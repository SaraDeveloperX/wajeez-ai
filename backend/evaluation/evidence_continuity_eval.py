"""Evaluate Phase 7D continuity on the exact seven Phase 7B selections."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import (
    _ranked_flow_candidates,
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)
from evaluation.generalization_safety_eval import (
    PINS,
    PRETIX_REJECTED_HANDLERS,
    _known_false_classifier,
)
from evaluation.principal_flow_ranking_eval import _known_paths, _raw_files


PHASE7B_PATH = (
    WORKSPACE
    / ".artifacts"
    / "phase7b-runtime-selection-2026-08-24"
    / "seven-repo-before-after.json"
)
OUTPUT_ROOT = (
    WORKSPACE / ".artifacts" / "phase7d-evidence-continuity-2026-08-24"
)
CONTINUITY_TYPES = {
    "delegates_to_native_runtime",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "re_exports",
    "workflow_registration",
}
REGISTRATION_TYPES = {
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "workflow_registration",
}


def _is_continuity_relationship(item) -> bool:
    return (
        item.relationship_type in CONTINUITY_TYPES
        or item.evidence_type == "next_reexported_route_handler"
    )


def _continuity_semantic_error(item) -> str | None:
    text = item.evidence_text
    if not item.direct or item.confidence != "high" or not item.source_line:
        return f"{item.evidence_id}:not_direct_high_confidence_line_grounded"
    if item.relationship_type == "re_exports":
        if item.evidence_type not in {
            "bound_named_reexport",
            "named_reexport",
            "wildcard_reexport",
        } or "export" not in text:
            return f"{item.evidence_id}:invalid_reexport_syntax"
    elif item.evidence_type == "next_reexported_route_handler":
        if item.relationship_type != "route_registration" or "export" not in text:
            return f"{item.evidence_id}:invalid_route_reexport_semantics"
    elif item.relationship_type in REGISTRATION_TYPES:
        if item.evidence_type == "loader_load_call":
            if ".load" not in text or not (item.target_symbol or "").endswith(".load"):
                return f"{item.evidence_id}:invalid_loader_registration_syntax"
        elif item.evidence_type == "define_middlewares_entry":
            if not item.target_symbol or item.target_symbol not in text:
                return f"{item.evidence_id}:invalid_middleware_entry_syntax"
        elif item.evidence_type == "middleware_use_call":
            if ".use" not in text:
                return f"{item.evidence_id}:invalid_middleware_use_syntax"
        else:
            return f"{item.evidence_id}:unrecognized_registration_evidence"
    elif item.relationship_type == "delegates_to_native_runtime":
        if (
            item.evidence_type != "compiled_extension_call"
            or not (item.external_target or "").startswith("native:")
            or "(" not in text
        ):
            return f"{item.evidence_id}:invalid_native_boundary_syntax"
    return None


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


def _flow_row(flow, relationships: dict[str, object]) -> dict:
    evidence = [
        relationships[evidence_id]
        for evidence_id in flow.evidence_ids
        if evidence_id in relationships
    ]
    return {
        "name": flow.name,
        "type": flow.type,
        "steps": [step.label for step in flow.steps],
        "relationships": [item.relationship_type for item in evidence],
        "evidence_ids": list(flow.evidence_ids),
        "completeness": flow.completeness,
        "confidence": flow.confidence,
        "missing_evidence": list(flow.missing_evidence),
    }


def evaluate(snapshot: str) -> dict:
    selection = json.loads(PHASE7B_PATH.read_text(encoding="utf-8"))
    rows: list[dict] = []
    for prior in selection["repositories"]:
        repository = prior["repository"]
        if prior["commit"] != PINS[repository]:
            raise RuntimeError(f"pin mismatch for {repository}")
        details = prior["after"]["selection_details"]
        raw = _raw_files(repository, details)
        known_paths = _known_paths(repository)
        ir = build_evidence_ir(raw, selection_details=details, known_paths=known_paths)
        context = build_flow_ranking_context(raw, details, repository=repository)
        semantic = build_semantic_architecture(ir, flow_ranking_context=context)
        graph = build_evidence_architecture_graph(semantic, ir)
        diagnostics = principal_flow_ranking_diagnostics(ir, semantic, context)
        candidates = _ranked_flow_candidates(
            ir, semantic.profile, semantic.components, context
        )
        relationship_by_id = {item.evidence_id: item for item in ir.relationships}
        continuity = [
            item for item in ir.relationships if _is_continuity_relationship(item)
        ]
        semantic_mismatches = [
            error
            for item in continuity
            if (error := _continuity_semantic_error(item))
        ]
        flow_component_ids = {
            component_id
            for item in diagnostics["selected"]
            for component_id in item["component_ids_crossed"]
        }
        flow_component_ids.update(
            component_id
            for item in diagnostics["rejected_high_scoring_alternatives"]
            for component_id in item["component_ids_crossed"]
        )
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
        invalid_flow_paths = sorted(
            {
                step.file
                for flow in semantic.principal_flows
                for step in flow.steps
                if step.file and step.file not in known_paths
            }
        )
        unsupported_language = repository in {"charmbracelet/gum", "getsentry/relay"}
        row = {
            "repository": repository,
            "commit": prior["commit"],
            "selection_paths": [item["path"] for item in details],
            "read_files": len(raw),
            "relationship_counts": dict(sorted(Counter(
                item.relationship_type for item in ir.relationships
            ).items())),
            "re_export_edges": sum(
                item.relationship_type == "re_exports" for item in continuity
            ),
            "reexport_route_edges": sum(
                item.evidence_type == "next_reexported_route_handler"
                for item in continuity
            ),
            "registration_relationships": sum(
                item.relationship_type in REGISTRATION_TYPES for item in continuity
            ),
            "native_runtime_boundaries": sum(
                item.relationship_type == "delegates_to_native_runtime"
                for item in continuity
            ),
            "continuity_relationships": [_relationship_row(item) for item in continuity],
            "continuity_semantic_mismatches": semantic_mismatches,
            "connected_semantic_components": len(flow_component_ids),
            "eligible_principal_flows": len(candidates),
            "selected_principal_flows": [
                _flow_row(flow, relationship_by_id)
                for flow in semantic.principal_flows
            ],
            "selected_flow_count": len(semantic.principal_flows),
            "unsupported_relationships": list(ir.validation_errors),
            "unsupported_flow_transitions": list(semantic.validation_errors),
            "unsupported_graph_edges": list(graph.validation_errors),
            "invalid_paths": invalid_flow_paths,
            "known_false_classifiers": [
                item.evidence_id for item in ir.relationships
                if _known_false_classifier(item)
            ],
            "pretix_false_projections": pretix_bad,
            "unsupported_language_failed_closed": (
                not unsupported_language
                or (
                    not semantic.principal_flows
                    and not graph.nodes
                    and not graph.edges
                )
            ),
            "flow_ranking": diagnostics,
        }
        rows.append(row)
        print(
            f"{repository}: continuity={len(continuity)} "
            f"eligible={len(candidates)} flows={len(semantic.principal_flows)}",
            flush=True,
        )

    summary = {
        "repositories": len(rows),
        "re_export_edges": sum(item["re_export_edges"] for item in rows),
        "reexport_route_edges": sum(item["reexport_route_edges"] for item in rows),
        "registration_relationships": sum(
            item["registration_relationships"] for item in rows
        ),
        "native_runtime_boundaries": sum(
            item["native_runtime_boundaries"] for item in rows
        ),
        "eligible_principal_flows": sum(
            item["eligible_principal_flows"] for item in rows
        ),
        "selected_principal_flows": sum(
            item["selected_flow_count"] for item in rows
        ),
        "unsupported_relationships": sum(
            len(item["unsupported_relationships"]) for item in rows
        ),
        "unsupported_flow_transitions": sum(
            len(item["unsupported_flow_transitions"]) for item in rows
        ),
        "unsupported_graph_edges": sum(
            len(item["unsupported_graph_edges"]) for item in rows
        ),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "known_false_classifiers": sum(
            len(item["known_false_classifiers"]) for item in rows
        ),
        "pretix_false_projections": sum(
            len(item["pretix_false_projections"]) for item in rows
        ),
        "continuity_semantic_mismatches": sum(
            len(item["continuity_semantic_mismatches"]) for item in rows
        ),
        "unsupported_languages_failed_closed": all(
            item["unsupported_language_failed_closed"] for item in rows
        ),
    }
    artifact = {
        "mode": "exact-phase7b-selections-cache-only-no-network-no-llm",
        "snapshot": snapshot,
        "summary": summary,
        "repositories": rows,
    }
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_ROOT / f"{snapshot}.json"
    output_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    if snapshot == "after":
        before_path = OUTPUT_ROOT / "before.json"
        if before_path.exists():
            before = json.loads(before_path.read_text(encoding="utf-8"))
            before_by_repo = {
                item["repository"]: item for item in before["repositories"]
            }
            comparisons = []
            for after in rows:
                prior = before_by_repo[after["repository"]]
                comparisons.append({
                    "repository": after["repository"],
                    "commit": after["commit"],
                    "selection_unchanged": (
                        after["selection_paths"] == prior["selection_paths"]
                    ),
                    "before": {
                        key: prior[key]
                        for key in (
                            "re_export_edges",
                            "registration_relationships",
                            "native_runtime_boundaries",
                            "connected_semantic_components",
                            "eligible_principal_flows",
                            "selected_principal_flows",
                        )
                    },
                    "after": {
                        key: after[key]
                        for key in (
                            "re_export_edges",
                            "registration_relationships",
                            "native_runtime_boundaries",
                            "connected_semantic_components",
                            "eligible_principal_flows",
                            "selected_principal_flows",
                        )
                    },
                    "new_relationships": after["continuity_relationships"],
                })
            focus = {
                item["repository"]: item for item in rows
                if item["repository"] in {
                    "formbricks/formbricks",
                    "dbt-labs/dbt-core",
                    "medusajs/medusa",
                }
            }
            passed = (
                focus["formbricks/formbricks"]["re_export_edges"] > 0
                and focus["dbt-labs/dbt-core"]["native_runtime_boundaries"] > 0
                and focus["medusajs/medusa"]["registration_relationships"] > 0
                and all(item["selection_unchanged"] for item in comparisons)
                and summary["unsupported_relationships"] == 0
                and summary["unsupported_flow_transitions"] == 0
                and summary["unsupported_graph_edges"] == 0
                and summary["invalid_paths"] == 0
                and summary["known_false_classifiers"] == 0
                and summary["pretix_false_projections"] == 0
                and summary["continuity_semantic_mismatches"] == 0
                and summary["unsupported_languages_failed_closed"]
            )
            comparison = {
                "mode": artifact["mode"],
                "summary": {**summary, "evidence_continuity_gate": passed},
                "repositories": comparisons,
            }
            comparison_path = OUTPUT_ROOT / "seven-repo-before-after.json"
            comparison_path.write_text(
                json.dumps(comparison, indent=2), encoding="utf-8"
            )
            print(f"wrote {comparison_path}")
    print(json.dumps(summary, indent=2))
    print(f"wrote {output_path}")
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", choices=("before", "after"), required=True)
    args = parser.parse_args()
    evaluate(args.snapshot)
