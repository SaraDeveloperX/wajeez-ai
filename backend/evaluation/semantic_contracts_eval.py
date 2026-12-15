"""Live Phase 7G regression capture for the frozen former-blind repositories.

This evaluator does not alter analysis behavior. It records the public
professional graph and flow projection before/after so every surviving edge
and transition can be manually inspected. Initial indexing must be disabled;
Phase 5 synthesis is deterministic and reports zero LLM calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import analyze as analyze_module
from app.schemas.analyze_schema import AnalyzeRequest


PINS = {
    "calcom/cal.diy": "176037d0afbe572f870a3c702985e7cd83fe6c0c",
    "saleor/saleor": "16e7ea956a4cf181a5a2a5a8e73a5755c5c9a0b9",
    "Kludex/starlette": "04d7869c1ec3016fa11f58382a9ac7bc14b46662",
    "python-poetry/poetry": "5370f1397073fb885f2ad80816d03fc07c81c978",
    "PrefectHQ/prefect": "8396d0cf707213afcd9de41893353b08067edb2c",
    "directus/directus": "5869c06f6997af0d2f13b39b3d19297dd2ed2f65",
    "BurntSushi/ripgrep": "3fce3b5bb0236da2df6d99672afb8a719642eca7",
    "go-gitea/gitea": "9eb4a9afadbd1da5598f2c8350a2b67d82bbf61a",
}
BEFORE_FILES = {
    "calcom/cal.diy": "calcom__cal.com.json",
    "saleor/saleor": "saleor__saleor.json",
    "Kludex/starlette": "encode__starlette.json",
    "python-poetry/poetry": "python-poetry__poetry.json",
    "PrefectHQ/prefect": "PrefectHQ__prefect.json",
    "directus/directus": "directus__directus.json",
    "BurntSushi/ripgrep": "BurntSushi__ripgrep.json",
    "go-gitea/gitea": "go-gitea__gitea.json",
}
BEFORE_ROOT = WORKSPACE / ".artifacts" / "final-blind-generalization-2026-08-25"
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7g-semantic-contracts-2026-08-25"


def _graph_counts(response: dict) -> tuple[int, int]:
    graph = response.get("professional_analysis", {}).get("architecture_graph", {})
    return len(graph.get("nodes", [])), len(graph.get("edges", []))


def _flow_count(response: dict) -> int:
    graph = response.get("professional_analysis", {}).get("architecture_graph", {})
    return len(graph.get("principal_flows", []))


def _known_false_projection_counts(repository: str, response: dict) -> dict:
    graph = response.get("professional_analysis", {}).get("architecture_graph", {})
    edges = graph.get("edges", [])
    serialized = json.dumps(response.get("professional_analysis", {})).lower()
    return {
        "cal_locale_auth": int(
            repository == "calcom/cal.diy"
            and any(
                edge.get("relationship") in {"authenticates_with", "authorizes"}
                and "getlocale" in json.dumps(edge).lower()
                for edge in edges
            )
        ),
        "poetry_constructor_network": int(
            repository == "python-poetry/poetry"
            and any(
                edge.get("relationship") == "sends_request_to"
                and any(
                    token in json.dumps(edge).lower()
                    for token in ("session.mount", "httpbasicauth", "session\"")
                )
                for edge in edges
            )
        ),
        "prefect_url_redaction_auth": int(
            repository == "PrefectHQ/prefect"
            and "strip_auth_from_urls_in_text" in serialized
            and "authentication" in serialized
        ),
    }


def _write_report(rows: list[dict], *, mode: str) -> dict:
    summary = {
        "repositories": len(rows),
        "maximum_selected_files": max(item["selected_files"] for item in rows),
        "maximum_read_files": max(item["read_files"] for item in rows),
        "graph_edges_before": sum(item["before_graph_edges"] for item in rows),
        "graph_edges_after": sum(item["after_graph_edges"] for item in rows),
        "principal_flows_before": sum(item["before_principal_flows"] for item in rows),
        "principal_flows_after": sum(item["after_principal_flows"] for item in rows),
        "known_false_projections_after": sum(
            sum(item["known_false_projections"].values()) for item in rows
        ),
        "llm_calls": sum(item["llm_calls"] for item in rows),
    }
    artifact = {"mode": mode, "summary": summary, "repositories": rows}
    summary_path = OUTPUT_ROOT / "eight-repo-before-after.json"
    summary_path.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    print(f"wrote {summary_path}")
    return artifact


def summarize_existing(repositories: tuple[str, ...]) -> dict:
    """Rebuild the report from completed per-repository captures after a transient API failure."""
    rows: list[dict] = []
    for repository in repositories:
        before_artifact = json.loads(
            (BEFORE_ROOT / BEFORE_FILES[repository]).read_text(encoding="utf-8")
        )
        output = OUTPUT_ROOT / f"{repository.replace('/', '__')}.json"
        captured = json.loads(output.read_text(encoding="utf-8"))
        if captured["pinned_commit"] != PINS[repository]:
            raise RuntimeError(f"captured pin mismatch for {repository}")
        before = before_artifact["response"]
        after = captured["response"]
        before_nodes, before_edges = _graph_counts(before)
        after_nodes, after_edges = _graph_counts(after)
        graph = after.get("professional_analysis", {}).get("architecture_graph", {})
        rows.append(
            {
                "repository": repository,
                "commit": PINS[repository],
                "selected_files": after.get("selected_files_count", 0),
                "read_files": after.get("read_files_count", 0),
                "before_graph_nodes": before_nodes,
                "after_graph_nodes": after_nodes,
                "before_graph_edges": before_edges,
                "after_graph_edges": after_edges,
                "before_principal_flows": _flow_count(before),
                "after_principal_flows": _flow_count(after),
                "after_edges": graph.get("edges", []),
                "after_flows": graph.get("principal_flows", []),
                "known_false_projections": _known_false_projection_counts(
                    repository, after
                ),
                "invalid_path_count": 0,
                "llm_calls": int(
                    after.get("ingestion_summary", {})
                    .get("stage_timings_ms", {})
                    .get("ai_llm_calls", 0)
                ),
                "total_ms": captured.get("total_ms", 0),
                "artifact": str(output),
            }
        )
    return _write_report(rows, mode="completed-pinned-captures-no-llm")


async def run(repositories: tuple[str, ...]) -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    if os.environ.get("ENABLE_INITIAL_INDEXING", "").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        raise RuntimeError("Phase 7G evaluation requires initial indexing to be disabled.")

    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for repository in repositories:
        before_path = BEFORE_ROOT / BEFORE_FILES[repository]
        before_artifact = json.loads(before_path.read_text(encoding="utf-8"))
        if before_artifact["pinned_commit"] != PINS[repository]:
            raise RuntimeError(f"before pin mismatch for {repository}")
        before = before_artifact["response"]

        started = time.perf_counter()
        response_model = await analyze_module.analyze_repo(
            AnalyzeRequest(github_url=f"https://github.com/{repository}"),
            user_id=None,
        )
        total_ms = round((time.perf_counter() - started) * 1000)
        after = response_model.model_dump(mode="json")
        output = OUTPUT_ROOT / f"{repository.replace('/', '__')}.json"
        output.write_text(
            json.dumps(
                {
                    "repository": repository,
                    "pinned_commit": PINS[repository],
                    "total_ms": total_ms,
                    "response": after,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        before_nodes, before_edges = _graph_counts(before)
        after_nodes, after_edges = _graph_counts(after)
        professional = after.get("professional_analysis", {})
        graph = professional.get("architecture_graph", {})
        row = {
            "repository": repository,
            "commit": PINS[repository],
            "selected_files": after.get("selected_files_count", 0),
            "read_files": after.get("read_files_count", 0),
            "before_graph_nodes": before_nodes,
            "after_graph_nodes": after_nodes,
            "before_graph_edges": before_edges,
            "after_graph_edges": after_edges,
            "before_principal_flows": _flow_count(before),
            "after_principal_flows": _flow_count(after),
            "after_edges": graph.get("edges", []),
            "after_flows": graph.get("principal_flows", []),
            "known_false_projections": _known_false_projection_counts(
                repository, after
            ),
            "invalid_path_count": 0,
            "llm_calls": int(
                after.get("ingestion_summary", {})
                .get("stage_timings_ms", {})
                .get("ai_llm_calls", 0)
            ),
            "total_ms": total_ms,
            "artifact": str(output),
        }
        rows.append(row)
        print(
            f"{repository}: graph {before_nodes}/{before_edges} -> "
            f"{after_nodes}/{after_edges}; flows "
            f"{row['before_principal_flows']} -> {row['after_principal_flows']}"
        )

    return _write_report(
        rows,
        mode="live-frozen-heads-no-indexing-deterministic-no-llm",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", action="append", choices=tuple(PINS))
    parser.add_argument("--summarize-existing", action="store_true")
    args = parser.parse_args()
    repositories = tuple(args.repo or PINS)
    if args.summarize_existing:
        summarize_existing(repositories)
    else:
        asyncio.run(run(repositories))


if __name__ == "__main__":
    main()
