"""Phase 7I coverage/confidence evaluation over frozen regression repositories.

Repository-specific path judgments live only in this evaluator.  Product code
uses repository identity, manifests, anchors, and semantic evidence without
repository-name or path exceptions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from evaluation.anchor_first_understanding_eval import (
    PINS,
    _old_capture,
    evaluate as evaluate_phase7h_pipeline,
)


OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7i-coverage-aware-2026-08-27"

# Strict onboarding judgments established during the Phase 7H manual audit.
# They are evaluation labels only, never imported by analysis code.
ACCEPTED_IMPORTANT_FILES = {
    "calcom/cal.diy": {
        "README.md", "package.json", "apps/web/app/layout.tsx",
        "apps/web/app/page.tsx", "apps/web/components/security/TwoFactorAuthAPI.ts",
    },
    "saleor/saleor": {
        "README.md", "pyproject.toml", "saleor/urls.py", "saleor/graphql/views.py",
        "saleor/graphql/api.py", "saleor/settings.py", "saleor/core/auth.py",
        "saleor/core/views.py", "saleor/__main__.py",
    },
    "Kludex/starlette": {
        "README.md", "pyproject.toml", "starlette/routing.py", "starlette/applications.py",
        "starlette/_exception_handler.py", "starlette/concurrency.py",
        "starlette/convertors.py", "starlette/datastructures.py",
        "starlette/exceptions.py", "starlette/middleware/authentication.py",
    },
    "python-poetry/poetry": {
        "README.md", "pyproject.toml", "src/poetry/__main__.py",
        "src/poetry/console/application.py",
        "src/poetry/console/commands/installer_command.py",
        "src/poetry/console/command_loader.py",
        "src/poetry/console/commands/command.py",
        "src/poetry/console/commands/env_command.py",
        "src/poetry/utils/authenticator.py",
        "src/poetry/repositories/pypi_repository.py",
    },
    "PrefectHQ/prefect": {
        "README.md", "pyproject.toml", "src/prefect/__init__.py",
        "src/prefect/__main__.py", "src/prefect/cli/__init__.py",
    },
    "directus/directus": {"readme.md", "package.json", "api/src/server.ts"},
    "BurntSushi/ripgrep": {"README.md", "Cargo.toml", "crates/core/main.rs"},
    "go-gitea/gitea": {"README.md", "go.mod", "main.go", "cmd/main.go"},
}


def _before_confidence(repository: str) -> dict:
    professional = _old_capture(repository).get("response", {}).get("professional_analysis", {})
    return {
        "overall": professional.get("confidence"),
        "architecture": professional.get("architecture_summary", {}).get("confidence"),
        "graph_nodes": len(professional.get("architecture_graph", {}).get("nodes", [])),
        "graph_edges": len(professional.get("architecture_graph", {}).get("edges", [])),
    }


def _important_precision(repository: str, paths: list[str]) -> dict:
    accepted_set = ACCEPTED_IMPORTANT_FILES[repository]
    accepted = [path for path in paths if path in accepted_set]
    return {
        "accepted": len(accepted),
        "returned": len(paths),
        "precision": round(len(accepted) / max(1, len(paths)), 4),
        "accepted_paths": accepted,
        "ancillary_paths": [path for path in paths if path not in accepted_set],
    }


def _start_here_usefulness(row: dict) -> dict:
    steps = row.get("start_here_after", [])
    paths = [item["path"] for item in steps]
    anchors = {item["path"] for item in row.get("selected_primary_anchors", [])}
    orientation_first = bool(paths) and (
        Path(paths[0]).name.lower().startswith("readme")
        or Path(paths[0]).name.lower() in {"package.json", "pyproject.toml", "cargo.toml", "go.mod"}
    )
    anchor_position = next((index for index, path in enumerate(paths) if path in anchors), None)
    anchor_early = anchor_position is not None and anchor_position <= 2
    explicit_stop = any(
        "verified reading path stops here" in item.get("what_to_understand", "").lower()
        or "not verified" in item.get("what_to_understand", "").lower()
        or "not statically analyzed" in item.get("what_to_understand", "").lower()
        for item in steps
    )
    return {
        "paths": paths,
        "orientation_first": orientation_first,
        "primary_anchor_early": anchor_early,
        "honest_stop_when_partial": explicit_stop,
        "useful": bool(
            paths
            and orientation_first
            and (anchor_early or row.get("unsupported_language_limitations"))
        ),
    }


async def evaluate(repository: str) -> dict:
    row = await evaluate_phase7h_pipeline(repository)
    coverage = row.get("architecture_coverage") or {}
    important_paths = [item["path"] for item in row.get("important_files_after", [])]
    semantic_errors = row.get("semantic_validation_errors", [])
    graph_errors = row.get("graph_validation_errors", [])
    visible_edges = row.get("visible_graph_edges", [])
    audited = row.get("architectural_evidence_audit", [])
    unsupported_edges = len(graph_errors)
    unsupported_transitions = sum(
        1 for value in semantic_errors if "transition" in value.lower()
    )
    return {
        **row,
        "before_confidence": _before_confidence(repository),
        "important_files_manual": _important_precision(repository, important_paths),
        "start_here_manual": _start_here_usefulness(row),
        "expected_surfaces": coverage.get("applicable_surfaces", []),
        "verified_surfaces": coverage.get("verified_surfaces", []),
        "missing_surfaces": coverage.get("missing_surfaces", []),
        "evidence_confidence": coverage.get("evidence_confidence", "low"),
        "component_confidence": coverage.get("component_confidence", "low"),
        "repository_architecture_confidence": coverage.get("architecture_confidence", "low"),
        "repository_architecture_coverage": coverage.get("coverage", 0.0),
        "graph_repository_coverage": coverage.get("graph_coverage", 0.0),
        "principal_flow_repository_coverage": [
            {
                "flow_id": item["flow_id"],
                "transition_correctness": item["transition_correctness"],
                "local_completeness": item["local_completeness"],
                "repository_importance": item["repository_importance"],
                "repository_coverage": item["repository_coverage"],
                "anchor_aligned": item["anchor_aligned"],
            }
            for item in coverage.get("flow_coverage", [])
        ],
        "unsupported_graph_edges": unsupported_edges,
        "unsupported_flow_transitions": unsupported_transitions,
        "semantically_verified_visible_evidence": sum(
            item.get("semantic_state") == "semantically_verified" for item in audited
        ),
        "visible_evidence_count": len(audited),
        "visible_edge_count": len(visible_edges),
    }


async def run(repositories: tuple[str, ...]) -> dict:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    rows = await asyncio.gather(*(evaluate(repository) for repository in repositories))
    for row in rows:
        name = row["repository"].replace("/", "__") + ".json"
        (OUTPUT_ROOT / name).write_text(
            json.dumps(row, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    supported = [
        item for item in rows
        if not any(
            not track.get("supported_deep_analysis", False)
            for track in (item.get("architecture_coverage") or {}).get("runtime_tracks", [])
        )
    ]
    unsupported = [item for item in rows if item not in supported]
    total_accepted = sum(item["important_files_manual"]["accepted"] for item in rows)
    total_returned = sum(item["important_files_manual"]["returned"] for item in rows)
    summary = {
        "repositories": len(rows),
        "supported_repositories": len(supported),
        "unsupported_repositories": len(unsupported),
        "important_files_accepted": total_accepted,
        "important_files_returned": total_returned,
        "important_files_precision": round(total_accepted / max(1, total_returned), 4),
        "start_here_useful": sum(item["start_here_manual"]["useful"] for item in rows),
        "anchor_aligned_flows": sum(
            item["anchor_aligned"]
            for row in rows
            for item in row["principal_flow_repository_coverage"]
        ),
        "emitted_flows": sum(len(row["principal_flow_repository_coverage"]) for row in rows),
        "unsupported_graph_edges": sum(item["unsupported_graph_edges"] for item in rows),
        "unsupported_flow_transitions": sum(item["unsupported_flow_transitions"] for item in rows),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "max_selected_files": max(len(item.get("selected_files", [])) if isinstance(item.get("selected_files"), list) else int(item.get("selected_files", 0)) for item in rows),
        "unsupported_architecture_confidence_low": all(
            item["repository_architecture_confidence"] == "low" for item in unsupported
        ),
        "mean_repository_coverage_supported": round(
            statistics.mean(item["repository_architecture_coverage"] for item in supported), 4
        ) if supported else 0.0,
        "mean_graph_coverage_supported": round(
            statistics.mean(item["graph_repository_coverage"] for item in supported), 4
        ) if supported else 0.0,
        "llm_calls": sum(item.get("llm_calls", 0) for item in rows),
    }
    summary["passed"] = (
        summary["important_files_precision"] >= 0.9
        and summary["start_here_useful"] == len(rows)
        and summary["anchor_aligned_flows"] == summary["emitted_flows"]
        and summary["unsupported_graph_edges"] == 0
        and summary["unsupported_flow_transitions"] == 0
        and summary["invalid_paths"] == 0
        and summary["max_selected_files"] <= 30
        and summary["unsupported_architecture_confidence_low"]
        and summary["llm_calls"] == 0
    )
    payload = {"summary": summary, "repositories": rows}
    (OUTPUT_ROOT / "summary.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return payload


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("repositories", nargs="*", choices=tuple(PINS))
    args = parser.parse_args()
    payload = asyncio.run(run(tuple(args.repositories) or tuple(PINS)))
    print(json.dumps(payload["summary"], indent=2))


if __name__ == "__main__":
    main()
