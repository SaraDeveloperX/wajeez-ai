"""Reconstruct configured-model failures without making external model calls."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.retrieval_grounding import (
    classify_query_intent,
    intent_evidence_strength,
)
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest
from evaluation.expanded_chat_eval import _fixture_data, _tokens

RESULTS_DIR = Path(__file__).with_name("results")
BASELINE_PATH = RESULTS_DIR / "maximum_quality_configured_model_final.json"


def _context(repo: str, data: dict) -> dict:
    return {
        "repository": {"full_name": repo},
        "important_files": data["important"],
        "important_files_content": [
            {
                "path": item["path"],
                "content_preview": item.get("content_preview", ""),
            }
            for item in data["contents"]
        ],
        "start_here": data["start_here"],
        "symbols": data["symbols"],
        "execution_flow": data["flow"],
        "import_relationships": data["imports"],
        "structure": data["structure"],
        "tech_stack": data["tech_stack"],
        "rag_indexing": {"status": "completed"},
    }


def _root_causes(row: dict, selected: list[dict], strength: str) -> list[str]:
    causes: list[str] = []
    expected = set(row.get("expected_sources") or [])
    selected_paths = {str(item.get("file_path") or "") for item in selected}
    evidence_present = bool(expected.intersection(selected_paths))
    refused = str(row.get("answer") or "").startswith(
        "I could not confirm"
    )
    if evidence_present and refused:
        causes.append("Evidence present but model ignored it")
        causes.append("Evidence present but prompt discouraged answering")
    if row.get("class") == "partial" and refused:
        causes.append("Partial evidence treated as insufficient")
        causes.append("Missing distinction between confirmed portion and missing portion")
        causes.append("Overly strong refusal language")
    if row.get("kind") == "technology":
        causes.append("Technology evidence hierarchy misunderstood")
    if row.get("kind") == "configuration":
        causes.append("Configuration evidence hierarchy misunderstood")
    if row.get("language") in {"arabic", "mixed"}:
        causes.append("Arabic query meaning not preserved")
    if row.get("kind") == "exact_symbol" and row.get("language") == "mixed":
        causes.append("Mixed-language identifier lost")
    if len(selected) >= 4:
        causes.append("Evidence packaging too verbose or poorly ordered")
    if strength in {"strong", "partial"} and refused:
        causes.append("Relevant evidence buried behind lower-value evidence")
    return list(dict.fromkeys(causes))


async def run() -> dict:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    failures = [row for row in baseline["cases"] if not row.get("correct")]
    fixtures = json.loads(
        (BACKEND_ROOT / "evaluation/repositories.json").read_text(encoding="utf-8")
    )
    resolved_rows = json.loads(
        (BACKEND_ROOT / "evaluation/resolved_repositories.json").read_text(
            encoding="utf-8"
        )
    )
    resolved = {row["repo"]: row for row in resolved_rows}
    fixture_by_repo = {row["repo"]: row for row in fixtures}
    data_by_repo = {
        repo: await _fixture_data(fixture_by_repo[repo], resolved)
        for repo in sorted({row["repo"] for row in failures})
    }

    originals = {
        name: getattr(chat_module, name)
        for name in (
            "_get_api_key",
            "embed_texts",
            "search_chunks",
            "load_saved_analysis_context",
            "call_llm",
            "_build_chunks_context",
        )
    }
    query_by_marker: dict[float, str] = {}
    active_chunks: list[dict] = []
    captured_chunks: list[dict] = []
    captured_prompt = ""

    async def fake_embed(texts: list[str]):
        vectors = []
        for value in texts:
            marker = float(len(query_by_marker) + 1)
            query_by_marker[marker] = value
            vectors.append([marker, 0.0])
        return vectors

    async def local_search(
        query_vector,
        repo_full_name,
        limit=5,
        file_path=None,
        symbol=None,
    ):
        question = query_by_marker.get(float(query_vector[0]), "")
        tokens = _tokens(question)
        ranked: list[dict] = []
        for chunk in active_chunks:
            if chunk["repo_full_name"] != repo_full_name:
                continue
            if file_path and chunk["file_path"] != file_path:
                continue
            if symbol and symbol not in chunk.get("symbols", []):
                continue
            haystack = f"{chunk['file_path']}\n{chunk['text']}".lower()
            overlap = sum(token in haystack for token in tokens)
            score = 0.28 + min(overlap * 0.12, 0.60)
            if file_path or symbol:
                score = max(score, 0.92)
            ranked.append({**chunk, "score": score})
        return sorted(
            ranked,
            key=lambda item: (-item["score"], item["file_path"]),
        )[:limit]

    async def no_saved(**_kwargs):
        return None

    async def capture_llm(_system: str, user: str):
        nonlocal captured_prompt
        captured_prompt = user
        return {
            "answer": chat_module.UNSUPPORTED_ANSWER,
            "supported": False,
            "source_paths": [],
            "claims": [],
            "limitations": [],
        }

    def capture_packet(chunks: list[dict], *_args, **_kwargs) -> str:
        nonlocal captured_chunks
        captured_chunks = [dict(item) for item in chunks]
        return originals["_build_chunks_context"](chunks)

    audit_rows: list[dict] = []
    try:
        chat_module._get_api_key = lambda: "audit-only"
        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = local_search
        chat_module.load_saved_analysis_context = no_saved
        chat_module.call_llm = capture_llm
        chat_module._build_chunks_context = capture_packet
        for row in failures:
            data = data_by_repo[row["repo"]]
            active_chunks = data["chunks"]
            captured_chunks = []
            captured_prompt = ""
            owner, name = row["repo"].split("/", 1)
            request = ChatRequest(
                question=row["question"],
                repository=ChatRepositoryIdentifier(
                    owner=owner,
                    name=name,
                    full_name=row["repo"],
                ),
                analysis_context=_context(row["repo"], data),
            )
            await chat_module.chat_with_repo(request, user_id=None)
            intent = classify_query_intent(row["question"], data["known"])
            strength = intent_evidence_strength(intent, captured_chunks)
            expected = set(row.get("expected_sources") or [])
            selected_paths = [
                str(item.get("file_path") or "") for item in captured_chunks
            ]
            sufficient = bool(expected.intersection(selected_paths))
            audit_rows.append({
                "repository": row["repo"],
                "question": row["question"],
                "language": row["language"],
                "query_intent": intent,
                "case_class": row["class"],
                "retrieved_evidence": [
                    {
                        "path": item.get("file_path"),
                        "source_type": item.get("source_type", "implementation"),
                        "symbol": item.get("matched_symbol") or item.get("symbol") or "",
                        "semantic_score": item.get("original_score", item.get("score", 0)),
                        "structural_match": bool(item.get("structural_match")),
                        "excerpt": re.sub(
                            r"\s+", " ", str(item.get("text") or "")
                        )[:320],
                    }
                    for item in captured_chunks
                ],
                "evidence_strength": strength,
                "evidence_that_should_have_been_used": [
                    path for path in selected_paths if path in expected
                ] or list(row.get("expected_sources") or [])[:3],
                "final_model_answer": row["answer"],
                "final_sources": row.get("sources") or [],
                "retrieval_actually_sufficient": sufficient,
                "generation_failed_closed_unnecessarily": bool(
                    sufficient
                    and str(row.get("answer") or "").startswith(
                        "I could not confirm"
                    )
                ),
                "source_attachment_wrong": bool(
                    row.get("sources")
                    and not set(row["sources"]).issubset(expected)
                ),
                "prompt_wording_excessively_conservative": bool(
                    sufficient and strength in {"strong", "partial"}
                ),
                "arabic_affected_interpretation": bool(
                    row["language"] in {"arabic", "mixed"}
                    and not row.get("correct")
                ),
                "root_causes": _root_causes(row, captured_chunks, strength),
                "prompt_packet_bytes": len(captured_prompt.encode("utf-8")),
            })
    finally:
        for name, value in originals.items():
            setattr(chat_module, name, value)

    category_counts = Counter(
        cause for row in audit_rows for cause in row["root_causes"]
    )
    artifact = {
        "label": "maximum_quality_configured_model_failure_audit",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "production_logic_modified_before_audit": False,
        "failed_cases": len(audit_rows),
        "root_cause_counts": dict(category_counts),
        "cases": audit_rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    output = RESULTS_DIR / f"{artifact['label']}.json"
    output.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps({
        "failed_cases": artifact["failed_cases"],
        "root_cause_counts": artifact["root_cause_counts"],
    }, indent=2, ensure_ascii=False))
    print(f"wrote {output}")
    return artifact


if __name__ == "__main__":
    asyncio.run(run())
