"""Offline Phase 7A safety regression on the seven exact blind-evaluation pins."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import build_unified_professional_analysis


PHASE7_ROOT = WORKSPACE / ".artifacts" / "phase7-blind-quality-2026-08-24"
BASELINE_PATH = PHASE7_ROOT / "pipeline-results.json"
SOURCE_ROOT = PHASE7_ROOT / "pinned-sources"
TREE_ROOT = PHASE7_ROOT / "tree-paths"
OUTPUT_PATH = (
    WORKSPACE
    / ".artifacts"
    / "phase7a-generalization-safety-2026-08-24"
    / "seven-repo-regression.json"
)
PINS = {
    "formbricks/formbricks": "b66c1dd978af618a0e402bd3343b456bed68594c",
    "pretix/pretix": "58f331ba1fecadb80584270460cb1308bb052c52",
    "dbt-labs/dbt-core": "4d2184ff357dbf54c8555e58c024ebe6ff956854",
    "encode/httpx": "b5addb64f0161ff6bfe94c124ef76f6a1fba5254",
    "medusajs/medusa": "2c49f5f074965b1bab373eddbc4ea61821401223",
    "charmbracelet/gum": "4d089f95507708a71f64dacfe7ca513219dd5267",
    "getsentry/relay": "6fbf0923add8368ec8762fe630c5731075eaf9e2",
}
PRETIX_REJECTED_HANDLERS = {
    "add_items_to_cart",
    "apply_voucher",
    "cancel_event",
    "clear_cart",
    "extend_cart_reservation",
    "remove_cart_position",
    "set_cart_addons",
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _raw_files(repository: str, baseline: dict) -> tuple[list[dict], set[str]]:
    source_dir = SOURCE_ROOT / _slug(repository)
    raw: list[dict] = []
    for item in baseline["response"]["important_files_content"]:
        path = item["path"]
        disk_path = source_dir.joinpath(*path.split("/"))
        raw.append(
            {
                "path": path,
                "language_hint": item.get("language_hint"),
                "content": disk_path.read_text(encoding="utf-8", errors="replace"),
            }
        )
    known_paths = {
        line.strip()
        for line in (TREE_ROOT / f"{_slug(repository)}.txt").read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    }
    return raw, known_paths


def _known_false_classifier(relationship) -> bool:
    text = " ".join(
        value.lower()
        for value in (
            relationship.source_file,
            relationship.source_symbol or "",
            relationship.target_file or "",
            relationship.target_symbol or "",
            relationship.evidence_text,
        )
    )
    if relationship.relationship_type in {"auth_dependency", "auth_usage"}:
        return "tokenize" in text or "securityschematypename" in text
    if relationship.relationship_type.startswith("database_"):
        return (
            "databaseurl" in text
            or "database-url" in text
            or "datagridbulkupdatecommand" in text
            or "data-grid" in relationship.source_file.lower()
        )
    if relationship.relationship_type == "config_read":
        return relationship.source_file.endswith("urls.py") and "as_view" in text
    return False


def evaluate() -> dict:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    baseline_by_repo = {item["repository"]: item for item in baseline["repositories"]}
    rows = []
    for repository, commit in PINS.items():
        prior = baseline_by_repo[repository]
        if prior["commit"] != commit:
            raise RuntimeError(f"pin mismatch for {repository}")
        raw, known_paths = _raw_files(repository, prior)
        ir = build_evidence_ir(raw, known_paths=known_paths)
        semantic = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(semantic, ir)
        unified = build_unified_professional_analysis(
            repository=repository,
            ir=ir,
            architecture=semantic,
            graph=graph,
            legacy_tech_stack=analyze_tech_stack(raw),
            read_files_content=raw,
        )
        nodes = {item.node_id: item for item in graph.nodes}
        relationship_by_id = {item.evidence_id: item for item in ir.relationships}
        pretix_bad = [
            edge.edge_id
            for edge in graph.edges
            if repository == "pretix/pretix"
            and nodes[edge.source_node_id].label == "Services"
            and any(
                handler in nodes[edge.target_node_id].label
                for handler in PRETIX_REJECTED_HANDLERS
            )
            and edge.relationship_type in {"invokes", "publishes"}
        ]
        unsupported_language = repository in {
            "charmbracelet/gum",
            "getsentry/relay",
        }
        language_limitations = [
            item
            for item in unified.limitations
            if item.subject.endswith("deep architecture analysis")
        ]
        public_paths = {
            path
            for item in unified.important_files
            for path in (item.path,)
        }
        public_paths.update(
            item.path for item in unified.start_here if item.path
        )
        invalid_paths = sorted(public_paths - known_paths)
        false_classifiers = [
            item.evidence_id
            for item in ir.relationships
            if _known_false_classifier(item)
        ]
        row = {
            "repository": repository,
            "commit": commit,
            "selected_files": len(raw),
            "selected_cap_preserved": len(raw) <= 30,
            "invalid_paths": invalid_paths,
            "relationship_counts": dict(
                sorted(Counter(item.relationship_type for item in ir.relationships).items())
            ),
            "graph_nodes": len(graph.nodes),
            "graph_edges": len(graph.edges),
            "edges": [
                {
                    "id": edge.edge_id,
                    "source": nodes[edge.source_node_id].label,
                    "target": nodes[edge.target_node_id].label,
                    "relationship": edge.relationship_type,
                    "evidence_ids": list(edge.evidence_ids),
                    "evidence": [
                        {
                            "source_file": relationship_by_id[evidence_id].source_file,
                            "source_symbol": relationship_by_id[evidence_id].source_symbol,
                            "target_file": relationship_by_id[evidence_id].target_file,
                            "target_symbol": relationship_by_id[evidence_id].target_symbol,
                            "evidence_type": relationship_by_id[evidence_id].evidence_type,
                        }
                        for evidence_id in edge.evidence_ids
                    ],
                }
                for edge in graph.edges
            ],
            "unsupported_graph_edges": len(graph.validation_errors),
            "graph_validation_errors": graph.validation_errors,
            "pretix_rejected_projections": pretix_bad,
            "known_false_classifier_evidence": false_classifiers,
            "language_capabilities": [
                {
                    "language": item.language,
                    "primary": item.primary,
                    "file_selection_support": item.file_selection_support,
                    "symbol_extraction_support": item.symbol_extraction_support,
                    "semantic_relationship_support": item.semantic_relationship_support,
                    "professional_architecture_support": item.professional_architecture_support,
                }
                for item in ir.language_capabilities
            ],
            "language_limitations": [item.subject for item in language_limitations],
            "unsupported_language_failed_closed": (
                not unsupported_language
                or (
                    not graph.nodes
                    and not graph.edges
                    and bool(language_limitations)
                )
            ),
            "semantic_validation_errors": semantic.validation_errors,
            "unified_validation_errors": unified.validation_errors,
        }
        row["passed"] = (
            row["selected_cap_preserved"]
            and not invalid_paths
            and not row["graph_validation_errors"]
            and not pretix_bad
            and not false_classifiers
            and row["unsupported_language_failed_closed"]
            and not row["semantic_validation_errors"]
            and not row["unified_validation_errors"]
        )
        rows.append(row)

    summary = {
        "repositories": len(rows),
        "repositories_passed": sum(item["passed"] for item in rows),
        "pretix_unsupported_edges_before": 14,
        "pretix_unsupported_edges_after": sum(
            len(item["pretix_rejected_projections"]) for item in rows
        ),
        "unsupported_graph_edges": sum(
            item["unsupported_graph_edges"] for item in rows
        ),
        "known_high_confidence_false_classifiers": sum(
            len(item["known_false_classifier_evidence"]) for item in rows
        ),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "unsupported_languages_failed_closed": all(
            item["unsupported_language_failed_closed"] for item in rows
        ),
    }
    summary["generalization_safety_gate"] = (
        summary["repositories_passed"] == len(rows)
        and summary["pretix_unsupported_edges_after"] == 0
        and summary["unsupported_graph_edges"] == 0
        and summary["known_high_confidence_false_classifiers"] == 0
        and summary["invalid_paths"] == 0
        and summary["unsupported_languages_failed_closed"]
    )
    artifact = {
        "mode": "offline-exact-phase7-pins-no-network-no-llm",
        "summary": summary,
        "repositories": rows,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {OUTPUT_PATH}")
    return artifact


if __name__ == "__main__":
    evaluate()
