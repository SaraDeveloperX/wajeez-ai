"""User-scoped retrieval of saved analysis snapshots for Ask Wajeez."""

from __future__ import annotations

import logging
import os
from typing import Optional
from uuid import UUID

import httpx

from app.services.ask_evidence_bundle import AskPersistenceError, shared_ask_storage_required

logger = logging.getLogger(__name__)


def _configuration() -> tuple[str, str] | None:
    supabase_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    service_role_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not supabase_url or not service_role_key:
        return None
    return supabase_url, service_role_key


def _valid_uuid(value: Optional[str]) -> str | None:
    if not value:
        return None
    try:
        return str(UUID(value))
    except (TypeError, ValueError):
        return None


def _first_row(value: object) -> dict | None:
    if not isinstance(value, list):
        raise ValueError("Invalid saved analysis response")
    if not value:
        return None
    if not isinstance(value[0], dict):
        raise ValueError("Invalid saved analysis row")
    return value[0]


async def load_saved_analysis_context(
    *,
    user_id: Optional[str],
    repository_id: Optional[str],
    owner: str,
    repo: str,
) -> dict | None:
    """Return the user's latest saved snapshot without exposing service credentials."""
    if not user_id:
        return None
    configuration = _configuration()
    if not configuration:
        if shared_ask_storage_required():
            raise AskPersistenceError("Saved analysis storage is not configured.")
        return None

    supabase_url, service_role_key = configuration
    headers = {
        "apikey": service_role_key,
        "Authorization": f"Bearer {service_role_key}",
    }
    resolved_repository_id = _valid_uuid(repository_id)

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            if not resolved_repository_id and owner and repo:
                repository_response = await client.get(
                    f"{supabase_url}/rest/v1/repositories",
                    headers=headers,
                    params={
                        "select": "id",
                        "user_id": f"eq.{user_id}",
                        "owner": f"eq.{owner}",
                        "repo": f"eq.{repo}",
                        "limit": "1",
                    },
                )
                repository_response.raise_for_status()
                repository_row = _first_row(repository_response.json())
                resolved_repository_id = _valid_uuid(
                    str(repository_row.get("id")) if repository_row else None
                )
                if repository_row is not None and not resolved_repository_id:
                    raise ValueError("Invalid saved repository identity")

            if not resolved_repository_id:
                return None

            history_response = await client.get(
                f"{supabase_url}/rest/v1/analysis_history",
                headers=headers,
                params={
                    "select": "result_snapshot",
                    "repository_id": f"eq.{resolved_repository_id}",
                    "user_id": f"eq.{user_id}",
                    "order": "created_at.desc",
                    "limit": "1",
                },
            )
            history_response.raise_for_status()
            history_row = _first_row(history_response.json())
            if history_row is None:
                return None
            snapshot = history_row.get("result_snapshot")
            if not isinstance(snapshot, dict):
                raise ValueError("Invalid saved analysis snapshot")
            return snapshot
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Saved analysis lookup failed: %s", type(exc).__name__)
        raise AskPersistenceError("Saved analysis storage could not be read; retry when available.") from exc
