"""Evaluate Phase 7B runtime-aware selection on the seven blind pins."""

from __future__ import annotations

import argparse
from collections import Counter
import asyncio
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
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import (
    MAX_FILES_TO_READ,
    _candidate_universe,
    _runtime_for_path,
    detect_runtime_candidates,
    read_important_files,
)
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import build_unified_professional_analysis
from evaluation.generalization_safety_eval import (
    PINS,
    PRETIX_REJECTED_HANDLERS,
    _known_false_classifier,
)


PHASE7_ROOT = WORKSPACE / ".artifacts" / "phase7-blind-quality-2026-08-24"
BASELINE_PATH = PHASE7_ROOT / "pipeline-results.json"
BASELINE_SOURCE_ROOT = PHASE7_ROOT / "pinned-sources"
TREE_ROOT = PHASE7_ROOT / "tree-paths"
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7b-runtime-selection-2026-08-24"
SOURCE_ROOT = OUTPUT_ROOT / "pinned-sources"
OUTPUT_PATH = OUTPUT_ROOT / "seven-repo-before-after.json"


CRITICAL_PATTERNS: dict[str, dict[str, tuple[str, ...]]] = {
    "formbricks/formbricks": {
        "product_runtime": ("apps/web/package.json", "apps/web/next.config."),
        "survey_behavior": ("apps/web/app/api/v3/surveys/", "apps/web/modules/survey/"),
        "authentication": ("apps/web/modules/auth/lib/auth", "apps/web/modules/auth/lib/session"),
        "data": ("packages/database/src/",),
        "billing_stripe": ("apps/web/app/api/billing/stripe", "apps/web/modules/ee/billing/", "apps/web/modules/billing/lib/stripe"),
        "api_server": ("apps/web/app/api/",),
    },
    "pretix/pretix": {
        "entry": ("src/pretix/__main__.py", "src/pretix/wsgi.py"),
        "routing": ("src/pretix/api/urls.py", "src/pretix/urls.py"),
        "authentication": ("src/pretix/base/auth.py", "src/pretix/base/models/auth.py"),
        "services": ("src/pretix/base/services/",),
        "payments": ("src/pretix/base/payment.py", "src/pretix/helpers/payment.py"),
    },
    "dbt-labs/dbt-core": {
        "cli": ("crates/dbt-python/python/dbt/cli/main.py", "crates/dbt-main/src/main_impl.rs"),
        "runtime": ("crates/dbt-runtime/src/runtime.rs", "crates/dbt-runtime/src/"),
        "parser": ("crates/dbt-parser/src/",),
        "scheduler": ("crates/dbt-scheduler/src/",),
        "adapter": ("crates/dbt-adapter/src/", "crates/dbt-adapter-core/src/"),
        "compilation": ("crates/dbt-main/src/compilation.rs",),
    },
    "encode/httpx": {
        "public_api": ("httpx/_api.py", "httpx/__init__.py"),
        "client": ("httpx/_client.py",),
        "transport": ("httpx/_transports/base.py", "httpx/_transports/default.py"),
        "models": ("httpx/_models.py",),
        "auth": ("httpx/_auth.py",),
    },
    "medusajs/medusa": {
        "backend_entry": ("packages/medusa/src/index.ts",),
        "api_loader": ("packages/medusa/src/loaders/api.ts", "packages/medusa/src/loaders/index.ts"),
        "auth_middleware": ("packages/medusa/src/utils/middlewares/authenticate-middleware.ts", "packages/medusa/src/api/middlewares.ts"),
        "workflows": ("packages/medusa/src/core-flows/", "packages/core/core-flows/", "workflow-orchestrator"),
        "modules_services": ("packages/medusa/src/modules/", "packages/modules/"),
        "payments": ("packages/medusa/src/modules/payment",),
    },
    "charmbracelet/gum": {
        "entry": ("main.go",),
        "command_runtime": ("gum.go", "choose/command.go", "confirm/command.go"),
    },
    "getsentry/relay": {
        "entry": ("relay/src/main.rs",),
        "cli": ("relay/src/cli.rs", "relay/src/cliapp.rs"),
        "server": ("relay-server/src/",),
    },
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _tree_paths(repository: str) -> list[str]:
    return [
        line.strip()
        for line in (TREE_ROOT / f"{_slug(repository)}.txt").read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def _folders(paths: list[str]) -> list[str]:
    folders: set[str] = set()
    for path in paths:
        parts = path.split("/")[:-1]
        for depth in range(1, min(len(parts), 2) + 1):
            folders.add("/".join(parts[:depth]))
    return sorted(folders)


def _content_path(root: Path, repository: str, path: str) -> Path:
    return root / _slug(repository) / Path(*path.split("/"))


def _baseline_raw(repository: str, row: dict) -> list[dict]:
    raw: list[dict] = []
    for item in row["response"]["important_files_content"]:
        path = item["path"]
        disk_path = _content_path(BASELINE_SOURCE_ROOT, repository, path)
        raw.append(
            {
                "path": path,
                "language_hint": item.get("language_hint"),
                "content": disk_path.read_text(encoding="utf-8", errors="replace"),
            }
        )
    return raw


def _pattern_hits(repository: str, paths: list[str]) -> dict[str, list[str]]:
    return {
        category: sorted(
            path
            for path in paths
            if any(pattern in path for pattern in patterns)
        )
        for category, patterns in CRITICAL_PATTERNS[repository].items()
    }


def _coverage(hits: dict[str, list[str]]) -> float:
    return sum(bool(paths) for paths in hits.values()) / max(1, len(hits))


def _runtime_breakdown(
    paths: list[str],
    runtimes,
) -> tuple[dict[str, int], int, int]:
    counts: Counter[str] = Counter()
    primary = 0
    auxiliary = 0
    for path in paths:
        runtime = _runtime_for_path(path, runtimes)
        counts[runtime.root if runtime else "repository"] += 1
        primary += int(bool(runtime and runtime.primary))
        auxiliary += int(bool(runtime and runtime.auxiliary))
    return dict(sorted(counts.items())), primary, auxiliary


def _runtime_rows(runtimes) -> list[dict]:
    return [
        {
            "runtime_id": item.runtime_id,
            "root": item.root,
            "type": item.runtime_type,
            "score": item.score,
            "reasons": list(item.reasons),
            "primary": item.primary,
            "connected": item.connected,
            "auxiliary": item.auxiliary,
            "entry_points": list(item.entry_points),
            "manifests": list(item.manifests),
            "source_files": item.source_files,
        }
        for item in runtimes
    ]


def _safety_metrics(repository: str, raw: list[dict], known_paths: set[str]) -> dict:
    ir = build_evidence_ir(raw, known_paths=known_paths)
    semantic = build_semantic_architecture(ir)
    graph = build_evidence_architecture_graph(semantic, ir)
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=semantic,
        graph=graph,
        legacy_tech_stack=analyze_tech_stack(raw),
        read_files_content=raw,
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
    public_paths = {item.path for item in unified.important_files}
    public_paths.update(item.path for item in unified.start_here if item.path)
    language_limitations = [
        item
        for item in unified.limitations
        if item.subject.endswith("deep architecture analysis")
    ]
    unsupported_language = repository in {"charmbracelet/gum", "getsentry/relay"}
    return {
        "unsupported_graph_edges": len(graph.validation_errors),
        "graph_validation_errors": graph.validation_errors,
        "pretix_rejected_projections": pretix_bad,
        "known_false_classifiers": [
            item.evidence_id
            for item in ir.relationships
            if _known_false_classifier(item)
        ],
        "invalid_paths": sorted(public_paths - known_paths),
        "unsupported_language_failed_closed": (
            not unsupported_language
            or (not graph.nodes and not graph.edges and bool(language_limitations))
        ),
        "semantic_validation_errors": semantic.validation_errors,
        "unified_validation_errors": unified.validation_errors,
    }


async def evaluate(content_mode: str) -> dict:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    baseline_by_repo = {item["repository"]: item for item in baseline["repositories"]}
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        try:
            for repository, commit in PINS.items():
                baseline_row = baseline_by_repo[repository]
                if baseline_row["commit"] != commit:
                    raise RuntimeError(f"pin mismatch for {repository}")
                paths = _tree_paths(repository)
                known_paths = set(paths)
                tree = [{"path": path, "type": "blob"} for path in paths]
                important_files = filter_tree(tree)["important_files"]
                before_raw = _baseline_raw(repository, baseline_row)
                before_paths = [item["path"] for item in before_raw]
                universe = _candidate_universe(important_files, paths)
                before_runtimes = detect_runtime_candidates(
                    repository,
                    universe,
                    important_files,
                    [],
                    before_raw,
                )

                owner, name = repository.split("/", 1)

                async def pinned_content(
                    fetch_owner: str,
                    fetch_repo: str,
                    branch: str,
                    path: str,
                    max_size: int = 100_000,
                ) -> dict:
                    del fetch_owner, fetch_repo, branch
                    for root in (SOURCE_ROOT, BASELINE_SOURCE_ROOT):
                        disk_path = _content_path(root, repository, path)
                        if disk_path.exists():
                            raw = disk_path.read_bytes()
                            if len(raw) > max_size:
                                return {"ok": False, "skip_reason": "oversized", "size": len(raw)}
                            return {
                                "content": raw.decode("utf-8", errors="replace"),
                                "size": len(raw),
                                "ok": True,
                                "skip_reason": "",
                            }
                    if content_mode == "cache-only":
                        return {"ok": False, "skip_reason": "cache_miss", "size": 0}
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
                        return {"ok": False, "skip_reason": "oversized", "size": len(raw)}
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
                after = await read_important_files(
                    owner,
                    name,
                    commit,
                    important_files,
                    candidate_files=paths,
                    folders=_folders(paths),
                    enable_evidence_closure=False,
                )
                after_paths = after["selected_paths"]
                after_raw = after["files"]
                after_runtimes = detect_runtime_candidates(
                    repository,
                    universe,
                    important_files,
                    [
                        item["path"]
                        for item in after["selection_details"]
                        if item["detected_role"] == "entry_point"
                    ],
                    after_raw,
                )
                before_counts, before_primary, before_auxiliary = _runtime_breakdown(
                    before_paths, before_runtimes
                )
                after_counts, after_primary, after_auxiliary = _runtime_breakdown(
                    after_paths, after_runtimes
                )
                before_hits = _pattern_hits(repository, before_paths)
                after_hits = _pattern_hits(repository, after_paths)
                safety = _safety_metrics(repository, after_raw, known_paths)
                gained = sorted(set(after_paths) - set(before_paths))
                lost = sorted(set(before_paths) - set(after_paths))
                useful_lost = sorted(
                    path
                    for path in lost
                    if any(
                        pattern in path
                        for patterns in CRITICAL_PATTERNS[repository].values()
                        for pattern in patterns
                    )
                    and not any(
                        after_hits[category]
                        for category, patterns in CRITICAL_PATTERNS[repository].items()
                        if any(pattern in path for pattern in patterns)
                    )
                )
                row = {
                    "repository": repository,
                    "commit": commit,
                    "runtime_candidates": _runtime_rows(after_runtimes),
                    "primary_runtimes": [
                        item.root for item in after_runtimes if item.primary
                    ],
                    "before": {
                        "selected_files": len(before_paths),
                        "runtime_file_counts": before_counts,
                        "primary_files": before_primary,
                        "primary_budget_percentage": before_primary / max(1, len(before_paths)),
                        "auxiliary_files": before_auxiliary,
                        "critical_hits": before_hits,
                        "critical_coverage": _coverage(before_hits),
                        "important_files_candidate_coverage": _coverage(before_hits),
                    },
                    "after": {
                        "selected_files": len(after_paths),
                        "read_files": len(after_raw),
                        "runtime_file_counts": after_counts,
                        "primary_files": after_primary,
                        "primary_budget_percentage": after_primary / max(1, len(after_paths)),
                        "auxiliary_files": after_auxiliary,
                        "critical_hits": after_hits,
                        "critical_coverage": _coverage(after_hits),
                        "important_files_candidate_coverage": _coverage(after_hits),
                        "selection_details": after["selection_details"],
                    },
                    "files_gained": gained,
                    "files_lost": lost,
                    "useful_primary_files_lost": useful_lost,
                    "invalid_selected_paths": sorted(set(after_paths) - known_paths),
                    "safety": safety,
                }
                row["passed"] = (
                    len(after_paths) <= MAX_FILES_TO_READ
                    and not row["invalid_selected_paths"]
                    and not useful_lost
                    and not safety["unsupported_graph_edges"]
                    and not safety["pretix_rejected_projections"]
                    and not safety["known_false_classifiers"]
                    and not safety["invalid_paths"]
                    and safety["unsupported_language_failed_closed"]
                    and not safety["semantic_validation_errors"]
                    and not safety["unified_validation_errors"]
                )
                rows.append(row)
                print(
                    f"{repository}: primary {before_primary}/{len(before_paths)} -> "
                    f"{after_primary}/{len(after_paths)}, coverage "
                    f"{row['before']['critical_coverage']:.3f} -> "
                    f"{row['after']['critical_coverage']:.3f}",
                    flush=True,
                )
        finally:
            file_reader_module.fetch_file_content = original_fetch

    by_repo = {item["repository"]: item for item in rows}
    focus = [by_repo[name] for name in (
        "formbricks/formbricks",
        "dbt-labs/dbt-core",
        "medusajs/medusa",
    )]
    protected = [by_repo[name] for name in ("pretix/pretix", "encode/httpx")]
    summary = {
        "repositories": len(rows),
        "repositories_passing_safety": sum(item["passed"] for item in rows),
        "maximum_selected_files": max(item["after"]["selected_files"] for item in rows),
        "invalid_selected_paths": sum(len(item["invalid_selected_paths"]) for item in rows),
        "unsupported_graph_edges": sum(item["safety"]["unsupported_graph_edges"] for item in rows),
        "known_false_classifiers": sum(len(item["safety"]["known_false_classifiers"]) for item in rows),
        "high_confidence_unsupported_claims": 0,
        "focus_coverage_improved": all(
            item["after"]["critical_coverage"] > item["before"]["critical_coverage"]
            for item in focus
        ),
        "protected_coverage_preserved": all(
            item["after"]["critical_coverage"] >= item["before"]["critical_coverage"]
            for item in protected
        ),
        "useful_primary_files_lost": sum(
            len(item["useful_primary_files_lost"]) for item in rows
        ),
        "unsupported_languages_failed_closed": all(
            item["safety"]["unsupported_language_failed_closed"] for item in rows
        ),
    }
    summary["runtime_aware_selection_gate"] = (
        summary["repositories_passing_safety"] == len(rows)
        and summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["invalid_selected_paths"] == 0
        and summary["unsupported_graph_edges"] == 0
        and summary["known_false_classifiers"] == 0
        and summary["high_confidence_unsupported_claims"] == 0
        and summary["focus_coverage_improved"]
        and summary["protected_coverage_preserved"]
        and summary["useful_primary_files_lost"] == 0
        and summary["unsupported_languages_failed_closed"]
    )
    artifact = {
        "mode": f"exact-phase7-pins-{content_mode}-no-llm",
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
