"""Benchmark old and evidence-backed architecture graphs on pinned repositories."""

from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers import file_reader as file_reader_module
from app.analyzers.architecture_map import build_architecture_map
from app.analyzers.evidence_architecture_graph import (
    HARD_MAX_GRAPH_EDGES,
    HARD_MAX_GRAPH_NODES,
    build_evidence_architecture_graph,
    evidence_architecture_graph_summary,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.tech_stack import analyze_tech_stack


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
EXPECTED_LABEL_TOKENS = {
    "nextjs/saas-starter": ("route", "auth", "database", "stripe"),
    "fastapi/full-stack-fastapi-template": ("api", "auth", "crud", "database"),
    "vitejs/vite": ("cli", "server", "plugin", "build", "config", "transform", "module graph"),
    "psf/requests": ("public request", "session", "transport"),
    "pallets/click": ("public click", "decorator", "parser", "parameter", "terminal", "command and context"),
}


def _tree_path(repo: str, ref: str) -> Path:
    return TREE_DIR / f"{repo.replace('/', '__')}__{ref}.json"


def _cache_path(ref: str, path: str) -> Path:
    return CONTENT_DIR / ref / f"{hashlib.sha256(path.encode('utf-8')).hexdigest()}.json"


def _edge_row(edge: dict, nodes: dict[str, dict], relationships: dict[str, dict]) -> dict:
    evidence = [relationships[evidence_id] for evidence_id in edge["evidence_ids"]]
    return {
        "source": nodes[edge["source_node_id"]]["label"],
        "target": nodes[edge["target_node_id"]]["label"],
        "relationship_type": edge["relationship_type"],
        "label": edge["label"],
        "evidence_ids": edge["evidence_ids"],
        "source_lines": [
            f"{item['source_file']}:{item['source_line']}" for item in evidence
        ],
        "direct": edge["direct"],
        "confidence": edge["confidence"],
        "principal_flow_ids": edge["principal_flow_ids"],
    }


async def evaluate() -> dict:
    resolved = {
        item["repo"]: item
        for item in json.loads(RESOLVED.read_text(encoding="utf-8"))
    }
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    try:
        for repo in AUDIT_REPOSITORIES:
            ref = resolved[repo]["ref"]
            tree = json.loads(_tree_path(repo, ref).read_text(encoding="utf-8"))["tree"]
            known = {item["path"] for item in tree if item.get("type") == "blob"}
            candidates = {
                item["path"]: int(item.get("size") or 0)
                for item in tree
                if item.get("type") == "blob"
            }
            file_tree = filter_tree(tree)

            async def cached_content(owner: str, name: str, branch: str, path: str) -> dict:
                del owner, name, branch
                cache = _cache_path(ref, path)
                if not cache.exists():
                    return {"ok": False, "skip_reason": "cache_miss", "size": 0}
                return json.loads(cache.read_text(encoding="utf-8"))

            file_reader_module.fetch_file_content = cached_content
            owner, name = repo.split("/", 1)
            read = await read_important_files(
                owner,
                name,
                ref,
                file_tree["important_files"],
                candidate_files=candidates,
                folders=file_tree["folders"],
            )
            ir = build_evidence_ir(
                read["files"],
                selection_details=read["selection_details"],
                known_paths=known,
            )
            semantic = build_semantic_architecture(ir)
            graph = build_evidence_architecture_graph(semantic, ir)
            value = graph.to_dict()
            graph_summary = evidence_architecture_graph_summary(graph)

            raw_imports = analyze_imports(read["files"], known_paths=known)
            structure = analyze_structure(
                file_tree["folders"],
                file_tree["important_files"],
                read["files"],
            )
            tech_stack = analyze_tech_stack(read["files"])
            old_graph = build_architecture_map(
                important_files=file_tree["important_files"],
                tech_stack=tech_stack,
                structure=structure,
                import_relationships=raw_imports,
            )

            node_by_id = {item["node_id"]: item for item in value["nodes"]}
            relationship_by_id = {
                item.evidence_id: {
                    "source_file": item.source_file,
                    "source_line": item.source_line,
                }
                for item in ir.relationships
            }
            component_names = {
                item.component_id: item.name for item in semantic.components
            }
            all_labels = " ".join(
                f"{item['label']} {item['responsibility']}".lower()
                for item in value["nodes"]
            )
            expected_tokens = EXPECTED_LABEL_TOKENS[repo]
            expected_coverage = sum(token in all_labels for token in expected_tokens)
            row = {
                "repo": repo,
                "ref": ref,
                "selected_files": len(read["selected_paths"]),
                "invalid_selected_paths": sorted(set(read["selected_paths"]) - known),
                "phase2_validation_errors": ir.validation_errors,
                "phase3_validation_errors": semantic.validation_errors,
                "old_graph": {
                    "node_count": len(old_graph["nodes"]),
                    "edge_count": len(old_graph["edges"]),
                    "node_type_diversity": len(
                        {item["type"] for item in old_graph["nodes"]}
                    ),
                    "nodes": [item["label"] for item in old_graph["nodes"]],
                    "edges": [
                        {
                            "source": item["source"],
                            "target": item["target"],
                            "relationship": item["relationship"],
                        }
                        for item in old_graph["edges"]
                    ],
                    "phase2_evidence_id_coverage_percentage": 0.0,
                },
                "new_graph": {
                    "node_count": graph_summary["node_count"],
                    "edge_count": graph_summary["edge_count"],
                    "node_type_diversity": graph_summary["node_type_diversity"],
                    "principal_flow_coverage_percentage": round(
                        graph_summary["principal_flow_coverage_rate"] * 100, 2
                    ),
                    "edge_evidence_coverage_percentage": round(
                        graph_summary["edge_evidence_coverage_rate"] * 100, 2
                    ),
                    "direct_edges": graph_summary["direct_edge_count"],
                    "inferred_edges": graph_summary["inferred_edge_count"],
                    "unsupported_edges": graph_summary["unsupported_edge_count"],
                    "duplicate_or_noisy_nodes_removed": (
                        value["pruning"]["duplicate_nodes_collapsed"]
                        + value["pruning"]["low_value_nodes_pruned"]
                    ),
                    "duplicate_or_noisy_edges_removed": (
                        value["pruning"]["duplicate_edges_collapsed"]
                        + value["pruning"]["low_value_edges_pruned"]
                    ),
                    "disconnected_but_valid_components": [
                        component_names.get(component_id, component_id)
                        for component_id in value[
                            "disconnected_valid_component_ids"
                        ]
                    ],
                    "missing_architecture": value[
                        "missing_architecture_evidence"
                    ],
                    "groups": [
                        {
                            "label": item["label"],
                            "type": item["type"],
                            "node_count": len(item["node_ids"]),
                        }
                        for item in value["groups"]
                    ],
                    "nodes": [
                        {
                            "id": item["node_id"],
                            "type": item["type"],
                            "label": item["label"],
                            "principal_flow_count": len(
                                item["principal_flow_ids"]
                            ),
                            "evidence_count": len(item["evidence_ids"]),
                            "confidence": item["confidence"],
                        }
                        for item in value["nodes"]
                    ],
                    "edges": [
                        _edge_row(item, node_by_id, relationship_by_id)
                        for item in value["edges"]
                    ],
                    "principal_flows": [
                        {
                            "name": item["name"],
                            "coverage_percentage": round(
                                item["coverage"] * 100, 2
                            ),
                            "visible_nodes": [
                                node_by_id[node_id]["label"]
                                for node_id in item["node_ids"]
                            ],
                            "visible_edge_count": len(item["edge_ids"]),
                            "collapsed_transition_count": len(
                                item["collapsed_evidence_ids"]
                            ),
                            "confidence": item["confidence"],
                        }
                        for item in value["principal_flows"]
                    ],
                    "pruning": value["pruning"],
                    "validation_errors": value["validation_errors"],
                    "expected_concept_coverage": {
                        "covered": expected_coverage,
                        "total": len(expected_tokens),
                        "missing": [
                            token for token in expected_tokens if token not in all_labels
                        ],
                    },
                },
            }
            rows.append(row)
            print(
                f"{repo}: old={row['old_graph']['node_count']}n/"
                f"{row['old_graph']['edge_count']}e new="
                f"{row['new_graph']['node_count']}n/"
                f"{row['new_graph']['edge_count']}e flow="
                f"{row['new_graph']['principal_flow_coverage_percentage']:.2f}% "
                f"unsupported={row['new_graph']['unsupported_edges']}",
                flush=True,
            )
    finally:
        file_reader_module.fetch_file_content = original_fetch

    architecture_signatures = {
        row["repo"]: (
            tuple(item["label"] for item in row["new_graph"]["nodes"]),
            tuple(
                (item["source"], item["relationship_type"], item["target"])
                for item in row["new_graph"]["edges"]
            ),
        )
        for row in rows
        if row["repo"] in {"vitejs/vite", "psf/requests", "pallets/click"}
    }
    summary = {
        "repositories_tested": len(rows),
        "maximum_selected_files": max(row["selected_files"] for row in rows),
        "invalid_selected_paths": sum(
            len(row["invalid_selected_paths"]) for row in rows
        ),
        "phase2_validation_errors": sum(
            len(row["phase2_validation_errors"]) for row in rows
        ),
        "phase3_validation_errors": sum(
            len(row["phase3_validation_errors"]) for row in rows
        ),
        "old_graph_nodes": sum(row["old_graph"]["node_count"] for row in rows),
        "old_graph_edges": sum(row["old_graph"]["edge_count"] for row in rows),
        "new_graph_nodes": sum(row["new_graph"]["node_count"] for row in rows),
        "new_graph_edges": sum(row["new_graph"]["edge_count"] for row in rows),
        "maximum_new_graph_nodes": max(
            row["new_graph"]["node_count"] for row in rows
        ),
        "maximum_new_graph_edges": max(
            row["new_graph"]["edge_count"] for row in rows
        ),
        "average_principal_flow_coverage_percentage": round(
            sum(
                row["new_graph"]["principal_flow_coverage_percentage"]
                for row in rows
            )
            / len(rows),
            2,
        ),
        "edge_evidence_coverage_percentage": round(
            sum(row["new_graph"]["edge_evidence_coverage_percentage"] for row in rows)
            / len(rows),
            2,
        ),
        "direct_edges": sum(row["new_graph"]["direct_edges"] for row in rows),
        "inferred_edges": sum(row["new_graph"]["inferred_edges"] for row in rows),
        "unsupported_edges": sum(
            row["new_graph"]["unsupported_edges"] for row in rows
        ),
        "repositories_with_all_expected_concepts": sum(
            not row["new_graph"]["expected_concept_coverage"]["missing"]
            for row in rows
        ),
        "specialized_nonidentical_graphs": (
            len(set(architecture_signatures.values()))
            == len(architecture_signatures)
        ),
        "additional_llm_calls": 0,
    }
    summary["evidence_architecture_graph_gate"] = (
        summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["invalid_selected_paths"] == 0
        and summary["phase2_validation_errors"] == 0
        and summary["phase3_validation_errors"] == 0
        and summary["maximum_new_graph_nodes"] <= HARD_MAX_GRAPH_NODES
        and summary["maximum_new_graph_edges"] <= HARD_MAX_GRAPH_EDGES
        and summary["average_principal_flow_coverage_percentage"] == 100.0
        and summary["edge_evidence_coverage_percentage"] == 100.0
        and summary["inferred_edges"] == 0
        and summary["unsupported_edges"] == 0
        and summary["repositories_with_all_expected_concepts"] == len(rows)
        and summary["specialized_nonidentical_graphs"]
        and summary["additional_llm_calls"] == 0
    )
    artifact = {
        "content_mode": "cache-only-offline-no-llm",
        "summary": summary,
        "repositories": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "evidence_architecture_graph_phase4.json"
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    asyncio.run(evaluate())
