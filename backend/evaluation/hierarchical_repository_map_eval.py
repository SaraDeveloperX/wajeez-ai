"""Phase 8A live evaluation for repository-map-first evidence acquisition.

Repository pins are evaluation inputs only.  No expected path, repository name,
or score is consumed by production selection code.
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

from dotenv import load_dotenv


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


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
from app.services.github_service import fetch_file_tree


PINS = {
    # Original Phase 1-6 repositories.
    "nextjs/saas-starter": "6e33e58b1e553a41fe22e6b941a7229a002de361",
    "fastapi/full-stack-fastapi-template": "546f18469c30fb1748da21f044189f2f83639ea6",
    "vitejs/vite": "e6b6b167afa0a80548829d1f24a0712f9194389a",
    "psf/requests": "414f0513c33883adf6f2b46901d4f0b38a455851",
    "pallets/click": "00e592cea702e0b2caa0dee42489fdb1c22cd845",
    # Phase 7 regression corpus.
    "formbricks/formbricks": "b66c1dd978af618a0e402bd3343b456bed68594c",
    "pretix/pretix": "58f331ba1fecadb80584270460cb1308bb052c52",
    "dbt-labs/dbt-core": "4d2184ff357dbf54c8555e58c024ebe6ff956854",
    "encode/httpx": "b5addb64f0161ff6bfe94c124ef76f6a1fba5254",
    "medusajs/medusa": "2c49f5f074965b1bab373eddbc4ea61821401223",
    "charmbracelet/gum": "4d089f95507708a71f64dacfe7ca513219dd5267",
    "getsentry/relay": "6fbf0923add8368ec8762fe630c5731075eaf9e2",
    # First frozen blind corpus.
    "calcom/cal.diy": "176037d0afbe572f870a3c702985e7cd83fe6c0c",
    "saleor/saleor": "16e7ea956a4cf181a5a2a5a8e73a5755c5c9a0b9",
    "Kludex/starlette": "04d7869c1ec3016fa11f58382a9ac7bc14b46662",
    "python-poetry/poetry": "5370f1397073fb885f2ad80816d03fc07c81c978",
    "PrefectHQ/prefect": "8396d0cf707213afcd9de41893353b08067edb2c",
    "directus/directus": "5869c06f6997af0d2f13b39b3d19297dd2ed2f65",
    "BurntSushi/ripgrep": "3fce3b5bb0236da2df6d99672afb8a719642eca7",
    "go-gitea/gitea": "9eb4a9afadbd1da5598f2c8350a2b67d82bbf61a",
    # Most recent frozen blind corpus.
    "twentyhq/twenty": "80631cc392c4d3ba4a17a64ee1d96ff457bf1dc7",
    "PostHog/posthog": "384e9cee47970a00025c15d07f53b84f15cfe874",
    "django/django": "3b767c5f6ab6a4421ea3892ac6afacd8aa1345d6",
    "pytest-dev/pytest": "fdba12e1708313f56e9cf713d260c029764ca2b7",
    "encode/django-rest-framework": "751a19fe1b237beca9af7d587fce55d3e09d3741",
    "home-assistant/core": "1057ceba5b9aa1d2c6fe4a3e57d8c4fed1f1b072",
    "astral-sh/ruff": "17761270a5f92dd37c2902bea566cae07ab4a392",
    "go-task/task": "b250872d9aebcd4857679553339d167478b63514",
}
GROUPS = {
    "original": list(PINS)[:5],
    "phase7": list(PINS)[5:12],
    "blind1": list(PINS)[12:20],
    "blind2": list(PINS)[20:28],
    "all": list(PINS),
}
DEFAULT_OUTPUT = WORKSPACE / ".artifacts" / "phase8a-hierarchical-map-2026-08-28"


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


async def evaluate(repository: str) -> dict:
    owner, repo = repository.split("/", 1)
    pin = PINS[repository]
    started = time.perf_counter()
    tree_started = time.perf_counter()
    tree_result = await fetch_file_tree(owner, repo, pin)
    tree_ms = round((time.perf_counter() - tree_started) * 1000, 2)
    filtered = filter_tree(tree_result["tree"])
    sizes = {
        item["path"]: int(item.get("size") or 0)
        for item in tree_result["tree"]
        if item.get("type") == "blob" and item.get("path")
    }
    read_started = time.perf_counter()
    read_result = await read_important_files(
        owner,
        repo,
        pin,
        filtered["important_files"],
        candidate_files=sizes,
        folders=filtered["folders"],
    )
    read_ms = round((time.perf_counter() - read_started) * 1000, 2)
    deterministic_started = time.perf_counter()
    raw = read_result["files"]
    details = read_result["selection_details"]
    known = set(sizes)
    ir = build_evidence_ir(raw, selection_details=details, known_paths=known)
    context = build_flow_ranking_context(
        raw,
        details,
        repository=repository,
        anchor_model=read_result["_anchor_model_object"],
    )
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(architecture, ir)
    deterministic_ms = round((time.perf_counter() - deterministic_started) * 1000, 2)
    evidence_ids = {relationship.evidence_id for relationship in ir.relationships}
    semantic_state_by_evidence = {
        relationship.evidence_id: relationship.semantic_state
        for relationship in ir.relationships
    }
    invalid_graph_evidence = [
        edge.edge_id
        for edge in graph.edges
        if not edge.evidence_ids or not set(edge.evidence_ids).issubset(evidence_ids)
    ]
    invalid_flow_evidence = [
        transition.transition_id
        for flow in architecture.principal_flows
        for transition in flow.transitions
        if not transition.evidence_ids
        or not set(transition.evidence_ids).issubset(evidence_ids)
    ]
    unverified_graph_semantics = [
        edge.edge_id
        for edge in graph.edges
        if any(
            semantic_state_by_evidence.get(evidence_id) != "semantically_verified"
            for evidence_id in edge.evidence_ids
        )
    ]
    unverified_flow_semantics = [
        transition.transition_id
        for flow in architecture.principal_flows
        for transition in flow.transitions
        if any(
            semantic_state_by_evidence.get(evidence_id) != "semantically_verified"
            for evidence_id in transition.evidence_ids
        )
    ]
    selected = read_result["selected_paths"]
    invalid_paths = sorted(set(selected) - known)
    acquisition = read_result["adaptive_acquisition"]
    if sizes and not acquisition.get("total_read_files"):
        raise RuntimeError("transient evaluation fetch failure: repository tree loaded but no files were read")
    repository_map = read_result["repository_map"]
    language_distribution = repository_map["language_distribution"]
    unsupported_primary = (
        max(language_distribution, key=language_distribution.get)
        if language_distribution
        and max(language_distribution, key=language_distribution.get) in {"Go", "Rust"}
        else ""
    )
    semantic_leakage = bool(
        unsupported_primary
        and (architecture.principal_flows or graph.edges)
    )
    return {
        "repository": repository,
        "commit": pin,
        "identity": read_result["repository_identity"],
        "identity_source_preview": next(
            (
                str(item.get("content") or "")[:20_000]
                for item in raw
                if item["path"] == read_result["repository_identity"].get("canonical_document_path")
            ),
            "",
        ),
        "repository_kind": repository_map["repository_kind"],
        "language_distribution": language_distribution,
        "tree_files": len(sizes),
        "package_runtime_candidates": [
            {
                "id": node["node_id"],
                "root": node["root"],
                "name": node["name"],
                "kind": node["kind"],
                "score": node["score"],
                "primary": node["primary"],
                "auxiliary": node["auxiliary"],
                "entries": node["declared_entries"],
                "reasons": node["score_reasons"],
            }
            for node in repository_map["packages"][:20]
        ],
        "package_runtime_edges": repository_map["package_edges"],
        "primary_product_surfaces": [
            node
            for node in repository_map["packages"]
            if node["node_id"] in repository_map["primary_surface_ids"]
        ],
        "primary_surface_ids": repository_map.get("primary_surface_ids", []),
        "secondary_surface_ids": repository_map.get("secondary_surface_ids", []),
        "auxiliary_surface_ids": repository_map.get("auxiliary_surface_ids", []),
        "surface_uncertainties": repository_map.get("surface_uncertainties", []),
        "primary_surface_allocation": acquisition.get("primary_surface_allocation", []),
        "anchor_completion": acquisition.get("anchor_completion", {}),
        "rejected_surfaces": acquisition["rejected_high_scoring_surfaces"],
        "structural_anchors": read_result["anchor_model"]["anchors"],
        "primary_anchor_paths": read_result["anchor_model"]["primary_anchor_paths"],
        "structural_anchor_previews": {
            item["path"]: str(item.get("content") or "")[:20_000]
            for item in raw
            if item["path"] in set(repository_map["structural_anchor_candidates"])
        },
        "orientation_files": acquisition["orientation_files_read"],
        "initial_deep_files": acquisition["initial_deep_files"],
        "adaptive_expansion_files": acquisition["adaptive_expansion_files"],
        "selected_paths": selected,
        "selection_details": details,
        "unresolved_primary_surfaces": acquisition["unresolved_primary_surfaces"],
        "cost": {
            "orientation_files": acquisition["orientation_file_count"],
            "orientation_bytes": acquisition["orientation_bytes"],
            "deep_files": acquisition["deep_file_count"],
            "deep_bytes": acquisition["deep_source_bytes"],
            "total_files": acquisition["total_read_files"],
            "total_bytes": acquisition["total_selected_bytes"],
            "primary_runtime_deep_percentage": acquisition["primary_runtime_deep_percentage"],
            "auxiliary_file_rate": acquisition["auxiliary_file_rate"],
        },
        "safety": {
            "invalid_paths": invalid_paths,
            "invalid_graph_evidence": invalid_graph_evidence,
            "invalid_flow_evidence": invalid_flow_evidence,
            "evidence_ir_validation_errors": list(ir.validation_errors),
            "unverified_graph_semantics": unverified_graph_semantics,
            "unverified_flow_semantics": unverified_flow_semantics,
            "unsupported_language_semantic_leakage": semantic_leakage,
            "graph_edges": len(graph.edges),
            "flow_transitions": sum(len(flow.transitions) for flow in architecture.principal_flows),
        },
        "latency_ms": {
            "tree": tree_ms,
            "reading": read_ms,
            "deterministic": deterministic_ms,
            "total": round((time.perf_counter() - started) * 1000, 2),
            "llm_calls": 0,
        },
    }


async def main(group: str, output: Path, resume: bool, repository: str | None = None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    repositories = [repository] if repository else GROUPS[group]
    for repository in repositories:
        target = output / f"{_slug(repository)}.json"
        if resume and target.exists():
            result = json.loads(target.read_text(encoding="utf-8"))
        else:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    result = await evaluate(repository)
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
            result["identity"]["project_name"],
            [surface["root"] for surface in result["primary_product_surfaces"]],
            result["primary_anchor_paths"],
            result["cost"],
            flush=True,
        )
    totals = [result["latency_ms"]["total"] for result in results]
    percentile_index = max(0, min(len(totals) - 1, int((len(totals) - 1) * 0.95)))
    sorted_totals = sorted(totals)
    summary = {
        "group": group,
        "repositories": len(results),
        "invalid_paths": sum(len(result["safety"]["invalid_paths"]) for result in results),
        "invalid_graph_evidence": sum(len(result["safety"]["invalid_graph_evidence"]) for result in results),
        "invalid_flow_evidence": sum(len(result["safety"]["invalid_flow_evidence"]) for result in results),
        "evidence_ir_validation_errors": sum(
            len(result["safety"].get("evidence_ir_validation_errors", [])) for result in results
        ),
        "unverified_graph_semantics": sum(
            len(result["safety"].get("unverified_graph_semantics", [])) for result in results
        ),
        "unverified_flow_semantics": sum(
            len(result["safety"].get("unverified_flow_semantics", [])) for result in results
        ),
        "unsupported_language_semantic_leakage": sum(bool(result["safety"]["unsupported_language_semantic_leakage"]) for result in results),
        "mean_auxiliary_file_rate": round(statistics.mean(result["cost"]["auxiliary_file_rate"] for result in results), 4),
        "mean_primary_runtime_deep_percentage": round(
            statistics.mean(result["cost"]["primary_runtime_deep_percentage"] for result in results), 2
        ),
        "mean_orientation_files": round(
            statistics.mean(result["cost"]["orientation_files"] for result in results), 2
        ),
        "mean_deep_files": round(
            statistics.mean(result["cost"]["deep_files"] for result in results), 2
        ),
        "mean_orientation_bytes": round(
            statistics.mean(result["cost"]["orientation_bytes"] for result in results), 2
        ),
        "mean_deep_bytes": round(
            statistics.mean(result["cost"]["deep_bytes"] for result in results), 2
        ),
        "mean_total_files": round(statistics.mean(result["cost"]["total_files"] for result in results), 2),
        "mean_total_bytes": round(statistics.mean(result["cost"]["total_bytes"] for result in results), 2),
        "max_total_files": max(result["cost"]["total_files"] for result in results),
        "max_total_bytes": max(result["cost"]["total_bytes"] for result in results),
        "latency_ms": {
            "mean": round(statistics.mean(totals), 2),
            "median": round(statistics.median(totals), 2),
            "p95": round(sorted_totals[percentile_index], 2),
            "max": round(max(totals), 2),
        },
    }
    (output / f"summary-{group}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="blind2")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--repository", choices=PINS)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(BACKEND_ROOT / ".env")
    asyncio.run(main(args.group, args.output, args.resume, args.repository))
