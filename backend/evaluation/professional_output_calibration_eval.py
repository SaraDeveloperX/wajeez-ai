"""Evaluate Phase 7F professional-output calibration on the seven blind pins."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import build_unified_professional_analysis
from evaluation.generalization_safety_eval import PINS, _known_false_classifier
from evaluation.principal_flow_ranking_eval import _known_paths
from evaluation.runtime_aware_selection_eval import OUTPUT_PATH as PHASE7B_PATH


PHASE7E_ROOT = WORKSPACE / ".artifacts" / "phase7e-evidence-closure-2026-08-25"
PHASE7E_PATH = PHASE7E_ROOT / "seven-repo-before-after.json"
SOURCE_ROOTS = (
    PHASE7E_ROOT / "pinned-sources",
    WORKSPACE / ".artifacts" / "phase7b-runtime-selection-2026-08-24" / "pinned-sources",
    WORKSPACE / ".artifacts" / "phase7-blind-quality-2026-08-24" / "pinned-sources",
)
OUTPUT_ROOT = WORKSPACE / ".artifacts" / "phase7f-output-calibration-2026-08-25"

IDENTITY_TERMS = {
    "formbricks/formbricks": ("survey", "feedback", "experience", "qualtrics"),
    "pretix/pretix": ("ticket", "event", "presale"),
    "dbt-labs/dbt-core": ("dbt", "data", "transform"),
    "encode/httpx": ("http client", "httpx"),
    "medusajs/medusa": ("commerce", "medusa"),
    "charmbracelet/gum": ("shell script", "gum"),
    "getsentry/relay": ("sentry", "proxy", "relay"),
}

IMPORTANT_PATTERNS = {
    "formbricks/formbricks": (
        "readme", "apps/web/package.json", "apps/web/app/page", "apps/web/app/layout",
        "apps/web/app/api/", "apps/web/modules/api/", "apps/web/modules/auth/",
        "packages/database/", "stripe", "billing", "survey", "webhooks",
    ),
    "pretix/pretix": (
        "readme", "pyproject.toml", "src/pretix/__main__.py", "src/pretix/wsgi.py",
        "src/pretix/urls.py", "src/pretix/api/", "src/pretix/base/services/",
        "src/pretix/base/models/", "src/pretix/base/auth", "payment", "src/pretix/settings.py",
    ),
    "dbt-labs/dbt-core": (
        "readme", "cargo.toml", "pyproject.toml", "crates/dbt-python/python/dbt/cli/main.py",
        "crates/dbt-main/", "crates/dbt-runtime/",
    ),
    "encode/httpx": (
        "readme", "pyproject.toml", "httpx/__init__.py", "httpx/_api.py",
        "httpx/_client.py", "httpx/_transports/", "httpx/_auth.py", "httpx/_models.py",
        "httpx/_config.py", "httpx/_content.py", "httpx/_main.py", "httpx/_urls.py",
    ),
    "medusajs/medusa": (
        "readme", "package.json", "packages/medusa/src/index.ts",
        "packages/medusa/src/loaders/", "packages/medusa/src/api/",
        "authenticate-middleware", "core-flows", "modules/", "payment",
    ),
    "charmbracelet/gum": (
        "readme", "go.mod", "main.go", "gum.go", "command.go",
    ),
    "getsentry/relay": (
        "readme", "cargo.toml", "relay/src/main.rs", "relay/src/cli",
        "relay-server/src/",
    ),
}

LOW_VALUE_PATTERNS = (
    "/docs/", "/storybook/", "/examples/", "/tests/", "/test/",
    "/fixtures/", "/generated/", "/release/", "/admin/",
)

LIMITATION_TERMS = {
    "formbricks/formbricks": ("incomplete principal-flow",),
    "pretix/pretix": ("unread",),
    "dbt-labs/dbt-core": ("rust", "native runtime"),
    "encode/httpx": ("dynamic dispatch",),
    "medusajs/medusa": ("external runtime",),
    "charmbracelet/gum": ("go",),
    "getsentry/relay": ("rust",),
}


def _slug(repository: str) -> str:
    return repository.replace("/", "__")


def _content(repository: str, path: str) -> str | None:
    for root in SOURCE_ROOTS:
        candidate = root / _slug(repository) / Path(*path.split("/"))
        if candidate.exists():
            return candidate.read_text(encoding="utf-8", errors="replace")
    return None


def _final_selection(repository: str, phase7b: dict, phase7e: dict) -> tuple[list[dict], list[dict]]:
    phase7b_row = next(item for item in phase7b["repositories"] if item["repository"] == repository)
    phase7e_row = next(item for item in phase7e["repositories"] if item["repository"] == repository)
    details = [dict(item) for item in phase7b_row["after"]["selection_details"]]
    admitted = {item["path"]: item for item in phase7e_row["targets_actually_admitted"]}
    for replacement in phase7e_row["replacements"]:
        index = next(
            index for index, item in enumerate(details)
            if item["path"] == replacement["evicted_file"]
        )
        target = admitted[replacement["admitted_file"]]
        details[index] = {
            "path": target["path"],
            "selection_reason": target["selection_reason"],
            "detected_role": target["role"],
            "selection_pass": 3,
            "dependency_expanded": True,
            "source_entry_point": (
                target["source_entry_points"][0]
                if target["source_entry_points"] else None
            ),
            "evidence_closure_admitted": True,
            "evidence_closure_depth": target["depth"],
            "source_evidence_ids": target["evidence_ids"],
            "principal_flow_ids": target["flow_ids"],
        }
    raw: list[dict] = []
    for detail in details:
        content = _content(repository, detail["path"])
        detail["was_read"] = content is not None
        if content is not None:
            raw.append({"path": detail["path"], "content": content})
    return details, raw


def _important_precision(repository: str, paths: list[str]) -> tuple[float, list[str]]:
    patterns = IMPORTANT_PATTERNS[repository]
    incorrect = [
        path for path in paths
        if not any(pattern in path.lower() for pattern in patterns)
        or any(pattern in f"/{path.lower()}/" for pattern in LOW_VALUE_PATTERNS)
    ]
    return (
        (len(paths) - len(incorrect)) / len(paths) if paths else 0.0,
        incorrect,
    )


def _row(repository: str, commit: str, details: list[dict], raw: list[dict]) -> dict:
    known_paths = _known_paths(repository)
    ir = build_evidence_ir(raw, selection_details=details, known_paths=known_paths)
    context = build_flow_ranking_context(raw, details, repository=repository)
    semantic = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(semantic, ir)
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=semantic,
        graph=graph,
        legacy_tech_stack=analyze_tech_stack(raw),
        read_files_content=raw,
    )
    important_paths = [item.path for item in unified.important_files]
    precision, incorrect = _important_precision(repository, important_paths)
    brief_text = unified.project_brief.project_identity.lower()
    identity_hit = any(term in brief_text for term in IDENTITY_TERMS[repository])
    public_paths = set(important_paths)
    public_paths.update(item.path for item in unified.start_here)
    unsupported_primary = [
        item.language for item in ir.language_capabilities
        if item.primary and not item.professional_architecture_support
    ]
    limitation_text = " ".join(
        f"{item.subject} {item.reason}" for item in unified.limitations
    ).lower()
    fallback_useful = (
        not unsupported_primary
        or (
            identity_hit
            and len(unified.important_files) >= 2
            and len(unified.start_here) >= 2
            and all(language in limitation_text for language in unsupported_primary)
        )
    )
    start_has_flow = any(item.principal_flow_ids for item in unified.start_here)
    start_has_entry = any(item.category == "entry_point" for item in unified.start_here)
    start_here_useful = (
        bool(unified.start_here)
        and Path(unified.start_here[0].path).name.lower().startswith("readme")
        and (
            (bool(semantic.principal_flows) and start_has_flow)
            or (not semantic.principal_flows and start_has_entry)
        )
    )
    limitations_useful = all(
        term in limitation_text for term in LIMITATION_TERMS[repository]
    )
    high_confidence_unsupported = []
    if unsupported_primary:
        if unified.project_brief.confidence == "high":
            high_confidence_unsupported.append("project_brief")
        high_confidence_unsupported.extend(
            key for key, value in unified.section_confidence.items()
            if value.level == "high"
        )
    if any(item.relationship_type == "delegates_to_native_runtime" for item in ir.relationships):
        high_confidence_unsupported.extend(
            key for key, value in unified.section_confidence.items()
            if key in {"architecture_summary", "start_here"} and value.level == "high"
        )
    return {
        "repository": repository,
        "commit": commit,
        "project_brief": unified.project_brief.__dict__,
        "project_identity_hit": identity_hit,
        "important_files": [item.__dict__ for item in unified.important_files],
        "important_files_precision": round(precision, 4),
        "incorrect_important_files": incorrect,
        "start_here": [item.__dict__ for item in unified.start_here],
        "section_confidence": {
            key: value.__dict__ for key, value in unified.section_confidence.items()
        },
        "limitations": [item.__dict__ for item in unified.limitations],
        "unsupported_primary_languages": unsupported_primary,
        "supported_language_fallback_useful": fallback_useful,
        "start_here_useful": start_here_useful,
        "limitations_useful": limitations_useful,
        "high_confidence_unsupported_claims": sorted(set(high_confidence_unsupported)),
        "unsupported_claims": list(unified.validation_errors),
        "invalid_paths": sorted(public_paths - known_paths),
        "known_false_classifiers": [
            item.evidence_id for item in ir.relationships if _known_false_classifier(item)
        ],
        "principal_flow_count": len(semantic.principal_flows),
        "average_flow_completeness": round(
            sum(item.completeness for item in semantic.principal_flows)
            / len(semantic.principal_flows), 4
        ) if semantic.principal_flows else 0.0,
        "graph_validation_errors": list(graph.validation_errors),
    }


def evaluate(snapshot: str) -> dict:
    phase7b = json.loads(PHASE7B_PATH.read_text(encoding="utf-8"))
    phase7e = json.loads(PHASE7E_PATH.read_text(encoding="utf-8"))
    rows = []
    for repository, commit in PINS.items():
        details, raw = _final_selection(repository, phase7b, phase7e)
        row = _row(repository, commit, details, raw)
        rows.append(row)
        print(
            f"{repository}: identity={row['project_identity_hit']} "
            f"important={len(row['important_files'])} "
            f"precision={row['important_files_precision']:.3f} "
            f"start={len(row['start_here'])}",
            flush=True,
        )

    applicable = [item for item in rows if item["principal_flow_count"]]
    important_total = sum(len(item["important_files"]) for item in applicable)
    incorrect_total = sum(len(item["incorrect_important_files"]) for item in applicable)
    summary = {
        "repositories": len(rows),
        "project_identity_correct": sum(item["project_identity_hit"] for item in rows),
        "important_files": important_total,
        "incorrect_important_files": incorrect_total,
        "important_files_precision": round(
            (important_total - incorrect_total) / important_total, 4
        ) if important_total else 0.0,
        "useful_supported_language_fallbacks": sum(
            item["supported_language_fallback_useful"] for item in rows
            if item["unsupported_primary_languages"] and not item["principal_flow_count"]
        ),
        "useful_start_here_plans": sum(item["start_here_useful"] for item in rows),
        "useful_limitations": sum(item["limitations_useful"] for item in rows),
        "high_confidence_unsupported_claims": sum(
            len(item["high_confidence_unsupported_claims"]) for item in rows
        ),
        "unsupported_claims": sum(len(item["unsupported_claims"]) for item in rows),
        "invalid_paths": sum(len(item["invalid_paths"]) for item in rows),
        "known_false_classifiers": sum(len(item["known_false_classifiers"]) for item in rows),
        "unsupported_graph_edges": sum(len(item["graph_validation_errors"]) for item in rows),
    }
    artifact = {
        "mode": "exact-phase7e-selections-cache-only-no-llm",
        "snapshot": snapshot,
        "summary": summary,
        "repositories": rows,
    }
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_ROOT / f"{snapshot}.json"
    output_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")

    if snapshot == "after":
        before_path = OUTPUT_ROOT / "before.json"
        if not before_path.exists():
            raise RuntimeError("Run the before snapshot first")
        before = json.loads(before_path.read_text(encoding="utf-8"))
        before_by_repo = {item["repository"]: item for item in before["repositories"]}
        comparisons = []
        for row in rows:
            prior = before_by_repo[row["repository"]]
            comparisons.append({
                "repository": row["repository"],
                "commit": row["commit"],
                "before": prior,
                "after": row,
            })
        gate = (
            summary["project_identity_correct"] == len(rows)
            and summary["important_files_precision"] >= 0.9
            and summary["useful_supported_language_fallbacks"] == 2
            and summary["useful_start_here_plans"] == len(rows)
            and summary["useful_limitations"] == len(rows)
            and summary["high_confidence_unsupported_claims"] == 0
            and summary["unsupported_claims"] == 0
            and summary["invalid_paths"] == 0
            and summary["known_false_classifiers"] == 0
            and summary["unsupported_graph_edges"] == 0
        )
        comparison = {
            "mode": artifact["mode"],
            "summary": {**summary, "professional_output_calibration_gate": gate},
            "repositories": comparisons,
        }
        comparison_path = OUTPUT_ROOT / "seven-repo-before-after.json"
        comparison_path.write_text(json.dumps(comparison, indent=2), encoding="utf-8")
        print(f"wrote {comparison_path}")
    print(json.dumps(summary, indent=2))
    print(f"wrote {output_path}")
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", choices=("before", "after"), required=True)
    args = parser.parse_args()
    evaluate(args.snapshot)
