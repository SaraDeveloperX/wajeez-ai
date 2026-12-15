"""Phase 9A deterministic representative surface-selection evaluation.

Repository pins are evaluation inputs only. Production ambiguity decisions use
only the verified Phase 8 repository map and manifest anchor evidence.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.services.github_service import fetch_file_tree
from evaluation.multi_surface_anchor_completion_eval import ALL_PINS


WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = WORKSPACE / ".artifacts" / "phase9a-ambiguity-selection-2026-09-03"


def _candidate_sizes(tree: list[dict]) -> dict[str, int]:
    return {
        str(item["path"]): int(item.get("size") or 0)
        for item in tree
        if item.get("type") == "blob" and item.get("path")
    }


def _scope_metrics(
    result: dict[str, Any], surface_id: str, known_paths: set[str]
) -> dict[str, Any]:
    expected_runtime_id = surface_id.replace("package:", "runtime:", 1)
    deep = [
        item
        for item in result.get("selection_details", [])
        if int(item.get("selection_pass") or 0) > 0 and item.get("was_read")
    ]
    leaked = [
        item["path"]
        for item in deep
        if item.get("runtime_id") != expected_runtime_id
    ]
    return {
        "surface_id": surface_id,
        "analysis_mode": result.get("surface_selection", {}).get("analysis_mode"),
        "selected_surface_id": result.get("surface_selection", {}).get("selected_surface_id"),
        "primary_runtimes": result.get("primary_runtimes", []),
        "deep_files": len(deep),
        "deep_scope_leaks": leaked,
        "invalid_paths": sorted(set(result.get("selected_paths", [])) - known_paths),
    }


async def evaluate(repository: str) -> dict[str, Any]:
    owner, repo = repository.split("/", 1)
    pin = ALL_PINS[repository]
    tree_result = await fetch_file_tree(owner, repo, pin)
    tree = list(tree_result.get("tree", []))
    filtered = filter_tree(tree)
    sizes = _candidate_sizes(tree)
    common = {
        "candidate_files": sizes,
        "folders": filtered.get("folders", []),
    }
    initial = await read_important_files(
        owner,
        repo,
        pin,
        filtered.get("important_files", []),
        **common,
    )
    selection = initial.get("surface_selection", {})
    choices = list(selection.get("candidate_surfaces", []))
    selected_runs: list[dict[str, Any]] = []
    if selection.get("analysis_mode") == "surface_selection_required":
        for choice in choices:
            selected = await read_important_files(
                owner,
                repo,
                pin,
                filtered.get("important_files", []),
                selected_surface_id=choice["surface_id"],
                **common,
            )
            selected_runs.append(
                _scope_metrics(selected, choice["surface_id"], set(sizes))
            )
    known = set(sizes)
    return {
        "repository": repository,
        "commit": pin,
        "analysis_mode": selection.get("analysis_mode", "automatic"),
        "choice_count": len(choices),
        "choices": choices,
        "auxiliary_choices": [
            item["root"]
            for item in choices
            if any(
                token in item["root"].lower().split("/")
                for token in ("docs", "tests", "examples", "dev", "tooling", "vendor")
            )
        ],
        "orientation_files": initial.get("adaptive_acquisition", {}).get(
            "orientation_file_count", 0
        ),
        "initial_deep_files": initial.get("adaptive_acquisition", {}).get(
            "deep_file_count", 0
        ),
        "invalid_paths": sorted(set(initial.get("selected_paths", [])) - known),
        "selected_runs": selected_runs,
    }


async def run(repositories: list[str], output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for repository in repositories:
        row = await evaluate(repository)
        rows.append(row)
        (output / f"{repository.replace('/', '__')}.json").write_text(
            json.dumps(row, indent=2), encoding="utf-8"
        )
    summary = {
        "repositories": len(rows),
        "automatic": sum(item["analysis_mode"] == "automatic" for item in rows),
        "selection_required": sum(
            item["analysis_mode"] == "surface_selection_required" for item in rows
        ),
        "verified_choices": sum(item["choice_count"] for item in rows),
        "auxiliary_choices": sum(len(item["auxiliary_choices"]) for item in rows),
        "pending_deep_files": sum(
            item["initial_deep_files"]
            for item in rows
            if item["analysis_mode"] == "surface_selection_required"
        ),
        "selected_scope_leaks": sum(
            len(run["deep_scope_leaks"])
            for item in rows
            for run in item["selected_runs"]
        ),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "selected_invalid_paths": sum(
            len(run["invalid_paths"])
            for item in rows
            for run in item["selected_runs"]
        ),
        "llm_calls": 0,
    }
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", action="append", choices=ALL_PINS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(WORKSPACE / "backend" / ".env")
    repositories = args.repository or ["n8n-io/n8n", "encode/httpx"]
    asyncio.run(run(repositories, args.output))


if __name__ == "__main__":
    main()
