"""Measure the complete configured analysis pipeline against live GitHub data."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.ai_analysis import get_last_ai_timing
from app.api import analyze as analyze_module
from app.schemas.analyze_schema import AnalyzeRequest
from app.services.pinecone_service import delete_repo_chunks

RESULTS_DIR = Path(__file__).with_name("results")
DEFAULT_REPOS = (
    "nestjs/typescript-starter",
    "pallets/click",
    "psf/requests",
)


def _percentile(values: list[int], quantile: float) -> int:
    ordered = sorted(values)
    index = max(0, math.ceil(quantile * len(ordered)) - 1)
    return ordered[index]


def _aggregate(rows: list[dict]) -> dict:
    totals = [row["total_ms"] for row in rows]
    stage_names = sorted({
        name
        for row in rows
        for name in row["stage_timings_ms"]
        if not name.startswith("ai_prompt_")
    })
    stages = {}
    for name in stage_names:
        values = [
            row["stage_timings_ms"][name]
            for row in rows
            if name in row["stage_timings_ms"]
        ]
        stages[name] = {
            "average_ms": round(statistics.fmean(values)),
            "p50_ms": round(statistics.median(values)),
            "max_ms": max(values),
        }
    profile_keys = (
        "prompt_construction_ms",
        "prompt_bytes",
        "prompt_token_estimate",
        "model_request_ms",
        "output_parsing_ms",
        "grounding_validation_ms",
    )
    ai_profile = {}
    for key in profile_keys:
        values = [row["ai_profile"][key] for row in rows if key in row["ai_profile"]]
        if values:
            ai_profile[f"average_{key}"] = round(statistics.fmean(values))
            ai_profile[f"max_{key}"] = max(values)
    return {
        "repositories": len(rows),
        "average_ms": round(statistics.fmean(totals)),
        "p50_ms": round(statistics.median(totals)),
        "p95_ms": _percentile(totals, 0.95),
        "max_ms": max(totals),
        "stage_timings": stages,
        "ai_synthesis_profile": ai_profile,
    }


async def run(label: str, repos: tuple[str, ...]) -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    run_id = uuid.uuid4().hex
    index_enabled = os.environ.get("ENABLE_INITIAL_INDEXING", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    original_index = analyze_module._run_initial_indexing
    cleanup_names: list[str] = []

    async def isolated_index(owner: str, repo: str, files: list[dict]):
        eval_owner = f"wajeez-latency-eval-{run_id}"
        eval_repo = f"{owner}-{repo}"
        if index_enabled:
            cleanup_names.append(f"{eval_owner}/{eval_repo}")
        return await original_index(eval_owner, eval_repo, files)

    rows: list[dict] = []
    cleanup: dict[str, bool] = {}
    analyze_module._run_initial_indexing = isolated_index
    try:
        for repo_full_name in repos:
            started = time.perf_counter()
            response = await analyze_module.analyze_repo(
                AnalyzeRequest(github_url=f"https://github.com/{repo_full_name}"),
                user_id=None,
            )
            total_ms = int((time.perf_counter() - started) * 1000)
            if response.ai_analysis is None:
                raise RuntimeError(
                    f"Configured LLM synthesis was unavailable for {repo_full_name}."
                )
            ingestion = response.ingestion_summary
            rows.append({
                "repository": repo_full_name,
                "source_mode": "live GitHub; no evaluation content cache",
                "total_ms": total_ms,
                "stage_timings_ms": dict(ingestion.stage_timings_ms),
                "ai_profile": get_last_ai_timing(),
                "selected_files": ingestion.selected_files_count,
                "read_files": ingestion.read_files_count,
                "rag_indexing_status": ingestion.rag_indexing_status,
            })
    finally:
        analyze_module._run_initial_indexing = original_index
        for repo_full_name in sorted(set(cleanup_names)):
            cleanup[repo_full_name] = await delete_repo_chunks(repo_full_name)

    artifact = {
        "label": label,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "pipeline": "real GitHub + configured LLM + current analysis code",
        "cache_only": False,
        "configured_initial_indexing_enabled": index_enabled,
        "summary": _aggregate(rows),
        "repositories": rows,
        "isolated_index_cleanup": cleanup,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    output = RESULTS_DIR / f"{label}.json"
    output.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(artifact["summary"], indent=2))
    print(f"wrote {output}")
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="maximum_quality_full_live_latency_final")
    parser.add_argument("--repo", action="append", dest="repos")
    args = parser.parse_args()
    asyncio.run(run(args.label, tuple(args.repos or DEFAULT_REPOS)))


if __name__ == "__main__":
    main()
