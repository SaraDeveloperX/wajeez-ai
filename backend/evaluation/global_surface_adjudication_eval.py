"""Phase 8D shadow-only global repository-surface adjudication evaluation.

Fresh holdout pins were frozen on 2026-08-31 before Wajeez output was read.
Repository names and manual judgments belong to evaluation only; production
analysis does not import this module.
"""

from __future__ import annotations

import argparse
import asyncio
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
from app.analyzers.global_surface_adjudication import (
    MAX_ADJUDICATOR_CALLS,
    MAX_ADJUDICATOR_TOOL_CALLS,
    MAX_CANDIDATE_SURFACES,
    adjudicator_response_schema,
    adjudicator_system_prompt,
    adjudicator_user_prompt,
    run_shadow_global_adjudication,
)
from app.analyzers.repository_anchors import RepositoryAnchorModel, RepositoryIdentity
from app.analyzers.repository_map_models import RepositoryMap
from app.services.github_service import fetch_file_tree
from evaluation.hierarchical_repository_map_eval import PINS as PHASE8A_PINS
from evaluation.shadow_agentic_surface_eval import (
    HOLDOUT_PINS as PHASE8A1_PINS,
    _anchor_model,
    _identity,
    _regression_baseline,
    _repository_map,
)


RECENT_FRESH_PINS = {
    "getsentry/sentry": "63618ec25f914f76bfcd14ca87241e42feb1de30",
    "zulip/zulip": "49ed929428a8bada600dfb2fc51432135e045396",
    "langchain-ai/langchain": "e92c8a08bf382121cc1e95f7e75ddc8cb9c01ab0",
    "payloadcms/payload": "72ee1751b153bd1cf9e44a7fad85563fa3f57b4e",
    "Kludex/uvicorn": "eed8e7212a60681a9c3c865305cdd227a2b16f90",
    "pypa/pip": "a3dfd76dd76bca2ed07eed75ddeb6050cf215438",
    "junegunn/fzf": "f7ae439ff5b2f8298716d39783a546db793b0625",
    "sharkdp/bat": "b671e53c2cd0177beb357cf6cb997ee4215c7155",
}
FRESH_HOLDOUT_PINS = {
    "open-webui/open-webui": "d3e8bf3405e848cfba377814d0aa7ba7290e414d",
    "reflex-dev/reflex": "dd96aea556948ea95217ef1d8b5431546dc58363",
    "microsoft/playwright": "de214f440b7e34937fe4886f046b78b757136087",
    "apache/superset": "f3985d88a1b0faaa71a32b03b2f39fce30ac1af3",
    "astral-sh/uv": "7896d580c245493c88ea5be56724e6e42ee7d197",
    "huggingface/transformers": "42ca97014c85d71a88ad60d55f08cb9fb4d26e2c",
}
REGRESSION_PINS = {**PHASE8A_PINS, **PHASE8A1_PINS, **RECENT_FRESH_PINS}
ALL_PINS = {**REGRESSION_PINS, **FRESH_HOLDOUT_PINS}
GROUPS = {
    "regression": tuple(REGRESSION_PINS),
    "fresh": tuple(FRESH_HOLDOUT_PINS),
    "all": tuple(ALL_PINS),
}

PHASE8A_DIR = WORKSPACE / ".artifacts" / "phase8a-hierarchical-map-2026-08-28"
PHASE8A1_DIR = WORKSPACE / ".artifacts" / "phase8a1-shadow-agentic-2026-08-30"
RECENT_FRESH_DIR = WORKSPACE / ".artifacts" / "fresh-blind-generalization-2026-08-31"
OUTPUT = WORKSPACE / ".artifacts" / "phase8d-global-surface-adjudication-2026-08-31"
MODEL = "gpt-4o-mini"
MAX_OUTPUT_TOKENS = 1600
INPUT_PRICE_PER_MILLION = 0.15
OUTPUT_PRICE_PER_MILLION = 0.60


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _model_known_paths(
    mapped: RepositoryMap,
    anchors: RepositoryAnchorModel,
    extra: list[str] | tuple[str, ...] = (),
) -> set[str]:
    known = set(extra)
    known.update(mapped.manifests)
    known.update(mapped.orientation_candidates)
    known.update(mapped.structural_anchor_candidates)
    for node in mapped.packages:
        known.update(node.manifests)
        known.update(node.declared_entries)
    for edge in mapped.package_edges:
        known.add(edge.manifest)
    for anchor in anchors.anchors:
        known.add(anchor.path)
        known.update(anchor.implementation_targets)
    return {path for path in known if path}


def _frozen_phase8a_baseline(repository: str) -> dict[str, Any]:
    baseline = _regression_baseline(repository)
    identity = _identity(baseline["identity"])
    mapped = _repository_map(baseline["repository_map"])
    anchors = _anchor_model(identity, baseline["anchor_model"])
    known = _model_known_paths(mapped, anchors, tuple(baseline.get("selected_paths", [])))
    return {"identity": identity, "repository_map": mapped, "anchors": anchors, "known": known}


def _recent_full_baseline(repository: str) -> dict[str, Any]:
    payload = json.loads((RECENT_FRESH_DIR / f"{_slug(repository)}.json").read_text(encoding="utf-8"))
    identity = _identity(payload["repository_identity"])
    mapped = _repository_map(payload["repository_map"])
    anchors = _anchor_model(identity, payload["anchor_model"])
    known = _model_known_paths(mapped, anchors, tuple(payload.get("selected_paths", [])))
    return {"identity": identity, "repository_map": mapped, "anchors": anchors, "known": known}


def _frozen_phase8a1_baseline(repository: str) -> dict[str, Any]:
    payload = json.loads((PHASE8A1_DIR / f"{_slug(repository)}.json").read_text(encoding="utf-8"))
    identity = _identity(payload["identity"])
    proposals = payload.get("recommendation", {}).get("proposals", [])
    proposal_by_id = {item.get("surface_id"): item for item in proposals}
    surface_ids = list(dict.fromkeys([
        *payload.get("baseline_surface_ids", []),
        *proposal_by_id,
    ]))
    packages = []
    known = set(identity.source_paths)
    for surface_id in surface_ids:
        root = str(surface_id).removeprefix("package:") or "."
        proposal = proposal_by_id.get(surface_id, {})
        evidence = proposal.get("verified_evidence", [])
        manifests = [
            item["path"] for item in evidence
            if item.get("evidence_type") == "manifest" and item.get("path")
        ]
        entries = [
            item["path"] for item in evidence
            if item.get("evidence_type") in {"runtime_entry", "source_anchor"} and item.get("path")
        ]
        if root == "." and not manifests:
            manifests = [
                path for path in identity.source_paths
                if path.endswith(("package.json", "pyproject.toml", "Cargo.toml", "go.mod"))
            ]
        known.update(manifests)
        known.update(entries)
        role = proposal.get("proposed_role") or (
            "CLI" if identity.project_kind == "CLI"
            else "framework" if identity.project_kind == "framework"
            else "deployable application"
        )
        packages.append({
            "node_id": surface_id,
            "root": root,
            "name": root.rsplit("/", 1)[-1] if root != "." else identity.project_name,
            "kind": role,
            "manifests": manifests,
            "source_roots": [],
            "languages": {},
            "source_file_count": 1,
            "scripts": [],
            "bins": [],
            "exports": [],
            "declared_entries": entries,
            "dependencies": [],
            "workspace_members": [],
            "description": "",
            "deployable": role in {"deployable application", "backend/API", "frontend", "worker", "CLI"},
            "public": role in {"CLI", "public library", "framework", "SDK"},
            "auxiliary": "devel" in root or "docs" in root or "test" in root,
            "primary": surface_id in payload.get("baseline_surface_ids", []),
            "score": int(proposal.get("advisory_score") or 100),
            "score_reasons": [],
            "rejection_reasons": [],
        })
    mapped = _repository_map({
        "repository": repository,
        "repository_kind": payload["repository_kind"],
        "language_distribution": {},
        "top_level_areas": [],
        "packages": packages,
        "package_edges": [],
        "manifests": sorted({path for item in packages for path in item["manifests"]}),
        "orientation_candidates": list(identity.source_paths),
        "structural_anchor_candidates": sorted({path for item in packages for path in item["declared_entries"]}),
        "primary_surface_ids": payload.get("baseline_surface_ids", []),
        "rejected_surface_ids": [item for item in surface_ids if item not in payload.get("baseline_surface_ids", [])],
        "diagnostics": {"source": "frozen_phase8a1_shadow_artifact"},
    })
    anchors = _anchor_model(identity, {
        "anchors": [],
        "primary_anchor_ids": [],
        "primary_anchor_paths": [],
        "anchor_reachable_paths": [],
        "diagnostics": ["anchor details unavailable in the frozen Phase 8A.1 projection"],
    })
    return {"identity": identity, "repository_map": mapped, "anchors": anchors, "known": known}


async def _live_baseline(repository: str) -> tuple[dict[str, Any], float]:
    cache = OUTPUT / "baselines" / f"{_slug(repository)}.json"
    if cache.exists():
        payload = json.loads(cache.read_text(encoding="utf-8"))
        identity = _identity(payload["identity"])
        mapped = _repository_map(payload["repository_map"])
        anchors = _anchor_model(identity, payload["anchor_model"])
        return {
            "identity": identity,
            "repository_map": mapped,
            "anchors": anchors,
            "known": set(payload["known_paths"]),
        }, 0.0
    owner, repo = repository.split("/", 1)
    pin = ALL_PINS[repository]
    started = time.perf_counter()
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
    anchor_model = read_result["_anchor_model_object"]
    baseline = {
        "identity": anchor_model.identity,
        "repository_map": _repository_map(read_result["repository_map"]),
        "anchors": anchor_model,
        "known": set(sizes),
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "identity": baseline["identity"].to_dict(),
        "repository_map": baseline["repository_map"].to_dict(),
        "anchor_model": baseline["anchors"].to_dict(),
        "known_paths": sorted(baseline["known"]),
    }), encoding="utf-8")
    return baseline, round((time.perf_counter() - started) * 1000, 2)


class MeasuredAdjudicator:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any]) -> dict[str, Any] | None:
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            self.calls.append({
                "status": "skipped_no_key", "input_tokens": 0,
                "output_tokens": 0, "latency_ms": 0,
            })
            return None
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": MODEL,
                        "temperature": 0,
                        "max_tokens": MAX_OUTPUT_TOKENS,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": adjudicator_response_schema(),
                        },
                        "messages": [
                            {"role": "system", "content": adjudicator_system_prompt()},
                            {"role": "user", "content": adjudicator_user_prompt(request)},
                        ],
                    },
                )
                response.raise_for_status()
            body = response.json()
            usage = body.get("usage", {})
            self.calls.append({
                "status": "ok",
                "input_tokens": int(usage.get("prompt_tokens") or 0),
                "output_tokens": int(usage.get("completion_tokens") or 0),
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            })
            return json.loads(body["choices"][0]["message"]["content"])
        except Exception as error:
            detail = ""
            if isinstance(error, httpx.HTTPStatusError):
                detail = error.response.text[:1000]
            self.calls.append({
                "status": f"failed:{type(error).__name__}",
                "detail": detail,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            })
            return None


async def evaluate(repository: str, *, gate_only: bool = False) -> dict[str, Any]:
    started = time.perf_counter()
    baseline_ms = 0.0
    if repository in PHASE8A_PINS:
        baseline = _frozen_phase8a_baseline(repository)
        baseline_source = "frozen_phase8a_artifact"
    elif repository in PHASE8A1_PINS:
        baseline = _frozen_phase8a1_baseline(repository)
        baseline_source = "frozen_phase8a1_artifact"
    elif repository in RECENT_FRESH_PINS:
        baseline = _recent_full_baseline(repository)
        baseline_source = "frozen_fresh_regression_artifact"
    else:
        baseline, baseline_ms = await _live_baseline(repository)
        baseline_source = "live_phase8a_pipeline"

    measured = MeasuredAdjudicator()

    async def no_adjudicator(_request):
        return None

    adjudication_started = time.perf_counter()
    recommendation = await run_shadow_global_adjudication(
        repository,
        baseline["repository_map"],
        baseline["identity"],
        baseline["anchors"],
        baseline["known"],
        no_adjudicator if gate_only else measured,
    )
    adjudication_ms = round((time.perf_counter() - adjudication_started) * 1000, 2)
    calls = measured.calls
    input_tokens = sum(item["input_tokens"] for item in calls)
    output_tokens = sum(item["output_tokens"] for item in calls)
    estimated_cost = (
        input_tokens * INPUT_PRICE_PER_MILLION / 1_000_000
        + output_tokens * OUTPUT_PRICE_PER_MILLION / 1_000_000
    )
    verified = recommendation.adjudication
    node_by_id = {node.node_id: node for node in baseline["repository_map"].packages}
    changed = set(recommendation.baseline_surface_ids) != set(recommendation.assisted_surface_ids)
    return {
        "repository": repository,
        "commit": ALL_PINS[repository],
        "fresh_holdout": repository in FRESH_HOLDOUT_PINS,
        "baseline_source": baseline_source,
        "identity": baseline["identity"].to_dict(),
        "repository_kind": baseline["repository_map"].repository_kind,
        "ambiguity": recommendation.ambiguity.to_dict(),
        "baseline_surface_ids": list(recommendation.baseline_surface_ids),
        "adjudicated_surface_ids": list(recommendation.assisted_surface_ids),
        "surface_changed": changed,
        "baseline_surfaces": [
            node_by_id[item].to_dict() for item in recommendation.baseline_surface_ids if item in node_by_id
        ],
        "adjudicated_surfaces": [
            node_by_id[item].to_dict() for item in recommendation.assisted_surface_ids if item in node_by_id
        ],
        "secondary_surface_ids": list(recommendation.secondary_surface_ids),
        "auxiliary_surface_ids": list(recommendation.auxiliary_surface_ids),
        "recommendation": recommendation.to_dict(),
        "verification": {
            "valid": bool(verified and verified.valid),
            "verified_evidence_claims": len(verified.verified_evidence) if verified else 0,
            "verified_ranking_reasons": len(verified.verified_ranking_reasons) if verified else 0,
            "verified_contradictions": len(verified.verified_contradictions) if verified else 0,
            "rejected_claims": len(verified.rejected_claims) if verified else 0,
            "scored_unverified_claims": 0,
            "invalid_verified_paths": [
                item["path"] for item in (verified.verified_evidence if verified else ())
                if item["path"] not in baseline["known"]
            ],
        },
        "cost": {
            "adjudicator_calls": len(calls),
            "successful_calls": sum(item["status"] == "ok" for item in calls),
            "tool_calls": recommendation.adjudicator_tool_calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_usd": round(estimated_cost, 6),
            "records": calls,
        },
        "latency_ms": {
            "baseline": baseline_ms,
            "adjudication": adjudication_ms,
            "total": round((time.perf_counter() - started) * 1000, 2),
        },
        "production_output_changed": recommendation.production_changed,
    }


def _summary(results: list[dict[str, Any]], group: str) -> dict[str, Any]:
    triggered = [item for item in results if item["ambiguity"]["triggered"]]
    clear = [item for item in results if not item["ambiguity"]["triggered"]]
    records = [record for item in results for record in item["cost"]["records"]]
    successful_latency = [record["latency_ms"] for record in records if record["status"] == "ok"]
    return {
        "group": group,
        "repositories": len(results),
        "fresh_holdout_repositories": sum(item["fresh_holdout"] for item in results),
        "triggered_repositories": len(triggered),
        "trigger_rate": round(len(triggered) / max(1, len(results)), 4),
        "clear_repositories": len(clear),
        "clear_repository_regressions": sum(item["surface_changed"] for item in clear),
        "changed_recommendations": sum(item["surface_changed"] for item in results),
        "valid_adjudications": sum(item["verification"]["valid"] for item in results),
        "verified_evidence_claims": sum(item["verification"]["verified_evidence_claims"] for item in results),
        "verified_ranking_reasons": sum(item["verification"]["verified_ranking_reasons"] for item in results),
        "rejected_claims": sum(item["verification"]["rejected_claims"] for item in results),
        "scored_unverified_claims": sum(item["verification"]["scored_unverified_claims"] for item in results),
        "invalid_verified_paths": sum(len(item["verification"]["invalid_verified_paths"]) for item in results),
        "model_calls": len(records),
        "successful_model_calls": sum(item["status"] == "ok" for item in records),
        "tool_calls": sum(item["cost"]["tool_calls"] for item in results),
        "input_tokens": sum(item["cost"]["input_tokens"] for item in results),
        "output_tokens": sum(item["cost"]["output_tokens"] for item in results),
        "estimated_usd": round(sum(item["cost"]["estimated_usd"] for item in results), 6),
        "model_latency_ms": {
            "mean": round(statistics.mean(successful_latency), 2) if successful_latency else 0,
            "median": round(statistics.median(successful_latency), 2) if successful_latency else 0,
            "max": round(max(successful_latency), 2) if successful_latency else 0,
        },
        "production_output_changes": sum(item["production_output_changed"] for item in results),
        "bounds": {
            "calls_per_ambiguous_repository": MAX_ADJUDICATOR_CALLS,
            "tool_calls": MAX_ADJUDICATOR_TOOL_CALLS,
            "candidate_surfaces": MAX_CANDIDATE_SURFACES,
            "maximum_output_tokens": MAX_OUTPUT_TOKENS,
        },
    }


async def main(
    group: str,
    output: Path,
    resume: bool,
    gate_only: bool,
    repository: str | None,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    repositories = (repository,) if repository else GROUPS[group]
    results: list[dict[str, Any]] = []
    for name in repositories:
        target = output / f"{_slug(name)}.json"
        if resume and target.exists():
            result = json.loads(target.read_text(encoding="utf-8"))
        else:
            result = await evaluate(name, gate_only=gate_only)
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        results.append(result)
        print(name, result["ambiguity"]["triggered"], result["surface_changed"], flush=True)
    summary = _summary(results, group)
    (output / f"summary-{group}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="fresh")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--gate-only", action="store_true")
    parser.add_argument("--repository", choices=ALL_PINS)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(BACKEND_ROOT / ".env")
    asyncio.run(main(args.group, args.output, args.resume, args.gate_only, args.repository))
