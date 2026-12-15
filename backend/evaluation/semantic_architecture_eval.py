"""Evaluate Phase 3 semantic architecture on the five pinned repositories."""

from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers import file_reader as file_reader_module
from app.analyzers.evidence_ir import build_evidence_ir, evidence_ir_summary
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files
from app.analyzers.semantic_architecture import (
    ARCHITECTURAL_RELATIONSHIP_TYPES,
    build_semantic_architecture,
    semantic_architecture_summary,
)


TREE_DIR = WORKSPACE / ".tmp/accuracy_eval_trees"
CONTENT_DIR = WORKSPACE / ".tmp/accuracy_eval_contents"
RESULTS_DIR = Path(__file__).with_name("results")
RESOLVED = Path(__file__).with_name("resolved_repositories.json")
AUDIT_REPOSITORIES = (
    "nextjs/saas-starter",
    "fastapi/full-stack-fastapi-template",
    "vitejs/vite",
    "psf/requests",
    "pallets/click",
)
EXPECTED_PROFILES = {
    "nextjs/saas-starter": "nextjs_application",
    "fastapi/full-stack-fastapi-template": "fastapi_application",
    "vitejs/vite": "vite_tooling",
    "psf/requests": "requests_library",
    "pallets/click": "click_library",
}


def _tree_path(repo: str, ref: str) -> Path:
    return TREE_DIR / f"{repo.replace('/', '__')}__{ref}.json"


def _cache_path(ref: str, path: str) -> Path:
    digest = hashlib.sha256(path.encode("utf-8")).hexdigest()
    return CONTENT_DIR / ref / f"{digest}.json"


def _flow_row(flow: dict, relationships: dict[str, dict]) -> dict:
    steps = {item["step_id"]: item for item in flow["steps"]}
    transitions = []
    for transition in flow["transitions"]:
        source = steps[transition["source_step_id"]]
        target = steps[transition["target_step_id"]]
        evidence = relationships[transition["evidence_ids"][0]]
        transitions.append(
            {
                "source": source["label"],
                "target": target["label"],
                "relationship_type": transition["relationship_type"],
                "evidence_ids": transition["evidence_ids"],
                "source_line": f"{evidence['source_file']}:{evidence['source_line']}",
                "direct": transition["direct"],
                "confidence": transition["confidence"],
            }
        )
    return {
        "name": flow["name"],
        "type": flow["type"],
        "completeness": flow["completeness"],
        "steps": [item["label"] for item in flow["steps"]],
        "transitions": transitions,
        "missing_evidence": flow["missing_evidence"],
        "confidence": flow["confidence"],
    }


async def evaluate() -> dict:
    resolved = {
        item["repo"]: item
        for item in json.loads(RESOLVED.read_text(encoding="utf-8"))
    }
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    try:
        for repo in AUDIT_REPOSITORIES:
            ref = resolved[repo]["ref"]
            tree = json.loads(_tree_path(repo, ref).read_text(encoding="utf-8"))["tree"]
            known = {item["path"] for item in tree if item.get("type") == "blob"}
            candidates = {
                item["path"]: int(item.get("size") or 0)
                for item in tree
                if item.get("type") == "blob"
            }
            file_tree = filter_tree(tree)

            async def cached_content(owner: str, name: str, branch: str, path: str) -> dict:
                del owner, name, branch
                cache = _cache_path(ref, path)
                if not cache.exists():
                    return {"ok": False, "skip_reason": "cache_miss", "size": 0}
                return json.loads(cache.read_text(encoding="utf-8"))

            file_reader_module.fetch_file_content = cached_content
            owner, name = repo.split("/", 1)
            read = await read_important_files(
                owner,
                name,
                ref,
                file_tree["important_files"],
                candidate_files=candidates,
                folders=file_tree["folders"],
            )
            ir = build_evidence_ir(
                read["files"],
                selection_details=read["selection_details"],
                known_paths=known,
            )
            model = build_semantic_architecture(ir)
            value = model.to_dict()
            summary = semantic_architecture_summary(model)
            phase2 = evidence_ir_summary(ir)
            relationships = {
                item.evidence_id: {
                    "source_file": item.source_file,
                    "source_line": item.source_line,
                    "relationship_type": item.relationship_type,
                }
                for item in ir.relationships
            }
            architectural_ids = {
                item.evidence_id
                for item in ir.relationships
                if item.relationship_type in ARCHITECTURAL_RELATIONSHIP_TYPES
            }
            referenced_ids = {
                evidence_id
                for collection in (
                    value["components"],
                    value["semantic_transitions"],
                    value["interfaces"],
                    value["principal_flows"],
                    value["cross_cutting_concerns"],
                )
                for item in collection
                for evidence_id in item["evidence_ids"]
                if evidence_id in architectural_ids
            }
            row = {
                "repo": repo,
                "ref": ref,
                "selected_files": len(read["selected_paths"]),
                "read_files": len(read["files"]),
                "invalid_selected_paths": sorted(set(read["selected_paths"]) - known),
                "phase2_relationships": len(ir.relationships),
                "phase2_unsupported_relationships": len(ir.validation_errors),
                "profile": value["profile"],
                "runtime_units_detected": [
                    {
                        "name": item["name"],
                        "type": item["type"],
                        "responsibility": item["responsibility"],
                        "entry_points": item["entry_points"],
                        "confidence": item["confidence"],
                    }
                    for item in value["runtime_units"]
                ],
                "semantic_components": [
                    {
                        "name": item["name"],
                        "type": item["type"],
                        "files": item["files"],
                        "confidence": item["confidence"],
                    }
                    for item in value["components"]
                ],
                "verified_interfaces": [
                    {
                        "name": item["name"],
                        "type": item["type"],
                        "method": item["method"],
                        "path": item["path"],
                        "handler": f"{item['handler_file']}:{item['handler_symbol'] or ''}",
                        "evidence_ids": item["evidence_ids"],
                    }
                    for item in value["interfaces"]
                ],
                "principal_flows": [
                    _flow_row(item, relationships) for item in value["principal_flows"]
                ],
                "principal_flow_count": summary["principal_flow_count"],
                "average_flow_completeness": round(summary["average_flow_completeness"], 3),
                "direct_transitions": summary["direct_flow_transition_count"],
                "inferred_transitions": summary["inferred_flow_transition_count"],
                "evidence_coverage_percentage": round(
                    len(referenced_ids) / len(architectural_ids) * 100
                    if architectural_ids
                    else 100.0,
                    2,
                ),
                "raw_relationships": value["raw_relationship_count"],
                "semantic_component_transitions": len(value["semantic_transitions"]),
                "duplicate_or_noisy_relationships_removed": value["noisy_relationships_removed"],
                "noise_reduction_percentage": round(
                    value["noisy_relationships_removed"] / value["raw_relationship_count"] * 100
                    if value["raw_relationship_count"]
                    else 0.0,
                    2,
                ),
                "cross_cutting_concerns": [
                    {
                        "type": item["type"],
                        "mechanism": item["mechanism"],
                        "evidence_count": len(item["evidence_ids"]),
                        "confidence": item["confidence"],
                    }
                    for item in value["cross_cutting_concerns"]
                ],
                "unsupported_transitions": len(value["validation_errors"]),
                "validation_errors": value["validation_errors"],
                "important_missing_architecture": value["missing_architecture_evidence"],
            }
            rows.append(row)
            print(
                f"{repo}: profile={row['profile']} units={len(row['runtime_units_detected'])} "
                f"components={len(row['semantic_components'])} interfaces={len(row['verified_interfaces'])} "
                f"flows={row['principal_flow_count']} unsupported={row['unsupported_transitions']}",
                flush=True,
            )
    finally:
        file_reader_module.fetch_file_content = original_fetch

    specialized = {
        row["repo"]: tuple(item["name"] for item in row["semantic_components"])
        for row in rows
        if row["repo"] in {"vitejs/vite", "psf/requests", "pallets/click"}
    }
    summary = {
        "repositories_tested": len(rows),
        "maximum_selected_files": max(row["selected_files"] for row in rows),
        "invalid_selected_paths": sum(len(row["invalid_selected_paths"]) for row in rows),
        "phase2_unsupported_relationships": sum(row["phase2_unsupported_relationships"] for row in rows),
        "runtime_units": sum(len(row["runtime_units_detected"]) for row in rows),
        "semantic_components": sum(len(row["semantic_components"]) for row in rows),
        "verified_interfaces": sum(len(row["verified_interfaces"]) for row in rows),
        "principal_flows": sum(row["principal_flow_count"] for row in rows),
        "average_flow_completeness": round(
            sum(row["average_flow_completeness"] for row in rows) / len(rows), 3
        ),
        "direct_transitions": sum(row["direct_transitions"] for row in rows),
        "inferred_transitions": sum(row["inferred_transitions"] for row in rows),
        "average_evidence_coverage_percentage": round(
            sum(row["evidence_coverage_percentage"] for row in rows) / len(rows), 2
        ),
        "duplicate_or_noisy_relationships_removed": sum(
            row["duplicate_or_noisy_relationships_removed"] for row in rows
        ),
        "unsupported_transitions": sum(row["unsupported_transitions"] for row in rows),
        "repositories_with_expected_profile": sum(
            row["profile"] == EXPECTED_PROFILES[row["repo"]] for row in rows
        ),
        "specialized_nonidentical_models": len(set(specialized.values())) == len(specialized),
        "llm_calls_added": 0,
    }
    summary["semantic_architecture_gate"] = (
        summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["invalid_selected_paths"] == 0
        and summary["phase2_unsupported_relationships"] == 0
        and summary["unsupported_transitions"] == 0
        and summary["inferred_transitions"] == 0
        and summary["repositories_with_expected_profile"] == len(rows)
        and summary["specialized_nonidentical_models"]
        and all(1 <= row["principal_flow_count"] <= 3 for row in rows)
        and all(len(row["semantic_components"]) >= 3 for row in rows)
        and summary["llm_calls_added"] == 0
    )
    artifact = {
        "content_mode": "cache-only-offline-no-llm",
        "summary": summary,
        "repositories": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "semantic_architecture_phase3.json"
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    asyncio.run(evaluate())
