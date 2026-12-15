"""Validate the concise Phase 6 public contract for the five pinned repositories."""

from __future__ import annotations

import json
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
PHASE5_PATH = Path(__file__).with_name("results") / "unified_analysis_phase5.json"
OUTPUT_PATH = Path(__file__).with_name("results") / "professional_results_phase6.json"
FIXTURE_PATH = (
    WORKSPACE
    / ".artifacts"
    / "phase6-professional-results"
    / "five-repo-results.json"
)
FORBIDDEN_PUBLIC_KEYS = {
    "evidence_ids",
    "evidence_registry",
    "relationships",
    "validation_errors",
    "rank_score",
    "score",
}


def _walk_keys(value: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys.update(_walk_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.update(_walk_keys(item))
    return keys


def _fixture(row: dict) -> dict:
    owner, repo = row["repo"].split("/", 1)
    public = row["public_projection"]
    professional = public["professional_analysis"]
    important_paths = [item["path"] for item in professional["important_files"]]
    questions = [item["question"] for item in professional["suggested_questions"]]
    return {
        "owner": owner,
        "repo": repo,
        "status": "valid",
        "analysis_mode": "standard",
        "tree_count": row["selected_files"],
        "selected_files_count": row["selected_files"],
        "read_files_count": row["read_files"],
        "skipped_files_count": row["selected_files"] - row["read_files"],
        "coverage_notes": [],
        "metadata": {
            "name": repo,
            "full_name": row["repo"],
            "description": professional["project_brief"]["behavior"],
            "language": None,
            "private": False,
            "stars": 0,
            "forks": 0,
            "open_issues_count": 0,
            "default_branch": "pinned audit ref",
            "html_url": f"https://github.com/{row['repo']}",
            "created_at": None,
            "updated_at": None,
        },
        "file_tree": {
            "total_files": row["selected_files"],
            "analyzed_files": row["read_files"],
            "ignored_files_count": 0,
            "folders": [],
            "important_files": important_paths,
        },
        "important_files_content": [],
        "important_file_details": public["important_file_details"],
        "tech_stack": public["tech_stack"],
        "structure": None,
        "import_relationships": [],
        "graph_json": None,
        "ai_analysis": public["ai_analysis"],
        "reading_path": [],
        "warnings": [],
        "project_brief": public["project_brief"],
        "start_here": public["start_here"],
        "architecture_map": {"summary": "", "nodes": [], "edges": []},
        "ask_wajeez": {
            "repo_full_name": row["repo"],
            "grounding": "analysis_context",
            "indexed_chunks": 0,
            "suggested_questions": questions,
        },
        "appendix": None,
        "professional_analysis": professional,
    }


def evaluate() -> dict:
    phase5 = json.loads(PHASE5_PATH.read_text(encoding="utf-8"))
    rows: list[dict] = []
    fixtures: dict[str, dict] = {}
    signatures: set[tuple] = set()
    for source in phase5["repositories"]:
        professional = source["public_projection"]["professional_analysis"]
        graph = professional["architecture_graph"]
        edges = graph["edges"]
        evidence_references = [
            reference
            for edge in edges
            for reference in edge.get("evidence", [])
        ]
        keys = _walk_keys(professional)
        important_paths = [item["path"] for item in professional["important_files"]]
        internal_important_paths = [
            item["path"] for item in source["after_outputs"]["important_files"]
        ]
        flow_ids = {flow["id"] for flow in graph["principal_flows"]}
        flow_edges = {
            edge_id
            for flow in graph["principal_flows"]
            for edge_id in flow["edge_ids"]
        }
        edge_ids = {edge["id"] for edge in edges}
        signature = (
            professional["profile"],
            tuple(sorted({node["type"] for node in graph["nodes"]})),
            tuple(sorted({edge["relationship"] for edge in edges})),
        )
        signatures.add(signature)
        row = {
            "repo": source["repo"],
            "profile": professional["profile"],
            "node_count": len(graph["nodes"]),
            "edge_count": len(edges),
            "principal_flow_count": len(graph["principal_flows"]),
            "concern_types": [item["type"] for item in professional["concerns"]],
            "technology_role_count": len(professional["technology_roles"]),
            "important_file_count": len(important_paths),
            "reading_plan_count": len(professional["reading_plan"]),
            "suggested_question_count": len(professional["suggested_questions"]),
            "important_files_match_phase5": important_paths == internal_important_paths,
            "all_edges_have_evidence": bool(edges)
            and all(edge.get("evidence") for edge in edges),
            "all_edge_evidence_has_path": all(
                reference.get("path") for reference in evidence_references
            ),
            "unsupported_or_raw_keys": sorted(keys.intersection(FORBIDDEN_PUBLIC_KEYS)),
            "principal_flow_edges_valid": flow_edges.issubset(edge_ids),
            "principal_flow_ids_unique": len(flow_ids) == len(graph["principal_flows"]),
            "limitations": professional["limitations"],
            "confidence": professional["confidence"],
            "public_payload_bytes": len(
                json.dumps(professional, separators=(",", ":")).encode("utf-8")
            ),
        }
        row["passed"] = (
            row["important_files_match_phase5"]
            and row["all_edges_have_evidence"]
            and row["all_edge_evidence_has_path"]
            and not row["unsupported_or_raw_keys"]
            and row["principal_flow_edges_valid"]
            and row["principal_flow_ids_unique"]
            and 1 <= row["principal_flow_count"] <= 3
            and row["node_count"] <= 24
            and row["edge_count"] <= 40
            and row["suggested_question_count"] > 0
        )
        rows.append(row)
        fixtures[source["repo"]] = _fixture(source)

    summary = {
        "repositories_tested": len(rows),
        "repositories_passed": sum(item["passed"] for item in rows),
        "unsupported_public_relationships": sum(
            not item["all_edges_have_evidence"] for item in rows
        ),
        "raw_ir_keys_exposed": sum(
            len(item["unsupported_or_raw_keys"]) for item in rows
        ),
        "important_file_mismatches": sum(
            not item["important_files_match_phase5"] for item in rows
        ),
        "distinct_repository_signatures": len(signatures),
        "additional_llm_calls": 0,
        "phase5_gate_preserved": phase5["summary"]["unified_analysis_gate"],
    }
    summary["professional_results_gate"] = (
        summary["repositories_passed"] == len(rows)
        and summary["unsupported_public_relationships"] == 0
        and summary["raw_ir_keys_exposed"] == 0
        and summary["important_file_mismatches"] == 0
        and summary["distinct_repository_signatures"] == len(rows)
        and summary["additional_llm_calls"] == 0
        and summary["phase5_gate_preserved"]
    )
    artifact = {
        "content_mode": "cache-only-offline-no-llm",
        "summary": summary,
        "repositories": rows,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE_PATH.write_text(json.dumps(fixtures, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {OUTPUT_PATH}")
    print(f"wrote {FIXTURE_PATH}")
    return artifact


if __name__ == "__main__":
    evaluate()
