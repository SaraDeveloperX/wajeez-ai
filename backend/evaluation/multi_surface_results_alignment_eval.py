"""Phase 8G deterministic multi-surface results-alignment evaluation.

Pins select evaluation inputs only.  Production ranking never receives an
expected path, repository name, or manual answer key.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import statistics
from typing import Any

from dotenv import load_dotenv

from evaluation import hierarchical_repository_map_eval as hierarchical_eval
from evaluation.multi_surface_anchor_completion_eval import ALL_PINS as REGRESSION_PINS

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)
from app.analyzers.unified_analysis import build_unified_professional_analysis
from app.services.github_service import fetch_file_tree


WORKSPACE = Path(__file__).resolve().parents[2]
OUTPUT = WORKSPACE / ".artifacts" / "phase8g-multi-surface-results-2026-09-02"
EVALUATION_VERSION = "phase8g-multi-surface-results-v1"

# Frozen with git ls-remote before the first pipeline run on 2026-09-02.
FRESH_HOLDOUT_PINS = {
    "sqlalchemy/sqlalchemy": "a4cb8dbb8499c9238f3207794a2d3f36cea36aae",
    "python/mypy": "3ad6157f9b66e71738bf39cae939aef7c3fd7ea8",
    "apollographql/apollo-client": "70e3a11d93c8ef8d64aa2a7d12b02b773a57c7ca",
    "hoppscotch/hoppscotch": "ac145e7f758151b41fd46d3e5f513886ce9068ba",
}
ALL_PINS = {**REGRESSION_PINS, **FRESH_HOLDOUT_PINS}
hierarchical_eval.PINS.update(ALL_PINS)
GROUPS = {
    "regression": tuple(REGRESSION_PINS),
    "fresh": tuple(FRESH_HOLDOUT_PINS),
    "all": tuple(ALL_PINS),
}

_ANCILLARY_PARTS = {
    "docs", "documentation", "examples", "fixtures", "release", "scripts",
    "storybook", "test", "tests", "testing", "website",
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _important_file_accepted(item: object, detail: dict[str, Any]) -> bool:
    path = str(getattr(item, "path"))
    parts = set(path.lower().split("/"))
    if parts.intersection(_ANCILLARY_PARTS):
        return False
    if detail.get("runtime_priority") == "auxiliary":
        return False
    basename = path.rsplit("/", 1)[-1].lower()
    architectural_role = str(detail.get("detected_role") or "") in {
        "routes_controllers_handlers",
        "services_business_logic",
        "authentication",
        "models_schemas_data_database",
        "configuration_environment",
        "external_service_client_integrations",
        "core_runtime_package_internals",
        "entry_point",
    }
    return bool(
        basename.startswith("readme")
        or basename in {"package.json", "pyproject.toml", "setup.cfg", "setup.py", "cargo.toml", "go.mod"}
        or detail.get("primary_anchor")
        or getattr(item, "principal_flow_ids")
        or getattr(item, "interface_ids")
        or (
            detail.get("runtime_priority") == "primary"
            and (getattr(item, "component_ids") or architectural_role)
        )
    )


async def evaluate(repository: str) -> dict[str, Any]:
    owner, repo = repository.split("/", 1)
    pin = ALL_PINS[repository]
    tree_result = await fetch_file_tree(owner, repo, pin)
    filtered = filter_tree(tree_result["tree"])
    sizes = {
        item["path"]: int(item.get("size") or 0)
        for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    read_result = await read_important_files(
        owner,
        repo,
        pin,
        filtered["important_files"],
        candidate_files=sizes,
        folders=filtered["folders"],
    )
    raw = read_result["files"]
    details = read_result["selection_details"]
    known = set(sizes)
    detail_by_path = {item["path"]: item for item in details}
    ir = build_evidence_ir(raw, selection_details=details, known_paths=known)
    anchor_model = read_result["_anchor_model_object"]
    context = build_flow_ranking_context(
        raw, details, repository=repository, anchor_model=anchor_model
    )
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    flow_diagnostics = principal_flow_ranking_diagnostics(ir, architecture, context)
    graph = build_evidence_architecture_graph(architecture, ir)
    runtime_candidates = read_result.get("runtime_candidates", [])
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=architecture,
        graph=graph,
        read_files_content=raw,
        anchor_model=anchor_model,
        runtime_candidates=runtime_candidates,
    )

    primary_runtime_ids = {
        str(item["runtime_id"])
        for item in runtime_candidates
        if item.get("primary")
    }
    anchored_runtime_ids = {
        str(item.runtime_id)
        for item in anchor_model.anchors
        if item.primary and item.runtime_id in primary_runtime_ids
    }
    important_runtime_ids = {
        str(detail_by_path[item.path].get("runtime_id"))
        for item in unified.important_files
        if item.path in detail_by_path and detail_by_path[item.path].get("runtime_id")
    }
    start_runtime_ids = {
        str(detail_by_path[item.path].get("runtime_id"))
        for item in unified.start_here
        if item.path in detail_by_path and detail_by_path[item.path].get("runtime_id")
    }
    file_by_path = {item.path: item for item in ir.files}
    flow_runtime_ids: list[str] = []
    invalid_flow_origins: list[str] = []
    unsupported_transitions: list[str] = []
    evidence_state = {
        item.evidence_id: item.semantic_state for item in ir.relationships
    }
    for flow in architecture.principal_flows:
        first_path = flow.steps[0].file if flow.steps else None
        first = file_by_path.get(first_path or "")
        runtime_id = str(first.runtime_id) if first and first.runtime_id else ""
        if runtime_id:
            flow_runtime_ids.append(runtime_id)
        if not first or not first.primary_anchor or runtime_id not in anchored_runtime_ids:
            invalid_flow_origins.append(flow.flow_id)
        for transition in flow.transitions:
            if (
                not transition.evidence_ids
                or any(evidence_state.get(value) != "semantically_verified" for value in transition.evidence_ids)
            ):
                unsupported_transitions.append(transition.transition_id)

    unsupported_graph_edges = [
        edge.edge_id
        for edge in graph.edges
        if (
            not edge.evidence_ids
            or any(evidence_state.get(value) != "semantically_verified" for value in edge.evidence_ids)
        )
    ]
    accepted = [
        item.path
        for item in unified.important_files
        if _important_file_accepted(item, detail_by_path.get(item.path, {}))
    ]
    unanchored_runtime_ids = primary_runtime_ids - anchored_runtime_ids
    limitation_text = " ".join(
        f"{item.subject} {item.reason}" for item in unified.limitations
    ).lower()
    honest_unanchored = {
        runtime_id
        for runtime_id in unanchored_runtime_ids
        if runtime_id.lower() in limitation_text and "no principal flow is fabricated" in limitation_text
    }
    flow_counts = Counter(flow_runtime_ids)
    represented_flow_surfaces = set(flow_runtime_ids)
    duplicate_minor_promotions = sum(
        max(0, count - 1)
        for runtime_id, count in flow_counts.items()
        if anchored_runtime_ids - represented_flow_surfaces
    )
    selected = set(read_result.get("selected_paths", []))
    acquisition = read_result.get("adaptive_acquisition", {})
    return {
        "repository": repository,
        "commit": pin,
        "primary_runtime_ids": sorted(primary_runtime_ids),
        "anchored_primary_runtime_ids": sorted(anchored_runtime_ids),
        "primary_anchors": [
            item.to_dict() for item in anchor_model.anchors if item.primary
        ],
        "important_files": [item.path for item in unified.important_files],
        "important_files_accepted": accepted,
        "important_files_precision": round(len(accepted) / max(1, len(unified.important_files)), 4),
        "important_surface_representation": sorted(important_runtime_ids.intersection(anchored_runtime_ids)),
        "start_here": [item.path for item in unified.start_here],
        "start_surface_representation": sorted(start_runtime_ids.intersection(anchored_runtime_ids)),
        "principal_flows": [
            {
                "id": flow.flow_id,
                "name": flow.name,
                "runtime_id": flow_runtime_ids[index] if index < len(flow_runtime_ids) else None,
                "start": flow.steps[0].file if flow.steps else None,
                "steps": [step.file or step.label for step in flow.steps],
                "transitions": [item.relationship_type for item in flow.transitions],
            }
            for index, flow in enumerate(architecture.principal_flows)
        ],
        "flow_ranking": flow_diagnostics,
        "flow_surface_representation": sorted(represented_flow_surfaces.intersection(anchored_runtime_ids)),
        "unanchored_primary_runtime_ids": sorted(unanchored_runtime_ids),
        "honest_unanchored_limitations": sorted(honest_unanchored),
        "validation": {
            "invalid_paths": sorted(selected - known),
            "unified_errors": list(unified.validation_errors),
            "graph_errors": list(graph.validation_errors),
            "unsupported_graph_edges": unsupported_graph_edges,
            "unsupported_flow_transitions": unsupported_transitions,
            "invalid_flow_origins": invalid_flow_origins,
            "minor_or_duplicate_flow_promotions": duplicate_minor_promotions,
            "llm_calls": 0,
        },
        "read_cost": {
            "total_files": acquisition.get("total_read_files", len(raw)),
            "deep_files": acquisition.get("deep_file_count", 0),
            "total_bytes": acquisition.get("total_selected_bytes", 0),
        },
    }


def summarize(rows: list[dict[str, Any]], group: str) -> dict[str, Any]:
    important_returned = sum(len(item["important_files"]) for item in rows)
    important_accepted = sum(len(item["important_files_accepted"]) for item in rows)
    anchored = sum(len(item["anchored_primary_runtime_ids"]) for item in rows)
    important_represented = sum(len(item["important_surface_representation"]) for item in rows)
    start_represented = sum(len(item["start_surface_representation"]) for item in rows)
    flow_represented = sum(len(item["flow_surface_representation"]) for item in rows)
    unanchored = sum(len(item["unanchored_primary_runtime_ids"]) for item in rows)
    honest_unanchored = sum(len(item["honest_unanchored_limitations"]) for item in rows)
    return {
        "group": group,
        "repositories": len(rows),
        "important_files_accepted": important_accepted,
        "important_files_returned": important_returned,
        "important_files_precision": round(important_accepted / max(1, important_returned), 4),
        "anchored_primary_surfaces": anchored,
        "important_file_surface_coverage": round(important_represented / max(1, anchored), 4),
        "start_here_surface_coverage": round(start_represented / max(1, anchored), 4),
        "flow_surface_coverage": round(flow_represented / max(1, anchored), 4),
        "unanchored_surfaces": unanchored,
        "honest_unanchored_limitations": honest_unanchored,
        "invalid_paths": sum(len(item["validation"]["invalid_paths"]) for item in rows),
        "unsupported_graph_edges": sum(len(item["validation"]["unsupported_graph_edges"]) for item in rows),
        "unsupported_flow_transitions": sum(len(item["validation"]["unsupported_flow_transitions"]) for item in rows),
        "invalid_flow_origins": sum(len(item["validation"]["invalid_flow_origins"]) for item in rows),
        "minor_or_duplicate_flow_promotions": sum(item["validation"]["minor_or_duplicate_flow_promotions"] for item in rows),
        "unified_validation_errors": sum(len(item["validation"]["unified_errors"]) for item in rows),
        "graph_validation_errors": sum(len(item["validation"]["graph_errors"]) for item in rows),
        "mean_total_read_files": round(statistics.mean(item["read_cost"]["total_files"] for item in rows), 2) if rows else 0,
        "maximum_total_read_files": max((item["read_cost"]["total_files"] for item in rows), default=0),
        "llm_calls": 0,
    }


async def run(
    group: str,
    label: str,
    concurrency: int,
    repository: str | None,
    resume: bool,
) -> None:
    output = OUTPUT / label
    output.mkdir(parents=True, exist_ok=True)
    repositories = (repository,) if repository else GROUPS[group]
    semaphore = asyncio.Semaphore(max(1, min(4, concurrency)))

    async def one(name: str) -> dict[str, Any]:
        target = output / f"{_slug(name)}.json"
        if resume and target.exists():
            cached = json.loads(target.read_text(encoding="utf-8"))
            if cached.get("evaluation_version") == EVALUATION_VERSION:
                return cached
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                async with semaphore:
                    row = await evaluate(name)
                break
            except Exception as error:
                last_error = error
                if attempt < 2:
                    await asyncio.sleep(attempt + 1)
        else:
            assert last_error is not None
            raise last_error
        row["evaluation_version"] = EVALUATION_VERSION
        target.write_text(json.dumps(row, indent=2), encoding="utf-8")
        return row

    rows = list(await asyncio.gather(*(one(item) for item in repositories)))
    summary = summarize(rows, group)
    (output / f"summary-{group}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="fresh")
    parser.add_argument("--label", required=True)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--repository", choices=ALL_PINS)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(WORKSPACE / "backend" / ".env")
    asyncio.run(
        run(args.group, args.label, args.concurrency, args.repository, args.resume)
    )


if __name__ == "__main__":
    main()
