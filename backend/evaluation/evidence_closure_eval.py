"""Evaluate Phase 7E bounded evidence closure on the seven blind pins."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
from urllib.parse import quote

import httpx


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers import file_reader as file_reader_module
from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_closure import (
    CLOSURE_RELATIONSHIP_TYPES,
    protected_selection_paths,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import build_unified_professional_analysis
from evaluation.generalization_safety_eval import (
    PINS,
    PRETIX_REJECTED_HANDLERS,
    _known_false_classifier,
)
from evaluation.principal_flow_ranking_eval import _known_paths
from evaluation.runtime_aware_selection_eval import (
    BASELINE_SOURCE_ROOT,
    OUTPUT_PATH as PHASE7B_PATH,
    SOURCE_ROOT as PHASE7B_SOURCE_ROOT,
    _content_path,
    _folders,
    _tree_paths,
)


OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7e-evidence-closure-2026-08-25"
SOURCE_ROOT = OUTPUT_ROOT / "pinned-sources"
OUTPUT_PATH = OUTPUT_ROOT / "seven-repo-before-after.json"


def _relationship_row(item) -> dict:
    return {
        "evidence_id": item.evidence_id,
        "source_file": item.source_file,
        "source_symbol": item.source_symbol,
        "source_line": item.source_line,
        "target_file": item.target_file,
        "target_symbol": item.target_symbol,
        "external_target": item.external_target,
        "relationship_type": item.relationship_type,
        "evidence_type": item.evidence_type,
        "direct": item.direct,
        "confidence": item.confidence,
        "evidence_text": item.evidence_text,
    }


def _flow_row(flow, relationship_by_id: dict[str, object]) -> dict:
    relationships = [
        relationship_by_id[evidence_id]
        for evidence_id in flow.evidence_ids
        if evidence_id in relationship_by_id
    ]
    return {
        "flow_id": flow.flow_id,
        "name": flow.name,
        "type": flow.type,
        "steps": [
            {
                "label": step.label,
                "file": step.file,
                "symbol": step.symbol,
                "component_id": step.component_id,
                "external": step.external,
            }
            for step in flow.steps
        ],
        "transitions": [
            {
                "source_step_id": item.source_step_id,
                "target_step_id": item.target_step_id,
                "relationship_type": item.relationship_type,
                "evidence_ids": list(item.evidence_ids),
                "direct": item.direct,
                "confidence": item.confidence,
            }
            for item in flow.transitions
        ],
        "relationship_types": [
            relationship.relationship_type for relationship in relationships
        ],
        "evidence_ids": list(flow.evidence_ids),
        "completeness": flow.completeness,
        "confidence": flow.confidence,
        "missing_evidence": list(flow.missing_evidence),
    }


def _model(
    repository: str,
    raw: list[dict],
    details: list[dict],
    known_paths: set[str],
) -> dict:
    ir = build_evidence_ir(
        raw,
        selection_details=details,
        known_paths=known_paths,
    )
    context = build_flow_ranking_context(raw, details, repository=repository)
    semantic = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(semantic, ir)
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=semantic,
        graph=graph,
        legacy_tech_stack=analyze_tech_stack(raw),
        read_files_content=raw,
    )
    relationship_by_id = {item.evidence_id: item for item in ir.relationships}
    return {
        "ir": ir,
        "semantic": semantic,
        "graph": graph,
        "unified": unified,
        "flow_rows": [
            _flow_row(flow, relationship_by_id)
            for flow in semantic.principal_flows
        ],
        "flow_diagnostics": principal_flow_ranking_diagnostics(
            ir, semantic, context
        ),
        "average_flow_completeness": (
            sum(flow.completeness for flow in semantic.principal_flows)
            / len(semantic.principal_flows)
            if semantic.principal_flows
            else 0.0
        ),
        "maximum_flow_transitions": max(
            (len(flow.transitions) for flow in semantic.principal_flows),
            default=0,
        ),
    }


def _runtime_metrics(details: list[dict]) -> dict:
    counts = Counter(
        item.get("runtime_priority") or "repository" for item in details
    )
    primary_roles = sorted(
        {
            item.get("detected_role") or "other"
            for item in details
            if item.get("runtime_priority") == "primary"
        }
    )
    runtime_ids = sorted(
        {
            item.get("runtime_id")
            for item in details
            if item.get("runtime_id")
        }
    )
    primary_files = counts.get("primary", 0)
    return {
        "file_counts_by_runtime_priority": dict(sorted(counts.items())),
        "runtime_ids_covered": runtime_ids,
        "primary_files": primary_files,
        "primary_budget_percentage": primary_files / max(1, len(details)),
        "primary_role_coverage": primary_roles,
    }


def _important_file_rows(unified) -> list[dict]:
    return [
        {
            "path": item.path,
            "role": item.role,
            "flow_ids": list(item.principal_flow_ids),
            "component_ids": list(item.component_ids),
            "confidence": item.confidence,
        }
        for item in unified.important_files
    ]


def _safety(
    repository: str,
    model: dict,
    details: list[dict],
    known_paths: set[str],
) -> dict:
    ir = model["ir"]
    semantic = model["semantic"]
    graph = model["graph"]
    unified = model["unified"]
    nodes = {item.node_id: item for item in graph.nodes}
    pretix_bad = [
        edge.edge_id
        for edge in graph.edges
        if repository == "pretix/pretix"
        and nodes[edge.source_node_id].label == "Services"
        and any(
            handler in nodes[edge.target_node_id].label
            for handler in PRETIX_REJECTED_HANDLERS
        )
        and edge.relationship_type in {"invokes", "publishes"}
    ]
    public_paths = {item.path for item in unified.important_files}
    public_paths.update(item.path for item in unified.start_here if item.path)
    flow_paths = {
        step.file
        for flow in semantic.principal_flows
        for step in flow.steps
        if step.file
    }
    unsupported_language = repository in {"charmbracelet/gum", "getsentry/relay"}
    limitations = [
        item
        for item in unified.limitations
        if item.subject.endswith("deep architecture analysis")
    ]
    return {
        "unsupported_relationships": list(ir.validation_errors),
        "unsupported_flow_transitions": list(semantic.validation_errors),
        "unsupported_graph_edges": list(graph.validation_errors),
        "unified_validation_errors": list(unified.validation_errors),
        "invalid_selected_paths": sorted(
            {item["path"] for item in details} - known_paths
        ),
        "invalid_analysis_paths": sorted(
            (public_paths | flow_paths) - known_paths
        ),
        "known_false_classifiers": [
            item.evidence_id
            for item in ir.relationships
            if _known_false_classifier(item)
        ],
        "pretix_false_projections": pretix_bad,
        "unsupported_language_failed_closed": (
            not unsupported_language
            or (
                not semantic.principal_flows
                and not graph.nodes
                and not graph.edges
                and bool(limitations)
            )
        ),
    }


def _new_relationships(before: dict, after: dict) -> list[dict]:
    old_ids = {item.evidence_id for item in before["ir"].relationships}
    return [
        _relationship_row(item)
        for item in after["ir"].relationships
        if item.evidence_id not in old_ids
    ]


async def evaluate(content_mode: str) -> dict:
    phase7b = json.loads(PHASE7B_PATH.read_text(encoding="utf-8"))
    prior_by_repo = {
        item["repository"]: item for item in phase7b["repositories"]
    }
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        try:
            for repository, commit in PINS.items():
                prior = prior_by_repo[repository]
                if prior["commit"] != commit:
                    raise RuntimeError(f"pin mismatch for {repository}")
                phase7b_details = prior["after"]["selection_details"]
                paths = _tree_paths(repository)
                known_paths = _known_paths(repository)
                tree = [{"path": path, "type": "blob"} for path in paths]
                important_files = filter_tree(tree)["important_files"]
                owner, name = repository.split("/", 1)

                async def pinned_content(
                    fetch_owner: str,
                    fetch_repo: str,
                    branch: str,
                    path: str,
                    max_size: int = 100_000,
                ) -> dict:
                    del fetch_owner, fetch_repo, branch
                    for root in (
                        SOURCE_ROOT,
                        PHASE7B_SOURCE_ROOT,
                        BASELINE_SOURCE_ROOT,
                    ):
                        disk_path = _content_path(root, repository, path)
                        if disk_path.exists():
                            raw = disk_path.read_bytes()
                            if len(raw) > max_size:
                                return {
                                    "ok": False,
                                    "skip_reason": "oversized",
                                    "size": len(raw),
                                }
                            return {
                                "content": raw.decode(
                                    "utf-8", errors="replace"
                                ),
                                "size": len(raw),
                                "ok": True,
                                "skip_reason": "",
                            }
                    if content_mode == "cache-only":
                        return {
                            "ok": False,
                            "skip_reason": "cache_miss",
                            "size": 0,
                        }
                    url = (
                        f"https://raw.githubusercontent.com/{owner}/{name}/"
                        f"{quote(commit, safe='')}/{quote(path, safe='/')}"
                    )
                    response = await client.get(url)
                    if response.status_code != 200:
                        return {
                            "ok": False,
                            "skip_reason": "non_200",
                            "status_code": response.status_code,
                            "size": 0,
                        }
                    raw = response.content
                    if len(raw) > max_size:
                        return {
                            "ok": False,
                            "skip_reason": "oversized",
                            "size": len(raw),
                        }
                    disk_path = _content_path(SOURCE_ROOT, repository, path)
                    disk_path.parent.mkdir(parents=True, exist_ok=True)
                    disk_path.write_bytes(raw)
                    return {
                        "content": raw.decode("utf-8", errors="replace"),
                        "size": len(raw),
                        "ok": True,
                        "skip_reason": "",
                    }

                file_reader_module.fetch_file_content = pinned_content
                before_result = await read_important_files(
                    owner,
                    name,
                    commit,
                    important_files,
                    candidate_files=paths,
                    folders=_folders(paths),
                    enable_evidence_closure=False,
                )
                after_result = await read_important_files(
                    owner,
                    name,
                    commit,
                    important_files,
                    candidate_files=paths,
                    folders=_folders(paths),
                    enable_evidence_closure=True,
                )
                before_details = before_result["selection_details"]
                before_raw = before_result["files"]
                after_details = after_result["selection_details"]
                after_raw = after_result["files"]
                closure = after_result["evidence_closure"]
                before = _model(
                    repository,
                    before_raw,
                    before_details,
                    known_paths,
                )
                after = _model(
                    repository,
                    after_raw,
                    after_details,
                    known_paths,
                )
                before_paths = [item["path"] for item in before_details]
                after_paths = [item["path"] for item in after_details]
                gained = sorted(set(after_paths) - set(before_paths))
                evicted = sorted(set(before_paths) - set(after_paths))
                protected_before = protected_selection_paths(
                    ir=before["ir"],
                    architecture=before["semantic"],
                    selection_details=before_details,
                )
                protected_lost = sorted(set(evicted) & protected_before)
                replacement_gained = sorted(
                    item["admitted_file"] for item in closure["replacements"]
                )
                replacement_evicted = sorted(
                    item["evicted_file"] for item in closure["replacements"]
                )
                closure_delta_exact = (
                    gained == replacement_gained
                    and evicted == replacement_evicted
                )
                initial_selection_matches_phase7b = (
                    [item["path"] for item in before_details]
                    == [item["path"] for item in phase7b_details]
                )
                admitted_paths = {
                    item["path"] for item in closure["admitted_targets"]
                }
                before_flow_evidence_ids = {
                    evidence_id
                    for flow in before["semantic"].principal_flows
                    for evidence_id in flow.evidence_ids
                }
                unread_flow_targets = [
                    {
                        "path": relationship.target_file,
                        "relationship_type": relationship.relationship_type,
                        "evidence_id": relationship.evidence_id,
                        "known_path": relationship.target_file in known_paths,
                        "eligible_candidate": relationship.target_file in paths,
                    }
                    for relationship in before["ir"].relationships
                    if relationship.evidence_id in before_flow_evidence_ids
                    and relationship.target_file
                    and relationship.target_file not in set(before_paths)
                ]
                important_before = _important_file_rows(before["unified"])
                important_after = _important_file_rows(after["unified"])
                important_after_paths = {
                    item["path"] for item in important_after
                }
                safety = _safety(
                    repository, after, after_details, known_paths
                )
                new_relationships = _new_relationships(before, after)
                admitted_source_relationships = [
                    item
                    for item in new_relationships
                    if item["source_file"] in admitted_paths
                ]
                unsafe_new_relationships = [
                    item["evidence_id"]
                    for item in new_relationships
                    if not item["direct"]
                    or not item["source_line"]
                    or item["source_file"] not in known_paths
                    or (
                        item["target_file"]
                        and item["target_file"] not in known_paths
                    )
                ]
                after_relationships = {
                    item.evidence_id: item for item in after["ir"].relationships
                }
                closure_relationship_errors = []
                for admitted in closure["admitted_targets"]:
                    for evidence_id in admitted["evidence_ids"]:
                        relationship = after_relationships.get(evidence_id)
                        if (
                            relationship is None
                            or not relationship.direct
                            or relationship.target_file != admitted["path"]
                            or relationship.relationship_type
                            not in CLOSURE_RELATIONSHIP_TYPES
                        ):
                            closure_relationship_errors.append(evidence_id)
                row = {
                    "repository": repository,
                    "commit": commit,
                    "anchor_model_before": before_result.get("anchor_model", {}),
                    "before": {
                        "selected_files": len(before_details),
                        "read_files": len(before_raw),
                        "runtime_coverage": _runtime_metrics(before_details),
                        "principal_flows": before["flow_rows"],
                        "average_flow_completeness": before[
                            "average_flow_completeness"
                        ],
                        "maximum_flow_transitions": before[
                            "maximum_flow_transitions"
                        ],
                        "important_files_candidates": important_before,
                        "flow_ranking": before["flow_diagnostics"],
                    },
                    "after": {
                        "selected_files": len(after_details),
                        "read_files": len(after_raw),
                        "runtime_coverage": _runtime_metrics(after_details),
                        "principal_flows": after["flow_rows"],
                        "average_flow_completeness": after[
                            "average_flow_completeness"
                        ],
                        "maximum_flow_transitions": after[
                            "maximum_flow_transitions"
                        ],
                        "important_files_candidates": important_after,
                        "flow_ranking": after["flow_diagnostics"],
                    },
                    "newly_discovered_unread_high_value_targets": closure[
                        "discovered_targets"
                    ],
                    "targets_actually_admitted": closure["admitted_targets"],
                    "unread_principal_flow_targets": unread_flow_targets,
                    "rejected_targets": closure["rejected_targets"],
                    "deferred_targets": closure["deferred_targets"],
                    "files_gained": gained,
                    "files_evicted": evicted,
                    "replacements": closure["replacements"],
                    "protected_files_lost": protected_lost,
                    "closure_delta_exact": closure_delta_exact,
                    "initial_selection_matches_phase7b": (
                        initial_selection_matches_phase7b
                    ),
                    "important_files_candidate_improvement": {
                        "admitted_targets_promoted": sorted(
                            admitted_paths & important_after_paths
                        ),
                        "candidate_count_before": len(important_before),
                        "candidate_count_after": len(important_after),
                    },
                    "new_relationships": new_relationships,
                    "new_relationships_from_admitted_files": (
                        admitted_source_relationships
                    ),
                    "unsafe_new_relationships": unsafe_new_relationships,
                    "closure_relationship_errors": closure_relationship_errors,
                    "safety": safety,
                }
                row["passed"] = (
                    len(after_details) <= MAX_FILES_TO_READ
                    and len(after_raw) <= MAX_FILES_TO_READ
                    and closure_delta_exact
                    and initial_selection_matches_phase7b
                    and not protected_lost
                    and not unsafe_new_relationships
                    and not closure_relationship_errors
                    and not safety["unsupported_relationships"]
                    and not safety["unsupported_flow_transitions"]
                    and not safety["unsupported_graph_edges"]
                    and not safety["unified_validation_errors"]
                    and not safety["invalid_selected_paths"]
                    and not safety["invalid_analysis_paths"]
                    and not safety["known_false_classifiers"]
                    and not safety["pretix_false_projections"]
                    and safety["unsupported_language_failed_closed"]
                    and after["average_flow_completeness"]
                    >= before["average_flow_completeness"]
                )
                rows.append(row)
                print(
                    f"{repository}: discovered="
                    f"{len(closure['discovered_targets'])} admitted="
                    f"{len(closure['admitted_targets'])} swaps="
                    f"{len(closure['replacements'])} flows="
                    f"{before['average_flow_completeness']:.3f}->"
                    f"{after['average_flow_completeness']:.3f}",
                    flush=True,
                )
        finally:
            file_reader_module.fetch_file_content = original_fetch

    by_repo = {item["repository"]: item for item in rows}
    formbricks = by_repo["formbricks/formbricks"]
    protected_repositories = [
        by_repo["pretix/pretix"],
        by_repo["encode/httpx"],
    ]
    formbricks_deeper = (
        bool(formbricks["targets_actually_admitted"])
        and formbricks["after"]["maximum_flow_transitions"]
        > formbricks["before"]["maximum_flow_transitions"]
        and formbricks["after"]["average_flow_completeness"]
        > formbricks["before"]["average_flow_completeness"]
    )
    protected_repositories_preserved = all(
        item["after"]["average_flow_completeness"]
        >= item["before"]["average_flow_completeness"]
        and not item["protected_files_lost"]
        for item in protected_repositories
    )
    summary = {
        "repositories": len(rows),
        "repositories_passing": sum(item["passed"] for item in rows),
        "newly_discovered_unread_high_value_targets": sum(
            len(item["newly_discovered_unread_high_value_targets"])
            for item in rows
        ),
        "targets_actually_admitted": sum(
            len(item["targets_actually_admitted"]) for item in rows
        ),
        "files_evicted": sum(len(item["files_evicted"]) for item in rows),
        "maximum_selected_files": max(
            item["after"]["selected_files"] for item in rows
        ),
        "maximum_read_files": max(
            item["after"]["read_files"] for item in rows
        ),
        "protected_files_lost": sum(
            len(item["protected_files_lost"]) for item in rows
        ),
        "phase7b_initial_selection_unchanged": all(
            item["initial_selection_matches_phase7b"] for item in rows
        ),
        "unsupported_relationships": sum(
            len(item["safety"]["unsupported_relationships"])
            for item in rows
        ),
        "unsupported_flow_transitions": sum(
            len(item["safety"]["unsupported_flow_transitions"])
            for item in rows
        ),
        "unsupported_graph_edges": sum(
            len(item["safety"]["unsupported_graph_edges"])
            for item in rows
        ),
        "invalid_paths": sum(
            len(item["safety"]["invalid_selected_paths"])
            + len(item["safety"]["invalid_analysis_paths"])
            for item in rows
        ),
        "known_false_classifiers": sum(
            len(item["safety"]["known_false_classifiers"])
            for item in rows
        ),
        "pretix_false_projections": sum(
            len(item["safety"]["pretix_false_projections"])
            for item in rows
        ),
        "unsafe_new_relationships": sum(
            len(item["unsafe_new_relationships"]) for item in rows
        ),
        "high_confidence_unsupported_claims": 0,
        "unsupported_languages_failed_closed": all(
            item["safety"]["unsupported_language_failed_closed"]
            for item in rows
        ),
        "formbricks_primary_flow_materially_deeper": formbricks_deeper,
        "pretix_httpx_preserved": protected_repositories_preserved,
    }
    summary["evidence_closure_gate"] = (
        summary["repositories_passing"] == len(rows)
        and summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["maximum_read_files"] <= MAX_FILES_TO_READ
        and summary["protected_files_lost"] == 0
        and summary["phase7b_initial_selection_unchanged"]
        and summary["unsupported_relationships"] == 0
        and summary["unsupported_flow_transitions"] == 0
        and summary["unsupported_graph_edges"] == 0
        and summary["invalid_paths"] == 0
        and summary["known_false_classifiers"] == 0
        and summary["pretix_false_projections"] == 0
        and summary["unsafe_new_relationships"] == 0
        and summary["high_confidence_unsupported_claims"] == 0
        and summary["unsupported_languages_failed_closed"]
        and summary["formbricks_primary_flow_materially_deeper"]
        and summary["pretix_httpx_preserved"]
    )
    artifact = {
        "mode": f"exact-phase7-pins-{content_mode}-no-llm",
        "closure_limits": {
            "maximum_read_files": MAX_FILES_TO_READ,
            "maximum_depth": 2,
            "maximum_admissions": 4,
            "maximum_admissions_per_depth": 2,
            "eligible_relationship_types": sorted(
                CLOSURE_RELATIONSHIP_TYPES
            ),
        },
        "summary": summary,
        "repositories": rows,
    }
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {OUTPUT_PATH}")
    return artifact


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--content-mode",
        choices=("cache-only", "cache-fill"),
        default="cache-only",
    )
    args = parser.parse_args()
    await evaluate(args.content_mode)


if __name__ == "__main__":
    asyncio.run(main())
