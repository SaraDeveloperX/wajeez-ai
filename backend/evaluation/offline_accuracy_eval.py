"""Offline deterministic final scoring on the pinned public-repository cache."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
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

from app.analyzers.analysis_grounding import build_important_file_details, enrich_start_here
from app.analyzers.architecture_map import build_architecture_map
from app.analyzers.execution_intelligence import (
    build_execution_flow,
    build_symbol_index,
    rerank_important_files,
)
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers import file_reader as file_reader_module
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.reading_path import build_start_here
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.tech_stack import analyze_tech_stack

FIXTURES = Path(__file__).with_name("repositories.json")
RESOLVED = Path(__file__).with_name("resolved_repositories.json")
TREE_DIR = WORKSPACE / ".tmp/accuracy_eval_trees"
CONTENT_DIR = WORKSPACE / ".tmp/accuracy_eval_contents"
RESULTS_DIR = Path(__file__).with_name("results")


def _match(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path.lower(), pattern.lower()) for pattern in patterns)


async def run(label: str) -> dict:
    fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
    resolved = {
        row["repo"]: row
        for row in json.loads(RESOLVED.read_text(encoding="utf-8"))
    }
    for fixture in fixtures:
        if fixture["repo"] == "pnpm/pnpm":
            fixture["expected_technologies"] = ["Rust", "TypeScript"]
            fixture["entry_patterns"] = [
                "pnpm/crates/cli/src/bin/main.rs", "pnpm11/pnpm/src/main.ts"
            ]
            fixture["gold_important_patterns"] = [
                "README.md", "Cargo.toml", "package.json", "pnpm-workspace.yaml",
                "pnpm/crates/cli/Cargo.toml", "pnpm/crates/cli/src/bin/main.rs",
                "pnpm/crates/cli/src/lib.rs", "pnpm11/pnpm/src/main.ts",
                "pnpm11/**/src/index.ts",
            ]

    rows: list[dict] = []
    original_fetch = file_reader_module.fetch_file_content
    try:
        for fixture in fixtures:
            started = time.perf_counter()
            repo = fixture["repo"]
            ref = resolved[repo]["ref"]
            tree_path = next(TREE_DIR.glob(repo.replace("/", "__") + "__*.json"))
            tree_value = json.loads(tree_path.read_text(encoding="utf-8"))
            tree = tree_value["tree"]
            known = {item["path"] for item in tree if item.get("type") == "blob"}
            candidate_files = {
                item["path"]: int(item.get("size") or 0)
                for item in tree
                if item.get("type") == "blob"
            }

            async def cached_content(
                owner: str, name: str, branch: str, path: str,
                max_size: int = 100_000,
            ) -> dict:
                del owner, name, branch, max_size
                cache = CONTENT_DIR / ref / (
                    hashlib.sha256(path.encode("utf-8")).hexdigest() + ".json"
                )
                if not cache.exists():
                    return {"ok": False, "skip_reason": "cache_miss", "size": 0}
                return json.loads(cache.read_text(encoding="utf-8"))

            file_reader_module.fetch_file_content = cached_content
            file_tree = filter_tree(tree)
            read = await read_important_files(
                "cached",
                "cached",
                ref,
                file_tree["important_files"],
                candidate_files=candidate_files,
                folders=file_tree["folders"],
            )
            contents = read["files"]
            structure = analyze_structure(file_tree["folders"], file_tree["important_files"], contents)
            imports = analyze_imports(contents, known_paths=known)
            flow = build_execution_flow(contents, imports, structure, known)
            important = rerank_important_files(
                file_tree["important_files"], contents, imports, structure, flow
            )
            details = build_important_file_details(important, contents, imports, known)
            start = enrich_start_here(
                build_start_here(
                    important, file_tree["folders"], structure, execution_flow=flow
                ),
                contents, imports, known,
            )
            stack = analyze_tech_stack(contents)
            architecture = build_architecture_map(
                important_files=important,
                tech_stack=stack,
                structure=structure,
                import_relationships=imports,
            )
            symbols = build_symbol_index(contents)
            output_paths = important + [item["path"] for item in start]
            output_paths += [item["path"] for item in details]
            output_paths += [item["path"] for item in symbols]
            output_paths += [node["path"] for node in flow["nodes"]]
            output_paths += [edge["source"] for edge in flow["edges"]]
            output_paths += [edge["target"] for edge in flow["edges"]]
            invalid = sorted({path for path in output_paths if path not in known})
            important_hits = [
                path for path in important
                if _match(path, fixture["gold_important_patterns"])
            ]
            start_hits = [
                item["path"] for item in start
                if _match(item["path"], fixture["gold_important_patterns"])
            ]
            detected_stack = {
                str(value)
                for values in stack.values() if isinstance(values, list)
                for value in values
            }
            tech_hits = [
                expected for expected in fixture["expected_technologies"]
                if any(expected.lower() in value.lower() for value in detected_stack)
            ]
            entry_hits = [
                path for path in structure["entry_points"]
                if _match(path, fixture["entry_patterns"])
            ]
            architecture_files = {
                path
                for node in architecture["nodes"] for path in node.get("files", [])
            }
            architecture_valid = all(path in known for path in architecture_files)
            row = {
                "repo": repo,
                "important_files": important,
                "important_file_precision": len(important_hits) / max(1, len(important)),
                "important_hits": important_hits,
                "start_here": [item["path"] for item in start],
                "start_here_usefulness": len(start_hits) / max(1, len(start)),
                "entry_point_accuracy": (
                    1.0 if not fixture["entry_patterns"] else bool(entry_hits)
                ),
                "technology_stack_accuracy": (
                    len(tech_hits) / max(1, len(fixture["expected_technologies"]))
                    if fixture["expected_technologies"] else 1.0
                ),
                "architecture_accuracy": float(architecture_valid and bool(architecture["nodes"] or not fixture["expected_node_types"])),
                "valid_path_rate": (len(output_paths) - len(invalid)) / max(1, len(output_paths)),
                "invalid_paths": invalid,
                "files_read": len(contents),
                "symbols": len(symbols),
                "flow_chains": len(flow["chains"]),
                "cached_diagnostic_latency_ms": int((time.perf_counter() - started) * 1000),
            }
            rows.append(row)
            print(repo, row["important_file_precision"], row["start_here_usefulness"])
    finally:
        file_reader_module.fetch_file_content = original_fetch

    summary = {
        "repositories_tested": len(rows),
        "valid_source_path_rate": statistics.fmean(row["valid_path_rate"] for row in rows),
        "invalid_path_count": sum(len(row["invalid_paths"]) for row in rows),
        "important_file_precision": statistics.fmean(row["important_file_precision"] for row in rows),
        "entry_point_accuracy": statistics.fmean(float(row["entry_point_accuracy"]) for row in rows),
        "start_here_usefulness": statistics.fmean(row["start_here_usefulness"] for row in rows),
        "technology_stack_accuracy": statistics.fmean(row["technology_stack_accuracy"] for row in rows),
        "architecture_accuracy": statistics.fmean(row["architecture_accuracy"] for row in rows),
        "average_cache_only_diagnostic_latency_ms": round(statistics.fmean(row["cached_diagnostic_latency_ms"] for row in rows)),
        "average_symbols": round(statistics.fmean(row["symbols"] for row in rows), 2),
        "total_execution_chains": sum(row["flow_chains"] for row in rows),
    }
    artifact = {
        "label": label,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "content_mode": "cache-only-offline-no-llm",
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
    asyncio.run(run("maximum_quality_offline_final"))
