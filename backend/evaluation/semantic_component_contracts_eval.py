"""Phase 8B component-contract evaluation over the frozen regression corpus.

Repository pins are evaluation data only. Production classification receives no
repository names or expected paths. The evaluator performs no LLM calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.evidence_semantics import relationship_is_projectable
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_component_contracts import (
    component_owns_endpoint,
    component_role_projection_is_licensed,
    validate_component_contracts,
)
from app.services.github_service import fetch_file_tree
from evaluation.hierarchical_repository_map_eval import (
    GROUPS as PHASE8A_GROUPS,
    PINS as PHASE8A_PINS,
)
from evaluation.shadow_agentic_surface_eval import HOLDOUT_PINS


PINS = {**PHASE8A_PINS, **HOLDOUT_PINS}
GROUPS = {
    **PHASE8A_GROUPS,
    "phase8a1_holdout": tuple(HOLDOUT_PINS),
    "all": tuple(PINS),
}


DEFAULT_OUTPUT = WORKSPACE / ".artifacts" / "phase8b-semantic-component-contracts-2026-08-29"


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _legacy_file_projection_risks(architecture, ir) -> list[dict]:
    risks: list[dict] = []
    for relationship in ir.relationships:
        if not relationship_is_projectable(relationship) or not relationship.target_file:
            continue
        source_by_file = [
            item
            for item in architecture.components
            if relationship.source_file in item.files
        ]
        target_by_file = [
            item
            for item in architecture.components
            if relationship.target_file in item.files
        ]
        if not source_by_file or not target_by_file:
            continue
        source_exact = [
            item
            for item in source_by_file
            if component_owns_endpoint(
                owned_files=item.files,
                owned_endpoints=item.owned_endpoints,
                relationship=relationship,
                endpoint="source",
            )
        ]
        target_exact = [
            item
            for item in target_by_file
            if component_owns_endpoint(
                owned_files=item.files,
                owned_endpoints=item.owned_endpoints,
                relationship=relationship,
                endpoint="target",
            )
        ]
        reason = None
        if len(source_exact) != 1 or len(target_exact) != 1:
            reason = "file ownership does not resolve to one exact source and target endpoint"
        elif not component_role_projection_is_licensed(
            source_exact[0].type, target_exact[0].type, relationship
        ):
            reason = "exact endpoints do not license the projected component-role pair"
        if reason:
            risks.append(
                {
                    "evidence_id": relationship.evidence_id,
                    "relationship_type": relationship.relationship_type,
                    "source": f"{relationship.source_file}:{relationship.source_symbol or 'module'}",
                    "target": f"{relationship.target_file}:{relationship.target_symbol or 'module'}",
                    "source_file_component_count": len(source_by_file),
                    "target_file_component_count": len(target_by_file),
                    "reason": reason,
                }
            )
    return risks


def _git_tree(repository: str, pin: str, cache_root: Path) -> dict:
    target = cache_root / _slug(repository)
    git_dir = target / ".git"
    if not git_dir.exists():
        target.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "init", "--quiet", str(target)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(target), "remote", "add", "origin", f"https://github.com/{repository}.git"],
            check=True,
            capture_output=True,
        )
    exists = subprocess.run(
        ["git", "-C", str(target), "cat-file", "-e", f"{pin}^{{commit}}"],
        capture_output=True,
    ).returncode == 0
    if not exists:
        subprocess.run(
            [
                "git",
                "-C",
                str(target),
                "fetch",
                "--quiet",
                "--depth=1",
                "--filter=blob:none",
                "origin",
                pin,
            ],
            check=True,
            capture_output=True,
        )
    try:
        listing = subprocess.run(
            ["git", "-C", str(target), "ls-tree", "-r", "-l", pin],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        sizes_available = listing.returncode == 0
    except subprocess.TimeoutExpired:
        listing = None
        sizes_available = False
    if not sizes_available:
        listing = subprocess.run(
            ["git", "-C", str(target), "ls-tree", "-r", pin],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    assert listing is not None
    output = listing.stdout
    tree = []
    for line in output.splitlines():
        metadata, path = line.split("\t", 1)
        values = metadata.split(maxsplit=3)
        _mode, object_type, _object_id = values[:3]
        raw_size = values[3] if sizes_available and len(values) == 4 else "0"
        if object_type != "blob":
            continue
        tree.append(
            {
                "path": path,
                "type": "blob",
                "size": int(raw_size) if raw_size.isdigit() else 0,
            }
        )
    return {"tree": tree, "truncated": False}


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
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(architecture, ir)
    nodes = {item.node_id: item for item in graph.nodes}
    relationships = {item.evidence_id: item for item in ir.relationships}
    component_errors = validate_component_contracts(
        architecture.components,
        ir,
        repository_profile=architecture.profile,
    )
    projection_errors = [
        item
        for item in [*architecture.validation_errors, *graph.validation_errors]
        if any(
            marker in item
            for marker in (
                "component_projection",
                "source_mismatch",
                "target_mismatch",
                "type_mismatch",
                "unlicensed_projection",
            )
        )
    ]
    edge_audit = []
    for edge in graph.edges:
        source = nodes[edge.source_node_id]
        target = nodes[edge.target_node_id]
        edge_audit.append(
            {
                "edge_id": edge.edge_id,
                "source": source.label,
                "source_type": source.type,
                "target": target.label,
                "target_type": target.type,
                "relationship": edge.relationship_type,
                "evidence": [
                    {
                        "evidence_id": evidence_id,
                        "source_file": relationships[evidence_id].source_file,
                        "source_symbol": relationships[evidence_id].source_symbol,
                        "source_line": relationships[evidence_id].source_line,
                        "target_file": relationships[evidence_id].target_file,
                        "target_symbol": relationships[evidence_id].target_symbol,
                        "external_target": relationships[evidence_id].external_target,
                        "raw_relationship_type": relationships[evidence_id].relationship_type,
                        "semantic_contract": relationships[evidence_id].semantic_contract,
                    }
                    for evidence_id in edge.evidence_ids
                ],
            }
        )

    selected = read_result["selected_paths"]
    invalid_paths = sorted(set(selected) - set(sizes))
    acquisition = read_result["adaptive_acquisition"]
    component_files: dict[str, int] = {}
    for component in architecture.components:
        for path in component.files:
            component_files[path] = component_files.get(path, 0) + 1
    unsupported_primary = any(
        item.primary and not item.professional_architecture_support
        for item in ir.language_capabilities
    )
    semantic_leakage = bool(
        unsupported_primary
        and (
            architecture.components
            or architecture.principal_flows
            or graph.edges
        )
    )
    diagnostics = architecture.component_diagnostics
    diagnostic_summary = diagnostics[0] if diagnostics else {}
    return {
        "repository": repository,
        "commit": pin,
        "profile": architecture.profile,
        "component_count": len(architecture.components),
        "component_role_count": len({item.role_contract for item in architecture.components}),
        "component_roles": sorted({item.role_contract for item in architecture.components}),
        "contracted_component_count": sum(bool(item.role_contract) for item in architecture.components),
        "exact_owned_endpoint_count": sum(len(item.owned_endpoints) for item in architecture.components),
        "component_audit": [
            {
                "component_id": item.component_id,
                "name": item.name,
                "type": item.type,
                "role_contract": item.role_contract,
                "files": item.files,
                "symbols": item.symbols,
                "owned_endpoints": item.owned_endpoints,
                "role_evidence_ids": item.role_evidence_ids,
                "confidence": item.confidence,
            }
            for item in architecture.components
        ],
        "mixed_file_split_count": sum(count > 1 for count in component_files.values()),
        "unresolved_role_count": int(diagnostic_summary.get("unresolved_role_count", 0)),
        "rejected_role_count": int(diagnostic_summary.get("rejected_role_count", 0)),
        "legacy_file_projection_risks": _legacy_file_projection_risks(architecture, ir),
        "component_contract_errors": component_errors,
        "component_projection_errors": projection_errors,
        "graph_validation_errors": list(graph.validation_errors),
        "semantic_validation_errors": list(architecture.validation_errors),
        "edge_audit": edge_audit,
        "graph_edges": len(graph.edges),
        "flow_transitions": sum(len(item.transitions) for item in architecture.principal_flows),
        "invalid_paths": invalid_paths,
        "unsupported_language_semantic_leakage": semantic_leakage,
        "phase8a_selection": {
            "primary_surfaces": read_result["repository_map"]["primary_surface_ids"],
            "primary_anchors": read_result["anchor_model"]["primary_anchor_paths"],
            "anchor_records": [
                {
                    "path": item.path,
                    "anchor_type": item.anchor_type,
                    "anchor_symbol": item.anchor_symbol,
                    "anchor_evidence": item.anchor_evidence,
                    "runtime_type": item.runtime_type,
                    "runtime_priority": item.runtime_priority,
                }
                for item in ir.files
                if item.primary_anchor
            ],
            "orientation_files": acquisition["orientation_file_count"],
            "deep_files": acquisition["deep_file_count"],
            "deep_bytes": acquisition["deep_source_bytes"],
            "primary_runtime_deep_percentage": acquisition["primary_runtime_deep_percentage"],
            "auxiliary_file_rate": acquisition["auxiliary_file_rate"],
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
    for repository in repositories:
        target = output / f"{_slug(repository)}.json"
        if resume and target.exists():
            result = json.loads(target.read_text(encoding="utf-8"))
        else:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    result = await evaluate(
                        repository, git_tree_cache=git_tree_cache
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
            repository,
            result["component_count"],
            len(result["legacy_file_projection_risks"]),
            len(result["component_projection_errors"]),
            flush=True,
        )
    summary = {
        "repositories": len(results),
        "components": sum(item["component_count"] for item in results),
        "contracted_components": sum(item["contracted_component_count"] for item in results),
        "component_roles": sorted(
            {
                role
                for item in results
                for role in item["component_roles"]
            }
        ),
        "legacy_file_projection_risks": sum(len(item["legacy_file_projection_risks"]) for item in results),
        "component_contract_errors": sum(len(item["component_contract_errors"]) for item in results),
        "unsupported_component_projections": sum(len(item["component_projection_errors"]) for item in results),
        "graph_validation_errors": sum(len(item["graph_validation_errors"]) for item in results),
        "semantic_validation_errors": sum(len(item["semantic_validation_errors"]) for item in results),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in results),
        "unsupported_language_semantic_leakage": sum(bool(item["unsupported_language_semantic_leakage"]) for item in results),
        "graph_edges_manually_auditable": sum(len(item["edge_audit"]) for item in results),
        "llm_calls": sum(item["llm_calls"] for item in results),
        "phase8a": {
            "mean_primary_runtime_deep_percentage": round(statistics.mean(item["phase8a_selection"]["primary_runtime_deep_percentage"] for item in results), 2),
            "mean_auxiliary_file_rate": round(statistics.mean(item["phase8a_selection"]["auxiliary_file_rate"] for item in results), 4),
            "max_deep_files": max(item["phase8a_selection"]["deep_files"] for item in results),
            "max_deep_bytes": max(item["phase8a_selection"]["deep_bytes"] for item in results),
        },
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
        raise RuntimeError("Phase 8B evaluator requires indexing to remain disabled.")
    asyncio.run(
        main(
            args.group,
            args.output,
            args.resume,
            args.repository,
            args.git_tree_cache,
        )
    )
