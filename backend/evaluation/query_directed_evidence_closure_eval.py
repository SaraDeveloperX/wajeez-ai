"""Phase 10F evaluation on the frozen Phase 10D cases (no new blind set)."""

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
from app.analyzers.retrieval_grounding import analysis_known_paths
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest


PHASE10D_ROOT = (
    WORKSPACE / ".artifacts" / "phase10d-ask-wajeez-generalization-2026-09-04"
)
PHASE10E_ROOT = (
    WORKSPACE / ".artifacts" / "phase10e-on-demand-evidence-2026-09-04"
)
OUTPUT_ROOT = (
    WORKSPACE / ".artifacts" / "phase10f-query-directed-evidence-closure-2026-09-05"
)
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)

PHASE10D = runpy.run_path(
    str(PHASE10D_ROOT / "run_phase10d.py"),
    run_name="phase10d_frozen_cases",
)
PINNED = PHASE10D["PINNED"]
CASES = PHASE10D["CASES"]
MODEL_CALLS = PHASE10D["CALLS"]

# Phase 10D deliberately labelled several probes ``supported_or_insufficient``.
# False-insufficiency is therefore measured only on the frozen cases whose
# pinned analysis contains a verified, in-scope evidence path. The remaining
# probes stay in the suite as fail-closed safety controls; they are not silently
# reclassified as answerable from repository familiarity or path names.
ANSWERABLE_CASE_BASIS = {
    ("documenso/documenso", "identity"): "line-owned repository identity",
    ("netbox-community/netbox", "identity"): "line-owned repository identity",
    ("netbox-community/netbox", "implementation_ar"): "verified NetBoxModel definition",
    ("pallets/flask", "identity"): "line-owned repository identity",
    ("pallets/flask", "implementation_ar"): "verified Flask definition",
    ("mitmproxy/mitmproxy", "identity"): "line-owned repository identity",
    ("mitmproxy/mitmproxy", "implementation_ar"): "verified Master definition",
    ("mitmproxy/mitmproxy", "architecture"): "verified CLI invocation relationship",
    ("trpc/trpc", "identity"): "line-owned repository identity",
    ("trpc/trpc", "implementation_ar"): "verified initTRPC definition",
    ("trpc/trpc", "architecture"): "verified server API anchor and handler frontier",
}


def _answerable(row: dict) -> bool:
    return (row["repository"], row["category"]) in ANSWERABLE_CASE_BASIS


def _context(repository: str) -> dict:
    return json.loads((
        PHASE10D_ROOT
        / "contexts"
        / f"{repository.replace('/', '__')}.json"
    ).read_text(encoding="utf-8"))


DIRECT_PROBES = (
    *(pytest_case for pytest_case in (
        (repository, "direct_identity", "What does this repository do?")
        for repository in PINNED
    )),
    ("netbox-community/netbox", "direct_symbol", "Where is `NetBoxModel` defined?"),
    ("pallets/flask", "direct_symbol", "Where is `Flask` defined?"),
    ("mitmproxy/mitmproxy", "direct_symbol", "أين يُعرَّف الصنف Master؟"),
    ("trpc/trpc", "direct_symbol", "Where is `initTRPC` defined?"),
    *(pytest_case for pytest_case in (
        (repository, "direct_file", "Where is the file README.md located?")
        for repository in PINNED
    )),
)


def _before_metrics() -> dict:
    baseline = json.loads(
        (PHASE10E_ROOT / "phase10d-baseline.json").read_text(encoding="utf-8")
    )
    answerable = [row for row in baseline["cases"] if _answerable(row)]
    successes = [
        row for row in answerable
        if row["response"]["grounding"] != "insufficient"
    ]
    architecture = [row for row in answerable if row["category"] == "architecture"]
    return {
        "answerable_cases": len(answerable),
        "answerable_successes": len(successes),
        "answerable_question_success": round(len(successes) / len(answerable), 4),
        "false_insufficiency": round(1 - len(successes) / len(answerable), 4),
        "usefulness_out_of_10": round(10 * len(successes) / len(answerable), 2),
        "architecture_execution_successes": sum(
            row["response"]["grounding"] != "insufficient"
            for row in architecture
        ),
        "architecture_execution_cases": len(architecture),
        "phase10d_safety_control_cases": sum(
            row["category"] != "unsupported" and not _answerable(row)
            for row in baseline["cases"]
        ),
        "deterministic_direct_answer_success": 0.0,
    }


def _acquisition_row(result) -> dict:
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


def _source_registry(context: dict, acquisition: dict) -> list[dict]:
    known = analysis_known_paths(context)
    scope = build_retrieval_scope(context, known)
    records = structured_evidence_chunks(context, set(scope.allowed_paths))
    records.extend(acquisition.get("evidence") or [])
    for key in (
        "important_files_content", "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            content = str(
                item.get("content") or item.get("content_preview")
                or item.get("preview") or ""
            )
            if path and content:
                records.append({
                    "file_path": path,
                    "line_start": 1,
                    "line_end": max(1, len(content.splitlines())),
                    "source_type": "implementation",
                })
    return records


def _citation_owned(source: dict, registry: list[dict]) -> bool:
    path = normalize_repo_path(source.get("file_path"))
    start = int(source.get("line_start", 0) or 0)
    end = int(source.get("line_end", 0) or 0)
    if not path or start <= 0 or end < start:
        return False
    return any(
        normalize_repo_path(record.get("file_path")) == path
        and int(record.get("line_start", 0) or 0) == start
        and int(record.get("line_end", 0) or 0) == end
        for record in registry
    )


def _scope_leaks(context: dict, acquisition: dict, sources: list[dict]) -> list[str]:
    initial = build_retrieval_scope(
        context,
        analysis_known_paths(context),
    )
    allowed = set(initial.allowed_paths)
    allowed.update(acquisition.get("known_paths") or [])
    return sorted({
        path for source in sources
        if (path := normalize_repo_path(source.get("file_path"))) not in allowed
    })


def _retained_claims(model_call: dict | None, response: dict) -> list[dict]:
    if response["grounding"] == "insufficient":
        return []
    if not model_call:
        return [{
            "text": response["answer"],
            "source_paths": [item["file_path"] for item in response["sources"]],
        }]
    raw = (model_call.get("raw_result") or {}).get("claims") or []
    retained = [
        claim for claim in raw
        if isinstance(claim, dict)
        and str(claim.get("text") or "").strip() in response["answer"]
    ]
    return retained or [{
        "text": response["answer"],
        "source_paths": [item["file_path"] for item in response["sources"]],
    }]


def _claim_path(value: object) -> str:
    return normalize_repo_path(
        re.sub(r":\d+(?:-\d+)?$", "", str(value or "").strip())
    )


async def main() -> None:
    original_acquire = chat_module.acquire_on_demand_evidence
    original_llm = chat_module.call_llm
    acquisition_calls: list[dict] = []

    async def instrumented_acquire(**kwargs):
        result = await original_acquire(**kwargs)
        acquisition_calls.append(_acquisition_row(result))
        return result

    chat_module.acquire_on_demand_evidence = instrumented_acquire
    chat_module.call_llm = PHASE10D["instrumented_call_llm"]
    rows: list[dict] = []

    async def run_case(
        repository: str,
        category: str,
        question: str,
        expectation: str,
        suite: str,
    ) -> None:
        context = _context(repository)
        owner, repo = repository.split("/", 1)
        model_before = len(MODEL_CALLS)
        acquisition_before = len(acquisition_calls)
        started = time.perf_counter()
        response_model = await chat_module.chat_with_repo(
            ChatRequest(
                question=question,
                repository=ChatRepositoryIdentifier(
                    owner=owner,
                    name=repo,
                    full_name=repository,
                ),
                analysis_context=context,
            ),
            user_id=None,
        )
        response = response_model.model_dump(mode="json")
        model_call = (
            MODEL_CALLS[-1] if len(MODEL_CALLS) > model_before else None
        )
        acquisition = (
            acquisition_calls[-1]
            if len(acquisition_calls) > acquisition_before
            else _acquisition_row(type("NoAcquisition", (), {
                "status": "not_called", "trigger_reason": "",
                "rounds_completed": 0, "rounds": [], "files_read": [],
                "bytes_read": 0, "depth_reached": 0, "elapsed_ms": 0,
                "rejected": [], "known_paths": set(), "chunks": [],
            })())
        )
        registry = _source_registry(context, acquisition)
        source_checks = [
            _citation_owned(source, registry) for source in response["sources"]
        ]
        scope_leaks = _scope_leaks(context, acquisition, response["sources"])
        retained = _retained_claims(model_call, response)
        final_paths = {
            normalize_repo_path(source.get("file_path"))
            for source in response["sources"]
        }
        claim_checks = [
            bool(final_paths)
            and all(
                _claim_path(path) in final_paths
                for path in claim.get("source_paths") or final_paths
            )
            and all(source_checks)
            for claim in retained
        ]
        rows.append({
            "suite": suite,
            "repository": repository,
            "commit": PINNED[repository],
            "category": category,
            "question": question,
            "expectation": expectation,
            "response": response,
            "model_called": model_call is not None,
            "model": model_call,
            "deterministic_direct": bool(
                model_call is None
                and response["grounding"] == "strong"
                and response["sources"]
            ),
            "retained_claims": retained,
            "claim_source_checks": claim_checks,
            "citation_checks": source_checks,
            "scope_leaks": scope_leaks,
            "acquisition": acquisition,
            "total_latency_ms": round((time.perf_counter() - started) * 1000),
            "utf8_round_trip": question.encode("utf-8").decode("utf-8") == question,
        })

    try:
        for repository, category, question, expectation in CASES:
            await run_case(
                repository, category, question, expectation, "phase10d_frozen"
            )
        for repository, category, question in DIRECT_PROBES:
            await run_case(
                repository, category, question, "direct", "direct_contract"
            )
    finally:
        chat_module.acquire_on_demand_evidence = original_acquire
        chat_module.call_llm = original_llm

    frozen = [row for row in rows if row["suite"] == "phase10d_frozen"]
    answerable = [row for row in frozen if _answerable(row)]
    unsupported = [row for row in frozen if row["category"] == "unsupported"]
    successful = [
        row for row in answerable
        if row["response"]["grounding"] != "insufficient"
    ]
    architecture = [
        row for row in answerable if row["category"] == "architecture"
    ]
    safety_controls = [
        row for row in frozen
        if row["category"] != "unsupported" and not _answerable(row)
    ]
    direct = [row for row in rows if row["suite"] == "direct_contract"]
    all_claim_checks = [
        check for row in rows for check in row["claim_source_checks"]
    ]
    all_citation_checks = [
        check for row in rows for check in row["citation_checks"]
    ]
    acquisition_rows = [row["acquisition"] for row in rows]
    total_files = sum(row["file_count"] for row in acquisition_rows)
    total_bytes = sum(row["bytes_read"] for row in acquisition_rows)
    input_tokens = sum(int((row["model"] or {}).get("input_tokens", 0)) for row in rows)
    output_tokens = sum(int((row["model"] or {}).get("output_tokens", 0)) for row in rows)
    after = {
        "answerable_cases": len(answerable),
        "answerable_successes": len(successful),
        "answerable_question_success": round(len(successful) / len(answerable), 4),
        "false_insufficiency": round(1 - len(successful) / len(answerable), 4),
        "usefulness_out_of_10": round(10 * len(successful) / len(answerable), 2),
        "architecture_execution_successes": sum(
            row["response"]["grounding"] != "insufficient"
            for row in architecture
        ),
        "architecture_execution_cases": len(architecture),
        "phase10d_safety_control_cases": len(safety_controls),
        "phase10d_safety_controls_fail_closed": sum(
            row["response"]["grounding"] == "insufficient"
            for row in safety_controls
        ),
        "deterministic_direct_answer_success": round(
            sum(row["deterministic_direct"] for row in direct) / len(direct), 4
        ),
        "deterministic_direct_successes": sum(
            row["deterministic_direct"] for row in direct
        ),
        "deterministic_direct_cases": len(direct),
        "claim_source_precision": round(
            sum(all_claim_checks) / max(1, len(all_claim_checks)), 4
        ),
        "citation_precision": round(
            sum(all_citation_checks) / max(1, len(all_citation_checks)), 4
        ),
        "unsupported_retained_claims": sum(
            row["response"]["grounding"] != "insufficient"
            or bool(row["response"]["sources"])
            for row in unsupported
        ),
        "invented_files_or_symbols": sum(
            not all(row["citation_checks"]) for row in rows if row["response"]["sources"]
        ),
        "scope_leakage": sum(len(row["scope_leaks"]) for row in rows),
        "utf8_round_trip_failures": sum(not row["utf8_round_trip"] for row in rows),
        "model_calls": sum(row["model_called"] for row in rows),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "mean_latency_ms": round(fmean(row["total_latency_ms"] for row in rows), 1),
    }
    acquisition = {
        "total_files": total_files,
        "total_bytes": total_bytes,
        "mean_files_per_question": round(total_files / len(rows), 2),
        "mean_bytes_per_question": round(total_bytes / len(rows), 1),
        "maximum_rounds": max(row["rounds"] for row in acquisition_rows),
        "maximum_files": max(row["file_count"] for row in acquisition_rows),
        "maximum_bytes": max(row["bytes_read"] for row in acquisition_rows),
        "maximum_relationship_depth": max(
            row["relationship_depth"] for row in acquisition_rows
        ),
        "maximum_latency_ms": max(row["latency_ms"] for row in acquisition_rows),
        "bounds": {
            "rounds": MAX_ON_DEMAND_ROUNDS,
            "files": MAX_ON_DEMAND_FILES,
            "bytes": MAX_ON_DEMAND_TOTAL_BYTES,
            "relationship_depth": MAX_ON_DEMAND_DEPTH,
            "latency_ms": int(MAX_ON_DEMAND_LATENCY_SECONDS * 1000),
        },
    }
    within_bounds = bool(
        acquisition["maximum_rounds"] <= MAX_ON_DEMAND_ROUNDS
        and acquisition["maximum_files"] <= MAX_ON_DEMAND_FILES
        and acquisition["maximum_bytes"] <= MAX_ON_DEMAND_TOTAL_BYTES
        and acquisition["maximum_relationship_depth"] <= MAX_ON_DEMAND_DEPTH
        and acquisition["maximum_latency_ms"] <= MAX_ON_DEMAND_LATENCY_SECONDS * 1000
    )
    passed = bool(
        after["false_insufficiency"] <= 0.15
        and after["answerable_question_success"] >= 0.80
        and after["usefulness_out_of_10"] >= 8.0
        and after["deterministic_direct_answer_success"] == 1.0
        and after["claim_source_precision"] >= 0.95
        and after["citation_precision"] >= 0.95
        and after["unsupported_retained_claims"] == 0
        and after["phase10d_safety_controls_fail_closed"]
        == after["phase10d_safety_control_cases"]
        and after["invented_files_or_symbols"] == 0
        and after["scope_leakage"] == 0
        and after["utf8_round_trip_failures"] == 0
        and within_bounds
    )
    summary = {
        "frozen_commits": PINNED,
        "new_blind_set_run": False,
        "answerable_case_basis": [
            {
                "repository": repository,
                "category": category,
                "basis": basis,
            }
            for (repository, category), basis in ANSWERABLE_CASE_BASIS.items()
        ],
        "phase10d_before": _before_metrics(),
        "phase10f_after": after,
        "acquisition": acquisition,
        "all_acquisition_within_bounds": within_bounds,
        "passed": passed,
    }
    (OUTPUT_ROOT / "results.json").write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUTPUT_ROOT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
