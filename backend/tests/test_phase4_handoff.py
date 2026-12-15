import asyncio
import pytest
from unittest.mock import patch

from fastapi import Request
from app.api import analyze, chat
from app.schemas.analyze_schema import AnalyzeRequest, ChatRequest
from app.services import ask_evidence_bundle as bundles
from test_phase4_ask_retrieval import fixture_bundle
from test_performance_caching import Replay, surface_fixture


@pytest.fixture(autouse=True)
def local_persistence_only(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")


def request(host="127.0.0.1"):
    return Request({"type": "http", "client": (host, 1000), "headers": [], "method": "POST", "path": "/api/chat"})


def test_guest_and_saved_authenticated_handles_load_server_side(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setenv("RATE_LIMIT_IP_HASH_SECRET", "local-test-secret")
    async def no_remote(*args): return False
    async def run():
        for user in [None, "alice"]:
            session_request = request()
            from app.services.ask_guest_session import ensure_guest_session
            ensure_guest_session(session_request)
            principal = bundles.ask_evidence_principal(session_request, user)
            handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=principal)
            # The browser supplies only a revision descriptor and opaque ID.
            body = ChatRequest(question="What is the role of Engine?", repository={"owner": "example", "name": "library"},
                               analysis_context_id=handle,
                               analysis_context={"repository_code_index": {"descriptor": True, "repository": "example/library", "ref": "a" * 40}})
            with patch.object(chat, "embed_texts", side_effect=AssertionError("vector dependency")):
                with patch.object(chat, "load_saved_analysis_context", side_effect=AssertionError("handle must not load latest snapshot")):
                    answer = await chat.chat_with_repo(body, user_id=user, request=session_request)
                assert answer.sources and answer.confidence != "low" and "coordinates invocation" in answer.answer
                denied = await chat.chat_with_repo(body, user_id="bob", request=request())
                assert not denied.sources and denied.grounding == "insufficient"
            snapshot = {"analysis_context_id": handle, "repository_code_index": body.analysis_context["repository_code_index"]}
            async def saved(**kwargs): return snapshot
            if user:
                with patch.object(chat, "load_saved_analysis_context", saved):
                    reopened = await chat.chat_with_repo(ChatRequest(question=body.question, repository=body.repository,
                                                                     repository_id="saved-repository"), user_id=user, request=request())
                    assert reopened.sources and "coordinates invocation" in reopened.answer
    with patch.object(bundles, "_save_remote", no_remote):
        asyncio.run(run())


def test_analyze_writes_guest_context_without_changing_results(tmp_path, monkeypatch):
    import httpx
    from app.services import github_service
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path / "ask"))
    monkeypatch.setenv("WAJEEZ_CODE_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("RATE_LIMIT_IP_HASH_SECRET", "local-test-secret")
    monkeypatch.setenv("ENABLE_INITIAL_INDEXING", "false")
    f = surface_fixture()
    # Use an unambiguous single-product fixture for the successful handoff.
    f["contents"] = {p: c for p, c in f["contents"].items() if "beta" not in p}
    f["tree"] = [r for r in f["tree"] if r["path"] in f["contents"]]
    replay = Replay(f)
    original_client = httpx.AsyncClient
    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(replay.handle)
        return original_client(*args, **kwargs)
    async def no_remote(*args): return False
    async def run():
        session_request = request()
        result = await analyze.analyze_repo(AnalyzeRequest(github_url="https://github.com/" + f["repository"]),
                                            user_id=None, request=session_request)
        assert result.analysis_context_id
        assert not hasattr(result, "selected_sources")
        bundle = await bundles.load_ask_evidence_bundle(result.analysis_context_id,
                    principal=bundles.ask_evidence_principal(session_request, None), repository=f["repository"], ref=f["commit"])
        assert bundle and bundle["rag_indexing"]["status"] == "indexing_skipped"
        assert bundle["important_files"] or bundle["professional_evidence"]["important_files"]
    with patch.object(github_service.httpx, "AsyncClient", client), patch.object(bundles, "_save_remote", no_remote):
        asyncio.run(run())


def test_same_revision_handle_cannot_be_rebound_to_another_surface(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    async def no_remote(*args): return False
    async def run():
        b = fixture_bundle()
        b["surface_selection"] = {"analysis_mode": "selected_product", "selected_surface_id": "alpha"}
        handle = await bundles.save_ask_evidence_bundle(b, principal="user:alice")
        body = ChatRequest(question="What is the role of Engine?", repository={"owner": "example", "name": "library"},
                           analysis_context_id=handle,
                           analysis_context={"repository_code_index": {"repository": "example/library", "ref": "a" * 40},
                                             "surface_selection": {"analysis_mode": "selected_product", "selected_surface_id": "beta"}})
        response = await chat.chat_with_repo(body, user_id="alice", request=request())
        assert response.grounding == "insufficient" and not response.sources
    with patch.object(bundles, "_save_remote", no_remote):
        asyncio.run(run())


def test_malformed_handle_descriptors_fail_closed_without_server_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    async def no_remote(*args): return False
    async def run():
        handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal="user:alice")
        for context in [{"repository_code_index": "malformed"},
                        {"repository_code_index": {"ref": "a" * 40}, "surface_selection": ["analysis_mode"]}]:
            body = ChatRequest(question="What is the role of Engine?", repository={"owner": "example", "name": "library"},
                               analysis_context_id=handle, analysis_context=context)
            result = await chat.chat_with_repo(body, user_id="alice", request=request())
            assert not result.sources and result.grounding == "insufficient"
    with patch.object(bundles, "_save_remote", no_remote):
        asyncio.run(run())
