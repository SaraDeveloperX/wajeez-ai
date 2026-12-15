"""Revision-bound Ask evidence survives an analysis worker restart."""

import asyncio
import hashlib
import json
import time
from functools import wraps
from pathlib import Path

import pytest

from app.services import ask_evidence_bundle as bundles


REF = "a" * 40
OTHER_REF = "b" * 40
REPOSITORY = "example/widgets"


@pytest.fixture(autouse=True)
def local_development_store(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SUPABASE_URL", "")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")


def async_test(function):
    @wraps(function)
    def run(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))
    return run


def _source(path: str, content: str) -> dict:
    return {"path": path, "content": content, "content_preview": content[:1000]}


def _analysis_inputs():
    path = "src/widgets/graph.py"
    lines = [f"# line {n}" for n in range(1, 19)]
    lines[3] = "class GraphBuilder:"
    lines[4] = "    def compile(self):"
    lines[5] = "        return Executable()"
    lines[12] = "class Executable:"
    lines[13] = "    def invoke(self):"
    lines[14] = "        return 1"
    content = "\n".join(lines) + "\n"
    source_digest = hashlib.sha256(content.encode()).hexdigest()
    relationship = {
        "evidence_id": "E1", "source_file": path,
        "source_symbol": "GraphBuilder.compile", "source_line": 6,
        "target_file": path, "target_symbol": "Executable",
        "relationship_type": "returns", "semantic_state": "verified",
        "direct": True, "conditional": False, "condition": None,
        "provenance": ["parser"], "source_digest": source_digest,
    }
    imported = {
        **relationship, "evidence_id": "E2", "source_line": 1,
        "relationship_type": "imports", "target_symbol": "something_else",
    }
    index = {
        "version": "12A.2", "repository": REPOSITORY, "ref": REF,
        "status": "partial", "complete": False,
        "incomplete_reasons": ["unreadable:src/widgets/other.py"],
        "files": [{"path": path, "indexed": True}],
        "symbols": [
            {"id": "S1", "name": "GraphBuilder", "qualified_name": "GraphBuilder",
             "file_path": path, "line_start": 4, "line_end": 7, "kind": "class",
             "exported": True},
            {"id": "S2", "name": "Executable", "qualified_name": "Executable",
             "file_path": path, "line_start": 13, "line_end": 16, "kind": "class",
             "exported": True},
        ],
        "relationships": [
            {"id": "R1", "source_file": path, "source_symbol": "GraphBuilder.compile",
             "source_line_start": 6, "target_file": path, "target_symbol": "Executable",
             "relationship_type": "returns", "resolved": True,
             "provenance": ["parser"]},
        ],
        "lookups": {"by_name": {"GraphBuilder": ["S1"], "Executable": ["S2"]},
                    "by_qualified_name": {}},
        "repository_identity": [], "source_provenance": [], "metrics": {},
    }
    semantic = {
        "principal_flows": [{
            "flow_id": "P1", "steps": [
                {"step_id": "A", "file": path, "symbol": "GraphBuilder.compile"},
                {"step_id": "B", "file": path, "symbol": "Executable"},
            ],
            "transitions": [{
                "source_step_id": "A", "target_step_id": "B",
                "relationship_type": "returns", "mode": "structural",
                "evidence_ids": ["E1"], "direct": False,
                "conditional": False,
            }],
        }],
        "components": [],
    }
    product = {
        "important_files": [{"path": path, "evidence_ids": ["E1"]}],
        "start_here": [{"path": path, "order": 1}],
        "flow": {"steps": [{"evidence_ids": ["E1"]}]},
    }
    return [_source(path, content)], {"relationships": [relationship, imported]}, semantic, index, product


def test_build_bundle_keeps_provenance_and_revision_without_full_source():
    raw, ir, semantic, index, product = _analysis_inputs()
    result = bundles.build_ask_evidence_bundle(
        REPOSITORY, REF, raw, ir, semantic, index, product,
        rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0},
    )
    assert result["repository"] == REPOSITORY
    assert result["ref"] == REF
    assert result["rag_indexing"]["status"] == "indexing_skipped"
    assert result["code_index"]["lookups"]["by_name"]["GraphBuilder"] == ["S1"]
    assert any(row["relationship_type"] == "returns" and row["transition_mode"] == "structural"
               for row in result["typed_relationships"])
    assert any(row["relationship_type"] == "imports" and row["transition_mode"] != "direct"
               for row in result["typed_relationships"])
    assert result["semantic_flow"]["principal_flows"][0]["transitions"][0]["evidence_ids"] == ["E1"]
    slices = result["selected_sources"]
    assert slices and all(row["line_start"] > 0 and row["line_end"] >= row["line_start"] for row in slices)
    assert all(row["source_digest"] == hashlib.sha256(raw[0]["content"].encode()).hexdigest() for row in slices)
    assert all(len(row["text"]) <= bundles.MAX_SOURCE_SLICE_CHARS for row in slices)
    assert raw[0]["content"] not in json.dumps(result)


@async_test
async def test_bundle_survives_memory_loss_and_rejects_wrong_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    async def no_remote(*args, **kwargs):
        return False
    monkeypatch.setattr(bundles, "_save_remote", no_remote)
    raw, ir, semantic, index, product = _analysis_inputs()
    bundle = bundles.build_ask_evidence_bundle(
        REPOSITORY, REF, raw, ir, semantic, index, product,
        rag_indexing={"status": "indexing_skipped"},
    )
    context_id = await bundles.save_ask_evidence_bundle(bundle, principal="guest:hashed-ip")
    assert context_id and len(context_id) >= 40
    assert await bundles.load_ask_evidence_bundle(
        context_id, principal="guest:hashed-ip", repository=REPOSITORY, ref=REF,
    ) == bundle
    assert await bundles.load_ask_evidence_bundle(
        context_id, principal="guest:other", repository=REPOSITORY, ref=REF,
    ) is None
    assert await bundles.load_ask_evidence_bundle(
        context_id, principal="guest:hashed-ip", repository=REPOSITORY, ref=OTHER_REF,
    ) is None
    assert await bundles.load_ask_evidence_bundle(
        context_id, principal="guest:hashed-ip", repository="other/widgets", ref=REF,
    ) is None
    assert await bundles.load_ask_evidence_bundle(
        "not-a-valid-context-id", principal="guest:hashed-ip", repository=REPOSITORY, ref=REF,
    ) is None


@async_test
async def test_bundle_expiry_and_failed_persistence_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("WAJEEZ_ASK_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setattr(bundles, "EVIDENCE_TTL_SECONDS", 1)
    async def no_remote(*args, **kwargs):
        return False
    monkeypatch.setattr(bundles, "_save_remote", no_remote)
    raw, ir, semantic, index, product = _analysis_inputs()
    bundle = bundles.build_ask_evidence_bundle(REPOSITORY, REF, raw, ir, semantic, index, product,
                                               rag_indexing={"status": "indexing_skipped"})
    context_id = await bundles.save_ask_evidence_bundle(bundle, principal="user:one")
    monkeypatch.setattr(bundles.time, "time", lambda: 10**12)
    assert await bundles.load_ask_evidence_bundle(context_id, principal="user:one",
                                                  repository=REPOSITORY, ref=REF) is None
    monkeypatch.setattr(bundles, "_save_local", lambda *args, **kwargs: False)
    assert await bundles.save_ask_evidence_bundle(bundle, principal="user:one") is None


def test_service_role_migration_is_backend_only():
    migration = (Path(__file__).resolve().parents[2] / "supabase" / "migrations"
                 / "20261005000000_ask_evidence_bundles.sql").read_text(encoding="utf-8").lower()
    assert "create table if not exists public.ask_evidence_bundles" in migration
    assert "enable row level security" in migration
    assert "revoke all" in migration and "from public, anon, authenticated" in migration
    assert "expires_at" in migration and "context_id_hash" in migration


def test_bundle_retains_verified_components_interfaces_and_reading_evidence():
    raw, ir, semantic, index, product = _analysis_inputs()
    proof = {"path": raw[0]["path"], "symbol": "GraphBuilder.compile", "line": 6,
             "confidence": "high", "direct": True}
    product["components"] = [{"label": "Execution engine", "responsibility": "Executes caller work.",
                              "owned_files": [raw[0]["path"]], "evidence": [proof]}]
    semantic["interfaces"] = [{"name": "GraphBuilder", "handler_file": raw[0]["path"],
                               "handler_symbol": "GraphBuilder", "evidence_ids": ["E1"]}]
    semantic["profile"] = "python_library"
    result = bundles.build_ask_evidence_bundle(REPOSITORY, REF, raw, ir, semantic, index, product,
                                               rag_indexing={"status": "indexing_skipped"})
    assert result["semantic_components"][0]["evidence"] == [proof]
    assert result["public_interfaces"][0]["handler_symbol"] == "GraphBuilder"
    assert result["repository_type"] == "python_library"
    assert result["important_files"] and result["reading_plan"]


def test_deep_method_slice_is_narrow_and_preserves_partial_source_coordinates():
    raw, ir, semantic, index, product = _analysis_inputs()
    path = raw[0]["path"]
    method = {"id": "deep", "name": "compile", "local_qualified_name": "GraphBuilder.compile",
              "file_path": path, "line_start": 5000, "line_end": 5100, "kind": "method"}
    index["symbols"].append(method)
    raw = [{"path": path, "content": "unmapped compressed preview", "structural_only": True,
            "source_complete": False, "source_slices": [
                {"start_line": 5000, "end_line": 5002, "content": "    def compile(self):\n        # build\n        return Executable()\n"}]}]
    result = bundles.build_ask_evidence_bundle(REPOSITORY, REF, raw, ir, semantic, index, product,
                                               rag_indexing={"status": "indexing_skipped"})
    slices = [s for s in result["selected_sources"] if s.get("symbol") == "GraphBuilder.compile"]
    assert slices and slices[0]["line_start"] == 5000 and slices[0]["line_end"] == 5002
    assert slices[0]["source_complete"] is False
    assert "unmapped" not in slices[0]["text"]


def test_bundle_preserves_file_digest_and_revision_licenses_vector_chunks():
    raw, ir, semantic, index, product = _analysis_inputs()
    index["source_provenance"] = {raw[0]["path"]: {"sha256": "digest", "line_count": 19}}
    result = bundles.build_ask_evidence_bundle(REPOSITORY, REF, raw, ir, semantic, index, product,
                                               rag_indexing={"status": "completed", "indexed_chunks": 1})
    assert result["code_index"]["source_provenance"][raw[0]["path"]]["sha256"] == "digest"
    assert result["vector_chunk_provenance"]
    assert "text" not in result["vector_chunk_provenance"][0]


def test_retained_index_symbols_keep_qualified_lookup_and_source_provenance():
    raw, ir, semantic, index, product = _analysis_inputs()
    index["symbols"].append({"id": "other", "name": "Helper", "local_qualified_name": "Helper",
                              "qualified_name": "other.module::Helper", "file_path": "other/module.py",
                              "line_start": 3, "line_end": 7, "kind": "class", "extraction_method": "python_ast"})
    index["source_provenance"] = {"other/module.py": {"sha256": "other-digest", "line_count": 10}}
    result = bundles.build_ask_evidence_bundle(REPOSITORY, REF, raw, ir, semantic, index, product,
                                               rag_indexing={"status": "indexing_skipped"})
    assert next(s for s in result["code_index"]["symbols"] if s["id"] == "other")["qualified_name"] == "other.module::Helper"
    assert result["code_index"]["source_provenance"]["other/module.py"]["sha256"] == "other-digest"
