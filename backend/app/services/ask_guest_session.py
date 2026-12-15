"""Cookie-bound guest access for the server-side Analyze-to-Ask handoff.

The session value is an opaque bearer secret confined to an HttpOnly cookie.
Access principals contain only its digest; IP-based quotas remain independent.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets

from fastapi import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send


GUEST_SESSION_COOKIE = "wajeez_ask_session"
GUEST_SESSION_MAX_AGE = 24 * 60 * 60
_SESSION_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def _valid_session(value: object) -> bool:
    if not isinstance(value, str) or not _SESSION_PATTERN.fullmatch(value):
        return False
    # Reject noncanonical padding bits as well as malformed values.
    raw = base64.urlsafe_b64decode(value + "=")
    return len(raw) == 32 and base64.urlsafe_b64encode(raw).decode().rstrip("=") == value


def _request_session(request: Request) -> str | None:
    value = getattr(request.state, "ask_guest_session", None)
    if _valid_session(value):
        return value
    value = request.cookies.get(GUEST_SESSION_COOKIE)
    return value if _valid_session(value) else None


def ensure_guest_session(request: Request) -> str:
    """Establish an Analyze session; callers must attach newly minted cookies."""
    value = _request_session(request)
    if value is None:
        value = secrets.token_urlsafe(32)
        request.state.ask_guest_session_minted = True
    request.state.ask_guest_session = value
    return value


def get_guest_principal(request: Request | None) -> str | None:
    """Consume an existing session without minting one or consulting the IP."""
    value = _request_session(request) if request is not None else None
    return f"guest-session:{hashlib.sha256(value.encode()).hexdigest()}" if value else None


def _is_production() -> bool:
    return any(os.environ.get(name, "").strip().lower() in {"production", "prod"}
               for name in ("ENVIRONMENT", "APP_ENV"))


def _attach_session_cookie(response: Response, request: Request) -> None:
    local_http = (request.url.scheme == "http" and
                  request.url.hostname in {"localhost", "127.0.0.1", "::1"} and
                  not _is_production())
    response.set_cookie(
        GUEST_SESSION_COOKIE,
        request.state.ask_guest_session,
        max_age=GUEST_SESSION_MAX_AGE,
        path="/api",
        secure=not local_http,
        httponly=True,
        samesite="lax" if local_http else "none",
    )


class AskGuestSessionMiddleware:
    """Mint/refresh sessions on Analyze; each new context gets a full cookie TTL."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or scope.get("method") != "POST" or
                scope.get("path", "").rstrip("/") != "/api/analyze"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        ensure_guest_session(request)

        async def send_with_session(message: Message) -> None:
            if message["type"] == "http.response.start":
                cookie_response = Response()
                _attach_session_cookie(cookie_response, request)
                message = {**message, "headers": [
                    *message.get("headers", []),
                    *[(name, value) for name, value in cookie_response.raw_headers
                      if name == b"set-cookie"],
                ]}
            await send(message)

        await self.app(scope, receive, send_with_session)
