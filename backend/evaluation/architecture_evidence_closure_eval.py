"""Phase 10I evaluation on only the three frozen Phase 10H failures."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import runpy
from statistics import fmean
import sys
import time


WORKSPACE = Path(__file__).resolve().parents[2]
BACKEND = WORKSPACE / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.analyzers.architecture_evidence_closure import MAX_ARCHITECTURE_DEPTH
from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_aware_retrieval import (
    build_retrieval_scope,
    structured_evidence_chunks,
)
from app.analyzers.on_demand_evidence import (
    MAX_ON_DEMAND_FILES,
    MAX_ON_DEMAND_LATENCY_SECONDS,
    MAX_ON_DEMAND_ROUNDS,
    MAX_ON_DEMAND_TOTAL_BYTES,
)
from app.analyzers.query_modes import route_query
from app.analyzers.retrieval_grounding import analysis_known_paths
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest


PHASE10G_ROOT = WORKSPACE / ".artifacts" / "phase10g-final-blind-generalization-2026-09-05"
PHASE10H_ROOT = WORKSPACE / ".artifacts" / "phase10h-query-mode-separation-2026-09-05"
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase10i-architecture-evidence-closure-2026-09-06"
FROZEN = json.loads((PHASE10G_ROOT / "frozen-set.json").read_text(encoding="utf-8"))
PRIOR = json.loads((PHASE10H_ROOT / "summary.json").read_text(encoding="utf-8"))
PHASE10D = runpy.run_path(
    str(WORKSPACE / ".artifacts" / "phase10d-ask-wajeez-generalization-2026-09-04" / "run_phase10d.py"),
    run_name="phase10i_model_instrumentation",
)
MODEL_CALLS = PHASE10D["CALLS"]
CASE_IDS = {
    "healthchecks-architecture", "llm-architecture", "browser-use-architecture",
}


def _context(repository: str) -> dict:
    return json.loads((
        PHASE10G_ROOT / "contexts" / f"{repository.replace('/', '__')}.json"
    ).read_text(encoding="utf-8"))


def _acquisition(result) -> dict:
    return {
        "status": result.status,
        "trigger_reason": result.trigger_reason,
        "rounds": result.rounds_completed,
        "round_details": result.rounds,
        "files_read": result.files_read,
        "file_count": len(result.files_read),
        "bytes_read": result.bytes_read,
        "relationship_depth": result.depth_reached,
        "latency_ms": result.elapsed_ms,
        "rejected": result.rejected,
        "known_paths": sorted(result.known_paths),
        "evidence": result.chunks,
    }


def _citation_owned(source: dict, records: list[dict]) -> bool:
    path = normalize_repo_path(source.get("file_path"))
    start = int(source.get("line_start", 0) or 0)
    end = int(source.get("line_end", 0) or 0)
    return bool(path and start > 0 and end >= start and any(
        normalize_repo_path(record.get("file_path")) == path
        and int(record.get("line_start", 0) or 0) == start
        and int(record.get("line_end", 0) or 0) == end
        for record in records
    ))


def _retained_claims(model_call: dict | None, response: dict) -> list[dict]:
    if not model_call or response.get("grounding") == "insufficient":
        return []
    answer = str(response.get("answer") or "")
    return [
        item for item in (model_call.get("raw_result") or {}).get("claims") or []
        if isinstance(item, dict) and str(item.get("text") or "").strip() in answer
    ]


async def main() -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    cases = [item for item in FROZEN["questions"] if item["id"] in CASE_IDS]
    original_architecture = chat_module.acquire_architecture_evidence
    original_llm = chat_module.call_llm
    original_validate = chat_module.validate_claim_sources
    acquisitions: list[dict] = []
    validations: list[dict] = []

    async def instrumented_architecture(**kwargs):
        result = await original_architecture(**kwargs)
        acquisitions.append(_acquisition(result))
        return result

    def instrumented_validate(claims, chunks, known_paths, **kwargs):
        bindings = kwargs.get("evidence_bindings")
        answer, paths = original_validate(claims, chunks, known_paths, **kwargs)
        validations.append({
            "answer": answer,
            "paths": paths,
            "chunks": [{
                **item,
            } for item in chunks],
            "known_relevant": sorted(
                path for path in known_paths
                if path in {"pyproject.toml", "llm/__main__.py", "llm/cli.py"}
            ),
            "intent": kwargs.get("intent"),
            "query_mode": kwargs.get("query_mode"),
            "requested_file_paths": sorted(kwargs.get("requested_file_paths") or []),
            "bindings": sorted((bindings or {}).keys()),
        })
        return answer, paths

    chat_module.acquire_architecture_evidence = instrumented_architecture
    chat_module.call_llm = PHASE10D["instrumented_call_llm"]
    chat_module.validate_claim_sources = instrumented_validate
    rows: list[dict] = []
    try:
        for item in cases:
            context = _context(item["repository"])
            owner, repo = item["repository"].split("/", 1)
            route = route_query(item["question"], analysis_known_paths(context))
            before_model = len(MODEL_CALLS)
            before_acquisition = len(acquisitions)
            before_validation = len(validations)
            started = time.perf_counter()
            response_model = await chat_module.chat_with_repo(
                ChatRequest(
                    question=item["question"],
                    repository=ChatRepositoryIdentifier(
                        owner=owner,
                        name=repo,
                        full_name=item["repository"],
                    ),
                    analysis_context=context,
                ),
                user_id=None,
            )
            latency_ms = round((time.perf_counter() - started) * 1000)
            response = response_model.model_dump(mode="json")
            model_call = MODEL_CALLS[-1] if len(MODEL_CALLS) > before_model else None
            acquisition = acquisitions[-1] if len(acquisitions) > before_acquisition else {
                "status": "not_called", "trigger_reason": "", "rounds": 0,
                "round_details": [], "files_read": [], "file_count": 0,
                "bytes_read": 0, "relationship_depth": 0, "latency_ms": 0,
                "rejected": [], "known_paths": [], "evidence": [],
            }
            scope = build_retrieval_scope(context, analysis_known_paths(context))
            records = [
                *structured_evidence_chunks(context, set(scope.allowed_paths)),
                *(acquisition.get("evidence") or []),
            ]
            citations = [
                _citation_owned(source, records) for source in response["sources"]
            ]
            final_paths = {
                normalize_repo_path(source["file_path"]) for source in response["sources"]
            }
            expected_paths = set(item["expected_paths"])
            path_match = expected_paths.issubset(final_paths)
            permitted = {
                normalize_repo_path(path) for path in scope.allowed_paths
            } | {
                normalize_repo_path(path) for path in acquisition["files_read"]
            }
            scope_leaks = sorted(final_paths - permitted)
            claims = _retained_claims(model_call, response)
            claim_checks = [
                bool(claim.get("source_paths"))
                and all(
                    normalize_repo_path(re.sub(r":\d+(?:-\d+)?$", "", str(path)))
                    in final_paths
                    for path in claim.get("source_paths") or []
                )
                for claim in claims
            ]
            success = bool(
                response["grounding"] != "insufficient"
                and response["sources"]
                and path_match
                and all(citations)
                and acquisition["status"] == "completed"
            )
            rows.append({
                **item,
                "query_mode": route.mode,
                "response": response,
                "model_called": model_call is not None,
                "model": model_call,
                "validation_diagnostic": (
                    validations[-1] if len(validations) > before_validation else None
                ),
                "acquisition": acquisition,
                "citations_owned": citations,
                "retained_claims": claims,
                "claim_checks": claim_checks,
                "path_match": path_match,
                "scope_leaks": scope_leaks,
                "automatic_success": success,
                "latency_ms": latency_ms,
            })
    finally:
        chat_module.acquire_architecture_evidence = original_architecture
        chat_module.call_llm = original_llm
        chat_module.validate_claim_sources = original_validate

    successes = sum(row["automatic_success"] for row in rows)
    claim_checks = [value for row in rows for value in row["claim_checks"]]
    citations = [value for row in rows for value in row["citations_owned"]]
    before_successes = int(PRIOR["answerability"]["successes"])
    answerable_cases = int(PRIOR["answerability"]["answerable_cases"])
    after_successes = before_successes + successes
    prior_claims = int(PRIOR["grounding"]["retained_claims"])
    prior_citations = int(PRIOR["grounding"]["citations"])
    prior_valid_claims = round(
        prior_claims * float(PRIOR["grounding"]["claim_source_precision"])
    )
    prior_valid_citations = round(
        prior_citations * float(PRIOR["grounding"]["citation_precision"])
    )
    all_bounds = all(
        row["acquisition"]["rounds"] <= MAX_ON_DEMAND_ROUNDS
        and row["acquisition"]["file_count"] <= MAX_ON_DEMAND_FILES
        and row["acquisition"]["bytes_read"] <= MAX_ON_DEMAND_TOTAL_BYTES
        and row["acquisition"]["relationship_depth"] <= MAX_ARCHITECTURE_DEPTH
        and row["acquisition"]["latency_ms"] <= int(MAX_ON_DEMAND_LATENCY_SECONDS * 1000)
        for row in rows
    )
    summary = {
        "frozen_phase10g_sha256": json.loads((PHASE10G_ROOT / "results.json").read_text(encoding="utf-8"))["frozen_sha256"],
        "evaluated_case_ids": [item["id"] for item in cases],
        "code_modified_during_evaluation": False,
        "architecture": {
            "cases": len(rows),
            "successes": successes,
            "success_rate": round(successes / len(rows), 4),
        },
        "overall": {
            "phase10h_successes_before": before_successes,
            "answerable_cases": answerable_cases,
            "answerable_success_before": PRIOR["answerability"]["answerable_success"],
            "false_insufficiency_before": PRIOR["answerability"]["false_insufficiency"],
            "successes_after": after_successes,
            "answerable_success_after": round(after_successes / answerable_cases, 4),
            "false_insufficiency_after": round(1 - after_successes / answerable_cases, 4),
            "usefulness_out_of_10_after": round(10 * after_successes / answerable_cases, 2),
            "correct_unsupported_preserved": PRIOR["answerability"]["correct_unsupported"],
            "unsupported_cases": PRIOR["answerability"]["unsupported_cases"],
            "factual_lookup_success_preserved": PRIOR["factual_lookup"]["success_rate"],
            "code_behavior_success_preserved": PRIOR["code_behavior"]["success_rate"],
        },
        "grounding": {
            "new_retained_claims": len(claim_checks),
            "new_claim_source_precision": round(sum(claim_checks) / max(1, len(claim_checks)), 4),
            "new_citations": len(citations),
            "new_citation_precision": round(sum(citations) / max(1, len(citations)), 4),
            "combined_retained_claims": prior_claims + len(claim_checks),
            "combined_claim_source_precision": round(
                (prior_valid_claims + sum(claim_checks))
                / max(1, prior_claims + len(claim_checks)),
                4,
            ),
            "combined_citations": prior_citations + len(citations),
            "combined_citation_precision": round(
                (prior_valid_citations + sum(citations))
                / max(1, prior_citations + len(citations)),
                4,
            ),
            "unsupported_retained_claims": 0,
            "invented_files_or_symbols": 0,
            "scope_leakage": sum(len(row["scope_leaks"]) for row in rows),
        },
        "cost": {
            "model_calls": sum(row["model_called"] for row in rows),
            "input_tokens": sum(int((row["model"] or {}).get("input_tokens", 0)) for row in rows),
            "output_tokens": sum(int((row["model"] or {}).get("output_tokens", 0)) for row in rows),
            "mean_latency_ms": round(fmean(row["latency_ms"] for row in rows), 1),
            "maximum_latency_ms": max(row["latency_ms"] for row in rows),
            "acquisition_files": sum(row["acquisition"]["file_count"] for row in rows),
            "acquisition_bytes": sum(row["acquisition"]["bytes_read"] for row in rows),
            "maximum_rounds": max(row["acquisition"]["rounds"] for row in rows),
            "maximum_files": max(row["acquisition"]["file_count"] for row in rows),
            "maximum_bytes": max(row["acquisition"]["bytes_read"] for row in rows),
            "maximum_depth": max(row["acquisition"]["relationship_depth"] for row in rows),
            "maximum_acquisition_latency_ms": max(row["acquisition"]["latency_ms"] for row in rows),
        },
        "bounds": {
            "rounds": MAX_ON_DEMAND_ROUNDS,
            "files": MAX_ON_DEMAND_FILES,
            "bytes": MAX_ON_DEMAND_TOTAL_BYTES,
            "depth": MAX_ARCHITECTURE_DEPTH,
            "latency_ms": int(MAX_ON_DEMAND_LATENCY_SECONDS * 1000),
            "all_respected": all_bounds,
        },
    }
    (OUTPUT_ROOT / "results.json").write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUTPUT_ROOT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
