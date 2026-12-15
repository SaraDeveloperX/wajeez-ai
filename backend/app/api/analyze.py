import asyncio
import json
import logging
import os
import sys
import time
import uuid

from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import AsyncIterator, Optional
from fastapi import APIRouter, HTTPException, Depends, Request

from app.services.auth_service import get_optional_user_id
from app.services.ask_guest_session import ensure_guest_session
from app.services.analysis_cache import request_cache_context, set_analysis_identity, immutable_ref
from app.services.ask_evidence_bundle import (
    AskPersistenceError, ask_evidence_principal, build_ask_evidence_bundle, save_ask_evidence_bundle,
    shared_ask_storage_required,
)
from app.analyzers.url_parser import parse_github_url
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers.surface_selection import SurfaceSelectionError
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.graph_builder import build_graph
from app.analyzers.architecture_map import build_architecture_map
from app.analyzers.execution_intelligence import (
    build_execution_flow,
    build_symbol_index,
    rerank_important_files,
)
from app.analyzers.evidence_ir import build_evidence_ir, evidence_ir_summary
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.repository_anchors import build_runtime_anchor_coverage
from app.analyzers.repository_code_index import (
    build_repository_code_index,
    repository_code_index_descriptor,
)
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    semantic_architecture_summary,
)
from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
    evidence_architecture_graph_summary,
)
from app.analyzers.unified_analysis import (
    build_unified_professional_analysis,
    project_ai_analysis,
    project_important_file_details,
    project_project_brief,
    project_public_professional_analysis,
    project_reading_path,
    project_start_here,
    project_tech_stack,
    unified_analysis_summary,
)
from app.analyzers.product_projection import (
    build_product_projection,
    project_product_brief,
    project_product_legacy_map,
    project_product_professional,
    project_product_tech_stack,
)
# Retained as a compatibility export for callers/tests; Phase 5 orchestration
# intentionally performs deterministic synthesis and does not invoke it.
from app.analyzers.ai_analysis import run_ai_analysis
from app.analyzers.evidence import tree_path_sets
from app.analyzers.chunker import build_chunks
from app.schemas.analyze_schema import (
    AIAnalysis,
    AnalysisAppendix,
    AnalyzeRequest,
    AnalyzeResponse,
    ArchitectureMap,
    AskWajeez,
    ExecutionFlow,
    FileContentItem,
    FileTreeSummary,
    GraphJson,
    ImportRelationship,
    ImportantFileEvidence,
    IngestionSummary,
    ProjectBrief,
    ProfessionalAnalysis,
    ProjectStructure,
    RagIndexing,
    ReadingStep,
    RepoMetadata,
    StartHereItem,
    SurfaceSelection,
    SymbolRecord,
    TechStack,
)
from app.services.github_service import fetch_github_metadata, fetch_file_tree
from app.services.embedding_service import embed_texts
from app.services.pinecone_service import delete_repo_chunks, upsert_chunks
from app.services.rate_limit_service import (
    DEFAULT_ANALYSIS_RATE_LIMIT_PER_MINUTE,
    acquire_analysis_quota,
    enforce_rate_limit,
    release_analysis_quota,
)

logger = logging.getLogger(__name__)


def _configure_analysis_logger() -> None:
    """Ensure analysis events reach production stdout at INFO level."""
    logger.setLevel(logging.INFO)
    logger.disabled = False
    if not any(
        getattr(handler, "_wajeez_analysis_handler", False)
        for handler in logger.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._wajeez_analysis_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.propagate = False


_configure_analysis_logger()

router = APIRouter(prefix="/api", tags=["analyze"])

_ASK_EVIDENCE_PRINCIPAL: ContextVar[str | None] = ContextVar("ask_evidence_principal", default=None)
_ANALYSIS_REQUEST_ID: ContextVar[str | None] = ContextVar(
    "analysis_request_id",
    default=None,
)
_ANALYSIS_STATE: ContextVar[dict[str, str | None] | None] = ContextVar(
    "analysis_state",
    default=None,
)

README_MIN_SIGNAL_CHARS = 120
VALID_CONFIDENCE = {"high", "medium", "low"}
MAX_PROJECT_BRIEF_EVIDENCE = 4
DEFAULT_ANALYSIS_TIMEOUT_SECONDS = 90.0
MAX_ANALYSIS_TIMEOUT_SECONDS = 110.0
LARGE_REPO_FILE_THRESHOLD = 1000
ANALYSIS_TIMEOUT_DETAIL = (
    "Analysis timed out before it could finish. Please try again later."
)
GENERIC_ANALYSIS_ERROR_DETAIL = (
    "Wajeez could not complete this analysis. Please try again later."
)
COVERAGE_NOTE = (
    "Wajeez reviewed the repository structure, key files, documentation, "
    "and entry points to build this overview."
)
COVERAGE_SECONDARY_NOTE = (
    "Low-priority generated or oversized files may be skipped to keep "
    "the overview relevant."
)
SAFE_LOG_FIELDS = {
    "authenticated",
    "canonical_owner",
    "canonical_repo",
    "owner",
    "repo",
    "stage",
    "endpoint_type",
    "elapsed_ms",
    "tree_count",
    "selected_files_count",
    "read_files_count",
    "skipped_files_count",
    "analysis_mode",
    "error_type",
    "event",
    "rate_limit_remaining",
    "rate_limit_reset",
    "redirect_count",
    "request_id",
    "retry_after",
    "status_code",
    "upstream_status_code",
    "original_owner",
    "original_repo",
}
GENERIC_BRIEF_PHRASES = {
    "use the generated reading path",
    "open this file to build context",
    "catering to developers",
    "modular architecture",
}
EXAMPLE_PATH_PARTS = {"demo", "demos", "example", "examples", "sample", "samples"}
CORE_BRIEF_BASENAME_RANK = {
    "readme.md": 0,
    "readme.rst": 0,
    "__init__.py": 1,
    "app.py": 2,
    "api.py": 3,
    "core.py": 4,
    "blueprints.py": 5,
    "routing.py": 6,
    "sessions.py": 7,
    "config.py": 8,
    "wrappers.py": 9,
    "ctx.py": 10,
    "cli.py": 11,
    "testing.py": 12,
}


def _count_skips(skipped: list[dict], reasons: set[str]) -> int:
    return sum(1 for item in skipped if item.get("reason") in reasons)


def _log_analysis_event(stage: str, **fields: object) -> None:
    state = _ANALYSIS_STATE.get()
    if state is not None:
        state["last_stage"] = stage
    payload = {
        "stage": stage,
        "request_id": fields.pop("request_id", None)
        or _ANALYSIS_REQUEST_ID.get(),
    }
    payload.update(
        {
            key: value
            for key, value in fields.items()
            if key in SAFE_LOG_FIELDS and value is not None
        }
    )
    logger.info(
        "analysis_event %s",
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
    )


@contextmanager
def _analysis_stage(stage: str, owner: str, repo: str, **initial: object):
    started = time.perf_counter()
    fields = dict(initial)
    _log_analysis_event(
        stage,
        owner=owner,
        repo=repo,
        event="started",
        **fields,
    )
    try:
        yield fields
    except Exception as exc:
        status_code = exc.status_code if isinstance(exc, HTTPException) else None
        safe_log_fields = getattr(exc, "safe_log_fields", {})
        safe_error_type = getattr(
            exc,
            "safe_error_type",
            type(exc).__name__,
        )
        _log_analysis_event(
            stage,
            owner=owner,
            repo=repo,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            error_type=safe_error_type,
            event="failed",
            status_code=status_code,
            **safe_log_fields,
            **fields,
        )
        raise
    else:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        state = _ANALYSIS_STATE.get()
        if state is not None:
            timings = state.setdefault("stage_timings_ms", {})
            if isinstance(timings, dict):
                timings[stage] = elapsed_ms
        _log_analysis_event(
            stage,
            owner=owner,
            repo=repo,
            elapsed_ms=elapsed_ms,
            event="completed",
            **fields,
        )


def _repo_identity(body: AnalyzeRequest) -> tuple[str | None, str | None]:
    try:
        return parse_github_url(body.github_url)
    except ValueError:
        return None, None


def _start_request_context() -> tuple[Token, Token]:
    return (
        _ANALYSIS_REQUEST_ID.set(uuid.uuid4().hex),
        _ANALYSIS_STATE.set({"last_stage": None}),
    )


def _reset_request_context(tokens: tuple[Token, Token]) -> None:
    request_token, stage_token = tokens
    _ANALYSIS_STATE.reset(stage_token)
    _ANALYSIS_REQUEST_ID.reset(request_token)


def current_analysis_log_context() -> tuple[str | None, str | None]:
    state = _ANALYSIS_STATE.get() or {}
    return _ANALYSIS_REQUEST_ID.get(), state.get("last_stage")


def _analysis_mode(file_tree: FileTreeSummary, tree_truncated: bool) -> str:
    if tree_truncated or file_tree.total_files >= LARGE_REPO_FILE_THRESHOLD:
        return "large_repo"
    return "standard"


def _rag_env_missing() -> list[str]:
    required = {
        "OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY", ""),
        "PINECONE_API_KEY": os.environ.get("PINECONE_API_KEY", ""),
        "PINECONE_HOST": os.environ.get("PINECONE_HOST", ""),
    }
    return [name for name, value in required.items() if not value]


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _analysis_timeout_seconds() -> float:
    raw = os.environ.get("ANALYSIS_TIMEOUT_SECONDS", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = DEFAULT_ANALYSIS_TIMEOUT_SECONDS
    if value <= 0:
        value = DEFAULT_ANALYSIS_TIMEOUT_SECONDS
    return min(value, MAX_ANALYSIS_TIMEOUT_SECONDS)

def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1].lower()


def _normalise_path(path: object) -> str:
    return str(path).replace("\\", "/").strip("/")


def _path_parts(path: object) -> list[str]:
    return [part.lower() for part in _normalise_path(path).split("/") if part]


def _path_has_part(path: object, names: set[str]) -> bool:
    return any(part in names for part in _path_parts(path))


def _is_real_file_path(path: object) -> bool:
    normalised = _normalise_path(path)
    if not normalised:
        return False
    lowered = normalised.lower()
    if "\n" in normalised or "\r" in normalised or "\t" in normalised:
        return False
    if lowered.startswith(("import ", "from ", "require(")):
        return False
    if " " in normalised:
        return False
    basename = _basename(normalised)
    return "/" in normalised or "." in basename or basename in {"dockerfile", "license"}


def _is_example_path(path: object) -> bool:
    return _path_has_part(path, EXAMPLE_PATH_PARTS)


def _is_config_path(path: object) -> bool:
    basename = _basename(_normalise_path(path))
    return (
        basename
        in {
            "angular.json",
            "build.gradle",
            "cargo.toml",
            "dockerfile",
            "go.mod",
            "package.json",
            "pipfile",
            "pom.xml",
            "pyproject.toml",
            "requirements.txt",
            "tsconfig.json",
        }
        or basename.startswith("docker-compose.")
        or basename.startswith("next.config.")
        or basename.startswith("postcss.config.")
        or basename.startswith("tailwind.config.")
        or basename.startswith("vite.config.")
        or basename.startswith("webpack.config.")
    )


def _has_flask_package(paths: list[str]) -> bool:
    lowered = {_normalise_path(path).lower() for path in paths}
    has_package = "src/flask/__init__.py" in lowered or "flask/__init__.py" in lowered
    has_core = any(
        path in lowered
        for path in {
            "src/flask/app.py",
            "src/flask/sansio/app.py",
            "src/flask/blueprints.py",
            "src/flask/sessions.py",
            "flask/app.py",
            "flask/blueprints.py",
            "flask/sessions.py",
        }
    )
    return has_package and has_core


def _is_readme_path(path: str) -> bool:
    return _basename(path).startswith("readme")


def _readme_content(raw_contents: list[dict]) -> str:
    for item in raw_contents:
        path = str(item.get("path", ""))
        if _is_readme_path(path):
            return str(item.get("content") or item.get("content_preview") or "")
    return ""


def _has_readme_signal(file_tree: FileTreeSummary, raw_contents: list[dict]) -> bool:
    return bool(_readme_content(raw_contents).strip())


def _has_readme_path(file_tree: FileTreeSummary) -> bool:
    return any(_is_readme_path(path) for path in file_tree.important_files)


def _tech_stack_has_markers(tech_stack: TechStack) -> bool:
    return any(bool(values) for values in tech_stack.model_dump().values())


def _append_unique(target: list[str], additions: list[str]) -> None:
    for item in additions:
        if item and item not in target:
            target.append(item)


def _build_analysis_limit_warnings(
    file_tree: FileTreeSummary,
    selected_paths: list[str],
    raw_contents: list[dict],
    import_relationships: list[dict],
    graph_json: GraphJson,
    tech_stack: TechStack,
) -> list[str]:
    warnings: list[str] = []
    read_count = len(raw_contents)

    if file_tree.analyzed_files and read_count < file_tree.analyzed_files:
        warnings.append(
            f"Wajeez read {read_count} selected file(s) out of {file_tree.analyzed_files} analyzed repository file(s), so this is a prioritized first-pass sample."
        )
    elif selected_paths and read_count < len(selected_paths):
        warnings.append(
            f"Wajeez could read {read_count} of {len(selected_paths)} selected file(s), so some selected evidence is missing."
        )

    readme = _readme_content(raw_contents).strip()
    if not readme and _has_readme_path(file_tree):
        warnings.append(
            "README was detected but no readable README content was available, so project purpose may be incomplete."
        )
    elif not _has_readme_path(file_tree):
        warnings.append(
            "README evidence is missing, so project purpose may be inferred from metadata, file names, and configuration only."
        )
    elif readme and len(readme) < README_MIN_SIGNAL_CHARS:
        warnings.append(
            "README evidence is very short, so project purpose and architecture should be treated as low confidence."
        )

    if read_count <= 2:
        warnings.append(
            f"Only {read_count} readable file(s) were available for analysis, so Wajeez will avoid strong architecture or feature claims."
        )

    if not import_relationships and not graph_json.edges:
        warnings.append(
            "No import relationships were detected in the readable files, so dependency graph analysis is limited."
        )

    if not _tech_stack_has_markers(tech_stack):
        warnings.append(
            "No strong technology stack markers were detected in the readable files."
        )

    return warnings


def _is_low_signal_analysis(
    file_tree: FileTreeSummary,
    raw_contents: list[dict],
    import_relationships: list[dict],
) -> bool:
    readme = _readme_content(raw_contents).strip()
    missing_or_weak_readme = (
        not _has_readme_signal(file_tree, raw_contents)
        or (bool(readme) and len(readme) < README_MIN_SIGNAL_CHARS)
    )
    tiny_tree = file_tree.analyzed_files <= 3 or len(raw_contents) <= 2
    return tiny_tree and missing_or_weak_readme and not import_relationships


def _apply_low_signal_ai_guardrails(
    ai_raw: dict,
    file_tree: FileTreeSummary,
    raw_contents: list[dict],
    import_relationships: list[dict],
) -> dict:
    if not _is_low_signal_analysis(file_tree, raw_contents, import_relationships):
        return ai_raw

    guarded = dict(ai_raw)
    read_count = len(raw_contents)
    readme = _readme_content(raw_contents).strip()
    evidence_basis = (
        "a short README and repository metadata"
        if readme
        else "repository metadata and selected file names"
    )

    guarded["architecture_summary"] = (
        f"Available repository evidence is limited to {evidence_basis}. "
        "Wajeez cannot infer a meaningful architecture or dependency structure from the current files."
    )

    brief = guarded.get("project_brief")
    if isinstance(brief, dict):
        guarded["project_brief"] = {
            **brief,
            "why_it_exists": (
                brief.get("why_it_exists")
                or brief.get("problem_it_solves")
                or "The available evidence does not clearly show why this repository exists."
            ),
            "how_it_works": guarded["architecture_summary"],
            "what_matters_most": (
                "The available evidence is too sparse for strong product or architecture claims."
            ),
            "most_important_thing": (
                "The available evidence is too sparse for strong product or architecture claims."
            ),
            "confidence": "low",
        }
        guarded["project_brief"]["problem_it_solves"] = guarded["project_brief"]["why_it_exists"]

    guarded["main_features"] = [
        (
            "The available files support only a limited first-pass description; no concrete feature set is visible from the selected evidence."
        )
    ]

    suggestions = list(guarded.get("suggestions") or [])
    practical_suggestions = [
        "Add or expand README documentation with purpose, setup, and usage details.",
        "Add source, configuration, or test files that make the project behavior easier to verify.",
    ]
    guarded["suggestions"] = practical_suggestions + [
        suggestion
        for suggestion in suggestions
        if isinstance(suggestion, str)
        and "architecture" not in suggestion.lower()
        and "feature" not in suggestion.lower()
    ][:2]

    health_notes = list(guarded.get("health_notes") or [])
    low_signal_note = (
        f"Low-signal analysis: only {read_count} readable file(s) and no import relationships were available."
    )
    guarded["health_notes"] = [low_signal_note] + [
        note for note in health_notes if isinstance(note, str) and note != low_signal_note
    ][:2]

    return guarded


def _clean_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _unique_paths(paths: list[object], known_paths: set[str] | None = None) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in paths:
        path = _normalise_path(value)
        if not path or path in seen:
            continue
        if not _is_real_file_path(path):
            continue
        if known_paths is not None and path not in known_paths:
            continue
        seen.add(path)
        result.append(path)
    return result


def _evidence_rank(path: str) -> tuple[int, int, str]:
    normalised = _normalise_path(path)
    basename = _basename(normalised)
    lowered = normalised.lower()

    if basename.startswith("readme"):
        return (0, len(_path_parts(normalised)), lowered)
    if _is_example_path(normalised):
        return (900, len(_path_parts(normalised)), lowered)
    if _is_config_path(normalised):
        return (700, len(_path_parts(normalised)), lowered)
    if _path_has_part(normalised, {"docs", "test", "tests", "__tests__"}) and not basename.startswith("readme"):
        return (600, len(_path_parts(normalised)), lowered)

    if basename in CORE_BRIEF_BASENAME_RANK:
        rank = CORE_BRIEF_BASENAME_RANK[basename]
        if _path_has_part(normalised, {"flask"}):
            return (rank, len(_path_parts(normalised)), lowered)
        return (100 + rank, len(_path_parts(normalised)), lowered)

    if _path_has_part(normalised, {"src", "app", "lib", "services", "analyzers"}):
        return (300, len(_path_parts(normalised)), lowered)

    return (500, len(_path_parts(normalised)), lowered)


def _compact_evidence(paths: list[object], known_paths: set[str]) -> list[str]:
    candidates = _unique_paths(paths, known_paths=known_paths)
    meaningful = [
        path
        for path in candidates
        if not _is_example_path(path)
        and not (_is_config_path(path) and len(candidates) > 1)
    ]
    ranked = sorted(meaningful or candidates, key=_evidence_rank)
    return ranked[:MAX_PROJECT_BRIEF_EVIDENCE]


def _focused_evidence_files(
    ai_brief: dict,
    raw_contents: list[dict],
    reading_path: list[dict],
    file_tree: FileTreeSummary,
) -> list[str]:
    readable_paths = [
        _normalise_path(item.get("path", ""))
        for item in raw_contents
        if _normalise_path(item.get("path", ""))
    ]
    known_paths = set(readable_paths)
    raw_ai_paths = ai_brief.get("evidence_files")
    ai_paths = raw_ai_paths if isinstance(raw_ai_paths, list) else []

    reading_paths: list[object] = []
    for step in reading_path:
        files = step.get("files") if isinstance(step, dict) else None
        if isinstance(files, list):
            reading_paths.extend(files)

    merged = list(ai_paths) + readable_paths + reading_paths + list(file_tree.important_files)
    return _compact_evidence(merged, known_paths=known_paths)


def _derive_brief_confidence(
    ai_brief: dict,
    ai_analysis: AIAnalysis | None,
    file_tree: FileTreeSummary,
    raw_contents: list[dict],
    import_relationships: list[dict],
    warnings: list[str],
) -> str:
    requested = _clean_text(ai_brief.get("confidence")).lower()
    warning_text = " ".join(warnings).lower()
    weak_evidence = (
        _is_low_signal_analysis(file_tree, raw_contents, import_relationships)
        or "very short" in warning_text
        or "readme evidence is missing" in warning_text
        or len(raw_contents) <= 2
    )
    sampled_evidence = (
        "prioritized first-pass sample" in warning_text
        or "could read" in warning_text
        or file_tree.analyzed_files > len(raw_contents) >= 1
    )

    if weak_evidence:
        return "low"

    if requested in VALID_CONFIDENCE:
        if requested == "high" and sampled_evidence:
            return "medium"
        return requested

    if (
        ai_analysis
        and len(raw_contents) >= 4
        and _readme_content(raw_contents).strip()
        and not sampled_evidence
    ):
        return "high"

    if ai_analysis or raw_contents:
        return "medium"

    return "low"


def _brief_value(ai_brief: dict, key: str) -> str:
    value = _clean_text(ai_brief.get(key))
    if _is_generic_brief_text(value):
        return ""
    return value


def _is_generic_brief_text(value: str) -> bool:
    lowered = value.lower()
    return any(phrase in lowered for phrase in GENERIC_BRIEF_PHRASES)


def _safe_brief_text(value: str, fallback: str) -> str:
    cleaned = _clean_text(value)
    return fallback if not cleaned or _is_generic_brief_text(cleaned) else cleaned


def _is_flask_like_repo(metadata: RepoMetadata, structure: ProjectStructure, evidence_files: list[str], file_tree: FileTreeSummary) -> bool:
    paths = list(file_tree.important_files) + evidence_files
    name = _clean_text(metadata.name).lower()
    full_name = _clean_text(metadata.full_name).lower()
    project_type = _clean_text(structure.project_type).lower()
    return (
        _has_flask_package(paths)
        or name == "flask"
        or full_name.endswith("/flask")
        or (_has_flask_package(paths) and "flask" in project_type)
    )


def _flask_brief_defaults() -> dict[str, str]:
    return {
        "what_it_does": (
            "Flask is a Python web framework for building web apps around an app object, routes, request handling, sessions, configuration, and extensions."
        ),
        "why_it_exists": (
            "It gives Python developers a small, flexible framework for building web applications without forcing a large application structure."
        ),
        "how_it_works": (
            "Core modules expose the Flask app object, request/response handling, routing, blueprints, sessions, configuration, CLI helpers, and testing support."
        ),
        "what_matters_most": (
            "Understand how the app object connects routing, request context, configuration, sessions, and response handling."
        ),
    }


def _first_file(paths: list[str], tokens: tuple[str, ...]) -> str:
    for path in paths:
        lower = path.lower()
        if any(token in lower for token in tokens):
            return path
    return ""


def _brief_flow_from_evidence(
    structure: ProjectStructure,
    evidence_files: list[str],
) -> str:
    first_entry = structure.entry_points[0] if structure.entry_points else ""
    api_file = _first_file(evidence_files, ("/api/", "/routes/", "/controllers/", "api.", "analyze.py", "chat.py"))
    service_file = _first_file(evidence_files, ("/services/", "/analyzers/", "service", "analysis", "llm"))

    if first_entry and api_file and service_file and first_entry != api_file:
        return (
            f"Start at {first_entry}; the selected evidence then points to {api_file} "
            f"for the request boundary and {service_file} for core logic."
        )
    if first_entry and service_file:
        return (
            f"Start at {first_entry}; {service_file} is the clearest selected file for the core logic that follows."
        )
    if first_entry:
        return f"Start at {first_entry}; it is the clearest entry point in the selected evidence."
    if len(evidence_files) >= 2:
        return (
            f"The selected evidence points first to {evidence_files[0]} and then {evidence_files[1]} "
            "to understand the high-level flow."
        )
    return "The available evidence does not show a clear high-level workflow."


def _build_project_brief(
    metadata: RepoMetadata,
    structure: ProjectStructure,
    ai_analysis: AIAnalysis | None,
    ai_raw: dict | None,
    raw_contents: list[dict],
    import_relationships: list[dict],
    reading_path: list[dict],
    file_tree: FileTreeSummary,
    warnings: list[str],
) -> ProjectBrief:
    ai_brief = (ai_raw or {}).get("project_brief")
    if not isinstance(ai_brief, dict):
        ai_brief = {}

    description = _clean_text(metadata.description)
    overview = _clean_text(ai_analysis.overview if ai_analysis else "")
    architecture = _clean_text(ai_analysis.architecture_summary if ai_analysis else "")
    project_type = _clean_text(structure.project_type)
    first_entry = structure.entry_points[0] if structure.entry_points else ""
    evidence_files = _focused_evidence_files(
        ai_brief=ai_brief,
        raw_contents=raw_contents,
        reading_path=reading_path,
        file_tree=file_tree,
    )
    flask_defaults = (
        _flask_brief_defaults()
        if _is_flask_like_repo(metadata, structure, evidence_files, file_tree)
        else {}
    )

    what_it_does = (
        flask_defaults.get("what_it_does")
        or _brief_value(ai_brief, "what_it_does")
        or overview
        or description
        or (
            f"The available evidence identifies this as a {project_type}."
            if project_type and project_type != "Unknown / General repository"
            else "The available evidence does not clearly state what this repository does."
        )
    )
    who_it_is_for = (
        (
            "Python developers building web applications."
            if flask_defaults
            else ""
        )
        or _brief_value(ai_brief, "who_it_is_for")
        or "The available repository evidence does not identify a specific audience."
    )
    why_it_exists = (
        flask_defaults.get("why_it_exists")
        or _brief_value(ai_brief, "why_it_exists")
        or _brief_value(ai_brief, "problem_it_solves")
        or (
            f"The repository description frames its use case as: {description}"
            if description
            else "The available repository evidence does not clearly show why this repository exists."
        )
    )
    problem_it_solves = why_it_exists
    how_it_works = (
        flask_defaults.get("how_it_works")
        or _brief_value(ai_brief, "how_it_works")
        or architecture
        or _brief_flow_from_evidence(structure, evidence_files)
    )
    what_matters_most = (
        flask_defaults.get("what_matters_most")
        or _brief_value(ai_brief, "what_matters_most")
        or _brief_value(ai_brief, "most_important_thing")
    )
    if not what_matters_most:
        if _is_low_signal_analysis(file_tree, raw_contents, import_relationships):
            what_matters_most = (
                "The available evidence is sparse, so treat this as a cautious first-pass analysis."
            )
        elif first_entry:
            what_matters_most = (
                f"Understand how {first_entry} hands control to the repository's core source files."
            )
        elif evidence_files:
            what_matters_most = (
                f"Use {evidence_files[0]} as the anchor for understanding the repository's core behavior."
            )
        else:
            what_matters_most = (
                "Treat this as a first-pass analysis because Wajeez only reads selected repository files."
            )
    most_important_thing = what_matters_most

    return ProjectBrief(
        what_it_does=_safe_brief_text(
            what_it_does,
            "The available evidence does not clearly state what this repository does.",
        ),
        why_it_exists=_safe_brief_text(
            why_it_exists,
            "The available repository evidence does not clearly show why this repository exists.",
        ),
        who_it_is_for=_safe_brief_text(
            who_it_is_for,
            "The available repository evidence does not identify a specific audience.",
        ),
        problem_it_solves=_safe_brief_text(
            problem_it_solves,
            "The available repository evidence does not clearly show why this repository exists.",
        ),
        how_it_works=_safe_brief_text(
            how_it_works,
            _brief_flow_from_evidence(structure, evidence_files),
        ),
        what_matters_most=_safe_brief_text(
            what_matters_most,
            "Understand the main source files before drawing conclusions from examples or configuration.",
        ),
        most_important_thing=_safe_brief_text(
            most_important_thing,
            "Understand the main source files before drawing conclusions from examples or configuration.",
        ),
        confidence=_derive_brief_confidence(
            ai_brief=ai_brief,
            ai_analysis=ai_analysis,
            file_tree=file_tree,
            raw_contents=raw_contents,
            import_relationships=import_relationships,
            warnings=warnings,
        ),
        evidence_files=evidence_files,
    )


def _build_ask_wajeez(
    owner: str,
    repo: str,
    rag_indexing: RagIndexing,
    raw_contents: list[dict],
    ai_analysis: AIAnalysis | None,
    start_here: list[StartHereItem],
    architecture_map: ArchitectureMap,
    verified_questions: list[str] | None = None,
) -> AskWajeez:
    if rag_indexing.status == "completed" and rag_indexing.indexed_chunks > 0:
        grounding = "rag"
    elif raw_contents or ai_analysis or start_here or architecture_map.nodes:
        grounding = "analysis_context"
    else:
        grounding = "limited"

    suggested_questions: list[str] = list(verified_questions or [])
    node_labels = [
        node.label
        for node in architecture_map.nodes
        if node.label and node.type != "unknown"
    ]

    if suggested_questions:
        pass
    elif {"Core Framework", "App / Request Handling"}.issubset(set(node_labels)):
        suggested_questions.extend(
            [
                "How does the Flask app object connect routing and request handling?",
                "Which files define blueprints, sessions, and config?",
            ]
        )
    elif node_labels:
        suggested_questions.append(f"How should I read the {node_labels[0]} part?")
        if len(node_labels) >= 2:
            suggested_questions.append(f"How do {node_labels[0]} and {node_labels[1]} connect?")
    else:
        suggested_questions.append("Which source files explain the main behavior?")

    if not verified_questions:
        core_item = next(
            (
                item
                for item in start_here
                if item.category in {"entry_point", "core_flow"}
            ),
            start_here[0] if start_here else None,
        )
        if core_item:
            suggested_questions.append(f"What should I notice in {core_item.path}?")
        else:
            suggested_questions.append("Which file controls the core logic?")

        if start_here:
            first_paths = [item.path for item in start_here[:2] if item.path]
            if len(first_paths) == 2:
                suggested_questions.append(
                    f"Why read {first_paths[0]} before {first_paths[1]}?"
                )
        elif len(node_labels) >= 2:
            suggested_questions.append("How do the main parts connect?")

    deduped_questions: list[str] = []
    for question in suggested_questions:
        if question not in deduped_questions:
            deduped_questions.append(question)

    return AskWajeez(
        repo_full_name=f"{owner}/{repo}",
        grounding=grounding,
        indexed_chunks=rag_indexing.indexed_chunks,
        suggested_questions=deduped_questions[:4],
    )


async def _run_initial_indexing(
    owner: str,
    repo: str,
    raw_contents: list[dict],
) -> RagIndexing:
    if not _env_bool("ENABLE_INITIAL_INDEXING", False):
        return RagIndexing(
            enabled=False,
            indexed_chunks=0,
            status="indexing_skipped",
            reason="File indexing was skipped for this analysis.",
        )

    try:
        repo_full_name = f"{owner}/{repo}"
        chunks = build_chunks(raw_contents, repo_full_name)

        if not chunks:
            return RagIndexing(
                enabled=False,
                indexed_chunks=0,
                status="skipped_no_chunks",
                reason="No readable repository chunks were available for indexing.",
            )

        missing_env = _rag_env_missing()
        if missing_env:
            return RagIndexing(
                enabled=False,
                indexed_chunks=0,
                status="unavailable",
                reason=(
                    "Missing required environment variables: "
                    f"{', '.join(missing_env)}."
                ),
            )

        embeddings = await embed_texts([chunk["text"] for chunk in chunks])
        if embeddings is None or len(embeddings) != len(chunks):
            return RagIndexing(
                enabled=False,
                indexed_chunks=0,
                status="failed",
                reason=(
                    "Embedding generation failed or returned an unexpected "
                    "number of vectors."
                ),
            )

        cleared_previous = await delete_repo_chunks(repo_full_name)
        if not cleared_previous:
            return RagIndexing(
                enabled=False,
                indexed_chunks=0,
                status="failed",
                reason=(
                    "The previous repository index could not be cleared safely, "
                    "so stale chunks were not reused."
                ),
            )

        count = await upsert_chunks(chunks, embeddings)
        return RagIndexing(
            enabled=count > 0,
            indexed_chunks=count,
            status="completed" if count > 0 else "failed",
            reason=(
                None
                if count > 0
                else "Pinecone upsert returned zero indexed chunks."
            ),
        )
    except Exception as exc:
        logger.warning("RAG indexing failed: %s", type(exc).__name__)
        return RagIndexing(
            enabled=False,
            indexed_chunks=0,
            status="failed",
            reason="Unexpected RAG indexing failure.",
        )


async def _enforce_analyze_rate_limit(
    request: Request,
    user_id: Optional[str] = Depends(get_optional_user_id),
) -> AsyncIterator[None]:
    started = time.perf_counter()
    enforce_rate_limit(
        request=request,
        user_id=user_id,
        scope="analyze",
        limit_env="ANALYSIS_RATE_LIMIT_PER_MINUTE",
        default_limit=DEFAULT_ANALYSIS_RATE_LIMIT_PER_MINUTE,
    )

    lease = await acquire_analysis_quota(request, user_id)
    try:
        yield
    finally:
        try:
            await release_analysis_quota(lease)
        except Exception as exc:
            _log_analysis_event(
                "quota_release",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                error_type=type(exc).__name__,
                event="failed",
            )
        else:
            _log_analysis_event(
                "quota_release",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                event="completed",
            )


async def _log_analyze_request(
    body: AnalyzeRequest,
) -> AsyncIterator[None]:
    tokens = _start_request_context()
    owner, repo = _repo_identity(body)
    if owner and repo:
        _log_analysis_event(
            "request_received",
            owner=owner,
            repo=repo,
            event="started",
        )
    else:
        _log_analysis_event(
            "request_received",
            error_type="InvalidRepositoryUrl",
            event="failed",
            status_code=400,
        )
    try:
        yield
    finally:
        _reset_request_context(tokens)


@router.post(
    "/analyze",
    response_model=AnalyzeResponse,
    dependencies=[
        Depends(_log_analyze_request),
        Depends(_enforce_analyze_rate_limit),
    ],
)
async def analyze_repo(
    body: AnalyzeRequest,
    user_id: Optional[str] = Depends(get_optional_user_id),
    request: Request = None,
):
    if request is not None and not user_id:
        ensure_guest_session(request)
    principal_token = _ASK_EVIDENCE_PRINCIPAL.set(ask_evidence_principal(request, user_id))
    direct_context = None
    owner, repo = _repo_identity(body)
    if _ANALYSIS_REQUEST_ID.get() is None:
        direct_context = _start_request_context()
        _log_analysis_event(
            "request_received",
            owner=owner,
            repo=repo,
            error_type=(None if owner and repo else "InvalidRepositoryUrl"),
            event=("started" if owner and repo else "failed"),
            status_code=(None if owner and repo else 400),
        )
    try:
        return await asyncio.wait_for(
            _analyze_repo_workflow(body, user_id),
            timeout=_analysis_timeout_seconds(),
        )
    except TimeoutError:
        state = _ANALYSIS_STATE.get() or {}
        _log_analysis_event(
            state.get("last_stage") or "request_received",
            owner=owner,
            repo=repo,
            elapsed_ms=int(_analysis_timeout_seconds() * 1000),
            error_type="AnalysisTimeout",
            event="failed",
            status_code=504,
        )
        raise HTTPException(status_code=504, detail=ANALYSIS_TIMEOUT_DETAIL)
    except asyncio.CancelledError:
        state = _ANALYSIS_STATE.get() or {}
        _log_analysis_event(
            state.get("last_stage") or "request_received",
            owner=owner,
            repo=repo,
            error_type="AnalysisCancelled",
            event="cancelled",
        )
        raise
    except HTTPException as exc:
        state = _ANALYSIS_STATE.get() or {}
        safe_log_fields = getattr(exc, "safe_log_fields", {})
        safe_error_type = getattr(
            exc,
            "safe_error_type",
            type(exc).__name__,
        )
        _log_analysis_event(
            state.get("last_stage") or "request_received",
            owner=owner,
            repo=repo,
            error_type=safe_error_type,
            event="failed",
            status_code=exc.status_code,
            **safe_log_fields,
        )
        raise
    except Exception as exc:
        state = _ANALYSIS_STATE.get() or {}
        _log_analysis_event(
            state.get("last_stage") or "request_received",
            owner=owner,
            repo=repo,
            error_type=type(exc).__name__,
            event="failed",
            status_code=500,
        )
        raise HTTPException(
            status_code=500,
            detail=GENERIC_ANALYSIS_ERROR_DETAIL,
        )
    finally:
        _ASK_EVIDENCE_PRINCIPAL.reset(principal_token)
        if direct_context is not None:
            _reset_request_context(direct_context)


@request_cache_context
async def _analyze_repo_workflow(
    body: AnalyzeRequest,
    user_id: Optional[str],
):
    ask_principal = _ASK_EVIDENCE_PRINCIPAL.get() or ask_evidence_principal(None, user_id)
    try:
        owner, repo = parse_github_url(body.github_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    with _analysis_stage("github_metadata_fetch", owner, repo) as metadata_stage:
        raw_metadata = await fetch_github_metadata(owner, repo)
        metadata = RepoMetadata(**raw_metadata)
        canonical_owner = str(raw_metadata.get("canonical_owner") or owner)
        canonical_repo = str(raw_metadata.get("canonical_repo") or repo)
        metadata_stage.update(
            {
                "canonical_owner": canonical_owner,
                "canonical_repo": canonical_repo,
                "original_owner": owner,
                "original_repo": repo,
                "redirect_count": int(raw_metadata.get("redirect_count") or 0),
            }
        )

    owner = canonical_owner
    repo = canonical_repo

    if metadata.private:
        raise HTTPException(
            status_code=400,
            detail="Private repositories are not supported. Please submit a public GitHub repository.",
        )

    branch = metadata.default_branch or "main"
    with _analysis_stage("github_tree_fetch", owner, repo) as stage:
        tree_result = await fetch_file_tree(owner, repo, branch)
        if isinstance(tree_result, dict):
            raw_tree = tree_result.get("tree", [])
            github_tree_truncated = bool(tree_result.get("truncated", False))
            commit = str(tree_result.get("commit_sha") or "")
            if immutable_ref(commit):
                branch = commit
        else:
            raw_tree = tree_result
            github_tree_truncated = False
        stage["tree_count"] = sum(
            1 for item in raw_tree if item.get("type") == "blob"
        )
    known_files, known_directories = tree_path_sets(raw_tree)
    set_analysis_identity(f"{owner}/{repo}", branch, body.surface_id)
    selection_candidates = {
        _normalise_path(item.get("path", "")): int(item.get("size") or 0)
        for item in raw_tree
        if item.get("type") == "blob" and _normalise_path(item.get("path", ""))
    }

    with _analysis_stage(
        "file_filtering",
        owner,
        repo,
        tree_count=stage["tree_count"],
    ) as filtering_stage:
        file_tree = FileTreeSummary(**filter_tree(raw_tree))
        selection_file_tree = file_tree.model_copy(deep=True)
        analysis_mode = _analysis_mode(file_tree, github_tree_truncated)
        filtering_stage["analysis_mode"] = analysis_mode
        filtering_stage["selected_files_count"] = len(
            file_tree.important_files
        )
    warnings: list[str] = []
    coverage_notes = (
        [COVERAGE_NOTE, COVERAGE_SECONDARY_NOTE]
        if analysis_mode == "large_repo"
        else []
    )

    with _analysis_stage(
        "file_reading",
        owner,
        repo,
        tree_count=file_tree.total_files,
        analysis_mode=analysis_mode,
    ) as reading_stage:
        try:
            read_result = await read_important_files(
                owner,
                repo,
                branch,
                file_tree.important_files,
                candidate_files=selection_candidates,
                folders=file_tree.folders,
                selected_surface_id=body.surface_id,
            )
        except SurfaceSelectionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        reading_stage["selected_files_count"] = len(
            read_result.get("selected_paths", [])
        )
        reading_stage["read_files_count"] = len(read_result.get("files", []))
        reading_stage["skipped_files_count"] = len(
            read_result.get("skipped", [])
        )
        acquisition = read_result.get("adaptive_acquisition") or {}
        if acquisition:
            reading_stage["orientation_files_count"] = acquisition.get(
                "orientation_file_count", 0
            )
            reading_stage["orientation_bytes"] = acquisition.get(
                "orientation_bytes", 0
            )
            reading_stage["deep_files_count"] = acquisition.get(
                "deep_file_count", 0
            )
            reading_stage["deep_source_bytes"] = acquisition.get(
                "deep_source_bytes", 0
            )
            reading_stage["primary_product_surfaces"] = acquisition.get(
                "selected_primary_product_surfaces", []
            )
            reading_stage["unresolved_primary_surfaces"] = acquisition.get(
                "unresolved_primary_surfaces", {}
            )
    selected_paths = read_result.get("selected_paths", [])
    raw_contents = read_result.get("files", [])
    skipped_files = read_result.get("skipped", [])
    important_files_content = [FileContentItem(**item) for item in raw_contents]

    skipped_oversized = _count_skips(skipped_files, {"oversized"})
    skipped_binary_non_utf8 = _count_skips(
        skipped_files,
        {"binary", "binary_or_unsupported", "non_utf8"},
    )
    failed_raw_fetch = _count_skips(
        skipped_files,
        {"fetch_error", "non_200", "timeout"},
    )
    unsupported_count = _count_skips(skipped_files, {"unsupported_file_type"})

    if skipped_oversized:
        warnings.append(
            f"Skipped {skipped_oversized} selected file(s) because they exceeded the safe size limit."
        )
    if skipped_binary_non_utf8:
        warnings.append(
            f"Skipped {skipped_binary_non_utf8} selected file(s) because they were binary or not UTF-8 text."
        )
    if failed_raw_fetch:
        warnings.append(
            f"Failed to fetch {failed_raw_fetch} selected file(s) from GitHub raw content."
        )
    if unsupported_count:
        warnings.append(
            f"Skipped {unsupported_count} selected non-text file(s); analysis "
            "continued with readable source, configuration, and documentation files."
        )

    surface_selection = SurfaceSelection(
        **(read_result.get("surface_selection") or {})
    )
    with _analysis_stage("repository_code_index", owner, repo) as index_stage:
        repository_code_index = await build_repository_code_index(
            owner=owner,
            repo=repo,
            ref=branch,
            raw_tree=raw_tree,
            preloaded_contents=raw_contents,
            tree_truncated=github_tree_truncated,
        )
        repository_code_index_handle = repository_code_index_descriptor(
            repository_code_index
        )
        index_metrics = repository_code_index.get("metrics") or {}
        index_stage["indexed_files"] = index_metrics.get("indexed_files", 0)
        index_stage["symbols"] = index_metrics.get("symbols", 0)
        index_stage["relationships"] = index_metrics.get("relationships", 0)
        index_stage["index_size_bytes"] = index_metrics.get("index_size_bytes", 0)
    if surface_selection.analysis_mode == "surface_selection_required":
        identity = read_result.get("repository_identity") or {}
        identity_purpose = str(
            identity.get("purpose")
            or metadata.description
            or f"{owner}/{repo} repository"
        )
        identity_sources = [
            str(path)
            for path in identity.get("source_paths", [])
            if str(path) in known_files
        ]
        file_tree.important_files = []
        ingestion_summary = IngestionSummary(
            analysis_mode=analysis_mode,
            total_files=file_tree.total_files,
            tree_count=file_tree.total_files,
            selected_files_count=len(selected_paths),
            read_files_count=len(raw_contents),
            skipped_files_count=len(skipped_files),
            skipped_oversized_files_count=skipped_oversized,
            skipped_binary_non_utf8_files_count=skipped_binary_non_utf8,
            failed_raw_fetch_count=failed_raw_fetch,
            github_tree_truncated=github_tree_truncated,
            ai_analysis_skipped=True,
            rag_indexing_status="not_started",
            stage_timings_ms=dict(
                (_ANALYSIS_STATE.get() or {}).get("stage_timings_ms") or {}
            ),
        )
        return AnalyzeResponse(
            owner=owner,
            repo=repo,
            status="valid",
            analysis_mode="surface_selection_required",
            repository_size_mode=analysis_mode,
            surface_selection=surface_selection,
            tree_count=file_tree.total_files,
            selected_files_count=len(selected_paths),
            read_files_count=len(raw_contents),
            skipped_files_count=len(skipped_files),
            coverage_notes=coverage_notes,
            metadata=metadata,
            file_tree=file_tree,
            important_files_content=important_files_content,
            ingestion_summary=ingestion_summary,
            warnings=warnings,
            repository_code_index=repository_code_index_handle,
            project_brief=ProjectBrief(
                what_it_does=identity_purpose,
                why_it_exists=identity_purpose,
                who_it_is_for="Developers and users of the repository's verified product surfaces.",
                problem_it_solves=identity_purpose,
                how_it_works=(
                    "Repository identity and runtime metadata are verified. Choose a product "
                    "surface before Wajeez acquires and analyzes deep code evidence."
                ),
                what_matters_most="Select the product surface you want to understand.",
                most_important_thing="Deep architecture analysis has not started yet.",
                confidence=str(identity.get("confidence") or "medium"),
                evidence_files=identity_sources,
            ),
        )

    with _analysis_stage(
        "structure_analysis",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ):
        structure = ProjectStructure(
            **analyze_structure(
                file_tree.folders, file_tree.important_files, raw_contents
            )
        )

    with _analysis_stage(
        "import_analysis",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ):
        raw_imports = analyze_imports(raw_contents, known_paths=known_files)
        import_relationships = [
            ImportRelationship(**rel) for rel in raw_imports
        ]
        graph_json = GraphJson(
            **build_graph(file_tree.important_files, raw_imports)
        )
    with _analysis_stage(
        "evidence_ir",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ) as evidence_ir_stage:
        evidence_ir = build_evidence_ir(
            raw_contents,
            selection_details=read_result.get("selection_details", []),
            known_paths=known_files,
            code_index=repository_code_index,
            repository_map=read_result.get("repository_map"),
        )
        evidence_ir_metrics = evidence_ir_summary(evidence_ir)
        evidence_ir_stage["symbol_count"] = evidence_ir_metrics["symbol_count"]
        evidence_ir_stage["relationship_count"] = evidence_ir_metrics[
            "relationship_count"
        ]
        evidence_ir_stage["unsupported_relationship_count"] = evidence_ir_metrics[
            "unsupported_relationship_count"
        ]
        read_result["evidence_ir"] = evidence_ir.to_dict()
    with _analysis_stage(
        "semantic_architecture",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ) as semantic_architecture_stage:
        flow_ranking_context = build_flow_ranking_context(
            raw_contents,
            read_result.get("selection_details", []),
            repository=f"{owner}/{repo}",
            anchor_model=read_result.get("_anchor_model_object"),
        )
        semantic_architecture = build_semantic_architecture(
            evidence_ir,
            flow_ranking_context=flow_ranking_context,
        )
        semantic_metrics = semantic_architecture_summary(semantic_architecture)
        semantic_architecture_stage["runtime_unit_count"] = semantic_metrics[
            "runtime_unit_count"
        ]
        semantic_architecture_stage["component_count"] = semantic_metrics[
            "component_count"
        ]
        semantic_architecture_stage["principal_flow_count"] = semantic_metrics[
            "principal_flow_count"
        ]
        semantic_architecture_stage["unsupported_transition_count"] = (
            semantic_metrics["unsupported_transition_count"]
        )
        # Internal-only hand-off. The public response schema and visible graph
        # continue to use the protected pre-Phase-3 paths below.
        read_result["semantic_architecture"] = semantic_architecture.to_dict()
        boundary_relationship_types = {
            "auth_dependency", "auth_usage", "authorization", "config_read",
            "database_query", "database_read", "database_write", "environment_read",
            "external_api_call", "http_request", "native_runtime_delegation",
            "delegates_to_native_runtime",
        }
        boundary_paths = {
            path
            for relationship in evidence_ir.relationships
            if relationship.relationship_type in boundary_relationship_types
            for path in (relationship.source_file, relationship.target_file)
            if path
        }
        anchor_model_object = read_result.get("_anchor_model_object")
        if anchor_model_object is not None:
            coverage = build_runtime_anchor_coverage(
                anchor_model_object,
                read_result.get("runtime_candidates", []),
                read_result.get("selection_details", []),
                semantic_components=semantic_architecture.components,
                principal_flows=semantic_architecture.principal_flows,
                boundary_paths=boundary_paths,
            )
            read_result["anchor_coverage"] = [item.to_dict() for item in coverage]
    with _analysis_stage(
        "evidence_architecture_graph",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ) as evidence_graph_stage:
        evidence_architecture_graph = build_evidence_architecture_graph(
            semantic_architecture,
            evidence_ir,
        )
        evidence_graph_metrics = evidence_architecture_graph_summary(
            evidence_architecture_graph
        )
        evidence_graph_stage["node_count"] = evidence_graph_metrics["node_count"]
        evidence_graph_stage["edge_count"] = evidence_graph_metrics["edge_count"]
        evidence_graph_stage["unsupported_edge_count"] = evidence_graph_metrics[
            "unsupported_edge_count"
        ]
        # Preserve the independent Phase 4 graph. Phase 6 projects its concise
        # semantic nodes and verified edges without exposing raw registry data.
        read_result["evidence_architecture_graph"] = (
            evidence_architecture_graph.to_dict()
        )
    execution_flow_raw = build_execution_flow(
        raw_contents,
        raw_imports,
        structure.model_dump(),
        known_files,
    )
    symbols_raw = build_symbol_index(raw_contents)
    legacy_presented_important_files = rerank_important_files(
        file_tree.important_files,
        raw_contents,
        raw_imports,
        structure.model_dump(),
        execution_flow_raw,
    )
    graph_json = GraphJson(
        **build_graph(legacy_presented_important_files, raw_imports)
    )

    with _analysis_stage(
        "tech_stack_analysis",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ):
        legacy_tech_stack_raw = analyze_tech_stack(raw_contents)

    # Retain the legacy map for backward-compatible clients. Phase 6 clients use
    # professional_analysis.architecture_graph instead.
    architecture_map = ArchitectureMap(
        **build_architecture_map(
            important_files=legacy_presented_important_files,
            tech_stack=legacy_tech_stack_raw,
            structure=structure.model_dump(),
            import_relationships=raw_imports,
        )
    )

    with _analysis_stage(
        "unified_professional_analysis",
        owner,
        repo,
        analysis_mode=analysis_mode,
    ) as unified_stage:
        unified_analysis = build_unified_professional_analysis(
            repository=f"{owner}/{repo}",
            ir=evidence_ir,
            architecture=semantic_architecture,
            graph=evidence_architecture_graph,
            legacy_tech_stack=legacy_tech_stack_raw,
            read_files_content=raw_contents,
            anchor_model=read_result.get("_anchor_model_object"),
            runtime_candidates=read_result.get("runtime_candidates", []),
        )
        unified_metrics = unified_analysis_summary(unified_analysis)
        unified_stage["capability_count"] = unified_metrics["capability_count"]
        unified_stage["important_file_count"] = unified_metrics[
            "important_file_count"
        ]
        unified_stage["unsupported_claim_count"] = unified_metrics[
            "unsupported_claim_count"
        ]
        unified_stage["repository_architecture_coverage"] = unified_metrics[
            "repository_architecture_coverage"
        ]
        unified_stage["repository_architecture_confidence"] = unified_metrics[
            "repository_architecture_confidence"
        ]
        # Keep the full internal representation for diagnostics. The response
        # receives a separate concise projection below.
        read_result["unified_professional_analysis"] = unified_analysis.to_dict()

    with _analysis_stage("product_projection", owner, repo, analysis_mode=analysis_mode) as product_stage:
        product = build_product_projection(
            f"{owner}/{repo}", evidence_ir, semantic_architecture, raw_contents,
            import_relationships=raw_imports,
        )
        product_stage["component_count"] = len(product.components) if product else 0
        product_stage["flow_step_count"] = len(product.flow["steps"]) if product else 0
        product_stage["unsupported_claim_count"] = len(product.errors) if product else 0
    if product and product.errors:
        raise ValueError("Product projection contains unsupported architectural claims")

    file_tree.important_files = (
        [item["path"] for item in product.important_files]
        if product else [item.path for item in unified_analysis.important_files]
    )
    important_file_details = (
        [ImportantFileEvidence(
            path=item["path"], reason=item["why_it_matters"],
            signals=[item["role"]], was_read=item["read_status"] == "read",
            grounding="strong", score=item["score"],
        ) for item in product.important_files]
        if product else [ImportantFileEvidence(**item) for item in project_important_file_details(unified_analysis)]
    )
    tech_stack = TechStack(**(project_product_tech_stack(product) if product else project_tech_stack(unified_analysis)))
    if product:
        architecture_map = ArchitectureMap(**project_product_legacy_map(product))

    _append_unique(
        warnings,
        _build_analysis_limit_warnings(
            file_tree=selection_file_tree,
            selected_paths=selected_paths,
            raw_contents=raw_contents,
            import_relationships=raw_imports,
            graph_json=graph_json,
            tech_stack=tech_stack,
        ),
    )

    reading_path_raw = (
        [{"title": f"{item['order']}. {item['path']}",
          "description": item["what_to_understand"], "files": [item["path"]],
          "reason": item["why_now"]} for item in product.start_here]
        if product else project_reading_path(unified_analysis)
    )
    reading_path = [ReadingStep(**step) for step in reading_path_raw]

    start_here_raw = (
        [{"order": item["order"], "path": item["path"],
          "reason": item["why_now"], "what_to_notice": item["what_to_understand"],
          "category": item["category"], "connects_to": item["connects_to_next"],
          "evidence_strength": "strong"} for item in product.start_here]
        if product else project_start_here(unified_analysis)
    )
    start_here = [StartHereItem(**item) for item in start_here_raw]

    # Phase 5 uses deterministic wording assembled from verified semantic
    # entities.  This replaces the prior free-form synthesis call and therefore
    # introduces no generated paths, components, flows, claims, or extra calls.
    with _analysis_stage(
        "ai_analysis",
        owner,
        repo,
        analysis_mode=analysis_mode,
        selected_files_count=len(selected_paths),
        read_files_count=len(raw_contents),
    ) as ai_stage:
        ai_raw = (
            {"overview": product.brief["identity"],
             "architecture_summary": product.brief["execution_model"],
             "main_features": [node["responsibility"] for node in product.components
                               if node["type"] != "external_caller"][:4],
             "suggestions": [item["question"] for item in product.questions],
             "health_notes": []}
            if product else project_ai_analysis(unified_analysis)
        )
        ai_stage["mode"] = "deterministic_verified_model"
        ai_stage["llm_calls"] = 0
    ai_analysis = AIAnalysis(**ai_raw)
    ai_analysis_skipped = True

    with _analysis_stage(
        "rag_indexing",
        owner,
        repo,
        readable_files_count=len(raw_contents),
    ):
        rag_indexing = await _run_initial_indexing(owner, repo, raw_contents)
    if rag_indexing.status == "indexing_skipped":
        warnings.append(
            "File indexing was skipped for this analysis. Ask Wajeez can use verified repository evidence."
        )
    elif rag_indexing.status != "completed":
        warnings.append(
            f"Vector indexing status is {rag_indexing.status}; Ask Wajeez can use verified repository evidence."
        )

    response_started = time.perf_counter()
    ingestion_summary = IngestionSummary(
        analysis_mode=analysis_mode,
        total_files=file_tree.total_files,
        tree_count=file_tree.total_files,
        selected_files_count=len(selected_paths),
        read_files_count=len(raw_contents),
        skipped_files_count=len(skipped_files),
        skipped_oversized_files_count=skipped_oversized,
        skipped_binary_non_utf8_files_count=skipped_binary_non_utf8,
        failed_raw_fetch_count=failed_raw_fetch,
        github_tree_truncated=github_tree_truncated,
        ai_analysis_skipped=ai_analysis_skipped,
        rag_indexing_status=rag_indexing.status,
        stage_timings_ms=dict((_ANALYSIS_STATE.get() or {}).get("stage_timings_ms") or {}),
    )

    project_brief = ProjectBrief(**(
        project_product_brief(product) if product else
        project_project_brief(unified_analysis, evidence_ir)
    ))
    ask_wajeez = _build_ask_wajeez(
        owner=owner,
        repo=repo,
        rag_indexing=rag_indexing,
        raw_contents=raw_contents,
        ai_analysis=ai_analysis,
        start_here=start_here,
        architecture_map=architecture_map,
        verified_questions=(
            [item["question"] for item in product.questions] if product else
            [item.question for item in unified_analysis.suggested_questions]
        ),
    )
    if product and not product.questions:
        ask_wajeez.suggested_questions = []
    appendix = AnalysisAppendix(
        tech_stack=tech_stack,
        important_files=file_tree.important_files,
        important_file_evidence=important_file_details,
        technical_details=structure,
        raw_imports=import_relationships,
        graph_internals=graph_json,
        health_notes=ai_analysis.health_notes if ai_analysis else [],
        ingestion_summary=ingestion_summary,
        warnings=warnings,
        readable_file_previews=important_files_content,
    )
    professional_public = project_public_professional_analysis(
        unified_analysis, evidence_ir, semantic_architecture, evidence_architecture_graph
    )
    if product:
        professional_public = project_product_professional(professional_public, product)
    professional_analysis = ProfessionalAnalysis(**professional_public)

    # Ask handoff consumes the successful, frozen analysis products. No bundle
    # contents are added to the public response or to browser snapshots.
    analysis_context_id = None
    if ask_principal and immutable_ref(branch):
        try:
            ask_bundle = build_ask_evidence_bundle(
                f"{owner}/{repo}", branch, raw_contents, evidence_ir,
                semantic_architecture, repository_code_index, product,
                rag_indexing=rag_indexing, professional_evidence=professional_public,
                surface_selection=surface_selection,
            )
            analysis_context_id = await save_ask_evidence_bundle(ask_bundle, principal=ask_principal)
        except AskPersistenceError:
            raise HTTPException(status_code=503, detail={
                "code": "ask_persistence_unavailable",
                "retryable": True,
                "message": "Analysis completed, but Ask evidence could not be saved. Please retry when storage is available.",
            })
        except Exception as exc:
            logger.warning("Ask evidence handoff unavailable: %s", type(exc).__name__)
        if not analysis_context_id:
            if shared_ask_storage_required():
                raise HTTPException(status_code=503, detail={
                    "code": "ask_persistence_unavailable", "retryable": True,
                    "message": "Analysis completed, but Ask evidence could not be saved. Please retry when storage is available.",
                })
            warnings.append("Verified Ask evidence could not be persisted for this analysis.")

    response = AnalyzeResponse(
        owner=owner,
        repo=repo,
        analysis_mode="automatic",
        repository_size_mode=analysis_mode,
        surface_selection=surface_selection,
        tree_count=file_tree.total_files,
        selected_files_count=len(selected_paths),
        read_files_count=len(raw_contents),
        skipped_files_count=len(skipped_files),
        coverage_notes=coverage_notes,
        metadata=metadata,
        file_tree=file_tree,
        important_files_content=important_files_content,
        important_file_details=important_file_details,
        symbols=[SymbolRecord(**item) for item in symbols_raw],
        execution_flow=ExecutionFlow(**execution_flow_raw),
        tech_stack=tech_stack,
        structure=structure,
        import_relationships=import_relationships,
        graph_json=graph_json,
        ai_analysis=ai_analysis,
        reading_path=reading_path,
        rag_indexing=rag_indexing,
        ingestion_summary=ingestion_summary,
        warnings=warnings,
        project_brief=project_brief,
        start_here=start_here,
        architecture_map=architecture_map,
        ask_wajeez=ask_wajeez,
        appendix=appendix,
        professional_analysis=professional_analysis,
        repository_code_index=repository_code_index_handle,
        analysis_context_id=analysis_context_id,
    )
    _log_analysis_event(
        "response_building",
        owner=owner,
        repo=repo,
        elapsed_ms=int((time.perf_counter() - response_started) * 1000),
        tree_count=file_tree.total_files,
        selected_files_count=len(selected_paths),
        read_files_count=len(raw_contents),
        skipped_files_count=len(skipped_files),
        analysis_mode=analysis_mode,
    )
    return response
