"""Generic Phase 4 contracts; no repository-specific behavior."""
import asyncio
import hashlib
from unittest.mock import patch

from app.services import ask_evidence_bundle as bundles


def fixture_bundle():
    path, runtime = "src/graph.py", "src/runtime.py"
    proof = lambda p, s, n: {"path": p, "symbol": s, "line": n, "direct": True, "confidence": "high"}
    symbols = [
        {"id": "builder", "name": "Builder", "local_qualified_name": "Builder", "kind": "class", "file_path": path, "line_start": 1, "line_end": 999},
        {"id": "compile", "name": "compile", "local_qualified_name": "Builder.compile", "kind": "method", "file_path": path, "line_start": 800, "line_end": 830},
        {"id": "executable", "name": "Executable", "local_qualified_name": "Executable", "kind": "class", "file_path": path, "line_start": 1000, "line_end": 1100},
        {"id": "engine", "name": "Engine", "local_qualified_name": "Engine", "kind": "class", "file_path": runtime, "line_start": 10, "line_end": 200},
    ]
    relationships = [
        {"evidence_id": "return", "source_file": path, "source_symbol": "Builder.compile", "source_line": 829, "target_file": path, "target_symbol": "Executable", "relationship_type": "returns", "semantic_state": "semantically_verified", "provenance": ["parser"], "conditional": False},
        {"evidence_id": "inherit", "source_file": path, "source_symbol": "Executable", "source_line": 1000, "target_file": runtime, "target_symbol": "Engine", "relationship_type": "inherits", "semantic_state": "semantically_verified", "provenance": ["parser"], "conditional": False},
    ]
    components = [
        {"id": "api", "label": "Graph authoring", "type": "library_builder", "owned_files": [path], "owned_symbols": ["Builder", "Builder.compile"], "responsibility": "Compose graph nodes and edges through Builder.", "evidence": [proof(path, "Builder.compile", 829)]},
        {"id": "engine", "label": "Execution engine", "type": "library_executable", "owned_files": [runtime], "owned_symbols": ["Engine"], "responsibility": "Engine coordinates invocation and execution machinery.", "evidence": [proof(runtime, "Engine", 10)]},
        {"id": "state", "label": "State and channels", "type": "state_subsystem", "owned_files": [runtime], "owned_symbols": ["Channel.update"], "responsibility": "Read and apply updates through shared state interfaces.", "evidence": [proof(runtime, "Channel.update", 40)]},
        {"id": "checkpoints", "label": "Checkpoint persistence", "type": "persistence", "owned_files": [runtime], "responsibility": "Load and save execution state when a persistence implementation is configured.", "evidence": [proof(runtime, "Saver.load", 80)]},
        {"id": "caller", "label": "External caller", "type": "external_caller", "owned_files": [], "responsibility": "The library consumer invokes the returned executable.", "evidence": [proof(runtime, "Engine.invoke", 20)]},
    ]
    return {"version": bundles.BUNDLE_VERSION, "repository": "example/library", "ref": "a" * 40,
            "code_index": {"repository": "example/library", "ref": "a" * 40, "symbols": symbols,
                           "files": [{"path": path}, {"path": runtime}], "relationships": [], "lookups": {}},
            "typed_relationships": relationships, "semantic_components": components,
            "selected_sources": [{"file_path": path, "symbol": "Builder.compile", "line_start": 829, "line_end": 829, "text": "        return Executable()", "source_complete": True, "provenance": "complete_source_read"}],
            "important_files": [{"path": path, "role": "Graph authoring", "why_it_matters": "Compose graph nodes and edges.", "evidence": [proof(path, "Builder.compile", 829)]}],
            "reading_plan": [{"path": path, "order": 1, "what_to_understand": "Learn the graph API implementation.", "evidence": [proof(path, "Builder.compile", 829)]}],
            "product_flow": {"steps": [], "transitions": [{"source": "api", "target": "caller", "relationship": "external_handoff", "evidence": [proof(path, "Builder.compile", 829)]}]},
            "rag_indexing": {"status": "indexing_skipped", "indexed_chunks": 0}}


def packet(q, bundle=None):
    from app.services import ask_retrieval
    return ask_retrieval.retrieve_ask_evidence(q, bundle or fixture_bundle())


def test_exact_method_precedes_class_and_keeps_execution_boundary():
    p = packet("How does Builder.compile() lead to execution?")
    assert p["retrieval_path"] == "exact_symbol"
    assert p["chunks"][0]["symbol"] == "Builder.compile"
    assert p["chunks"][0]["line_start"] == 800
    assert any(c.get("source_type") == "selected_source_slice" and c["line_start"] == 829 for c in p["chunks"])
    assert "External caller" in " ".join(c["text"] for c in p["chunks"])
    assert "inherits" in " ".join(c["text"] for c in p["chunks"])


def test_returned_executable_chain_is_not_displaced_by_incidental_constructors():
    b = fixture_bundle()
    b["typed_relationships"] = [
        {**b["typed_relationships"][0], "target_symbol": f"Helper{n}", "relationship_type": "constructs"}
        for n in range(20)] + b["typed_relationships"]
    from app.services import ask_retrieval
    answer = ask_retrieval.answer_from_packet(packet("How does Builder.compile() lead to execution?", b))
    assert "inherits `Engine`" in answer.answer
    assert "external caller" in answer.answer.lower()
    assert "execution begins" in answer.answer.lower()
    assert "Helper" not in answer.answer


def test_claim_validator_accepts_component_evidence_despite_purpose_intent():
    from app.analyzers.claim_grounding import validate_claim_sources
    c = {"file_path": "src/runtime.py", "symbol": "Engine.invoke", "line_start": 20,
         "line_end": 20, "source_type": "semantic_component", "structured_evidence": True,
         "semantic_state": "semantically_verified", "evidence_direct": True,
         "text": "Engine coordinates invocation and internal execution machinery."}
    answer, paths = validate_claim_sources(
        [{"text": "Engine coordinates invocation and execution machinery.", "source_paths": ["src/runtime.py"]}],
        [c], {"src/runtime.py"}, intent="general_repository_purpose", query_mode="architecture")
    assert answer and paths == ["src/runtime.py"]
    answer, paths = validate_claim_sources(
        [{"text": "Engine sends marketing emails to every user.", "source_paths": ["src/runtime.py"]}],
        [c], {"src/runtime.py"}, intent="general_repository_purpose", query_mode="architecture")
    assert not answer and not paths


def test_conditional_edge_cannot_validate_an_unconditional_call():
    from app.analyzers.claim_grounding import validate_claim_sources
    c = {"file_path": "src/runtime.py", "symbol": "Engine.invoke", "line_start": 20,
         "line_end": 20, "source_type": "verified_relationship", "structured_evidence": True,
         "semantic_state": "semantically_verified", "evidence_direct": True,
         "relationship_type": "calls", "relationship_target": "Saver.load",
         "relationship_target_path": "src/saver.py", "conditional": True, "condition": "saver is configured",
         "text": "When saver is configured, Engine.invoke calls Saver.load."}
    for text, supported in [("Engine.invoke always calls Saver.load.", False),
                            ("Engine.invoke calls Saver.load.", False),
                            ("When saver is configured, Engine.invoke calls Saver.load.", True)]:
        answer, _ = validate_claim_sources([{"text": text, "source_paths": ["src/runtime.py"]}],
                                           [c], {"src/runtime.py", "src/saver.py"}, intent="architecture")
        assert bool(answer) is supported


def test_component_role_and_conceptual_questions_reuse_semantics():
    for q, expected in [("What is the role of Engine?", "Execution engine"),
                        ("How are state updates handled?", "State and channels"),
                        ("How does checkpointing participate?", "when a persistence implementation is configured")]:
        p = packet(q)
        assert p["chunks"] and expected in " ".join(c["text"] for c in p["chunks"])
        assert any(c["source_type"] == "semantic_component" for c in p["chunks"])


def test_navigation_uses_reading_evidence_and_is_led_by_implementation():
    p = packet("Where should I start reading the graph API implementation?")
    assert p["retrieval_path"] == "reading_plan"
    assert p["chunks"][0]["file_path"] == "src/graph.py"
    assert p["chunks"][0]["source_type"] == "reading_plan"


def test_ambiguous_and_unknown_symbols_fail_closed():
    b = fixture_bundle()
    b["code_index"]["symbols"].append({**b["code_index"]["symbols"][3], "file_path": "src/other.py"})
    b["code_index"]["files"].append({"path": "src/other.py"})
    assert packet("Where is Engine defined?", b)["clarification_candidates"]
    assert packet("What is the role of MissingEngine?")["chunks"] == []
    assert packet("How does quantum teleportation work?")["chunks"] == []
    assert packet("What does missing/file.py do?")["chunks"] == []


def test_conditional_relationship_wording_cannot_be_unconditional():
    b = fixture_bundle()
    b["typed_relationships"].append({**b["typed_relationships"][0], "source_symbol": "Engine.invoke",
                                     "source_file": "src/runtime.py", "target_symbol": "Saver.load",
                                     "relationship_type": "calls", "conditional": True, "condition": "self.saver is not None"})
    p = packet("How does checkpointing participate?", b)
    from app.services import ask_retrieval
    answer = ask_retrieval.answer_from_packet(p)
    assert "when" in answer.answer.lower() and answer.sources and answer.confidence != "low"
    assert "always" not in answer.answer.lower()


def test_vector_search_is_skipped_for_skipped_failed_and_zero_indexing():
    from app.services import ask_retrieval
    async def check():
        for status, count in [("indexing_skipped", 0), ("failed", 0), ("completed", 0)]:
            b = fixture_bundle(); b["rag_indexing"] = {"status": status, "indexed_chunks": count}
            with patch.object(ask_retrieval, "embed_texts", side_effect=AssertionError("unnecessary embedding")):
                await ask_retrieval.enrich_with_vectors("Explain execution", b, packet("Explain execution", b))
    asyncio.run(check())


def test_vector_enrichment_requires_revision_licensed_chunk_and_cannot_displace_exact():
    from app.services import ask_retrieval
    b = fixture_bundle()
    b["rag_indexing"] = {"status": "completed", "indexed_chunks": 2}
    digest = hashlib.sha256(b"optional tracing engine instrumentation").hexdigest()
    b["vector_chunk_provenance"] = [{"file_path": "src/runtime.py", "chunk_index": 1,
                                    "content_sha256": digest, "line_start": 100, "line_end": 104}]
    async def embed(_): return [[0.1]]
    async def search(**kwargs):
        return [{"file_path": "src/runtime.py", "chunk_index": 1, "content_sha256": digest,
                 "line_start": 100, "line_end": 104, "text": "optional tracing engine instrumentation", "score": .9}
                for digest in ["stale", digest]]
    async def run():
        with patch.object(ask_retrieval, "embed_texts", embed), patch.object(ask_retrieval, "search_chunks", search):
            p = await ask_retrieval.enrich_with_vectors("How does tracing instrumentation work?", b,
                                                        packet("How does tracing instrumentation work?", b))
            assert p["vector_used"]
            assert [c["content_sha256"] for c in p["chunks"]] == [digest]
            assert p["chunks"][0]["line_start"] == 100
    asyncio.run(run())


def test_vectors_cannot_turn_an_unknown_entity_into_a_different_symbol():
    from app.services import ask_retrieval
    b = fixture_bundle(); b["rag_indexing"] = {"status": "completed", "indexed_chunks": 1}
    async def embed(_): raise AssertionError("Unknown entity must fail before vector retrieval")
    async def run():
        with patch.object(ask_retrieval, "embed_texts", embed):
            p = packet("What is the role of MissingEngine?", b)
            assert p.get("blocked") is True
            p = await ask_retrieval.enrich_with_vectors(p["question"], b, p)
            assert not p["vector_used"] and not p["chunks"]
    asyncio.run(run())


def test_vector_model_cannot_remove_a_verified_component_condition():
    from app.services import ask_retrieval
    b = fixture_bundle(); b["rag_indexing"] = {"status": "completed", "indexed_chunks": 1}
    text = "# Checkpoint persistence loads and saves execution state\nif self.saver is not None: self.saver.load(execution_state)"
    chunk = {"file_path": "src/runtime.py", "chunk_index": 1, "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
             "line_start": 100, "line_end": 101, "text": text, "source_type": "implementation", "score": .9}
    b["vector_chunk_provenance"] = [{k: v for k, v in chunk.items() if k not in ["text", "source_type", "score"]}]
    async def embed(_): return [[.1]]
    async def search(**kwargs): return [chunk]
    async def model(*args): return {"supported": True, "claims": [
        {"text": "Checkpoint persistence always loads and saves execution state.", "source_paths": ["src/runtime.py"]}]}
    async def run():
        with patch.object(ask_retrieval, "embed_texts", embed), patch.object(ask_retrieval, "search_chunks", search), \
             patch.object(ask_retrieval, "call_llm", model), patch.object(ask_retrieval, "_get_api_key", lambda: "configured"):
            answer = await ask_retrieval.answer_bundle_question("How does checkpointing participate?", b)
            assert "when a persistence implementation is configured" in answer.answer
            assert "always" not in answer.answer
    asyncio.run(run())


def test_unsupported_copy_does_not_blame_indexing():
    from app.api.chat import _unsupported_answer
    assert "indexed" not in _unsupported_answer("Does this implement teleportation?")


def test_raw_semantic_flow_and_public_interfaces_are_retrievable_without_product_projection():
    b = fixture_bundle(); b["product_flow"] = {}
    b["semantic_flow"] = {"principal_flows": [{"name": "Caller-mediated lifecycle", "type": "library_lifecycle",
       "steps": [{"file": "src/graph.py", "symbol": "Builder.compile", "label": "Builder.compile"},
                 {"file": None, "symbol": None, "label": "External caller", "external": True},
                 {"file": "src/runtime.py", "symbol": "Engine", "label": "Engine"}],
       "transitions": [{"mode": "caller_mediated", "evidence_ids": ["return"]}]}]}
    b["public_interfaces"] = [{"name": "Builder", "type": "public_library_api", "handler_file": "src/graph.py",
                               "handler_symbol": "Builder", "evidence": [{"path": "src/graph.py", "symbol": "Builder", "line": 1}]}]
    p = packet("Explain the main architecture and execution flow", b)
    assert any(c["source_type"] == "principal_flow" for c in p["chunks"])
    assert "External caller" in " ".join(c["text"] for c in p["chunks"])
    p = packet("Which public interfaces are exposed?", b)
    assert any(c["source_type"] == "verified_interface" for c in p["chunks"])


def test_verified_code_index_edges_are_reused_and_reexports_are_not_definitions():
    from app.services import ask_retrieval
    b = fixture_bundle()
    b["code_index"]["relationships"] = [{**r, "id": r["evidence_id"], "resolved": True,
                                          "source_line_start": r["source_line"]} for r in b["typed_relationships"]]
    b["typed_relationships"] = []
    answer = ask_retrieval.answer_from_packet(packet("How does Builder.compile() lead to execution?", b))
    assert "returns `Executable`" in answer.answer and "inherits `Engine`" in answer.answer
    b["code_index"]["relationships"].append({"id": "export", "source_file": "src/graph.py", "source_symbol": "Engine",
        "source_line_start": 5, "target_file": "src/runtime.py", "target_symbol": "Engine", "relationship_type": "re_exports",
        "resolved": True, "semantic_state": "semantically_verified", "provenance": ["parser"]})
    answer = ask_retrieval.answer_from_packet(packet("Where is Engine re-exported from src/graph.py?", b))
    assert "re-export" in answer.answer and "is defined" not in answer.answer
