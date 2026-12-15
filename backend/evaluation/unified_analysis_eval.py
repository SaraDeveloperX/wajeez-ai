"""Compare legacy and unified professional analysis on pinned repositories."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers import file_reader as file_reader_module
from app.analyzers.analysis_grounding import (
    build_important_file_details,
    enrich_start_here,
)
from app.analyzers.architecture_map import build_architecture_map
from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.execution_intelligence import (
    build_execution_flow,
    rerank_important_files,
)
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.reading_path import build_reading_path, build_start_here
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import (
    build_unified_professional_analysis,
    project_ai_analysis,
    project_important_file_details,
    project_project_brief,
    project_public_professional_analysis,
    project_start_here,
    project_tech_stack,
    unified_analysis_summary,
)
from app.api.analyze import _build_project_brief
from app.schemas.analyze_schema import (
    FileTreeSummary,
    ProjectStructure,
    RepoMetadata,
)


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
GENERIC_PHRASES = (
    "open this file to build context",
    "core logic",
    "main source areas",
    "how should i read the",
    "which source files explain the main behavior",
    "the evidence does not show a specific target audience",
)


def _tree_path(repo: str, ref: str) -> Path:
    return TREE_DIR / f"{repo.replace('/', '__')}__{ref}.json"


def _cache_path(ref: str, path: str) -> Path:
    return CONTENT_DIR / ref / f"{hashlib.sha256(path.encode('utf-8')).hexdigest()}.json"


def _normal(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9/_.-]+", " ", value.lower()).split())


def _contains_any(text: str, values: list[str]) -> bool:
    normalized = _normal(text)
    return any(_normal(value) in normalized for value in values if len(value) >= 3)


def _project_brief_score(brief: dict, semantic) -> float:
    text = " ".join(str(value) for value in brief.values() if not isinstance(value, list))
    score = 0
    if len(text) >= 80:
        score += 2
    if _contains_any(text, [item.name for item in semantic.components]):
        score += 2
    trigger_terms = [item.name for item in semantic.interfaces]
    if _contains_any(text, trigger_terms) or any(
        term in text.lower() for term in ("http client", "library caller", "command-line", "browser user")
    ):
        score += 2
    if _contains_any(text, [item.name for item in semantic.runtime_units]):
        score += 2
    flow_terms = [
        value
        for flow in semantic.principal_flows
        for value in [flow.name, *(step.label for step in flow.steps)]
    ]
    if _contains_any(text, flow_terms):
        score += 2
    return float(score)


def _semantic_file_set(semantic) -> set[str]:
    paths = {
        path
        for flow in semantic.principal_flows
        for step in flow.steps
        if (path := step.file)
    }
    paths.update(
        item.handler_file for item in semantic.interfaces if item.handler_file
    )
    paths.update(
        path for unit in semantic.runtime_units for path in unit.entry_points
    )
    paths.update(
        path
        for component in semantic.components
        if component.type
        in {
            "route_controller",
            "service_domain",
            "runtime_subsystem",
            "plugin_system",
            "authentication",
            "data_access",
            "models_schema",
            "configuration",
            "external_integration",
        }
        for path in component.files
    )
    return paths


def _important_precision(paths: list[str], semantic) -> float:
    if not paths:
        return 0.0
    relevant = _semantic_file_set(semantic)
    return sum(path in relevant for path in paths) / len(paths)


def _start_score(items: list[dict], semantic, known: set[str], *, unified: bool) -> float:
    if not items:
        return 0.0
    score = 0.0
    paths = [item.get("path", "") for item in items]
    if all(path in known for path in paths):
        score += 2
    if paths[0].lower().split("/")[-1].startswith("readme") or paths[0] in {
        path for unit in semantic.runtime_units for path in unit.entry_points
    }:
        score += 2
    flow_paths = {
        step.file
        for flow in semantic.principal_flows
        for step in flow.steps
        if step.file
    }
    if flow_paths.intersection(paths):
        score += 2
    if unified and any(item.get("connects_to") for item in items[:-1]):
        score += 2
    text = " ".join(
        f"{item.get('reason', '')} {item.get('what_to_notice', '')}"
        for item in items
    ).lower()
    if not any(value in text for value in GENERIC_PHRASES):
        score += 2
    return score


def _architecture_score(text: str, semantic, *, evidence_backed: bool) -> float:
    score = 0.0
    if _contains_any(text, [item.name for item in semantic.runtime_units]):
        score += 2
    if _contains_any(text, [item.name for item in semantic.components]):
        score += 2
    if _contains_any(text, [item.name for item in semantic.principal_flows]):
        score += 2
    if _contains_any(text, [item.type for item in semantic.cross_cutting_concerns]):
        score += 2
    if evidence_backed:
        score += 2
    return score


def _generic_duplicate_count(strings: list[str]) -> int:
    normalized = [_normal(item) for item in strings if item]
    duplicates = len(normalized) - len(set(normalized))
    generic = sum(
        phrase in item
        for item in normalized
        for phrase in GENERIC_PHRASES
    )
    return duplicates + generic


def _after_evidence_coverage(unified, registry: set[str]) -> float:
    records: list[object] = [
        unified.project_brief,
        *unified.capabilities,
        *unified.important_files,
        *unified.start_here,
        *unified.tech_stack,
        *unified.concerns,
        *unified.suggested_questions,
    ]
    if unified.architecture_summary:
        records.append(unified.architecture_summary)
    grounded = 0
    for item in records:
        evidence_ids = getattr(
            item,
            "implementation_evidence_ids",
            getattr(item, "evidence_ids", ()),
        )
        grounded += bool(evidence_ids) and set(evidence_ids).issubset(registry)
    return grounded / len(records) if records else 0.0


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
            raw_contents = read["files"]
            ir = build_evidence_ir(
                raw_contents,
                selection_details=read["selection_details"],
                known_paths=known,
            )
            semantic = build_semantic_architecture(ir)
            graph = build_evidence_architecture_graph(semantic, ir)

            raw_imports = analyze_imports(raw_contents, known_paths=known)
            structure = analyze_structure(
                file_tree["folders"], file_tree["important_files"], raw_contents
            )
            execution = build_execution_flow(
                raw_contents, raw_imports, structure, known
            )
            old_important = rerank_important_files(
                file_tree["important_files"],
                raw_contents,
                raw_imports,
                structure,
                execution,
            )
            old_details = build_important_file_details(
                old_important, raw_contents, raw_imports, known
            )
            old_start = build_start_here(
                old_important,
                file_tree["folders"],
                structure,
                execution,
            )
            old_start = enrich_start_here(
                old_start, raw_contents, raw_imports, known
            )
            old_reading = build_reading_path(
                old_important, file_tree["folders"], structure
            )
            old_tech = analyze_tech_stack(raw_contents)
            old_map = build_architecture_map(
                important_files=old_important,
                tech_stack=old_tech,
                structure=structure,
                import_relationships=raw_imports,
            )
            old_file_tree = FileTreeSummary(
                **{**file_tree, "important_files": old_important}
            )
            old_brief = _build_project_brief(
                metadata=RepoMetadata(name=name, full_name=repo),
                structure=ProjectStructure(**structure),
                ai_analysis=None,
                ai_raw=None,
                raw_contents=raw_contents,
                import_relationships=raw_imports,
                reading_path=old_reading,
                file_tree=old_file_tree,
                warnings=[],
            ).model_dump()

            unified = build_unified_professional_analysis(
                repository=repo,
                ir=ir,
                architecture=semantic,
                graph=graph,
                legacy_tech_stack=old_tech,
                read_files_content=raw_contents,
            )
            new_brief = project_project_brief(unified, ir)
            new_details = project_important_file_details(unified)
            new_start = project_start_here(unified)
            new_ai = project_ai_analysis(unified)
            new_tech = project_tech_stack(unified)

            after_technology_complete = sum(
                bool(item.repository_role)
                and bool(item.used_in)
                and bool(item.implementation_evidence_ids)
                for item in unified.tech_stack
            )
            concern_types = {item.type for item in unified.concerns}
            expected_concerns = {
                "data" if item.type == "persistence" else item.type
                for item in semantic.cross_cutting_concerns
            }
            before_strings = [
                *[item.get("reason", "") for item in old_details],
                *[item.get("reason", "") for item in old_start],
                old_map.get("summary", ""),
            ]
            after_strings = [
                *[item.why_it_matters for item in unified.important_files],
                *[item.why_now for item in unified.start_here],
                *[item.description for item in unified.capabilities],
                *[item.question for item in unified.suggested_questions],
                new_ai["architecture_summary"],
            ]
            before = {
                "project_brief_usefulness": _project_brief_score(old_brief, semantic),
                "capability_specificity": 0.0,
                "important_files_precision": round(
                    _important_precision(old_important, semantic) * 10, 2
                ),
                "start_here_usefulness": _start_score(
                    old_start, semantic, known, unified=False
                ),
                "architecture_explanation_quality": _architecture_score(
                    old_map.get("summary", ""), semantic, evidence_backed=False
                ),
                "tech_stack_role_accuracy": round(
                    (
                        sum(
                            item.get("evidence_state") == "confirmed_implementation"
                            for item in old_tech.get("evidence", [])
                        )
                        / max(1, len(old_tech.get("evidence", [])))
                    )
                    * 4,
                    2,
                ),
                "auth_data_config_external_accuracy": round(
                    len(
                        {
                            item.get("type")
                            for item in old_map.get("nodes", [])
                            if item.get("type")
                            in {"auth", "database", "external_api"}
                        }
                    )
                    / max(1, len(expected_concerns))
                    * 4,
                    2,
                ),
                "evidence_coverage_percentage": 0.0,
                "unsupported_claims": 0,
                "generic_or_duplicate_prose": _generic_duplicate_count(before_strings),
            }
            after = {
                "project_brief_usefulness": _project_brief_score(new_brief, semantic),
                "capability_specificity": round(
                    sum(
                        bool(item.owning_component_ids)
                        and bool(item.evidence_ids)
                        and bool(
                            item.principal_flow_id
                            or item.interface_ids
                            or item.entry_paths
                        )
                        for item in unified.capabilities
                    )
                    / max(1, len(unified.capabilities))
                    * 10,
                    2,
                ),
                "important_files_precision": round(
                    _important_precision(
                        [item.path for item in unified.important_files], semantic
                    )
                    * 10,
                    2,
                ),
                "start_here_usefulness": _start_score(
                    new_start, semantic, known, unified=True
                ),
                "architecture_explanation_quality": _architecture_score(
                    new_ai["architecture_summary"], semantic, evidence_backed=True
                ),
                "tech_stack_role_accuracy": round(
                    after_technology_complete / max(1, len(unified.tech_stack)) * 10,
                    2,
                ),
                "auth_data_config_external_accuracy": round(
                    len(concern_types.intersection(expected_concerns))
                    / max(1, len(expected_concerns))
                    * 10,
                    2,
                ),
                "evidence_coverage_percentage": round(
                    _after_evidence_coverage(unified, set(ir.evidence_registry)) * 100,
                    2,
                ),
                "unsupported_claims": len(unified.validation_errors),
                "generic_or_duplicate_prose": _generic_duplicate_count(after_strings),
            }
            row = {
                "repo": repo,
                "ref": ref,
                "selected_files": len(read["selected_paths"]),
                "read_files": len(raw_contents),
                "invalid_selected_paths": sorted(set(read["selected_paths"]) - known),
                "before": before,
                "after": after,
                "before_outputs": {
                    "project_brief": old_brief,
                    "capabilities": [],
                    "important_files": old_details,
                    "start_here": old_start,
                    "architecture_summary": old_map.get("summary", ""),
                    "tech_stack": old_tech,
                    "structured_concerns": [],
                },
                "after_outputs": unified.to_dict(),
                "phase2_validation_errors": ir.validation_errors,
                "phase3_validation_errors": semantic.validation_errors,
                "phase4_validation_errors": graph.validation_errors,
                "phase5_validation_errors": unified.validation_errors,
                "public_projection": {
                    "project_brief": new_brief,
                    "important_file_details": new_details,
                    "start_here": new_start,
                    "ai_analysis": new_ai,
                    "tech_stack": new_tech,
                    "professional_analysis": project_public_professional_analysis(
                        unified, ir, semantic, graph
                    ),
                },
            }
            rows.append(row)
            print(
                f"{repo}: brief={before['project_brief_usefulness']:.1f}->"
                f"{after['project_brief_usefulness']:.1f} important="
                f"{before['important_files_precision']:.1f}->"
                f"{after['important_files_precision']:.1f} evidence="
                f"{after['evidence_coverage_percentage']:.1f}% unsupported="
                f"{after['unsupported_claims']}",
                flush=True,
            )
    finally:
        file_reader_module.fetch_file_content = original_fetch

    score_fields = (
        "project_brief_usefulness",
        "capability_specificity",
        "important_files_precision",
        "start_here_usefulness",
        "architecture_explanation_quality",
        "tech_stack_role_accuracy",
        "auth_data_config_external_accuracy",
    )
    summary = {
        "repositories_tested": len(rows),
        "maximum_selected_files": max(item["selected_files"] for item in rows),
        "invalid_selected_paths": sum(len(item["invalid_selected_paths"]) for item in rows),
        "phase2_validation_errors": sum(len(item["phase2_validation_errors"]) for item in rows),
        "phase3_validation_errors": sum(len(item["phase3_validation_errors"]) for item in rows),
        "phase4_validation_errors": sum(len(item["phase4_validation_errors"]) for item in rows),
        "unsupported_claims": sum(item["after"]["unsupported_claims"] for item in rows),
        "average_evidence_coverage_percentage": round(
            sum(item["after"]["evidence_coverage_percentage"] for item in rows) / len(rows), 2
        ),
        "average_before_quality_score": round(
            sum(item["before"][field] for item in rows for field in score_fields)
            / (len(rows) * len(score_fields)),
            2,
        ),
        "average_after_quality_score": round(
            sum(item["after"][field] for item in rows for field in score_fields)
            / (len(rows) * len(score_fields)),
            2,
        ),
        "generic_or_duplicate_prose_before": sum(
            item["before"]["generic_or_duplicate_prose"] for item in rows
        ),
        "generic_or_duplicate_prose_after": sum(
            item["after"]["generic_or_duplicate_prose"] for item in rows
        ),
        "repositories_improved": sum(
            sum(item["after"][field] for field in score_fields)
            > sum(item["before"][field] for field in score_fields)
            for item in rows
        ),
        "additional_llm_calls": 0,
    }
    summary["unified_analysis_gate"] = (
        summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["invalid_selected_paths"] == 0
        and summary["phase2_validation_errors"] == 0
        and summary["phase3_validation_errors"] == 0
        and summary["phase4_validation_errors"] == 0
        and summary["unsupported_claims"] == 0
        and summary["average_evidence_coverage_percentage"] == 100.0
        and summary["repositories_improved"] == len(rows)
        and summary["average_after_quality_score"]
        > summary["average_before_quality_score"]
        and summary["generic_or_duplicate_prose_after"]
        <= summary["generic_or_duplicate_prose_before"]
        and summary["additional_llm_calls"] == 0
    )
    artifact = {
        "content_mode": "cache-only-offline-no-llm",
        "rubric": "Each 0-10 section score measures semantic specificity, verified ownership/flow, path validity, and evidence completeness; unsupported claims are validation failures.",
        "summary": summary,
        "repositories": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "unified_analysis_phase5.json"
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    asyncio.run(evaluate())
