"""Temporary History failures never masquerade as absent Ask evidence."""

import asyncio
from unittest.mock import patch

import httpx
import pytest

# Application imports must never load the workspace's dotenv configuration.
with patch("dotenv.load_dotenv", return_value=False):
    from app.api import chat
    from app.services import analysis_context_service as history
    from app.services.ask_evidence_bundle import AskPersistenceError
    from app.services import rate_limit_service

from fastapi import FastAPI


USER = "11111111-1111-4111-8111-111111111111"
REPOSITORY = "22222222-2222-4222-8222-222222222222"


def use_storage(monkeypatch, handler):
    monkeypatch.setattr(history, "_configuration", lambda: ("https://fixture.invalid", "fixture-key"))
    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(history.httpx, "AsyncClient", client)
    return real_client


def load(repository_id=REPOSITORY):
    return history.load_saved_analysis_context(
        user_id=USER, repository_id=repository_id, owner="example", repo="library",
    )


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_history_http_outage_is_recoverable(monkeypatch, status):
    use_storage(monkeypatch, lambda request: httpx.Response(status, json={"message": "private backend detail"}))
    with pytest.raises(AskPersistenceError):
        asyncio.run(load())


def test_history_transport_timeout_is_recoverable(monkeypatch):
    def timeout(request):
        raise httpx.ReadTimeout("private storage endpoint", request=request)

    use_storage(monkeypatch, timeout)
    with pytest.raises(AskPersistenceError):
        asyncio.run(load())


@pytest.mark.parametrize("payload", [{}, [None], [{"result_snapshot": "invalid"}], [{"unrelated": "value"}]])
def test_malformed_history_response_is_not_missing_history(monkeypatch, payload):
    use_storage(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(AskPersistenceError):
        asyncio.run(load())


def test_invalid_json_is_recoverable(monkeypatch):
    use_storage(monkeypatch, lambda request: httpx.Response(200, content=b"invalid json"))
    with pytest.raises(AskPersistenceError):
        asyncio.run(load())


def test_proven_missing_history_remains_absent(monkeypatch):
    use_storage(monkeypatch, lambda request: httpx.Response(200, json=[]))
    assert asyncio.run(load()) is None


def test_missing_production_storage_configuration_is_recoverable(monkeypatch):
    monkeypatch.setattr(history, "_configuration", lambda: None)
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(AskPersistenceError):
        asyncio.run(load())


def test_blank_local_legacy_configuration_preserves_absent_context(monkeypatch):
    monkeypatch.setattr(history, "_configuration", lambda: None)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    assert asyncio.run(load()) is None


@pytest.mark.parametrize("payload", [{}, [None], [{"id": "invalid"}]])
def test_malformed_repository_resolution_is_recoverable(monkeypatch, payload):
    use_storage(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(AskPersistenceError):
        asyncio.run(load(repository_id=None))


def test_valid_history_preserves_handle_and_scopes_lookup_to_user(monkeypatch):
    snapshot = {"analysis_context_id": "bound-handle", "repository_code_index": {"ref": "a" * 40}}

    def storage(request):
        assert request.url.host == "fixture.invalid"
        assert request.headers["authorization"] == "Bearer fixture-key"
        assert request.url.params["user_id"] == "eq." + USER
        if request.url.path.endswith("/repositories"):
            return httpx.Response(200, json=[{"id": REPOSITORY}])
        assert request.url.params["repository_id"] == "eq." + REPOSITORY
        return httpx.Response(200, json=[{"result_snapshot": snapshot}])

    use_storage(monkeypatch, storage)
    assert asyncio.run(load(repository_id=None)) == snapshot


@pytest.mark.parametrize("status,payload", [(503, {}), (404, {"code": "PGRST205"}), (200, [{"result_snapshot": "invalid"}])])
def test_no_handle_history_outage_returns_safe_503_before_retrieval(monkeypatch, status, payload):
    real_client = use_storage(monkeypatch, lambda request: httpx.Response(status, json=payload))
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append("external work")
        raise AssertionError("Persistence failure must stop before retrieval or quota acquisition")

    def forbidden_sync(*args, **kwargs):
        calls.append("quota")
        raise AssertionError("No analysis quota is acquired by a failed History reopen")

    for name in ("embed_texts", "search_chunks", "call_llm", "acquire_on_demand_evidence", "acquire_repository_code_index_evidence", "answer_bundle_question"):
        monkeypatch.setattr(chat, name, forbidden)
    monkeypatch.setattr(rate_limit_service, "acquire_analysis_quota", forbidden_sync)
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[chat.get_optional_user_id] = lambda: USER
    app.dependency_overrides[chat._enforce_chat_rate_limit] = lambda: None

    async def run():
        async with real_client(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            return await client.post("/api/chat", json={
                "question": "Where should I start?", "repository_id": REPOSITORY,
                "repository": {"owner": "example", "name": "library"},
            })

    response = asyncio.run(run())
    assert response.status_code == 503
    assert response.json() == {"detail": {
        "code": "ask_persistence_unavailable", "retryable": True,
        "message": "Ask evidence storage is temporarily unavailable. Please retry.",
    }}
    assert calls == []
