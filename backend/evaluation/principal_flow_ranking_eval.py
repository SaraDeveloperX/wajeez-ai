"""Evaluate Phase 7C flow ranking on the exact seven Phase 7B selections."""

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
    _candidate_chains,
    _chain_score,
    _chain_theme,
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)
from evaluation.generalization_safety_eval import PINS, _known_false_classifier


PHASE7_ROOT = WORKSPACE / ".artifacts" / "phase7-blind-quality-2026-08-24"
PHASE7B_ROOT = WORKSPACE / ".artifacts" / "phase7b-runtime-selection-2026-08-24"
PHASE7B_PATH = PHASE7B_ROOT / "seven-repo-before-after.json"
TREE_ROOT = PHASE7_ROOT / "tree-paths"
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7c-principal-flow-ranking-2026-08-24"


EXPECTED_SIGNALS: dict[str, tuple[str, ...]] = {
    "formbricks/formbricks": ("survey", "api", "auth", "session", "database", "billing", "stripe"),
    "pretix/pretix": ("ticket", "cart", "presale", "api", "celery", "payment", "auth"),
    "dbt-labs/dbt-core": ("cli", "runtime", "parser", "scheduler", "adapter", "compile"),
    "encode/httpx": ("api", "client", "request", "session", "transport", "send"),
    "medusajs/medusa": ("api", "middleware", "auth", "workflow", "service", "module", "payment"),
    "charmbracelet/gum": (),
    "getsentry/relay": (),
}

BOUNDARY_TYPES = {
    "auth_dependency",
    "auth_usage",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "external_api_call",
    "route_registration",
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _known_paths(repository: str) -> set[str]:
    return {
        line.strip()
        for line in (TREE_ROOT / f"{_slug(repository)}.txt").read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    }


def _raw_files(repository: str, details: list[dict]) -> list[dict]:
    raw: list[dict] = []
    for detail in details:
        if not detail.get("was_read"):
            continue
        path = detail["path"]
        disk_path = None
        for root in (PHASE7B_ROOT / "pinned-sources", PHASE7_ROOT / "pinned-sources"):
            candidate = root / _slug(repository) / Path(*path.split("/"))
            if candidate.exists():
                disk_path = candidate
                break
        if disk_path is None:
            raise RuntimeError(f"missing cached source for {repository}:{path}")
        raw.append(
            {
                "path": path,
                "content": disk_path.read_text(encoding="utf-8", errors="replace"),
            }
        )
    return raw


def _flow_row(flow, relationship_by_id: dict, detail_by_path: dict) -> dict:
    relationships = [
        relationship_by_id[evidence_id]
        for evidence_id in flow.evidence_ids
        if evidence_id in relationship_by_id
    ]
    components = sorted(
        {step.component_id for step in flow.steps if step.component_id}
    )
    boundary_types = sorted(
        {
            relationship.relationship_type
            for relationship in relationships
            if relationship.relationship_type in BOUNDARY_TYPES
        }
    )
    first = relationships[0] if relationships else None
    entry_detail = detail_by_path.get(first.source_file if first else "", {})
    label = " ".join(step.label.lower() for step in flow.steps)
    expected_hits = sorted(
        token
        for token in EXPECTED_SIGNALS.get(detail_by_path.get("__repository__", ""), ())
        if token in label
    )
    return {
        "id": flow.flow_id,
        "name": flow.name,
        "type": flow.type,
        "entry": flow.steps[0].label if flow.steps else None,
        "entry_file": first.source_file if first else None,
        "primary_runtime": entry_detail.get("runtime_id"),
        "runtime_priority": entry_detail.get("runtime_priority", "repository"),
        "components_crossed": components,
        "component_count": len(components),
        "architectural_boundaries_crossed": boundary_types,
        "transition_count": len(flow.transitions),
        "evidence_completeness": flow.completeness,
        "confidence": flow.confidence,
        "evidence_ids": list(flow.evidence_ids),
        "steps": [step.label for step in flow.steps],
        "relationships": [relationship.relationship_type for relationship in relationships],
        "expected_signal_hits": expected_hits,
        "missing_evidence": list(flow.missing_evidence),
    }


def _candidate_row(chain, profile: str) -> dict:
    return {
        "theme": _chain_theme(chain, profile),
        "legacy_score": list(_chain_score(chain, profile)),
        "entry": f"{chain[0].source_file}:{chain[0].source_symbol or ''}",
        "steps": [
            f"{item.source_file}:{item.source_symbol or ''} -> "
            f"{item.target_file or item.external_target or ''}:{item.target_symbol or ''}"
            for item in chain
        ],
        "relationships": [item.relationship_type for item in chain],
        "evidence_ids": [item.evidence_id for item in chain],
    }


def evaluate(snapshot: str) -> dict:
    phase7b = json.loads(PHASE7B_PATH.read_text(encoding="utf-8"))
    rows: list[dict] = []
    for prior in phase7b["repositories"]:
        repository = prior["repository"]
        if prior["commit"] != PINS[repository]:
            raise RuntimeError(f"pin mismatch for {repository}")
        details = prior["after"]["selection_details"]
        raw = _raw_files(repository, details)
        known_paths = _known_paths(repository)
        ir = build_evidence_ir(
            raw,
            selection_details=details,
            known_paths=known_paths,
        )
        context = (
            build_flow_ranking_context(raw, details, repository=repository)
            if snapshot == "after"
            else None
        )
        semantic = build_semantic_architecture(
            ir,
            flow_ranking_context=context,
        )
        ranking_diagnostics = principal_flow_ranking_diagnostics(
            ir, semantic, context
        )
        graph = build_evidence_architecture_graph(semantic, ir)
        relationship_by_id = {
            item.evidence_id: item for item in ir.relationships
        }
        detail_by_path = {item["path"]: item for item in details}
        detail_by_path["__repository__"] = repository
        candidates = sorted(
            _candidate_chains(ir, semantic.profile, context),
            key=lambda chain: _chain_score(chain, semantic.profile),
            reverse=True,
        )
        flows = [
            _flow_row(flow, relationship_by_id, detail_by_path)
            for flow in semantic.principal_flows
        ]
        diagnostics_by_evidence = {
            tuple(item["evidence_ids"]): item
            for item in ranking_diagnostics["selected"]
        }
        for flow in flows:
            diagnostics = diagnostics_by_evidence.get(tuple(flow["evidence_ids"]), {})
            flow["evidence_completeness"] = diagnostics.get(
                "evidence_completeness", flow["evidence_completeness"]
            )
            flow["repository_importance_score"] = diagnostics.get(
                "repository_importance_score", 0
            )
            flow["rank_score"] = diagnostics.get("rank_score", 0)
            flow["components_crossed"] = diagnostics.get(
                "components_crossed", flow["components_crossed"]
            )
            flow["component_ids_crossed"] = diagnostics.get(
                "component_ids_crossed", []
            )
            flow["architectural_boundaries_crossed"] = diagnostics.get(
                "architectural_boundaries_crossed",
                flow["architectural_boundaries_crossed"],
            )
            flow["why_it_outranked_alternatives"] = diagnostics.get(
                "why_it_outranked_alternatives", ""
            )
        public_paths = {
            step.file
            for flow in semantic.principal_flows
            for step in flow.steps
            if step.file
        }
        unsupported_language = repository in {
            "charmbracelet/gum",
            "getsentry/relay",
        }
        row = {
            "repository": repository,
            "commit": prior["commit"],
            "profile": semantic.profile,
            "selected_files": len(details),
            "read_files": len(raw),
            "principal_flows": flows,
            "flow_count": len(flows),
            "top_candidates": [
                _candidate_row(chain, semantic.profile) for chain in candidates[:12]
            ],
            "flow_ranking": ranking_diagnostics,
            "auxiliary_flow_count": sum(
                flow["runtime_priority"] == "auxiliary" for flow in flows
            ),
            "primary_runtime_flow_count": sum(
                flow["runtime_priority"] == "primary" for flow in flows
            ),
            "expected_signal_hits": sorted(
                {
                    token
                    for flow in flows
                    for token in flow["expected_signal_hits"]
                }
            ),
            "invalid_paths": sorted(public_paths - known_paths),
            "unsupported_flow_transitions": len(semantic.validation_errors),
            "unsupported_graph_edges": len(graph.validation_errors),
            "known_false_classifiers": [
                item.evidence_id for item in ir.relationships if _known_false_classifier(item)
            ],
            "unsupported_language_failed_closed": (
                not unsupported_language
                or (
                    not semantic.principal_flows
                    and not graph.nodes
                    and not graph.edges
                )
            ),
            "relationship_counts": dict(
                sorted(Counter(item.relationship_type for item in ir.relationships).items())
            ),
            "architectural_relationships": [
                {
                    "evidence_id": item.evidence_id,
                    "source_file": item.source_file,
                    "source_symbol": item.source_symbol,
                    "source_line": item.source_line,
                    "target_file": item.target_file,
                    "target_symbol": item.target_symbol,
                    "external_target": item.external_target,
                    "relationship_type": item.relationship_type,
                    "evidence_type": item.evidence_type,
                    "extraction_method": item.extraction_method,
                    "confidence": item.confidence,
                    "evidence_text": item.evidence_text,
                }
                for item in ir.relationships
                if item.relationship_type != "imports"
            ],
        }
        rows.append(row)
        print(
            f"{repository}: profile={semantic.profile} flows={len(flows)} "
            f"primary={row['primary_runtime_flow_count']} "
            f"signals={','.join(row['expected_signal_hits']) or '-'}",
            flush=True,
        )

    summary = {
        "repositories": len(rows),
        "principal_flows": sum(item["flow_count"] for item in rows),
        "primary_runtime_flows": sum(
            item["primary_runtime_flow_count"] for item in rows
        ),
        "auxiliary_flows": sum(item["auxiliary_flow_count"] for item in rows),
        "unsupported_flow_transitions": sum(
            item["unsupported_flow_transitions"] for item in rows
        ),
        "unsupported_graph_edges": sum(item["unsupported_graph_edges"] for item in rows),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "known_false_classifiers": sum(
            len(item["known_false_classifiers"]) for item in rows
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
            usefulness_after = {
                "formbricks/formbricks": 0.0,
                "pretix/pretix": 9.0,
                "dbt-labs/dbt-core": 0.0,
                "encode/httpx": 9.5,
                "medusajs/medusa": 7.0,
                "charmbracelet/gum": 10.0,
                "getsentry/relay": 10.0,
            }
            usefulness_before = {
                "formbricks/formbricks": 0.0,
                "pretix/pretix": 0.0,
                "dbt-labs/dbt-core": 0.0,
                "encode/httpx": 2.0,
                "medusajs/medusa": 0.0,
                "charmbracelet/gum": 10.0,
                "getsentry/relay": 10.0,
            }
            for after_row in rows:
                repository = after_row["repository"]
                before_row = before_by_repo[repository]
                flow_files = sorted(
                    {
                        step.rsplit(":", 1)[0] if ":" in step else step
                        for flow in after_row["principal_flows"]
                        for step in flow["steps"]
                        if not step.startswith("environment:")
                    }
                )
                comparisons.append(
                    {
                        "repository": repository,
                        "before_flows": before_row["principal_flows"],
                        "after_flows": after_row["principal_flows"],
                        "usefulness_before": usefulness_before[repository],
                        "usefulness_after": usefulness_after[repository],
                        "materially_improved": (
                            usefulness_after[repository]
                            > usefulness_before[repository]
                        ),
                        "runtime_alignment": (
                            after_row["primary_runtime_flow_count"]
                            / max(1, after_row["flow_count"])
                        ),
                        "architecture_boundary_coverage": sorted(
                            {
                                boundary
                                for flow in after_row["flow_ranking"]["selected"]
                                for boundary in flow["architectural_boundaries_crossed"]
                            }
                        ),
                        "auxiliary_flow_domination": after_row["auxiliary_flow_count"],
                        "future_important_files_start_here_candidates": flow_files,
                        "rejected_high_scoring_alternatives": after_row["flow_ranking"][
                            "rejected_high_scoring_alternatives"
                        ][:6],
                    }
                )
            focus = {
                item["repository"]: item
                for item in comparisons
                if item["repository"]
                in {
                    "formbricks/formbricks",
                    "pretix/pretix",
                    "dbt-labs/dbt-core",
                    "encode/httpx",
                    "medusajs/medusa",
                }
            }
            gate = (
                all(item["materially_improved"] for item in focus.values())
                and summary["unsupported_flow_transitions"] == 0
                and summary["unsupported_graph_edges"] == 0
                and summary["invalid_paths"] == 0
                and summary["known_false_classifiers"] == 0
                and summary["unsupported_languages_failed_closed"]
            )
            combined = {
                "mode": artifact["mode"],
                "summary": {
                    **summary,
                    "focus_repositories_materially_improved": sum(
                        item["materially_improved"] for item in focus.values()
                    ),
                    "focus_repositories_required": len(focus),
                    "principal_flow_ranking_gate": gate,
                },
                "repositories": comparisons,
            }
            comparison_path = OUTPUT_ROOT / "seven-repo-before-after.json"
            comparison_path.write_text(
                json.dumps(combined, indent=2), encoding="utf-8"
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
