"""Evaluate smart evidence selection on the five pinned audit repositories."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import hashlib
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
from app.analyzers.file_filter import _importance_score, filter_tree
from app.analyzers.file_reader import (
    MAX_FILES_TO_READ,
    detect_selection_role,
    read_important_files,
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

CRITICAL_ARCHITECTURE_FILES: dict[str, tuple[str, ...]] = {
    "nextjs/saas-starter": (
        "app/api/stripe/checkout/route.ts",
        "app/api/stripe/webhook/route.ts",
        "lib/auth/middleware.ts",
        "lib/auth/session.ts",
        "lib/db/drizzle.ts",
        "lib/db/queries.ts",
        "lib/db/schema.ts",
        "lib/payments/actions.ts",
        "lib/payments/stripe.ts",
    ),
    "fastapi/full-stack-fastapi-template": (
        "backend/app/api/main.py",
        "backend/app/api/deps.py",
        "backend/app/api/routes/items.py",
        "backend/app/api/routes/login.py",
        "backend/app/api/routes/users.py",
        "backend/app/core/config.py",
        "backend/app/core/db.py",
        "backend/app/core/security.py",
        "backend/app/crud.py",
        "backend/app/models.py",
    ),
    "vitejs/vite": (
        "packages/vite/src/node/cli.ts",
        "packages/vite/src/node/index.ts",
        "packages/vite/src/node/build.ts",
        "packages/vite/src/node/config.ts",
        "packages/vite/src/node/plugin.ts",
        "packages/vite/src/node/server/index.ts",
        "packages/vite/src/node/server/moduleGraph.ts",
        "packages/vite/src/node/server/pluginContainer.ts",
        "packages/vite/src/node/server/transformRequest.ts",
    ),
    "psf/requests": (
        "src/requests/__init__.py",
        "src/requests/api.py",
        "src/requests/sessions.py",
        "src/requests/models.py",
        "src/requests/adapters.py",
        "src/requests/auth.py",
    ),
    "pallets/click": (
        "src/click/__init__.py",
        "src/click/core.py",
        "src/click/decorators.py",
        "src/click/parser.py",
        "src/click/types.py",
        "src/click/termui.py",
        "src/click/_termui_impl.py",
    ),
}


def _baseline_selection(important_files: list[str]) -> list[str]:
    paths = list(dict.fromkeys(important_files))
    paths.sort(
        key=lambda path: (
            -_importance_score(path),
            path.count("/"),
            path.lower(),
        )
    )
    return paths[:MAX_FILES_TO_READ]


def _tree_path(repo: str, ref: str) -> Path:
    return TREE_DIR / f"{repo.replace('/', '__')}__{ref}.json"


def _cache_path(ref: str, path: str) -> Path:
    return CONTENT_DIR / ref / (hashlib.sha256(path.encode("utf-8")).hexdigest() + ".json")


def _cached_ok(ref: str, path: str) -> bool:
    cache = _cache_path(ref, path)
    if not cache.exists():
        return False
    value = json.loads(cache.read_text(encoding="utf-8"))
    return bool(value.get("ok", True))


def _baseline_entries(paths: list[str]) -> list[str]:
    ranked = [
        (rank, path)
        for path in paths
        if (rank := file_reader_module._entry_candidate_rank(path)) is not None
    ]
    return [path for _, path in sorted(ranked, key=lambda item: item[0])[:5]]


def _baseline_details(paths: list[str]) -> list[dict]:
    entries = _baseline_entries(paths)
    return [
        {
            "path": path,
            "detected_role": detect_selection_role(path, entries),
            "selection_pass": 0,
            "dependency_expanded": False,
            "source_entry_point": None,
        }
        for path in paths
    ]


def _role_paths(details: list[dict], *roles: str) -> list[str]:
    accepted = set(roles)
    return [item["path"] for item in details if item["detected_role"] in accepted]


def _role_counts(details: list[dict]) -> dict[str, int]:
    return dict(sorted(Counter(item["detected_role"] for item in details).items()))


async def _evaluate(content_mode: str) -> dict:
    resolved = {
        item["repo"]: item
        for item in json.loads(RESOLVED.read_text(encoding="utf-8"))
    }
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        try:
            for repo in AUDIT_REPOSITORIES:
                ref = resolved[repo]["ref"]
                tree = json.loads(_tree_path(repo, ref).read_text(encoding="utf-8"))["tree"]
                known = {item["path"] for item in tree if item.get("type") == "blob"}
                candidate_files = {
                    item["path"]: int(item.get("size") or 0)
                    for item in tree
                    if item.get("type") == "blob"
                }
                file_tree = filter_tree(tree)
                owner, name = repo.split("/", 1)

                async def cached_content(
                    fetch_owner: str,
                    fetch_repo: str,
                    branch: str,
                    path: str,
                    max_size: int = 100_000,
                ) -> dict:
                    del fetch_owner, fetch_repo, branch
                    cache = _cache_path(ref, path)
                    if cache.exists():
                        return json.loads(cache.read_text(encoding="utf-8"))
                    if content_mode == "cache-only":
                        return {"ok": False, "skip_reason": "cache_miss", "size": 0}
                    url = (
                        f"https://raw.githubusercontent.com/{owner}/{name}/"
                        f"{quote(ref, safe='')}/{quote(path, safe='/')}"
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
                    if len(raw) > min(max_size, 100_000):
                        return {"ok": False, "skip_reason": "oversized", "size": len(raw)}
                    try:
                        content = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        return {"ok": False, "skip_reason": "non_utf8", "size": len(raw)}
                    value = {
                        "content": content,
                        "size": len(raw),
                        "ok": True,
                        "skip_reason": "",
                    }
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                    return value

                file_reader_module.fetch_file_content = cached_content
                before_paths = _baseline_selection(file_tree["important_files"])
                before_details = _baseline_details(before_paths)
                after = await read_important_files(
                    owner,
                    name,
                    ref,
                    file_tree["important_files"],
                    candidate_files=candidate_files,
                    folders=file_tree["folders"],
                )
                after_paths = after["selected_paths"]
                after_read = {item["path"] for item in after["files"]}
                targets = set(CRITICAL_ARCHITECTURE_FILES[repo])
                before_read = {path for path in before_paths if _cached_ok(ref, path)}
                before_target_hits = sorted(targets.intersection(before_read))
                after_target_hits = sorted(targets.intersection(after_read))
                row = {
                    "repo": repo,
                    "ref": ref,
                    "before": {
                        "selected_count": len(before_paths),
                        "readable_cached_count": sum(_cached_ok(ref, path) for path in before_paths),
                        "role_counts": _role_counts(before_details),
                        "entry_points": _role_paths(before_details, "entry_point"),
                        "routes": _role_paths(before_details, "routes"),
                        "services_core": _role_paths(before_details, "services", "core_runtime"),
                        "authentication": _role_paths(before_details, "authentication"),
                        "data": _role_paths(before_details, "data"),
                        "configuration": _role_paths(before_details, "configuration"),
                        "external_integrations": _role_paths(before_details, "external_integration"),
                        "critical_target_hits": before_target_hits,
                    },
                    "after": {
                        "selected_count": len(after_paths),
                        "read_count": len(after_read),
                        "role_counts": _role_counts(after["selection_details"]),
                        "entry_points": _role_paths(after["selection_details"], "entry_point"),
                        "routes": _role_paths(after["selection_details"], "routes"),
                        "services_core": _role_paths(after["selection_details"], "services", "core_runtime"),
                        "authentication": _role_paths(after["selection_details"], "authentication"),
                        "data": _role_paths(after["selection_details"], "data"),
                        "configuration": _role_paths(after["selection_details"], "configuration"),
                        "external_integrations": _role_paths(after["selection_details"], "external_integration"),
                        "dependency_expanded": [
                            item["path"]
                            for item in after["selection_details"]
                            if item["dependency_expanded"]
                        ],
                        "critical_target_hits": after_target_hits,
                    },
                    "new_critical_files_read": sorted(set(after_target_hits) - set(before_paths)),
                    "useful_target_files_lost": sorted(set(before_target_hits) - after_read),
                    "invalid_selected_paths": sorted(set(after_paths) - known),
                    "critical_coverage_before": len(before_target_hits) / len(targets),
                    "critical_coverage_after": len(after_target_hits) / len(targets),
                    "selection_details": after["selection_details"],
                }
                rows.append(row)
                print(
                    f"{repo}: before={row['critical_coverage_before']:.3f} "
                    f"after={row['critical_coverage_after']:.3f} "
                    f"selected={len(after_paths)} read={len(after_read)}",
                    flush=True,
                )
        finally:
            file_reader_module.fetch_file_content = original_fetch

    average_before = sum(row["critical_coverage_before"] for row in rows) / len(rows)
    average_after = sum(row["critical_coverage_after"] for row in rows) / len(rows)
    summary = {
        "repositories_tested": len(rows),
        "maximum_selected_files": max(row["after"]["selected_count"] for row in rows),
        "invalid_selected_path_count": sum(len(row["invalid_selected_paths"]) for row in rows),
        "average_critical_coverage_before": average_before,
        "average_critical_coverage_after": average_after,
        "coverage_improvement": average_after - average_before,
        "useful_target_files_lost": sum(len(row["useful_target_files_lost"]) for row in rows),
    }
    summary["smart_selection_gate"] = (
        summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["invalid_selected_path_count"] == 0
        and summary["average_critical_coverage_after"] > summary["average_critical_coverage_before"]
        and summary["useful_target_files_lost"] == 0
    )
    return {"content_mode": content_mode, "summary": summary, "repositories": rows}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="smart_selection_after")
    parser.add_argument("--content-mode", choices=("cache-only", "cache-fill"), default="cache-only")
    args = parser.parse_args()
    artifact = await _evaluate(args.content_mode)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    output = RESULTS_DIR / f"{args.label}.json"
    output.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(artifact["summary"], indent=2))
    print(f"wrote {output}")


if __name__ == "__main__":
    asyncio.run(main())
