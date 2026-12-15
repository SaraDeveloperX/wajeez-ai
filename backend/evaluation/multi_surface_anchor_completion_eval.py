"""Phase 8F per-product-surface anchor completion evaluation.

Repository pins are evaluation inputs only. Production anchor discovery never
receives repository names, expected paths, or expected anchor types.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
from typing import Any

from dotenv import load_dotenv

from evaluation import hierarchical_repository_map_eval as hierarchical_eval
from evaluation.hierarchical_repository_map_eval import evaluate
from evaluation.product_surface_sets_eval import ALL_PINS as PHASE8E_PINS


WORKSPACE = Path(__file__).resolve().parents[2]
OUTPUT = WORKSPACE / ".artifacts" / "phase8f-multi-surface-anchors-2026-09-02"
EVALUATION_VERSION = "phase8f-multi-surface-anchors-v1"

# Frozen before the first Phase 8F pipeline execution.
FRESH_HOLDOUT_PINS = {
    "streamlit/streamlit": "09631bfc6725d2c7569de85a1099f4ef486debc2",
    "Textualize/textual": "06dbeef4bb70fb718236aa418ed658ef4667a126",
    "localstack/localstack": "8b9a79f05846835cf4dff63ab7eefdde9df83783",
    "gristlabs/grist-core": "4762c0a1422fe48a5feeb86a775e012ad4615d22",
}
REGRESSION_PINS = dict(PHASE8E_PINS)
ALL_PINS = {**REGRESSION_PINS, **FRESH_HOLDOUT_PINS}
hierarchical_eval.PINS.update(ALL_PINS)
GROUPS = {
    "regression": tuple(REGRESSION_PINS),
    "fresh": tuple(FRESH_HOLDOUT_PINS),
    "all": tuple(ALL_PINS),
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _summarize(rows: list[dict[str, Any]], group: str) -> dict[str, Any]:
    allocations = [
        allocation
        for row in rows
        for allocation in row.get("primary_surface_allocation", [])
    ]
    anchored = [item for item in allocations if item.get("structural_anchors")]
    completion_files = [
        path
        for row in rows
        for path in row.get("anchor_completion", {}).get("files_read", [])
    ]
    statuses = [
        status
        for row in rows
        for status in row.get("anchor_completion", {}).get("surface_statuses", [])
    ]
    costs = [row.get("cost", {}) for row in rows]
    safeties = [row.get("safety", {}) for row in rows]
    return {
        "group": group,
        "repositories": len(rows),
        "primary_surfaces": len(allocations),
        "verified_primary_surface_anchors": len(anchored),
        "anchor_coverage": round(len(anchored) / max(1, len(allocations)), 4),
        "explicitly_unanchored_surfaces": sum(
            status.get("status") == "unanchored" for status in statuses
        ),
        "anchor_completion_files": len(completion_files),
        "mean_completion_files_per_repository": round(
            len(completion_files) / max(1, len(rows)), 2
        ),
        "mean_deep_files": round(
            statistics.mean(item.get("deep_files", 0) for item in costs), 2
        ) if costs else 0,
        "maximum_deep_files": max((item.get("deep_files", 0) for item in costs), default=0),
        "maximum_deep_bytes": max((item.get("deep_bytes", 0) for item in costs), default=0),
        "invalid_paths": sum(len(item.get("invalid_paths", [])) for item in safeties),
        "invalid_graph_evidence": sum(len(item.get("invalid_graph_evidence", [])) for item in safeties),
        "invalid_flow_evidence": sum(len(item.get("invalid_flow_evidence", [])) for item in safeties),
        "unverified_graph_semantics": sum(len(item.get("unverified_graph_semantics", [])) for item in safeties),
        "unverified_flow_semantics": sum(len(item.get("unverified_flow_semantics", [])) for item in safeties),
        "unsupported_language_semantic_leakage": sum(
            bool(item.get("unsupported_language_semantic_leakage")) for item in safeties
        ),
        "llm_calls": 0,
    }


async def _run(
    group: str,
    label: str,
    repositories: tuple[str, ...],
    concurrency: int,
    resume: bool,
) -> None:
    output_dir = OUTPUT / label
    output_dir.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(max(1, min(4, concurrency)))

    async def run_one(repository: str) -> dict[str, Any]:
        target = output_dir / f"{_slug(repository)}.json"
        if resume and target.exists():
            cached = json.loads(target.read_text(encoding="utf-8"))
            if cached.get("evaluation_version") == EVALUATION_VERSION:
                return cached
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                async with semaphore:
                    row = await evaluate(repository)
                break
            except Exception as error:
                last_error = error
                if attempt < 2:
                    await asyncio.sleep(attempt + 1)
        else:
            assert last_error is not None
            raise last_error
        row["evaluation_version"] = EVALUATION_VERSION
        target.write_text(
            json.dumps(row, indent=2), encoding="utf-8"
        )
        return row

    rows = list(await asyncio.gather(*(run_one(repository) for repository in repositories)))
    summary = _summarize(rows, group)
    (output_dir / f"summary-{group}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="fresh")
    parser.add_argument("--label", required=True)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--repository", choices=ALL_PINS)
    args = parser.parse_args()
    load_dotenv(WORKSPACE / ".env")
    load_dotenv(WORKSPACE / "backend" / ".env")
    asyncio.run(
        _run(
            args.group,
            args.label,
            (args.repository,) if args.repository else GROUPS[args.group],
            args.concurrency,
            args.resume,
        )
    )


if __name__ == "__main__":
    main()
