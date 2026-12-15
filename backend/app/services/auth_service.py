"""Verify Supabase access tokens against server-configured trust anchors."""

import json
import logging
import os
from threading import Lock
from time import monotonic as _monotonic
from typing import Optional
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

_JWKS_TTL_SECONDS = 300
_JWKS_REFRESH_INTERVAL_SECONDS = 30
_JWKS_TIMEOUT_SECONDS = 5
_JWKS_MAX_BYTES = 65536
_JWKS_MAX_KEYS = 32
_MAX_KID_LENGTH = 128
_MAX_TOKEN_LENGTH = 16384


class _JWKSUnavailable(Exception):
    """Discovery failed; no expired key may be used to authenticate."""


def _trusted_issuer() -> str:
    # Never derive discovery or issuer from a JWT claim, jku, x5u, or jwk.
    configured = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    try:
        parsed = urlsplit(configured)
        if (not configured or any(ord(c) <= 32 or ord(c) >= 127 for c in configured)
                or any(c in configured for c in "\\%?#")
                or parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("Invalid Supabase origin")
        parsed.port  # Validate malformed and out-of-range ports.
    except ValueError:
        logger.error("SUPABASE_URL must be a trusted HTTPS project origin")
        raise HTTPException(status_code=500, detail="Server authentication misconfiguration") from None
    return configured + "/auth/v1"


def _valid_kid(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_KID_LENGTH and not value.isspace()


def _fetch_jwks(url: str) -> dict:
    """Bound discovery latency/size and refuse redirects to another trust anchor."""
    try:
        deadline = _monotonic() + _JWKS_TIMEOUT_SECONDS
        with httpx.Client(timeout=_JWKS_TIMEOUT_SECONDS, follow_redirects=False,
                          trust_env=False) as client:
            with client.stream("GET", url, headers={"Accept": "application/json"}) as response:
                if response.status_code != 200:
                    raise _JWKSUnavailable()
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=8192):
                    body.extend(chunk)
                    if len(body) > _JWKS_MAX_BYTES or _monotonic() > deadline:
                        raise _JWKSUnavailable()
        document = json.loads(body)
        if (not isinstance(document, dict) or not isinstance(document.get("keys"), list)
                or len(document["keys"]) > _JWKS_MAX_KEYS):
            raise _JWKSUnavailable()
        return document
    except (httpx.HTTPError, ValueError, RecursionError) as exc:
        raise _JWKSUnavailable() from exc


def _es256_keys(document: dict) -> dict:
    keys = {}
    seen = set()
    for entry in document["keys"]:
        if not isinstance(entry, dict):
            raise _JWKSUnavailable()
        kid = entry.get("kid")
        if not _valid_kid(kid):
            continue
        if kid in seen:
            # A kid must resolve to exactly one key, including across algorithms.
            raise _JWKSUnavailable()
        seen.add(kid)
        if (entry.get("kty") != "EC" or entry.get("crv") != "P-256"
                or entry.get("alg") not in (None, "ES256")
                or entry.get("use") not in (None, "sig")
                or entry.get("key_ops") not in (None, ["verify"])
                or "d" in entry):
            continue
        try:
            keys[kid] = jwt.PyJWK.from_dict(entry, algorithm="ES256").key
        except (jwt.PyJWTError, ValueError, TypeError):
            # An unusable key cannot authenticate; never reinterpret its algorithm.
            continue
    return keys


class _JWKSCache:
    """One bounded project cache per process; refreshes replace, never merge, keys.

    Unknown kids can trigger one refresh per 30 seconds (also bounds outage retries).
    Keys expire after five minutes, regardless of provider Cache-Control. A failed
    refresh preserves only still-fresh keys; it never extends their expiration.
    Supabase's own edge cache may delay discovery of rotations/revocations further.
    """

    def __init__(self):
        self._lock = Lock()
        self._url = None
        self._keys = {}
        self._expires_at = 0.0
        self._last_attempt = None
        self._refresh_failed = False

    def signing_key(self, url: str, kid: str):
        with self._lock:
            if url != self._url:
                self._url = url
                self._keys = {}
                self._expires_at = 0.0
                self._last_attempt = None
                self._refresh_failed = False
            now = _monotonic()
            fresh = now < self._expires_at
            if fresh and kid in self._keys:
                return self._keys[kid]
            if (self._last_attempt is not None
                    and now - self._last_attempt < _JWKS_REFRESH_INTERVAL_SECONDS):
                if not fresh or self._refresh_failed:
                    raise _JWKSUnavailable()
                raise jwt.InvalidTokenError("Unknown signing key")
            self._last_attempt = now
            try:
                keys = _es256_keys(_fetch_jwks(url))
            except _JWKSUnavailable:
                self._refresh_failed = True
                raise
            self._keys = keys
            self._expires_at = _monotonic() + _JWKS_TTL_SECONDS
            self._refresh_failed = False
            if kid not in keys:
                raise jwt.InvalidTokenError("Unknown signing key")
            return keys[kid]


_jwks_cache = _JWKSCache()


def _decode_access_token(token: str) -> dict:
    header = jwt.get_unverified_header(token)
    # Headers are untrusted selectors only. Both branches pin their own algorithm
    # and key type; an ES256 failure must never fall back to a shared secret.
    algorithm = header.get("alg")
    if algorithm not in ("ES256", "HS256") or header.get("crit") or header.get("b64") is False:
        raise jwt.InvalidTokenError("Unsupported JWT header")
    if algorithm == "ES256" and not _valid_kid(header.get("kid")):
        raise jwt.InvalidTokenError("Missing or invalid signing key id")
    secret = os.environ.get("SUPABASE_JWT_SECRET")
    if algorithm == "HS256" and (not secret or not secret.strip()):
        raise jwt.InvalidTokenError("Legacy verification is not configured")
    issuer = _trusted_issuer()
    options = {"require": ["iss", "aud", "exp", "sub", "role"], "strict_aud": True}
    if algorithm == "ES256":
        key = _jwks_cache.signing_key(issuer + "/.well-known/jwks.json", header["kid"])
        payload = jwt.decode(token, key, algorithms=["ES256"], audience="authenticated",
                             issuer=issuer, options=options)
    else:
        payload = jwt.decode(token, secret, algorithms=["HS256"], audience="authenticated",
                             issuer=issuer, options=options)
    # PyJWT accepts some coercible NumericDates; our access-token contract is strict.
    if (not isinstance(payload["sub"], str) or not payload["sub"].strip()
            or payload["role"] != "authenticated"
            or any(type(payload[claim]) is not int for claim in ("exp", "iat", "nbf")
                   if claim in payload)):
        raise jwt.InvalidTokenError("Invalid identity or time claims")
    return payload


def get_optional_user_id(request: Request) -> Optional[str]:
    """Only absent credentials may become a guest when REQUIRE_AUTH is false.

    Supplied credentials must always verify. Discovery failures return 503;
    invalid tokens return 401 without revealing token contents or key details.
    """
    require_auth = os.environ.get("REQUIRE_AUTH", "false").lower() in ("true", "1", "yes")
    authorization = request.headers.getlist("Authorization")
    if not authorization:
        if require_auth:
            raise HTTPException(status_code=401, detail="Authentication required")
        return None
    try:
        if len(authorization) != 1 or not authorization[0].startswith("Bearer "):
            raise jwt.InvalidTokenError("Invalid authorization header")
        token = authorization[0][7:]
        if not token or len(token) > _MAX_TOKEN_LENGTH or any(c.isspace() for c in token):
            raise jwt.InvalidTokenError("Invalid bearer token")
        return _decode_access_token(token)["sub"]
    except _JWKSUnavailable:
        logger.warning("JWT key discovery unavailable")
        raise HTTPException(status_code=503, detail="Authentication temporarily unavailable") from None
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        logger.warning("JWT verification failed: %s", type(exc).__name__)
        raise HTTPException(status_code=401, detail="Invalid authentication token") from None
