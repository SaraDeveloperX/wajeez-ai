"""Phase 8E deterministic product-surface-set evaluation.

Repository pins are evaluation data only. Production selection contains no
repository-name or path exceptions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
from typing import Any

from evaluation.global_surface_adjudication_eval import (
    FRESH_HOLDOUT_PINS as PHASE8D_HOLDOUT_PINS,
    RECENT_FRESH_PINS,
)
from evaluation import hierarchical_repository_map_eval as hierarchical_eval
from evaluation.hierarchical_repository_map_eval import (
    PINS as PHASE8A_PINS,
    evaluate,
)
from evaluation.shadow_agentic_surface_eval import HOLDOUT_PINS as PHASE8A1_PINS


WORKSPACE = Path(__file__).resolve().parents[2]
OUTPUT = WORKSPACE / ".artifacts" / "phase8e-product-surface-sets-2026-09-01"
EVALUATION_VERSION = "phase8e-surface-sets-v4"

# Frozen before the first Phase 8E pipeline execution.
FRESH_HOLDOUT_PINS = {
    "n8n-io/n8n": "09527fb530bb777e48fc6e5943edbc001b054c84",
    "dagster-io/dagster": "370958a1f1f82793e946af706083eb1892a5cca9",
    "jupyterlab/jupyterlab": "9312e29b7bbc95ef905b96afe00c93361943f2f6",
    "frappe/frappe": "c113883d60bf09ad91995c42a8d6aab98727e617",
}
REGRESSION_PINS = {
    **PHASE8A_PINS,
    **PHASE8A1_PINS,
    **RECENT_FRESH_PINS,
    **PHASE8D_HOLDOUT_PINS,
}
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
    primary_counts = [len(row.get("primary_surface_ids", [])) for row in rows]
    allocations = [
        allocation
        for row in rows
        for allocation in row.get("primary_surface_allocation", [])
    ]
    represented = [item for item in allocations if item.get("deep_file_count", 0) > 0]
    anchored = [item for item in allocations if item.get("structural_anchors")]
    ancillary_promotions = [
        surface
        for row in rows
        for surface in row.get("primary_product_surfaces", [])
        if surface.get("auxiliary")
        or surface.get("surface_class") == "auxiliary_tooling"
    ]
    invalid_paths = sum(len(row.get("safety", {}).get("invalid_paths", [])) for row in rows)
    return {
        "group": group,
        "repositories": len(rows),
        "single_surface_repositories": sum(count == 1 for count in primary_counts),
        "multi_surface_repositories": sum(count > 1 for count in primary_counts),
        "mean_primary_surface_count": round(statistics.mean(primary_counts), 3) if primary_counts else 0,
        "maximum_primary_surface_count": max(primary_counts, default=0),
        "primary_surfaces_with_deep_evidence": len(represented),
        "primary_surface_evidence_coverage": round(len(represented) / max(1, len(allocations)), 4),
        "primary_surfaces_with_verified_anchor": len(anchored),
        "primary_surface_anchor_coverage": round(len(anchored) / max(1, len(allocations)), 4),
        "ancillary_primary_promotions": len(ancillary_promotions),
        "uncertain_repositories": sum(bool(row.get("surface_uncertainties")) for row in rows),
        "invalid_paths": invalid_paths,
        "maximum_deep_files": max((row.get("cost", {}).get("deep_files", 0) for row in rows), default=0),
        "maximum_deep_bytes": max((row.get("cost", {}).get("deep_bytes", 0) for row in rows), default=0),
        "llm_calls": 0,
    }


async def main(
    group: str,
    resume: bool,
    concurrency: int,
    repository: str | None,
) -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(max(1, min(4, concurrency)))

    async def run_one(repository: str) -> dict[str, Any]:
        output_path = OUTPUT / f"{_slug(repository)}.json"
        row: dict[str, Any] | None = None
        if resume and output_path.exists():
            candidate = json.loads(output_path.read_text(encoding="utf-8"))
            if candidate.get("evaluation_version") == EVALUATION_VERSION:
                row = candidate
        if row is None:
            async with semaphore:
                row = await evaluate(repository)
            row["evaluation_version"] = EVALUATION_VERSION
            output_path.write_text(json.dumps(row, indent=2), encoding="utf-8")
        print(
            repository,
            row.get("primary_surface_ids", []),
            len(row.get("primary_surface_allocation", [])),
        )
        return row

    repositories = (repository,) if repository else GROUPS[group]
    rows = await asyncio.gather(*(run_one(item) for item in repositories))
    summary = _summarize(rows, group)
    (OUTPUT / f"summary-{group}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--group", choices=GROUPS, default="fresh")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--repository", choices=ALL_PINS)
    args = parser.parse_args()
    asyncio.run(main(args.group, args.resume, args.concurrency, args.repository))
