"""Reject untrusted browser API writes before cookies, bodies or dependencies."""

from __future__ import annotations

from ipaddress import IPv6Address
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.services.auth_service import get_optional_user_id


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_FETCH_SITES = frozenset({"same-origin", "same-site", "none"})
_DOMAIN_AUTHORITY = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]+)?")
_IPV6_AUTHORITY = re.compile(r"\[[0-9A-Fa-f:]+\](?::[0-9]+)?")
ORIGIN_REJECTION_DETAIL = "Request origin is not allowed."


def serialized_http_origin(value: str) -> str | None:
    """Validate one exact HTTP(S) origin, without repairing request headers."""
    if (not value or any(ord(char) <= 32 or ord(char) >= 127 for char in value)
            or any(char in value for char in ("\\", "%", "*", ",", "?", "#"))):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment):
            return None
        # Accessing port validates malformed and out-of-range port values.
        parsed.port
        if parsed.netloc.startswith("["):
            if not _IPV6_AUTHORITY.fullmatch(parsed.netloc):
                return None
            IPv6Address(parsed.hostname)
        else:
            if not _DOMAIN_AUTHORITY.fullmatch(parsed.netloc):
                return None
            labels = parsed.hostname.removesuffix(".").split(".")
            if any(not label or len(label) > 63 or label.startswith("-")
                   or label.endswith("-") for label in labels):
                return None
        return value
    except ValueError:
        return None


def _referer_origin(value: str) -> str | None:
    if (not value or any(ord(char) <= 32 or ord(char) >= 127 for char in value)
            or "\\" in value or "#" in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.fragment or parsed.username is not None or parsed.password is not None:
            return None
        return serialized_http_origin(f"{parsed.scheme}://{parsed.netloc}")
    except ValueError:
        return None


class RequestOriginMiddleware:
    """CORS controls response access; this guard controls unsafe API execution.

    Originless cookie-free clients retain the existing route authentication.
    Cookies require trusted browser provenance, except non-browser clients whose
    Bearer token is verified by the existing auth service before any side effect.
    """

    def __init__(self, app: ASGIApp, *, trusted_origins: list[str]):
        self.app = app
        self.trusted_origins = frozenset(trusted_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") in _SAFE_METHODS
                or not (path == "/api" or path.startswith("/api/"))):
            await self.app(scope, receive, send)
            return
        if not self._allowed(scope):
            await JSONResponse(status_code=403, content={
                "detail": ORIGIN_REJECTION_DETAIL,
            })(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _allowed(self, scope: Scope) -> bool:
        headers: dict[bytes, list[str]] = {}
        for name, value in scope.get("headers", []):
            headers.setdefault(name.lower(), []).append(value.decode("latin-1"))
        origins = headers.get(b"origin", [])
        referers = headers.get(b"referer", [])
        if len(origins) > 1 or len(referers) > 1:
            return False

        # Same-origin browser calls can use the API directly. Forwarded headers
        # are deliberately not used to expand the trusted origin set here.
        hosts = headers.get(b"host", [])
        own_origin = (serialized_http_origin(f"{scope.get('scheme', '')}://{hosts[0]}")
                      if len(hosts) == 1 else None)

        def trusted(origin: str | None) -> bool:
            return bool(origin and (origin in self.trusted_origins or origin == own_origin))

        if origins:
            return trusted(serialized_http_origin(origins[0]))

        fetch_sites = headers.get(b"sec-fetch-site", [])
        if fetch_sites and (len(fetch_sites) != 1 or fetch_sites[0] not in _FETCH_SITES):
            return False
        if referers:
            return trusted(_referer_origin(referers[0]))
        if b"cookie" not in headers:
            return True

        # A Bearer header alone is not proof of authentication. Only verified
        # originless non-browser API clients may carry an incidental cookie.
        authorization = headers.get(b"authorization", [])
        if (fetch_sites or len(authorization) != 1
                or not authorization[0].startswith("Bearer ")):
            return False
        try:
            return bool(get_optional_user_id(Request(scope)))
        except HTTPException:
            return False
