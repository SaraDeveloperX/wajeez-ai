"""Phase 8A.1 shadow-only bounded surface exploration evaluation.

The holdout pins below were frozen on 2026-08-30 before running Wajeez on
them.  Repository-specific data in this file is evaluation input only; the
production repository map, selectors, and API do not import this module.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import fields
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any

import httpx
from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.repository_anchors import (
    RepositoryAnchor,
    RepositoryAnchorModel,
    RepositoryIdentity,
)
from app.analyzers.repository_map_models import (
    PackageRuntimeEdge,
    PackageRuntimeNode,
    RepositoryArea,
    RepositoryMap,
)
from app.analyzers.shadow_surface_exploration import (
    MAX_EXPLORE_WORKERS,
    run_shadow_surface_exploration,
    worker_system_prompt,
    worker_user_prompt,
)
from app.services.github_service import (
    fetch_file_content,
    fetch_file_tree,
    shared_file_content_client,
)
from evaluation.hierarchical_repository_map_eval import PINS as REGRESSION_PINS


HOLDOUT_PINS = {
    "outline/outline": "d55e7f37e551a72d7b959ededa79e267fb946f1d",
    "apache/airflow": "5dabdb8f586d9f022de5269a064be05f6fa7aafe",
    "pydantic/pydantic": "f512b087202f58ec90a9d38c9102858567d72440",
    "ansible/ansible": "deecfd6e8c030c7fe23c4fd9bc6b94cd0422132c",
}
ALL_PINS = {**REGRESSION_PINS, **HOLDOUT_PINS}
GROUPS = {
    "regression": tuple(REGRESSION_PINS),
    "holdout": tuple(HOLDOUT_PINS),
    "all": tuple(ALL_PINS),
}

PHASE8A_DIR = WORKSPACE / ".artifacts" / "phase8a-hierarchical-map-2026-08-28"
OUTPUT = WORKSPACE / ".artifacts" / "phase8a1-shadow-agentic-2026-08-30"
MODEL = "gpt-4o-mini"
MAX_OUTPUT_TOKENS = 700
INPUT_PRICE_PER_MILLION = 0.15
OUTPUT_PRICE_PER_MILLION = 0.60


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _tuple_fields(cls, payload: dict[str, Any], names: set[str]):
    allowed = {item.name for item in fields(cls)}
    values = {key: value for key, value in payload.items() if key in allowed}
    for name in names:
        if name in values and isinstance(values[name], list):
            values[name] = tuple(values[name])
    return cls(**values)


def _identity(payload: dict[str, Any]) -> RepositoryIdentity:
    return _tuple_fields(
        RepositoryIdentity,
        payload,
        {"runtime_surfaces", "source_paths", "source_hierarchy", "limitations"},
    )


def _repository_map(payload: dict[str, Any]) -> RepositoryMap:
    areas = tuple(
        _tuple_fields(RepositoryArea, item, {"manifests"})
        for item in payload.get("top_level_areas", [])
    )
    packages = tuple(
        _tuple_fields(
            PackageRuntimeNode,
            item,
            {
                "manifests", "source_roots", "scripts", "bins", "exports",
                "declared_entries", "dependencies", "workspace_members",
                "score_reasons", "rejection_reasons",
            },
        )
        for item in payload.get("packages", [])
    )
    edges = tuple(
        _tuple_fields(PackageRuntimeEdge, item, set())
        for item in payload.get("package_edges", [])
    )
    return RepositoryMap(
        repository=payload["repository"],
        repository_kind=payload["repository_kind"],
        language_distribution=payload.get("language_distribution", {}),
        top_level_areas=areas,
        packages=packages,
        package_edges=edges,
        manifests=tuple(payload.get("manifests", [])),
        orientation_candidates=tuple(payload.get("orientation_candidates", [])),
        structural_anchor_candidates=tuple(payload.get("structural_anchor_candidates", [])),
        primary_surface_ids=tuple(payload.get("primary_surface_ids", [])),
        rejected_surface_ids=tuple(payload.get("rejected_surface_ids", [])),
        diagnostics=payload.get("diagnostics", {}),
    )


def _anchor_model(identity: RepositoryIdentity, payload: dict[str, Any]) -> RepositoryAnchorModel:
    anchors = tuple(
        _tuple_fields(
            RepositoryAnchor,
            item,
            {"evidence", "implementation_targets"},
        )
        for item in payload.get("anchors", [])
    )
    return RepositoryAnchorModel(
        identity=identity,
        anchors=anchors,
        primary_anchor_ids=tuple(payload.get("primary_anchor_ids", [])),
        primary_anchor_paths=tuple(payload.get("primary_anchor_paths", [])),
        anchor_reachable_paths=tuple(payload.get("anchor_reachable_paths", [])),
        diagnostics=tuple(payload.get("diagnostics", [])),
    )


async def _phase8a_baseline(repository: str, tree_result: dict[str, Any]) -> dict[str, Any]:
    owner, repo = repository.split("/", 1)
    pin = ALL_PINS[repository]
    filtered = filter_tree(tree_result["tree"])
    sizes = {
        item["path"]: int(item.get("size") or 0)
        for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    result = await read_important_files(
        owner,
        repo,
        pin,
        filtered["important_files"],
        candidate_files=sizes,
        folders=filtered["folders"],
    )
    return {
        "identity": result["repository_identity"],
        "repository_map": result["repository_map"],
        "anchor_model": result["anchor_model"],
        "items": result["files"],
        "selected_paths": result["selected_paths"],
        "adaptive_acquisition": result["adaptive_acquisition"],
    }


def _regression_baseline(repository: str) -> dict[str, Any]:
    path = PHASE8A_DIR / f"{_slug(repository)}.json"
    artifact = json.loads(path.read_text(encoding="utf-8"))
    identity = artifact["identity"]
    full_primary = {
        item["node_id"]: item for item in artifact["primary_product_surfaces"]
    }
    sparse_packages = []
    for item in artifact["package_runtime_candidates"]:
        if item["id"] in full_primary:
            sparse_packages.append(full_primary[item["id"]])
            continue
        sparse_packages.append({
            "node_id": item["id"],
            "root": item["root"],
            "name": item["name"],
            "kind": item["kind"],
            "manifests": [],
            "source_roots": [],
            "languages": {},
            "source_file_count": 1,
            "scripts": [],
            "bins": [],
            "exports": [],
            "declared_entries": item.get("entries", []),
            "dependencies": [],
            "workspace_members": [],
            "description": "",
            "deployable": item["kind"] in {"frontend", "backend/API", "deployable application", "worker", "CLI"},
            "public": item["kind"] in {"CLI", "public library", "SDK", "framework"},
            "auxiliary": item["auxiliary"],
            "primary": item["primary"],
            "score": item["score"],
            "score_reasons": item.get("reasons", []),
            "rejection_reasons": [],
        })
    repository_map = {
        "repository": repository,
        "repository_kind": artifact["repository_kind"],
        "language_distribution": artifact["language_distribution"],
        "top_level_areas": [],
        "packages": sparse_packages,
        "package_edges": artifact["package_runtime_edges"],
        "manifests": [],
        "orientation_candidates": artifact["orientation_files"],
        "structural_anchor_candidates": list(artifact.get("structural_anchor_previews", {})),
        "primary_surface_ids": [item["node_id"] for item in artifact["primary_product_surfaces"]],
        "rejected_surface_ids": [item["id"] for item in artifact["package_runtime_candidates"] if not item["primary"]],
        "diagnostics": {"source": "phase8a frozen evaluation artifact"},
    }
    anchor_model = {
        "anchors": artifact["structural_anchors"],
        "primary_anchor_ids": [item["anchor_id"] for item in artifact["structural_anchors"] if item["primary"]],
        "primary_anchor_paths": artifact["primary_anchor_paths"],
        "anchor_reachable_paths": [
            target
            for item in artifact["structural_anchors"] if item["primary"]
            for target in item.get("implementation_targets", [])
        ],
        "diagnostics": artifact.get("anchor_diagnostics", []),
    }
    items = []
    if identity.get("canonical_document_path") and artifact.get("identity_source_preview"):
        items.append({
            "path": identity["canonical_document_path"],
            "content": artifact["identity_source_preview"],
        })
    items.extend(
        {"path": path, "content": content}
        for path, content in artifact.get("structural_anchor_previews", {}).items()
    )
    return {
        "identity": identity,
        "repository_map": repository_map,
        "anchor_model": anchor_model,
        "items": items,
        "selected_paths": artifact["selected_paths"],
        "adaptive_acquisition": {"source": "frozen_phase8a_artifact"},
    }


class MeasuredWorker:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any]) -> dict[str, Any] | None:
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            self.calls.append({"status": "skipped_no_key", "input_tokens": 0, "output_tokens": 0, "latency_ms": 0})
            return None
        system = worker_system_prompt()
        user = worker_user_prompt(request)
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                response = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": MODEL,
                        "temperature": 0,
                        "max_tokens": MAX_OUTPUT_TOKENS,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
                response.raise_for_status()
            body = response.json()
            usage = body.get("usage", {})
            record = {
                "status": "ok",
                "input_tokens": int(usage.get("prompt_tokens") or 0),
                "output_tokens": int(usage.get("completion_tokens") or 0),
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            self.calls.append(record)
            return json.loads(body["choices"][0]["message"]["content"])
        except Exception as error:
            self.calls.append({
                "status": f"failed:{type(error).__name__}",
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            })
            return None


async def evaluate(repository: str, *, gate_only: bool = False) -> dict[str, Any]:
    owner, repo = repository.split("/", 1)
    pin = ALL_PINS[repository]
    started = time.perf_counter()
    tree_started = time.perf_counter()
    tree_result = await fetch_file_tree(owner, repo, pin)
    tree_ms = round((time.perf_counter() - tree_started) * 1000, 2)
    known = {
        item["path"] for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    sizes = {
        item["path"]: int(item.get("size") or 0)
        for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    baseline = (
        await _phase8a_baseline(repository, tree_result)
        if repository in HOLDOUT_PINS
        else _regression_baseline(repository)
    )
    identity = _identity(baseline["identity"])
    mapped = _repository_map(baseline["repository_map"])
    anchors = _anchor_model(identity, baseline["anchor_model"])
    measured_worker = MeasuredWorker()

    async def loader(paths: tuple[str, ...]) -> list[dict[str, Any]]:
        async with shared_file_content_client():
            fetched = await asyncio.gather(
                *(fetch_file_content(owner, repo, pin, path) for path in paths),
                return_exceptions=True,
            )
        return [
            {"path": path, "content": result["content"]}
            for path, result in zip(paths, fetched)
            if isinstance(result, dict) and result.get("content") is not None
        ]

    if gate_only:
        async def no_worker(_request):
            return None
        worker = no_worker
    else:
        worker = measured_worker
    exploration_started = time.perf_counter()
    recommendation = await run_shadow_surface_exploration(
        repository,
        mapped,
        identity,
        anchors,
        baseline["items"],
        known,
        worker,
        path_sizes=sizes,
        path_loader=None if gate_only else loader,
    )
    exploration_ms = round((time.perf_counter() - exploration_started) * 1000, 2)
    baseline_anchor_roots = {
        node.node_id
        for node in mapped.primary_surfaces
        if any(anchor.primary and (node.root == "." or anchor.path.startswith(f"{node.root}/")) for anchor in anchors.anchors)
    }
    assisted_anchor_roots = baseline_anchor_roots | {
        proposal.surface_id
        for proposal in recommendation.proposals
        if proposal.role_verified
        and (
            proposal.verified_anchors
            or any(
                evidence.get("evidence_type") in {"source_anchor", "runtime_entry"}
                for evidence in proposal.verified_evidence
            )
        )
    }
    verified_claims = sum(
        len(item.verified_evidence) + len(item.verified_anchors)
        for item in recommendation.proposals
    )
    rejected_claims = sum(len(item.rejected_claims) for item in recommendation.proposals)
    input_tokens = sum(item["input_tokens"] for item in measured_worker.calls)
    output_tokens = sum(item["output_tokens"] for item in measured_worker.calls)
    estimated_cost = (
        input_tokens * INPUT_PRICE_PER_MILLION / 1_000_000
        + output_tokens * OUTPUT_PRICE_PER_MILLION / 1_000_000
    )
    baseline_surface_set = set(recommendation.baseline_surface_ids)
    assisted_surface_set = set(recommendation.assisted_surface_ids)
    return {
        "repository": repository,
        "commit": pin,
        "holdout": repository in HOLDOUT_PINS,
        "identity": identity.to_dict(),
        "repository_kind": mapped.repository_kind,
        "ambiguity": recommendation.ambiguity.to_dict(),
        "baseline_surface_ids": list(recommendation.baseline_surface_ids),
        "assisted_surface_ids": list(recommendation.assisted_surface_ids),
        "candidate_surfaces": [
            {
                "id": node.node_id,
                "root": node.root,
                "kind": node.kind,
                "score": node.score,
                "primary": node.node_id in recommendation.baseline_surface_ids,
                "entries": list(node.declared_entries),
            }
            for node in mapped.packages[:20]
        ],
        "surface_changed": baseline_surface_set != assisted_surface_set,
        "baseline_anchor_surface_coverage": round(len(baseline_anchor_roots) / max(1, len(baseline_surface_set)), 4),
        "assisted_anchor_surface_coverage": round(len(assisted_anchor_roots.intersection(assisted_surface_set)) / max(1, len(assisted_surface_set)), 4),
        "recommendation": recommendation.to_dict(),
        "verification": {
            "verified_claims": verified_claims,
            "rejected_claims": rejected_claims,
            "scored_unverified_claims": 0,
            "invalid_verified_paths": [
                evidence["path"]
                for proposal in recommendation.proposals
                for evidence in proposal.verified_evidence
                if evidence["path"] not in known
            ] + [
                anchor["path"]
                for proposal in recommendation.proposals
                for anchor in proposal.verified_anchors
                if anchor["path"] not in known
            ],
        },
        "cost": {
            "workers": recommendation.worker_count,
            "model_calls": len(measured_worker.calls),
            "successful_model_calls": sum(item["status"] == "ok" for item in measured_worker.calls),
            "worker_tool_calls": recommendation.worker_tool_calls,
            "verification_read_calls": recommendation.verification_read_calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_usd": round(estimated_cost, 6),
            "model_call_records": measured_worker.calls,
        },
        "latency_ms": {
            "tree": tree_ms,
            "shadow_exploration": exploration_ms,
            "total": round((time.perf_counter() - started) * 1000, 2),
        },
        "production_output_changed": recommendation.production_changed,
    }


def _summary(results: list[dict[str, Any]], group: str) -> dict[str, Any]:
    triggered = [item for item in results if item["ambiguity"]["triggered"]]
    clear = [item for item in results if not item["ambiguity"]["triggered"]]
    calls = [record for item in results for record in item["cost"]["model_call_records"]]
    successful_latencies = [item["latency_ms"] for item in calls if item["status"] == "ok"]
    baseline_anchor = statistics.mean(item["baseline_anchor_surface_coverage"] for item in results)
    assisted_anchor = statistics.mean(item["assisted_anchor_surface_coverage"] for item in results)
    return {
        "group": group,
        "repositories": len(results),
        "holdout_repositories": sum(item["holdout"] for item in results),
        "triggered_repositories": len(triggered),
        "trigger_rate": round(len(triggered) / max(1, len(results)), 4),
        "clear_repositories": len(clear),
        "clear_repository_surface_regressions": sum(item["surface_changed"] for item in clear),
        "surface_recommendations_changed": sum(item["surface_changed"] for item in results),
        "baseline_anchor_surface_coverage": round(baseline_anchor, 4),
        "assisted_anchor_surface_coverage": round(assisted_anchor, 4),
        "anchor_coverage_delta": round(assisted_anchor - baseline_anchor, 4),
        "verified_claims": sum(item["verification"]["verified_claims"] for item in results),
        "rejected_claims": sum(item["verification"]["rejected_claims"] for item in results),
        "scored_unverified_claims": sum(item["verification"]["scored_unverified_claims"] for item in results),
        "invalid_verified_paths": sum(len(item["verification"]["invalid_verified_paths"]) for item in results),
        "workers": sum(item["cost"]["workers"] for item in results),
        "maximum_workers_per_repository": max((item["cost"]["workers"] for item in results), default=0),
        "model_calls": len(calls),
        "successful_model_calls": sum(item["status"] == "ok" for item in calls),
        "worker_tool_calls": sum(item["cost"]["worker_tool_calls"] for item in results),
        "verification_read_calls": sum(item["cost"]["verification_read_calls"] for item in results),
        "input_tokens": sum(item["cost"]["input_tokens"] for item in results),
        "output_tokens": sum(item["cost"]["output_tokens"] for item in results),
        "estimated_usd": round(sum(item["cost"]["estimated_usd"] for item in results), 6),
        "model_latency_ms": {
            "mean": round(statistics.mean(successful_latencies), 2) if successful_latencies else 0,
            "median": round(statistics.median(successful_latencies), 2) if successful_latencies else 0,
            "max": round(max(successful_latencies), 2) if successful_latencies else 0,
        },
        "production_output_changes": sum(item["production_output_changed"] for item in results),
        "bounds": {"maximum_workers": MAX_EXPLORE_WORKERS, "maximum_output_tokens_per_worker": MAX_OUTPUT_TOKENS},
    }


def _refresh_saved_metrics(result: dict[str, Any]) -> dict[str, Any]:
    """Recompute derived coverage without repeating paid shadow calls."""
    baseline = set(result.get("baseline_surface_ids", []))
    assisted = set(result.get("assisted_surface_ids", []))
    baseline_count = round(
        float(result.get("baseline_anchor_surface_coverage", 0)) * len(baseline)
    )
    proposals = result.get("recommendation", {}).get("proposals", [])
    covered_additions = {
        proposal.get("surface_id")
        for proposal in proposals
        if proposal.get("surface_id") in assisted - baseline
        and proposal.get("role_verified")
        and (
            proposal.get("verified_anchors")
            or any(
                evidence.get("evidence_type") in {"source_anchor", "runtime_entry"}
                for evidence in proposal.get("verified_evidence", [])
            )
        )
    }
    removed = baseline - assisted
    # Current shadow admission only adds verified surfaces. Fail closed if a
    # future evaluator removes a baseline surface and its anchor ownership is
    # unavailable in the saved artifact.
    if not removed:
        result["assisted_anchor_surface_coverage"] = round(
            (baseline_count + len(covered_additions)) / max(1, len(assisted)), 4
        )
    return result


async def main(group: str, output: Path, resume: bool, gate_only: bool, repository: str | None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    repositories = (repository,) if repository else GROUPS[group]
    results: list[dict[str, Any]] = []
    for name in repositories:
        target = output / f"{_slug(name)}.json"
        if resume and target.exists():
            result = _refresh_saved_metrics(json.loads(target.read_text(encoding="utf-8")))
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        else:
            result = await evaluate(name, gate_only=gate_only)
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        results.append(result)
        print(name, result["ambiguity"]["triggered"], result["cost"]["workers"], flush=True)
    summary = _summary(results, group)
    (output / f"summary-{group}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="holdout")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--gate-only", action="store_true")
    parser.add_argument("--repository", choices=ALL_PINS)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(BACKEND_ROOT / ".env")
    asyncio.run(main(args.group, args.output, args.resume, args.gate_only, args.repository))
