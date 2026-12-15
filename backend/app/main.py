from dotenv import load_dotenv
load_dotenv()

import logging
import json
import os
import sys

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.analyze import (
    current_analysis_log_context,
    router as analyze_router,
)
from app.api.chat import router as chat_router
from app.services.ask_evidence_cleanup import evidence_lifespan
from app.services.ask_guest_session import AskGuestSessionMiddleware
from app.services.api_proxy_identity import ApiProxyIdentityMiddleware
from app.services.request_security import RequestOriginMiddleware, serialized_http_origin
from app.services.request_body_limit import RequestBodyLimitMiddleware

logger = logging.getLogger(__name__)


def _configure_main_logger() -> None:
    logger.setLevel(logging.INFO)
    logger.disabled = False
    if not any(
        getattr(handler, "_wajeez_main_handler", False)
        for handler in logger.handlers
    ):
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._wajeez_main_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.propagate = False


_configure_main_logger()

app = FastAPI(
    title="Wajeez",
    description="GitHub Repository Intelligence Platform",
    version="0.1.0",
    lifespan=evidence_lifespan,
)

# CORS is configurable via CORS_ORIGINS env var (comma-separated).
_default_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]
_origins_raw = os.environ.get("CORS_ORIGINS", "")

def _normalize_cors_origins(raw_origins: str) -> list[str]:
    normalized: list[str] = []
    for raw_origin in raw_origins.split(","):
        origin = raw_origin.strip().rstrip("/")
        if origin and serialized_http_origin(origin) is None:
            raise ValueError("CORS_ORIGINS must contain exact HTTP(S) origins")
        if origin and origin not in normalized:
            normalized.append(origin)
    return normalized


cors_origins = _normalize_cors_origins(_origins_raw) or _default_origins

app.add_middleware(AskGuestSessionMiddleware)
# Proxy identity must authenticate the envelope and enforce its own timeout
# before the general body limit reads or replays any request bytes.
app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(ApiProxyIdentityMiddleware)
app.add_middleware(RequestOriginMiddleware, trusted_origins=cors_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _sanitize_validation_error(error: dict) -> dict:
    loc = error.get("loc", [])
    if not isinstance(loc, (list, tuple)):
        loc = [str(loc)]

    return {
        "type": str(error.get("type", "validation_error")),
        "loc": [
            item if isinstance(item, (str, int)) else str(item)
            for item in loc
        ],
        "msg": str(error.get("msg", "Invalid request input")),
    }


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
):
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                _sanitize_validation_error(error)
                for error in exc.errors()
            ],
        },
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    request_id, analysis_stage = current_analysis_log_context()
    payload = {
        "error_type": type(exc).__name__,
        "stage": analysis_stage or "unhandled_exception",
        "status_code": 500,
    }
    if request_id:
        payload["request_id"] = request_id
    logger.error(
        "application_error %s",
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ),
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal error occurred. Please try again later."},
    )


app.include_router(analyze_router)
app.include_router(chat_router)


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "wajeez"}
