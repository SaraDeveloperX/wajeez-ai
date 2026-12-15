"""Repository layout answers use scoped inventory, not inferred execution."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from starlette.requests import Request

from app.analyzers.query_modes import route_query
from app.api import chat
from app.schemas.analyze_schema import ChatRequest
from app.services import ask_evidence_bundle as bundles, ask_retrieval


REF = "a" * 40
QUESTION = "How is this project structured?"


def click_bundle():
    paths = ["README.md", "pyproject.toml", "src/click/__init__.py",
             "src/click/core.py", "src/click/decorators.py", "docs/index.rst",
             "examples/hello.py", "tests/test_core.py"]
    return {
        "version": bundles.BUNDLE_VERSION, "repository": "pallets/click", "ref": REF,
        "partial": True,
        "code_index": {"repository": "pallets/click", "ref": REF,
                       "files": [{"path": p, "status": "partial_source" if p.endswith("core.py") else "indexed"}
                                 for p in paths], "symbols": [], "relationships": [], "lookups": {}},
        "semantic_components": [{"id": "api", "label": "Public Click API",
                                 "owned_files": ["src/click/__init__.py"],
                                 "responsibility": "Re-exports the supported command-building API.",
                                 "evidence": [{"path": "src/click/__init__.py", "line": 1}]}],
        "selected_sources": [{"file_path": "src/click/core.py", "source_complete": False}],
        "product_flow": {}, "semantic_flow": {},
        "rag_indexing": {"status": "indexing_skipped", "indexed_chunks": 0},
    }


@pytest.mark.parametrize("question", [QUESTION, "How is the repository organized?",
    "How is this codebase organised?", "Explain the repository layout.",
    "What is the directory structure?", "Describe the folder organization.",
    "How are the packages arranged?", "Give me an overview of the project structure.",
    "How is this codebase laid out?", "What is the file layout?", "Explain its structure."])
def test_natural_structure_questions_have_architecture_intent(question):
    route = route_query(question)
    assert route.mode == "architecture"
    assert route.retrieval_intent == "architecture"
    packet = ask_retrieval.retrieve_ask_evidence(question, click_bundle())
    assert packet["retrieval_path"] == "repository_structure" and packet["facts"]


@pytest.mark.parametrize("question", ["How is this project's data structure stored?",
                                     "How does this project calculate memory layout?"])
def test_data_and_memory_structure_questions_keep_the_code_behavior_contract(question):
    assert route_query(question).mode == "code_behavior"


def test_directory_labels_cannot_inject_markdown_links():
    bundle = click_bundle()
    bundle["semantic_components"] = []
    bundle["code_index"]["files"] = [{"path": "docs[spoof](evil)/index.rst"}]
    response = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION, bundle))
    assert "docs\\[spoof\\](evil)/" in response.answer
    assert "[spoof](evil)" not in response.answer
    assert "/docs%5Bspoof%5D%28evil%29/index.rst" in response.answer


@pytest.mark.parametrize("rag", [{"status": "indexing_skipped", "indexed_chunks": 0},
                                  {"status": "completed", "indexed_chunks": 10}])
def test_exact_click_question_returns_layout_and_verified_components_without_vectors(rag):
    bundle = click_bundle()
    bundle["rag_indexing"] = rag
    with patch.object(ask_retrieval, "embed_texts", new_callable=AsyncMock) as embed, \
         patch.object(ask_retrieval, "search_chunks", new_callable=AsyncMock) as search, \
         patch.object(ask_retrieval, "call_llm", new_callable=AsyncMock) as llm:
        response = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION, bundle))
    embed.assert_not_called(); search.assert_not_called(); llm.assert_not_called()
    assert response.grounding == "strong"
    assert "Public Click API" in response.answer
    assert "Re-exports the supported command-building API" in response.answer
    for directory in ("src/click", "docs", "examples", "tests"):
        assert f"/tree/{REF}/{directory}" in response.answer
    assert f"/blob/{REF}/src/click/core.py" in response.answer
    assert "Observed" in response.answer and "incomplete" in response.answer.lower()
    assert "execution flow" in response.answer.lower()
    inventory = [s for s in response.sources if s.source_type == "repository_inventory"]
    assert inventory and all(s.line_start == 0 and s.line_end == 0 for s in inventory)
    assert {s.file_path for s in response.sources} <= {r["path"] for r in bundle["code_index"]["files"]}


def test_inventory_only_answer_does_not_infer_responsibilities_or_execution():
    bundle = click_bundle()
    bundle["semantic_components"] = []
    # Even a stored flow must not be substituted for the layout being asked for.
    bundle["semantic_flow"] = {"principal_flows": [{"steps": [{"label": "fabricated execution"}]}]}
    response = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION, bundle))
    assert response.sources and "core.py" in response.answer
    assert "fabricated execution" not in response.answer
    assert "engine" not in response.answer.lower()
    assert all(s.source_type == "repository_inventory" for s in response.sources)


@pytest.mark.parametrize("field,value", [("ref", "b" * 40), ("repository", "other/project")])
def test_mismatched_catalog_revision_or_repository_cannot_license_inventory(field, value):
    bundle = click_bundle()
    bundle["code_index"][field] = value
    packet = ask_retrieval.retrieve_ask_evidence(QUESTION, bundle)
    assert packet["blocked"] and not packet["facts"] and not packet["chunks"]


def test_mutable_revision_cannot_license_inventory():
    bundle = click_bundle()
    bundle["ref"] = bundle["code_index"]["ref"] = "main"
    packet = ask_retrieval.retrieve_ask_evidence(QUESTION, bundle)
    assert packet["blocked"] and not packet["facts"]


def test_inventory_and_component_responsibilities_stay_within_selected_scope():
    bundle = click_bundle()
    bundle["code_index"]["files"] += [{"path": "private/admin.py"}]
    bundle["surface_selection"] = {
        "analysis_mode": "selected_product", "selected_surface_id": "click",
        "candidate_surfaces": [{"surface_id": "click", "root": "src/click"},
                               {"surface_id": "admin", "root": "private"}],
    }
    bundle["semantic_components"] += [{"label": "Private administration",
        "owned_files": ["src/click/__init__.py", "private/admin.py"],
        "responsibility": "Controls privileged administration.",
        "evidence": [{"path": "src/click/__init__.py", "line": 1}]}]
    response = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION, bundle))
    assert response.sources
    assert "private" not in response.answer.lower() and "privileged" not in response.answer.lower()
    assert not any(s.file_path.startswith(("docs/", "examples/", "tests/", "private/")) for s in response.sources)
    denied = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION + " Include `private/admin.py`.", bundle))
    assert denied.grounding == "insufficient" and not denied.sources


def test_professional_scope_is_not_widened_to_the_entire_catalog():
    bundle = click_bundle()
    bundle["professional_evidence"] = {"architecture_summary": {"components": [
        {"files": ["src/click/__init__.py"], "evidence": [{"path": "src/click/__init__.py"}]}]}}
    response = asyncio.run(ask_retrieval.answer_bundle_question(QUESTION, bundle))
    assert response.sources
    assert {s.file_path for s in response.sources} <= {"README.md", "pyproject.toml", "src/click/__init__.py"}
    assert "core.py" not in response.answer


def test_large_catalog_respects_packet_and_answer_bounds():
    bundle = click_bundle()
    bundle["code_index"]["files"] += [{"path": f"packages/pkg{i}/module.py"} for i in range(2000)]
    packet = ask_retrieval.retrieve_ask_evidence(QUESTION, bundle)
    response = ask_retrieval.answer_from_packet(packet)
    assert packet["retrieval_path"] == "repository_structure"
    assert len(packet["chunks"]) <= ask_retrieval.MAX_PACKET_CHUNKS
    assert sum(len(c["text"]) for c in packet["chunks"]) <= ask_retrieval.MAX_PACKET_CHARS
    assert len(packet["facts"]) <= 7 and len(response.answer) < 4000


@pytest.mark.parametrize("principal,ref,selection", [
    ("mallory", REF, None), ("alice", "b" * 40, None),
    ("alice", REF, {"analysis_mode": "selected_product", "selected_surface_id": "other"}),
])
def test_structure_handle_rejects_unauthorized_principals_stale_revisions_and_scopes(
        tmp_path, monkeypatch, principal, ref, selection):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")
    async def run():
        bundle = click_bundle()
        bundle["surface_selection"] = {"analysis_mode": "selected_product", "selected_surface_id": "click"}
        handle = await bundles.save_ask_evidence_bundle(bundle, principal="user:alice")
        context = {"repository_code_index": {"repository": "pallets/click", "ref": ref}}
        if selection:
            context["surface_selection"] = selection
        body = ChatRequest(question=QUESTION, repository={"owner": "pallets", "name": "click"},
                           analysis_context_id=handle, analysis_context=context)
        request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 42)})
        with patch.object(chat, "answer_bundle_question", new_callable=AsyncMock) as retrieve:
            result = await chat.chat_with_repo(body, user_id=principal, request=request)
        retrieve.assert_not_called()
        assert result.grounding == "insufficient" and not result.sources
    with patch.object(bundles, "_save_remote", new=AsyncMock(return_value=False)):
        asyncio.run(run())


def test_bound_structure_handle_answers_after_reload_without_vectors(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")
    async def run():
        handle = await bundles.save_ask_evidence_bundle(click_bundle(), principal="user:alice")
        body = ChatRequest(question=QUESTION, repository={"owner": "pallets", "name": "click"},
            analysis_context_id=handle, analysis_context={"repository_code_index": {
                "descriptor": True, "repository": "pallets/click", "ref": REF}})
        request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 42)})
        response = await chat.chat_with_repo(body, user_id="alice", request=request)
        assert response.grounding == "strong" and response.sources
        assert "core.py" in response.answer and "Public Click API" in response.answer
    with patch.object(bundles, "_save_remote", new=AsyncMock(return_value=False)), \
         patch.object(ask_retrieval, "embed_texts", new_callable=AsyncMock) as embed:
        asyncio.run(run())
    embed.assert_not_called()
