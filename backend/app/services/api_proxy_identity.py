"""Authenticate the server-only Next.js proxy envelope before trusting its IP.

The HMAC binds request bytes, browser provenance, and credentials. TLS keeps the
envelope private between hosts. Freshness bounds captured requests; the nonce is
not a claim of shared replay prevention. Unsigned production ingress must be
disabled by configuring the shared key before proxy traffic is enabled.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import os
import re
import time

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


PROXY_BODY_MAX_BYTES = 1_048_576
PROXY_BODY_TIMEOUT_SECONDS = 10.0
PROXY_MAX_CLOCK_SKEW_SECONDS = 60
_PREFIX = b"x-wajeez-proxy-"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_PATHS = frozenset({"/api/analyze", "/api/chat"})
_HEX_64 = re.compile(r"[0-9a-f]{64}")
_HEX_32 = re.compile(r"[0-9a-f]{32}")
_TIMESTAMP = re.compile(r"[1-9][0-9]{0,10}")
_ENVELOPE_NAMES = frozenset({
    b"x-wajeez-proxy-timestamp", b"x-wajeez-proxy-nonce", b"x-wajeez-proxy-ip",
    b"x-wajeez-proxy-body-sha256", b"x-wajeez-proxy-signature",
})
_SIGNED_HEADER_BOUNDS = {
    b"origin": 256, b"referer": 4096, b"sec-fetch-site": 32,
    b"authorization": 8192, b"cookie": 8192, b"content-type": 256,
}


def _ascii_header(raw: bytes, maximum: int) -> str | None:
    if len(raw) > maximum or any(value < 32 or value > 126 for value in raw):
        return None
    return raw.decode("ascii")


async def _reject(scope: Scope, receive: Receive, send: Send, status: int = 403) -> None:
    if status == 503:
        detail: object = {"code": "api_proxy_unavailable", "retryable": True,
                          "message": "API access is temporarily unavailable. Please retry."}
    elif status == 413:
        detail = "Request body is too large."
    elif status == 408:
        detail = "Request body timed out. Please retry."
    else:
        detail = "Request could not be authorized."
    await JSONResponse(status_code=status, content={"detail": detail})(scope, receive, send)


class ApiProxyIdentityMiddleware:
    """Only a valid HMAC envelope can replace the transport client address.

When the key is absent, legacy direct traffic remains unchanged, but proxy
headers cannot opt callers into trusting an arbitrary IP. Once configured, all
unsafe API calls require the proxy, including originless API clients. Their
existing Bearer authorization remains enforced by the route after verification.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") in _SAFE_METHODS
                or not (path == "/api" or path.startswith("/api/"))):
            await self.app(scope, receive, send)
            return

        secret = os.environ.get("WAJEEZ_API_PROXY_SECRET", "")
        headers: dict[bytes, list[bytes]] = {}
        for name, value in scope.get("headers", []):
            headers.setdefault(name.lower(), []).append(value)
        proxy_names = {name for name in headers if name.startswith(_PREFIX)}
        if not secret:
            if proxy_names:
                await _reject(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if not _HEX_64.fullmatch(secret):
            await _reject(scope, receive, send, 503)
            return
        if (proxy_names != _ENVELOPE_NAMES or path not in _PATHS
                or scope.get("query_string", b"")
                or scope.get("raw_path", path.encode("ascii", errors="replace")) != path.encode("ascii")):
            await _reject(scope, receive, send)
            return

        # Duplicates and non-ASCII signed fields would otherwise introduce
        # differences between Python and fetch/header canonicalization.
        values: dict[bytes, str] = {}
        for name, bound in {**_SIGNED_HEADER_BOUNDS,
                            **{name: 64 for name in _ENVELOPE_NAMES}}.items():
            supplied = headers.get(name, [])
            if len(supplied) > 1:
                await _reject(scope, receive, send)
                return
            value = _ascii_header(supplied[0], bound) if supplied else ""
            if value is None:
                await _reject(scope, receive, send)
                return
            values[name] = value

        timestamp = values[b"x-wajeez-proxy-timestamp"]
        nonce = values[b"x-wajeez-proxy-nonce"]
        client_ip = values[b"x-wajeez-proxy-ip"]
        digest = values[b"x-wajeez-proxy-body-sha256"]
        signature = values[b"x-wajeez-proxy-signature"]
        if (not _TIMESTAMP.fullmatch(timestamp) or not _HEX_32.fullmatch(nonce)
                or not _HEX_64.fullmatch(digest) or not _HEX_64.fullmatch(signature)
                or abs(time.time() - int(timestamp)) > PROXY_MAX_CLOCK_SKEW_SECONDS
                or any(character in client_ip for character in ("%", ",", " "))):
            await _reject(scope, receive, send)
            return
        try:
            verified_ip = str(ipaddress.ip_address(client_ip))
        except ValueError:
            await _reject(scope, receive, send)
            return

        canonical = "\n".join([
            "wajeez-proxy-v1", timestamp, nonce, scope["method"], path, client_ip, digest,
            values[b"origin"], values[b"referer"], values[b"sec-fetch-site"],
            hashlib.sha256(values[b"authorization"].encode("ascii")).hexdigest(),
            hashlib.sha256(values[b"cookie"].encode("ascii")).hexdigest(), values[b"content-type"],
        ])
        expected = hmac.new(bytes.fromhex(secret), canonical.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            await _reject(scope, receive, send)
            return

        async def read_body() -> bytes:
            chunks: list[bytes] = []
            size = 0
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    raise ValueError("Request did not complete")
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > PROXY_BODY_MAX_BYTES:
                    raise OverflowError("Request exceeds body bound")
                chunks.append(chunk)
                if not message.get("more_body", False):
                    return b"".join(chunks)

        try:
            body = await asyncio.wait_for(read_body(), timeout=PROXY_BODY_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            await _reject(scope, receive, send, 408)
            return
        except OverflowError:
            await _reject(scope, receive, send, 413)
            return
        except ValueError:
            await _reject(scope, receive, send, 400)
            return
        if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), digest):
            await _reject(scope, receive, send)
            return

        # Scope replacement occurs only after every authenticated byte matches.
        client = scope.get("client")
        verified_scope = {**scope, "client": (verified_ip, client[1] if client else 0),
                          "headers": [(name, value) for name, value in scope.get("headers", [])
                                      if not name.lower().startswith(_PREFIX)]}
        replayed = False
        async def replay_body() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(verified_scope, replay_body, send)
