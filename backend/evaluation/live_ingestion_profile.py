"""Live GitHub ingestion profile with no LLM or external index writes."""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.execution_intelligence import build_execution_flow, rerank_important_files
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.tech_stack import analyze_tech_stack

RESULTS_DIR = Path(__file__).with_name("results")


async def run(label: str) -> dict:
    fixtures = json.loads(Path(__file__).with_name("resolved_repositories.json").read_text(encoding="utf-8"))
    rows: list[dict] = []
    for fixture in fixtures:
        repo = fixture["repo"]
        owner, name = repo.split("/", 1)
        ref = fixture["ref"]
        tree_path = next((WORKSPACE / ".tmp/accuracy_eval_trees").glob(repo.replace("/", "__") + "__*.json"))
        tree = json.loads(tree_path.read_text(encoding="utf-8"))["tree"]
        known = {item["path"] for item in tree if item.get("type") == "blob"}
        stages: dict[str, int] = {}
        total_started = time.perf_counter()

        started = time.perf_counter()
        file_tree = filter_tree(tree)
        stages["file_selection"] = int((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        read = await read_important_files(owner, name, ref, file_tree["important_files"])
        stages["file_content_fetch"] = int((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        structure = analyze_structure(file_tree["folders"], file_tree["important_files"], read["files"])
        stages["structure_analysis"] = int((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        imports = analyze_imports(read["files"], known_paths=known)
        stages["import_analysis"] = int((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        flow = build_execution_flow(read["files"], imports, structure, known)
        rerank_important_files(file_tree["important_files"], read["files"], imports, structure, flow)
        analyze_tech_stack(read["files"])
        stages["flow_ranking_stack"] = int((time.perf_counter() - started) * 1000)

        row = {
            "repo": repo,
            "tree_files": file_tree["total_files"],
            "selected_files": len(read["selected_paths"]),
            "read_files": len(read["files"]),
            "skipped_files": len(read["skipped"]),
            "stages_ms": stages,
            "total_ingestion_ms": int((time.perf_counter() - total_started) * 1000),
        }
        rows.append(row)
        print(repo, row["total_ingestion_ms"], stages["file_content_fetch"], flush=True)

    totals = [row["total_ingestion_ms"] for row in rows]
    file_reads = [row["stages_ms"]["file_content_fetch"] for row in rows]
    sorted_totals = sorted(totals)
    p95_index = max(0, min(len(sorted_totals) - 1, round(0.95 * len(sorted_totals) + 0.5) - 1))
    stage_names = rows[0]["stages_ms"].keys()
    summary = {
        "repositories_tested": len(rows),
        "mode": "live GitHub raw-file ingestion; no LLM; no indexing",
        "average_ingestion_ms": round(statistics.fmean(totals)),
        "p50_ingestion_ms": round(statistics.median(totals)),
        "p95_ingestion_ms": sorted_totals[p95_index],
        "average_file_content_fetch_ms": round(statistics.fmean(file_reads)),
        "max_file_content_fetch_ms": max(file_reads),
        "average_stages_ms": {
            stage: round(statistics.fmean(row["stages_ms"][stage] for row in rows))
            for stage in stage_names
        },
        "total_read_files": sum(row["read_files"] for row in rows),
    }
    artifact = {
        "label": label,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "repositories": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{label}.json"
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    asyncio.run(run("maximum_quality_live_ingestion"))
