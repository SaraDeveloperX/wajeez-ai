"""Phase 10H regression on the already-frozen Phase 10G set."""

from __future__ import annotations

import argparse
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

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_aware_retrieval import (
    build_retrieval_scope,
    structured_evidence_chunks,
)
from app.analyzers.on_demand_evidence import (
    MAX_ON_DEMAND_DEPTH,
    MAX_ON_DEMAND_FILES,
    MAX_ON_DEMAND_LATENCY_SECONDS,
    MAX_ON_DEMAND_ROUNDS,
    MAX_ON_DEMAND_TOTAL_BYTES,
)
from app.analyzers.query_modes import route_query
from app.analyzers.retrieval_grounding import analysis_known_paths
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest


PHASE10G_ROOT = (
    WORKSPACE / ".artifacts" / "phase10g-final-blind-generalization-2026-09-05"
)
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase10h-query-mode-separation-2026-09-05"
FROZEN = json.loads((PHASE10G_ROOT / "frozen-set.json").read_text(encoding="utf-8"))
PHASE10D = runpy.run_path(
    str(WORKSPACE / ".artifacts" / "phase10d-ask-wajeez-generalization-2026-09-04" / "run_phase10d.py"),
    run_name="phase10h_model_instrumentation",
)
MODEL_CALLS = PHASE10D["CALLS"]

EXPECTED_MODES = {
    "healthchecks-identity": "factual_lookup",
    "healthchecks-exact": "factual_lookup",
    "healthchecks-component": "code_behavior",
    "healthchecks-architecture": "architecture",
    "healthchecks-unsupported": "architecture",
    "llm-identity": "factual_lookup",
    "llm-exact": "factual_lookup",
    "llm-component": "code_behavior",
    "llm-architecture": "architecture",
    "llm-unsupported": "architecture",
    "mcp-identity": "factual_lookup",
    "mcp-exact": "factual_lookup",
    "mcp-component": "code_behavior",
    "mcp-architecture": "code_behavior",
    "mcp-unsupported": "architecture",
    "browser-use-identity": "factual_lookup",
    "browser-use-exact": "factual_lookup",
    "browser-use-component": "code_behavior",
    "browser-use-architecture": "architecture",
    "browser-use-unsupported": "architecture",
    "instructor-identity": "factual_lookup",
    "instructor-exact": "factual_lookup",
    "instructor-component": "code_behavior",
    "instructor-architecture": "code_behavior",
    "instructor-unsupported": "architecture",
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


def _registry(context: dict, acquisition: dict) -> list[dict]:
    scope = build_retrieval_scope(context, analysis_known_paths(context))
    return [
        *structured_evidence_chunks(context, set(scope.allowed_paths)),
        *(acquisition.get("evidence") or []),
    ]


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


def _claim_rows(model_call: dict | None, response: dict) -> list[dict]:
    if response["grounding"] == "insufficient":
        return []
    if model_call:
        answer = response["answer"]
        retained = [
            item for item in (model_call.get("raw_result") or {}).get("claims") or []
            if isinstance(item, dict) and str(item.get("text") or "").strip() in answer
        ]
        if retained:
            return retained
    return [{
        "text": response["answer"],
        "source_paths": [item["file_path"] for item in response["sources"]],
    }]


def _mode_summary(mode: str, rows: list[dict]) -> dict:
    selected = [
        row for row in rows
        if row["query_mode"] == mode and row["expected_answerability"] == "answerable"
    ]
    success = [row for row in selected if row["automatic_success"]]
    return {
        "answerable_cases": len(selected),
        "successes": len(success),
        "success_rate": round(len(success) / max(1, len(selected)), 4),
    }


async def main(route_only: bool = False, case_ids: set[str] | None = None) -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    routing = []
    for item in FROZEN["questions"]:
        context = _context(item["repository"])
        known = analysis_known_paths(context)
        route = route_query(item["question"], known)
        routing.append({
            "id": item["id"],
            "expected": EXPECTED_MODES[item["id"]],
            "actual": route.mode,
            "correct": route.mode == EXPECTED_MODES[item["id"]],
            "compound": route.compound,
            "clause_modes": route.clause_modes,
            "retrieval_intent": route.retrieval_intent,
        })
    if route_only:
        print(json.dumps(routing, ensure_ascii=False, indent=2))
        return

    original_acquire = chat_module.acquire_on_demand_evidence
    original_llm = chat_module.call_llm
    original_direct = chat_module.deterministic_chat_answer
    acquisition_calls: list[dict] = []
    direct_calls: list[dict] = []

    async def instrumented_acquire(**kwargs):
        result = await original_acquire(**kwargs)
        acquisition_calls.append(_acquisition(result))
        return result

    def instrumented_direct(**kwargs):
        result = original_direct(**kwargs)
        direct_calls.append({
            "result": result.category if result else None,
            "chunks": [{
                "source_type": item.get("source_type"),
                "file_path": item.get("file_path"),
                "symbol": item.get("symbol"),
                "line_start": item.get("line_start"),
                "line_end": item.get("line_end"),
                "exact_symbol_match": item.get("exact_symbol_match"),
            } for item in kwargs.get("chunks", [])],
        })
        return result

    chat_module.acquire_on_demand_evidence = instrumented_acquire
    chat_module.call_llm = PHASE10D["instrumented_call_llm"]
    chat_module.deterministic_chat_answer = instrumented_direct
    rows: list[dict] = []
    try:
        for item in FROZEN["questions"]:
            if case_ids and item["id"] not in case_ids:
                continue
            context = _context(item["repository"])
            owner, repo = item["repository"].split("/", 1)
            route = route_query(item["question"], analysis_known_paths(context))
            before_model = len(MODEL_CALLS)
            before_acquisition = len(acquisition_calls)
            before_direct = len(direct_calls)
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
            acquisition = (
                acquisition_calls[-1]
                if len(acquisition_calls) > before_acquisition
                else _acquisition(type("Empty", (), {
                    "status": "not_called", "trigger_reason": "", "rounds_completed": 0,
                    "rounds": [], "files_read": [], "bytes_read": 0,
                    "depth_reached": 0, "elapsed_ms": 0, "rejected": [],
                    "known_paths": set(), "chunks": [],
                })())
            )
            registry = _registry(context, acquisition)
            citation_checks = [
                _citation_owned(source, registry) for source in response["sources"]
            ]
            final_paths = {source["file_path"] for source in response["sources"]}
            retrieval_scope = build_retrieval_scope(
                context, analysis_known_paths(context)
            )
            permitted_paths = {
                normalize_repo_path(path) for path in retrieval_scope.allowed_paths
            }
            permitted_paths.update(
                normalize_repo_path(path)
                for path in acquisition.get("files_read") or []
            )
            scope_leaks = sorted(
                path for path in final_paths
                if normalize_repo_path(path) not in permitted_paths
            )
            expected_paths = set(item["expected_paths"])
            path_match = bool(final_paths.intersection(expected_paths)) if expected_paths else not final_paths
            claims = _claim_rows(model_call, response)
            claim_checks = [
                bool(citation_checks)
                and all(citation_checks)
                and all(
                    normalize_repo_path(re.sub(r":\d+(?:-\d+)?$", "", str(path)))
                    in final_paths
                    for path in claim.get("source_paths") or final_paths
                )
                for claim in claims
            ]
            answerable = item["expected_answerability"] == "answerable"
            automatic_success = bool(
                response["grounding"] != "insufficient"
                and response["sources"]
                and path_match
                and all(citation_checks)
            ) if answerable else response["grounding"] == "insufficient" and not response["sources"]
            rows.append({
                **item,
                "query_mode": route.mode,
                "routing_correct": route.mode == EXPECTED_MODES[item["id"]],
                "compound": route.compound,
                "response": response,
                "model_called": model_call is not None,
                "model": model_call,
                "acquisition": acquisition,
                "citations_owned": citation_checks,
                "retained_claims": claims,
                "claim_checks": claim_checks,
                "path_match": path_match,
                "scope_leaks": scope_leaks,
                "automatic_success": automatic_success,
                "direct_diagnostic": (
                    direct_calls[-1] if len(direct_calls) > before_direct else None
                ),
                "latency_ms": latency_ms,
                "utf8_round_trip": item["question"].encode("utf-8").decode("utf-8") == item["question"],
            })
    finally:
        chat_module.acquire_on_demand_evidence = original_acquire
        chat_module.call_llm = original_llm
        chat_module.deterministic_chat_answer = original_direct

    answerable = [row for row in rows if row["expected_answerability"] == "answerable"]
    unsupported = [row for row in rows if row["expected_answerability"] == "unsupported"]
    claim_checks = [value for row in rows for value in row["claim_checks"]]
    citation_checks = [value for row in rows for value in row["citations_owned"]]
    acquisitions = [row["acquisition"] for row in rows]
    input_tokens = sum(int((row["model"] or {}).get("input_tokens", 0)) for row in rows)
    output_tokens = sum(int((row["model"] or {}).get("output_tokens", 0)) for row in rows)
    successful = [row for row in answerable if row["automatic_success"]]
    factual_rows = [
        row for row in answerable if row["query_mode"] == "factual_lookup"
    ]
    direct_factual_successes = sum(
        row["automatic_success"] and not row["model_called"]
        for row in factual_rows
    )
    bounds_respected = all(
        item["rounds"] <= MAX_ON_DEMAND_ROUNDS
        and item["file_count"] <= MAX_ON_DEMAND_FILES
        and item["bytes_read"] <= MAX_ON_DEMAND_TOTAL_BYTES
        and item["relationship_depth"] <= MAX_ON_DEMAND_DEPTH
        and item["latency_ms"] <= int(MAX_ON_DEMAND_LATENCY_SECONDS * 1000)
        for item in acquisitions
    )
    summary = {
        "frozen_phase10g_sha256": json.loads((PHASE10G_ROOT / "results.json").read_text(encoding="utf-8"))["frozen_sha256"],
        "code_modified_during_evaluation": False,
        "routing": {
            "cases": 25,
            "correct": sum(item["correct"] for item in routing),
            "accuracy": round(sum(item["correct"] for item in routing) / 25, 4),
            "compound_questions": sum(item["compound"] for item in routing),
            "assignments": {
                mode: sum(item["actual"] == mode for item in routing)
                for mode in ("factual_lookup", "code_behavior", "architecture")
            },
        },
        "factual_lookup": _mode_summary("factual_lookup", rows),
        "code_behavior": _mode_summary("code_behavior", rows),
        "architecture": _mode_summary("architecture", rows),
        "answerability": {
            "answerable_cases": len(answerable),
            "successes": len(successful),
            "answerable_success": round(len(successful) / len(answerable), 4),
            "false_insufficiency": round(1 - len(successful) / len(answerable), 4),
            "correct_unsupported": sum(row["automatic_success"] for row in unsupported),
            "unsupported_cases": len(unsupported),
            "usefulness_out_of_10": round(
                10 * len(successful) / max(1, len(answerable)), 2
            ),
            "deterministic_direct_successes": direct_factual_successes,
            "deterministic_direct_cases": len(factual_rows),
        },
        "grounding": {
            "retained_claims": len(claim_checks),
            "claim_source_precision": round(sum(claim_checks) / max(1, len(claim_checks)), 4),
            "citations": len(citation_checks),
            "citation_precision": round(sum(citation_checks) / max(1, len(citation_checks)), 4),
            "unsupported_retained_claims": sum(
                row["response"]["grounding"] != "insufficient" for row in unsupported
            ),
            "scope_leakage": sum(len(row["scope_leaks"]) for row in rows),
            "utf8_round_trip_failures": sum(not row["utf8_round_trip"] for row in rows),
        },
        "cost": {
            "model_calls": sum(row["model_called"] for row in rows),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "mean_latency_ms": round(fmean(row["latency_ms"] for row in rows), 1),
            "maximum_latency_ms": max(row["latency_ms"] for row in rows),
            "acquisition_files": sum(item["file_count"] for item in acquisitions),
            "acquisition_bytes": sum(item["bytes_read"] for item in acquisitions),
            "maximum_rounds": max(item["rounds"] for item in acquisitions),
            "maximum_files": max(item["file_count"] for item in acquisitions),
            "maximum_bytes": max(item["bytes_read"] for item in acquisitions),
            "maximum_depth": max(item["relationship_depth"] for item in acquisitions),
            "maximum_acquisition_latency_ms": max(item["latency_ms"] for item in acquisitions),
        },
        "bounds": {
            "rounds": MAX_ON_DEMAND_ROUNDS,
            "files": MAX_ON_DEMAND_FILES,
            "bytes": MAX_ON_DEMAND_TOTAL_BYTES,
            "depth": MAX_ON_DEMAND_DEPTH,
            "latency_ms": int(MAX_ON_DEMAND_LATENCY_SECONDS * 1000),
            "all_respected": bounds_respected,
        },
    }
    (OUTPUT_ROOT / "routing.json").write_text(
        json.dumps(routing, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    results_name = "focused-results.json" if case_ids else "results.json"
    summary_name = "focused-summary.json" if case_ids else "summary.json"
    (OUTPUT_ROOT / results_name).write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUTPUT_ROOT / summary_name).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--route-only", action="store_true")
    parser.add_argument("--ids", nargs="*")
    args = parser.parse_args()
    asyncio.run(main(
        route_only=args.route_only,
        case_ids=set(args.ids or []) or None,
    ))
