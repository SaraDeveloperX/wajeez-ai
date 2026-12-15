"""Pinned Phase 7H anchor-first evaluation without LLM calls.

This evaluator contains repository pins only as evaluation inputs.  Selection,
identity, anchor detection, and ranking remain repository-agnostic.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
    evidence_architecture_graph_summary,
)
from app.analyzers.evidence_ir import build_evidence_ir, evidence_ir_summary
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.repository_anchors import build_runtime_anchor_coverage
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
    semantic_architecture_summary,
)
from app.analyzers.unified_analysis import build_unified_professional_analysis
from app.services.github_service import fetch_file_tree


PINS = {
    "calcom/cal.diy": "176037d0afbe572f870a3c702985e7cd83fe6c0c",
    "saleor/saleor": "16e7ea956a4cf181a5a2a5a8e73a5755c5c9a0b9",
    "Kludex/starlette": "04d7869c1ec3016fa11f58382a9ac7bc14b46662",
    "python-poetry/poetry": "5370f1397073fb885f2ad80816d03fc07c81c978",
    "PrefectHQ/prefect": "8396d0cf707213afcd9de41893353b08067edb2c",
    "directus/directus": "5869c06f6997af0d2f13b39b3d19297dd2ed2f65",
    "BurntSushi/ripgrep": "3fce3b5bb0236da2df6d99672afb8a719642eca7",
    "go-gitea/gitea": "9eb4a9afadbd1da5598f2c8350a2b67d82bbf61a",
}
BEFORE_FILES = {
    "calcom/cal.diy": "calcom__cal.diy.json",
    "saleor/saleor": "saleor__saleor.json",
    "Kludex/starlette": "Kludex__starlette.json",
    "python-poetry/poetry": "python-poetry__poetry.json",
    "PrefectHQ/prefect": "PrefectHQ__prefect.json",
    "directus/directus": "directus__directus.json",
    "BurntSushi/ripgrep": "BurntSushi__ripgrep.json",
    "go-gitea/gitea": "go-gitea__gitea.json",
}
BEFORE_ROOT = WORKSPACE / ".artifacts" / "phase7g-semantic-contracts-2026-08-25"
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7h-anchor-first-2026-08-27"


def _old_capture(repository: str) -> dict:
    path = BEFORE_ROOT / BEFORE_FILES[repository]
    if not path.exists() and repository == "Kludex/starlette":
        path = BEFORE_ROOT / "encode__starlette.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _old_selection(capture: dict) -> list[str]:
    return [item["path"] for item in capture["response"].get("important_files_content", [])]


def _old_flows(capture: dict) -> list[dict]:
    return (
        capture["response"]
        .get("professional_analysis", {})
        .get("architecture_graph", {})
        .get("principal_flows", [])
    )


def _boundary_paths(ir) -> set[str]:
    boundary_types = {
        "auth_dependency", "auth_usage", "authorization", "config_read",
        "database_query", "database_read", "database_write", "environment_read",
        "external_api_call", "http_request", "delegates_to_native_runtime",
    }
    return {
        path
        for relationship in ir.relationships
        if relationship.relationship_type in boundary_types
        for path in (relationship.source_file, relationship.target_file)
        if path
    }


async def evaluate(repository: str) -> dict:
    owner, repo = repository.split("/", 1)
    pin = PINS[repository]
    before = _old_capture(repository)
    started = time.perf_counter()
    tree_result = await fetch_file_tree(owner, repo, pin)
    filtered = filter_tree(tree_result["tree"])
    candidate_sizes = {
        item["path"]: int(item.get("size") or 0)
        for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    read_result = await read_important_files(
        owner,
        repo,
        pin,
        filtered["important_files"],
        candidate_files=candidate_sizes,
        folders=filtered["folders"],
    )
    raw = read_result["files"]
    details = read_result["selection_details"]
    known_paths = set(candidate_sizes)
    ir = build_evidence_ir(raw, selection_details=details, known_paths=known_paths)
    anchor_model = read_result["_anchor_model_object"]
    context = build_flow_ranking_context(
        raw,
        details,
        repository=repository,
        anchor_model=anchor_model,
    )
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(architecture, ir)
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=architecture,
        graph=graph,
        read_files_content=raw,
        anchor_model=anchor_model,
        runtime_candidates=read_result["runtime_candidates"],
    )
    coverage = build_runtime_anchor_coverage(
        anchor_model,
        read_result["runtime_candidates"],
        details,
        semantic_components=architecture.components,
        principal_flows=architecture.principal_flows,
        boundary_paths=_boundary_paths(ir),
    )
    diagnostics = principal_flow_ranking_diagnostics(ir, architecture, context)
    old_selection = _old_selection(before)
    selected = read_result["selected_paths"]
    primary_budget = sum(
        item.get("runtime_priority") == "primary" for item in details
    )
    anchor_allocations = [
        {
            "path": item["path"],
            "anchor_id": item.get("anchor_id"),
            "anchor_type": item.get("anchor_type"),
            "distance": item.get("anchor_distance"),
            "source": item.get("anchor_source_path"),
            "reason": item.get("selection_reason"),
        }
        for item in details
        if item.get("anchor_id")
    ]
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    ir_metrics = evidence_ir_summary(ir)
    semantic_metrics = semantic_architecture_summary(architecture)
    graph_metrics = evidence_architecture_graph_summary(graph)
    visible_evidence_ids = {
        evidence_id
        for edge in graph.edges
        for evidence_id in edge.evidence_ids
    } | {
        evidence_id
        for flow in architecture.principal_flows
        for transition in flow.transitions
        for evidence_id in transition.evidence_ids
    }
    evidence_by_id = {item.evidence_id: item for item in ir.relationships}
    return {
        "repository": repository,
        "commit": pin,
        "identity": read_result["repository_identity"],
        "primary_runtimes": read_result["primary_runtimes"],
        "runtime_candidates": read_result["runtime_candidates"],
        "candidate_anchors": read_result["anchor_model"]["anchors"],
        "selected_primary_anchors": [
            item for item in read_result["anchor_model"]["anchors"] if item["primary"]
        ],
        "anchor_diagnostics": read_result["anchor_model"]["diagnostics"],
        "anchor_allocations": anchor_allocations,
        "selected_files": len(selected),
        "read_files": len(raw),
        "primary_runtime_budget_percentage": round(primary_budget * 100 / max(1, len(details)), 1),
        "files_gained": sorted(set(selected) - set(old_selection)),
        "files_lost": sorted(set(old_selection) - set(selected)),
        "before_principal_flows": _old_flows(before),
        "after_principal_flows": [asdict(item) for item in architecture.principal_flows],
        "flow_ranking": diagnostics,
        "important_files_after": [asdict(item) for item in unified.important_files],
        "start_here_after": [asdict(item) for item in unified.start_here],
        "professional_limitations": [asdict(item) for item in unified.limitations],
        "architecture_coverage": (
            unified.architecture_coverage.to_dict()
            if unified.architecture_coverage else None
        ),
        "section_confidence": {
            key: asdict(value) for key, value in unified.section_confidence.items()
        },
        "coverage": [item.to_dict() for item in coverage],
        "ir_metrics": ir_metrics,
        "semantic_metrics": semantic_metrics,
        "graph_metrics": graph_metrics,
        "visible_graph_nodes": [asdict(item) for item in graph.nodes],
        "visible_graph_edges": [asdict(item) for item in graph.edges],
        "architectural_evidence_audit": [
            asdict(evidence_by_id[evidence_id])
            for evidence_id in sorted(visible_evidence_ids)
            if evidence_id in evidence_by_id
        ],
        "semantic_validation_errors": architecture.validation_errors,
        "graph_validation_errors": graph.validation_errors,
        "invalid_paths": sorted(
            path for path in selected if path not in known_paths
        ),
        "unsupported_language_limitations": [asdict(item) for item in architecture.missing_architecture_evidence],
        "llm_calls": 0,
        "total_ms": elapsed_ms,
    }


async def run(repositories: tuple[str, ...]) -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    if os.environ.get("ENABLE_INITIAL_INDEXING", "").strip().lower() in {"1", "true", "yes", "on"}:
        raise RuntimeError("Phase 7H evaluation requires initial indexing to remain disabled.")
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    rows = []
    for repository in repositories:
        row = await evaluate(repository)
        rows.append(row)
        path = OUTPUT_ROOT / f"{repository.replace('/', '__')}.json"
        path.write_text(json.dumps(row, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            f"{repository}: anchors={len(row['selected_primary_anchors'])} "
            f"selected/read={row['selected_files']}/{row['read_files']} "
            f"flows={len(row['after_principal_flows'])} safety="
            f"{len(row['semantic_validation_errors']) + len(row['graph_validation_errors'])}"
        )
    supported = [
        item for item in rows
        if not item["unsupported_language_limitations"]
    ]
    summary = {
        "repositories": len(rows),
        "supported_repositories": len(supported),
        "supported_with_primary_anchor": sum(bool(item["selected_primary_anchors"]) for item in supported),
        "maximum_selected_files": max(item["selected_files"] for item in rows),
        "maximum_read_files": max(item["read_files"] for item in rows),
        "unsupported_graph_or_flow_records": sum(
            len(item["semantic_validation_errors"]) + len(item["graph_validation_errors"])
            for item in rows
        ),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "llm_calls": 0,
        "mean_primary_runtime_budget_percentage": round(
            sum(item["primary_runtime_budget_percentage"] for item in rows) / len(rows), 1
        ),
    }
    artifact = {"summary": summary, "repositories": rows}
    (OUTPUT_ROOT / "summary.json").write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", action="append", choices=tuple(PINS))
    args = parser.parse_args()
    asyncio.run(run(tuple(args.repo or PINS)))


if __name__ == "__main__":
    main()
