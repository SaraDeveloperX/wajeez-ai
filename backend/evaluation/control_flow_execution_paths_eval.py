"""Phase 8C regression evaluation over the complete current corpus.

The baseline uses the same selected evidence but removes only the Phase 8C
call-site annotations.  Repository pins are evaluation data, never production
classification input.  No LLM calls are made.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import replace
import json
import os
from pathlib import Path
import statistics
import sys
import time

from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_component_contracts import validate_component_contracts
from app.services.github_service import fetch_file_tree
from evaluation.semantic_component_contracts_eval import GROUPS, PINS, _git_tree, _slug


DEFAULT_OUTPUT = WORKSPACE / ".artifacts" / "phase8c-control-flow-execution-paths-2026-08-30"
NON_PRINCIPAL_CONTEXTS = {
    "setup_bootstrap",
    "error_exception",
    "cleanup",
    "optional_compatibility",
    "fallback",
}


def _flow_context(flow, relationships: dict[str, object]) -> tuple[str, dict[str, int]]:
    counts = Counter(
        relationships[evidence_id].control_flow_context
        for evidence_id in flow.evidence_ids
        if evidence_id in relationships
    )
    harmful = next(
        (name for name in ("cleanup", "error_exception", "optional_compatibility", "fallback") if counts[name]),
        None,
    )
    if harmful:
        return harmful, dict(sorted(counts.items()))
    if counts["background_event"]:
        return "background_event", dict(sorted(counts.items()))
    if counts["normal_execution"]:
        return "normal_execution", dict(sorted(counts.items()))
    return "setup_bootstrap", dict(sorted(counts.items()))


def _flow_audit(architecture, ir) -> list[dict]:
    relationships = {item.evidence_id: item for item in ir.relationships}
    rows = []
    for flow in architecture.principal_flows:
        derived_context, counts = _flow_context(flow, relationships)
        transitions = []
        for transition in flow.transitions:
            evidence = [relationships.get(item) for item in transition.evidence_ids]
            valid = all(
                item
                and item.semantic_state == "semantically_verified"
                and item.direct
                and item.source_line > 0
                for item in evidence
            )
            transitions.append(
                {
                    "relationship_type": transition.relationship_type,
                    "context": transition.control_flow_context,
                    "evidence_ids": list(transition.evidence_ids),
                    "valid": valid,
                    "evidence": [
                        {
                            "source_file": item.source_file,
                            "source_symbol": item.source_symbol,
                            "source_line": item.source_line,
                            "target_file": item.target_file,
                            "target_symbol": item.target_symbol,
                            "external_target": item.external_target,
                            "semantic_contract": item.semantic_contract,
                            "control_flow_reason": item.control_flow_reason,
                        }
                        for item in evidence
                        if item
                    ],
                }
            )
        rows.append(
            {
                "flow_id": flow.flow_id,
                "name": flow.name,
                "type": flow.type,
                "execution_context": derived_context,
                "context_counts": counts,
                "steps": [
                    {
                        "file": step.file,
                        "symbol": step.symbol,
                        "external": step.external,
                    }
                    for step in flow.steps
                ],
                "transitions": transitions,
                "all_transitions_verified": all(item["valid"] for item in transitions),
            }
        )
    return rows


async def evaluate(repository: str, *, git_tree_cache: Path | None = None) -> dict:
    owner, repo = repository.split("/", 1)
    pin = PINS[repository]
    started = time.perf_counter()
    tree_result = (
        await asyncio.to_thread(_git_tree, repository, pin, git_tree_cache)
        if git_tree_cache
        else await fetch_file_tree(owner, repo, pin)
    )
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
    ir = build_evidence_ir(raw, selection_details=details, known_paths=set(sizes))
    context = build_flow_ranking_context(
        raw,
        details,
        repository=repository,
        anchor_model=read_result["_anchor_model_object"],
    )
    baseline_ir = replace(
        ir,
        relationships=[
            replace(
                item,
                control_flow_context="normal_execution",
                control_flow_reason="Phase 8C disabled for deterministic baseline.",
                control_flow_confidence="medium",
            )
            for item in ir.relationships
        ],
    )
    baseline = build_semantic_architecture(
        baseline_ir, flow_ranking_context=context
    )
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(architecture, ir)
    baseline_audit = _flow_audit(baseline, ir)
    after_audit = _flow_audit(architecture, ir)
    unsupported_transitions = sum(
        not transition["valid"]
        for flow in after_audit
        for transition in flow["transitions"]
    )
    promoted_nonprincipal = sum(
        flow["execution_context"] in NON_PRINCIPAL_CONTEXTS
        for flow in after_audit
    )
    context_counts = Counter(item.control_flow_context for item in ir.relationships)
    selected = read_result["selected_paths"]
    unsupported_primary = any(
        item.primary and not item.professional_architecture_support
        for item in ir.language_capabilities
    )
    component_errors = validate_component_contracts(
        architecture.components,
        ir,
        repository_profile=architecture.profile,
    )
    return {
        "repository": repository,
        "commit": pin,
        "relationship_contexts": dict(sorted(context_counts.items())),
        "baseline_flows": baseline_audit,
        "after_flows": after_audit,
        "baseline_nonprincipal_promotions": sum(
            flow["execution_context"] in NON_PRINCIPAL_CONTEXTS
            for flow in baseline_audit
        ),
        "after_nonprincipal_promotions": promoted_nonprincipal,
        "baseline_verified_principal_flows": sum(
            flow["all_transitions_verified"] for flow in baseline_audit
        ),
        "after_verified_principal_flows": sum(
            flow["all_transitions_verified"] for flow in after_audit
        ),
        "unsupported_flow_transitions": unsupported_transitions,
        "semantic_validation_errors": list(architecture.validation_errors),
        "graph_validation_errors": list(graph.validation_errors),
        "component_contract_errors": component_errors,
        "invalid_paths": sorted(set(selected) - set(sizes)),
        "unsupported_language_semantic_leakage": bool(
            unsupported_primary
            and (architecture.components or architecture.principal_flows or graph.edges)
        ),
        "phase8a_selection": {
            "primary_surfaces": read_result["repository_map"]["primary_surface_ids"],
            "primary_anchors": read_result["anchor_model"]["primary_anchor_paths"],
            "deep_files": read_result["adaptive_acquisition"]["deep_file_count"],
            "deep_bytes": read_result["adaptive_acquisition"]["deep_source_bytes"],
            "primary_runtime_deep_percentage": read_result["adaptive_acquisition"]["primary_runtime_deep_percentage"],
            "auxiliary_file_rate": read_result["adaptive_acquisition"]["auxiliary_file_rate"],
        },
        "llm_calls": 0,
        "total_ms": round((time.perf_counter() - started) * 1000, 2),
    }


async def main(
    group: str,
    output: Path,
    resume: bool,
    repository: str | None,
    git_tree_cache: Path | None,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    repositories = [repository] if repository else GROUPS[group]
    results = []
    for repository_name in repositories:
        target = output / f"{_slug(repository_name)}.json"
        if resume and target.exists():
            result = json.loads(target.read_text(encoding="utf-8"))
        else:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    result = await evaluate(
                        repository_name, git_tree_cache=git_tree_cache
                    )
                    break
                except Exception as error:
                    last_error = error
                    if attempt < 2:
                        await asyncio.sleep(attempt + 1)
            else:
                assert last_error is not None
                raise last_error
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        results.append(result)
        print(
            repository_name,
            len(result["baseline_flows"]),
            len(result["after_flows"]),
            result["after_nonprincipal_promotions"],
            flush=True,
        )

    summary = {
        "repositories": len(results),
        "relationships_by_context": dict(
            sorted(
                sum(
                    (Counter(item["relationship_contexts"]) for item in results),
                    Counter(),
                ).items()
            )
        ),
        "baseline_principal_flows": sum(len(item["baseline_flows"]) for item in results),
        "after_principal_flows": sum(len(item["after_flows"]) for item in results),
        "baseline_nonprincipal_promotions": sum(item["baseline_nonprincipal_promotions"] for item in results),
        "after_nonprincipal_promotions": sum(item["after_nonprincipal_promotions"] for item in results),
        "baseline_verified_principal_flows": sum(item["baseline_verified_principal_flows"] for item in results),
        "after_verified_principal_flows": sum(item["after_verified_principal_flows"] for item in results),
        "unsupported_flow_transitions": sum(item["unsupported_flow_transitions"] for item in results),
        "semantic_validation_errors": sum(len(item["semantic_validation_errors"]) for item in results),
        "graph_validation_errors": sum(len(item["graph_validation_errors"]) for item in results),
        "component_contract_errors": sum(len(item["component_contract_errors"]) for item in results),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in results),
        "unsupported_language_semantic_leakage": sum(bool(item["unsupported_language_semantic_leakage"]) for item in results),
        "phase8a": {
            "mean_primary_runtime_deep_percentage": round(statistics.mean(item["phase8a_selection"]["primary_runtime_deep_percentage"] for item in results), 2),
            "mean_auxiliary_file_rate": round(statistics.mean(item["phase8a_selection"]["auxiliary_file_rate"] for item in results), 4),
            "max_deep_files": max(item["phase8a_selection"]["deep_files"] for item in results),
            "max_deep_bytes": max(item["phase8a_selection"]["deep_bytes"] for item in results),
        },
        "llm_calls": sum(item["llm_calls"] for item in results),
        "total_ms": {
            "mean": round(statistics.mean(item["total_ms"] for item in results), 2),
            "median": round(statistics.median(item["total_ms"] for item in results), 2),
            "max": max(item["total_ms"] for item in results),
        },
    }
    (output / f"summary-{group}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="all")
    parser.add_argument("--repository", choices=PINS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--git-tree-cache", type=Path)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(BACKEND_ROOT / ".env")
    if os.environ.get("ENABLE_INITIAL_INDEXING", "").lower() in {"1", "true", "yes"}:
        raise RuntimeError("Phase 8C evaluator requires indexing to remain disabled.")
    asyncio.run(
        main(
            args.group,
            args.output,
            args.resume,
            args.repository,
            args.git_tree_cache,
        )
    )
