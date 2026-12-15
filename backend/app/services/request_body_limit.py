"""Bound API request bodies before JSON parsing or application side effects."""
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

DEFAULT_MAX_BODY_BYTES = 8 * 1024 * 1024


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_bytes: int = DEFAULT_MAX_BODY_BYTES):
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") in {"GET", "HEAD", "OPTIONS"}
                or not (path == "/api" or path.startswith("/api/"))):
            await self.app(scope, receive, send)
            return

        async def reject(status: int, detail: str) -> None:
            await JSONResponse(status_code=status, content={"detail": detail})(scope, receive, send)

        lengths = [value for name, value in scope.get("headers", [])
                   if name.lower() == b"content-length"]
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit():
                await reject(400, "Invalid Content-Length.")
                return
            digits = lengths[0].lstrip(b"0") or b"0"
            if len(digits) > len(str(self.max_bytes)) or int(digits) > self.max_bytes:
                await reject(413, "Request body is too large.")
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                await reject(400, "Invalid request body.")
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_bytes:
                await reject(413, "Request body is too large.")
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        if lengths and len(body) != int(digits):
            await reject(400, "Invalid Content-Length.")
            return

        payload = bytes(body)
        del body
        replayed = False

        async def replay() -> dict:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": payload, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
