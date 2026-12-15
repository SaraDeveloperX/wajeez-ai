"""Local request limiting plus shared Supabase analysis quotas."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Deque

import httpx
from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

RATE_LIMIT_EXCEEDED_DETAIL = "Rate limit exceeded. Please try again later."
ANALYSIS_LIMIT_REACHED_DETAIL = (
    "Analysis limit reached. Please try again later or sign in to continue."
)
ANALYSIS_QUOTA_UNAVAILABLE_DETAIL = (
    "Analysis is temporarily unavailable. Please try again later."
)

DEFAULT_WINDOW_SECONDS = 60
DEFAULT_ANALYZE_RATE_LIMIT = 3
DEFAULT_CHAT_RATE_LIMIT = 30
DEFAULT_CHAT_ANALYSIS_CONTEXT_MAX_BYTES = 120_000
DEFAULT_GUEST_DAILY_ANALYSIS_LIMIT = 3
DEFAULT_USER_DAILY_ANALYSIS_LIMIT = 20
DEFAULT_ANALYSIS_RATE_LIMIT_PER_MINUTE = 3
DEFAULT_MAX_ACTIVE_ANALYSES_PER_KEY = 1

_buckets: dict[tuple[str, str], Deque[float]] = {}
_lock = Lock()


@dataclass(frozen=True)
class AnalysisQuotaLease:
    quota_key: str
    quota_type: str
    day: str


class QuotaBackendError(RuntimeError):
    """Raised when the shared quota store cannot be used safely."""


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default

    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default

    return value if value > 0 else default


def _limiter_enabled() -> bool:
    return _env_bool("RATE_LIMIT_ENABLED", True)


def _is_production() -> bool:
    environment = (
        os.environ.get("ENVIRONMENT")
        or os.environ.get("APP_ENV")
        or "development"
    )
    return environment.strip().lower() in {"production", "prod"}


def _is_missing_or_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    return (
        not normalized
        or normalized == "change-me"
        or normalized.startswith("your-")
        or "your-project" in normalized
    )


def _client_key(request: Request, user_id: str | None) -> str:
    if user_id:
        return f"user:{user_id}"

    host = request.client.host if request.client else "unknown"
    secret = os.environ.get("RATE_LIMIT_IP_HASH_SECRET", "")
    if not _is_missing_or_placeholder(secret):
        digest = hmac.new(
            secret.encode("utf-8"),
            host.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"guest:{digest}"

    return f"ip:{host}"


def _quota_identity(request: Request, user_id: str | None) -> tuple[str, str]:
    if user_id:
        return f"user:{user_id}", "user"

    secret = os.environ.get("RATE_LIMIT_IP_HASH_SECRET", "")
    if _is_missing_or_placeholder(secret):
        raise QuotaBackendError("IP hash secret is not configured")

    host = request.client.host if request.client else "unknown"
    digest = hmac.new(
        secret.encode("utf-8"),
        host.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"guest:{digest}", "guest_ip"


def enforce_rate_limit(
    *,
    request: Request,
    user_id: str | None,
    scope: str,
    limit_env: str,
    default_limit: int,
) -> None:
    """Secondary, process-local burst protection."""
    if not _limiter_enabled():
        return

    window_seconds = _env_positive_int(
        "RATE_LIMIT_WINDOW_SECONDS",
        DEFAULT_WINDOW_SECONDS,
    )
    limit = _env_positive_int(limit_env, default_limit)
    now = time.monotonic()
    cutoff = now - window_seconds
    bucket_key = (scope, _client_key(request, user_id))

    with _lock:
        bucket = _buckets.setdefault(bucket_key, deque())

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            raise HTTPException(
                status_code=429,
                detail=RATE_LIMIT_EXCEEDED_DETAIL,
            )

        bucket.append(now)


def _quota_configuration() -> tuple[str, str]:
    supabase_url = os.environ.get("SUPABASE_URL", "")
    service_role_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    ip_hash_secret = os.environ.get("RATE_LIMIT_IP_HASH_SECRET", "")

    if any(
        _is_missing_or_placeholder(value)
        for value in (supabase_url, service_role_key, ip_hash_secret)
    ):
        raise QuotaBackendError("Persistent quota configuration is incomplete")

    return supabase_url.rstrip("/"), service_role_key


async def _call_quota_rpc(function_name: str, payload: dict) -> object:
    supabase_url, service_role_key = _quota_configuration()
    url = f"{supabase_url}/rest/v1/rpc/{function_name}"
    headers = {
        "apikey": service_role_key,
        "Authorization": f"Bearer {service_role_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.error(
            "Persistent quota RPC '%s' failed: %s",
            function_name,
            type(exc).__name__,
        )
        raise QuotaBackendError("Persistent quota RPC failed") from exc


def _first_rpc_row(result: object) -> dict:
    if isinstance(result, list) and result and isinstance(result[0], dict):
        return result[0]
    if isinstance(result, dict):
        return result
    raise QuotaBackendError("Persistent quota RPC returned an invalid response")


async def acquire_analysis_quota(
    request: Request,
    user_id: str | None,
) -> AnalysisQuotaLease | None:
    """Atomically reserve daily, minute, and concurrency capacity."""
    if not _limiter_enabled():
        if _is_production():
            logger.error("Analysis quota is disabled in production")
            raise HTTPException(
                status_code=503,
                detail=ANALYSIS_QUOTA_UNAVAILABLE_DETAIL,
            )
        return None

    try:
        _quota_configuration()
        quota_key, quota_type = _quota_identity(request, user_id)
    except QuotaBackendError:
        if _is_production():
            logger.error("Persistent analysis quota is not configured")
            raise HTTPException(
                status_code=503,
                detail=ANALYSIS_QUOTA_UNAVAILABLE_DETAIL,
            )
        logger.warning(
            "Persistent analysis quota is unavailable outside production; "
            "using the process-local limiter only"
        )
        return None

    daily_limit = _env_positive_int(
        "USER_DAILY_ANALYSIS_LIMIT"
        if user_id
        else "GUEST_DAILY_ANALYSIS_LIMIT",
        DEFAULT_USER_DAILY_ANALYSIS_LIMIT
        if user_id
        else DEFAULT_GUEST_DAILY_ANALYSIS_LIMIT,
    )
    minute_limit = _env_positive_int(
        "ANALYSIS_RATE_LIMIT_PER_MINUTE",
        DEFAULT_ANALYSIS_RATE_LIMIT_PER_MINUTE,
    )
    max_active = _env_positive_int(
        "MAX_ACTIVE_ANALYSES_PER_KEY",
        DEFAULT_MAX_ACTIVE_ANALYSES_PER_KEY,
    )

    try:
        result = await _call_quota_rpc(
            "acquire_analysis_quota",
            {
                "p_quota_key": quota_key,
                "p_quota_type": quota_type,
                "p_daily_limit": daily_limit,
                "p_minute_limit": minute_limit,
                "p_max_active": max_active,
            },
        )
        row = _first_rpc_row(result)
    except QuotaBackendError:
        raise HTTPException(
            status_code=503,
            detail=ANALYSIS_QUOTA_UNAVAILABLE_DETAIL,
        )

    if row.get("allowed") is not True:
        raise HTTPException(
            status_code=429,
            detail=ANALYSIS_LIMIT_REACHED_DETAIL,
        )

    quota_day = str(row.get("quota_day") or "")
    if not quota_day:
        logger.error("Persistent quota acquire response omitted quota_day")
        raise HTTPException(
            status_code=503,
            detail=ANALYSIS_QUOTA_UNAVAILABLE_DETAIL,
        )

    return AnalysisQuotaLease(
        quota_key=quota_key,
        quota_type=quota_type,
        day=quota_day,
    )


async def release_analysis_quota(lease: AnalysisQuotaLease | None) -> None:
    """Release an acquired active-analysis slot without exposing RPC errors."""
    if lease is None:
        return

    try:
        await _call_quota_rpc(
            "release_analysis_quota",
            {
                "p_quota_key": lease.quota_key,
                "p_quota_type": lease.quota_type,
                "p_day": lease.day,
            },
        )
    except QuotaBackendError as exc:
        logger.error("Failed to release persistent analysis quota: %s", exc)


def chat_analysis_context_max_bytes() -> int:
    return _env_positive_int(
        "CHAT_ANALYSIS_CONTEXT_MAX_BYTES",
        DEFAULT_CHAT_ANALYSIS_CONTEXT_MAX_BYTES,
    )


def reset_rate_limits_for_tests() -> None:
    with _lock:
        _buckets.clear()
