"""Bounded, deterministic question-time repository evidence acquisition.

This module does not assign architecture from paths.  Paths are used only to
choose a small set of files to inspect; symbols and relationships are admitted
only after the existing Evidence IR and Phase 7G semantic contracts verify
their syntax, endpoint, direction, and meaning.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import os
import re
import time
from typing import Iterable

from app.analyzers.evidence import explicit_path_mentions, normalize_repo_path
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.retrieval_grounding import requested_paths, requested_symbols
from app.analyzers.retrieval_grounding import analysis_known_paths
from app.services.github_service import (
    fetch_file_content,
    fetch_file_tree,
    fetch_query_source_content,
    shared_file_content_client,
)


MAX_ON_DEMAND_FILES = 12
MAX_ON_DEMAND_FILE_BYTES = 64_000
MAX_SYMBOL_SOURCE_FILE_BYTES = 512 * 1024
MAX_ON_DEMAND_TOTAL_BYTES = 512 * 1024
MAX_ON_DEMAND_DEPTH = 3
MAX_ON_DEMAND_LATENCY_SECONDS = 20.0
MAX_ON_DEMAND_ROUNDS = 3
INITIAL_BATCH_SIZE = 4
TREE_CACHE_TTL_SECONDS = 120.0
TREE_CACHE_MAX_ENTRIES = 8
_TREE_CACHE: OrderedDict[tuple[str, str, str], tuple[float, dict]] = OrderedDict()

SUPPORTED_SOURCE_EXTENSIONS = {
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".py",
}
ORIENTATION_NAMES = {
    "readme", "readme.md", "readme.rst", "readme.txt",
    "package.json", "pyproject.toml", "setup.py", "setup.cfg",
}
AUXILIARY_SEGMENTS = {
    "__tests__", "benchmark", "benchmarks", "docs", "examples", "fixtures",
    "generated", "migrations", "storybook", "tests", "test", "vendor",
}
ARCHITECTURE_INTENTS = {
    "architecture", "execution_data_flow", "cross_file_relationship",
    "routing", "authentication", "data_layer", "configuration", "entry_point",
}

# Query concepts guide which files to inspect; they never assign relationship
# semantics.  Any resulting architecture evidence still has to pass the IR
# semantic contracts below.
ACQUISITION_CONCEPTS: dict[str, set[str]] = {
    "routing": {"route", "router", "routing", "url", "endpoint", "handler", "dispatch", "request"},
    "route": {"route", "router", "routing", "url", "endpoint", "handler", "dispatch", "request"},
    "api": {"api", "route", "router", "endpoint", "handler", "request"},
    "data": {"data", "database", "db", "model", "query", "repository", "storage", "persist"},
    "database": {"data", "database", "db", "model", "query", "repository", "storage", "persist"},
    "authentication": {"authentication", "auth", "session", "login", "token", "guard"},
    "configuration": {"configuration", "config", "settings", "environment", "env", "loader"},
    "command": {"command", "cli", "main", "dispatch", "run"},
    "cli": {"command", "cli", "main", "dispatch", "run"},
    "server": {"server", "application", "app", "runtime", "startup", "main"},
    "application": {"server", "application", "app", "runtime", "startup", "main"},
    "app": {"server", "application", "app", "runtime", "startup", "main"},
    "main": {"command", "cli", "server", "application", "runtime", "startup", "run"},
    "proxy": {"proxy", "server", "connection", "layer", "addon", "runtime"},
    "addon": {"addon", "plugin", "extension", "hook", "runtime"},
    "adapter": {"adapter", "transport", "handler", "http", "request"},
    "transport": {"adapter", "transport", "handler", "http", "request"},
    "procedure": {"procedure", "router", "handler", "request"},
    "document": {"document", "sign", "signing", "signature"},
    "signing": {"document", "sign", "signing", "signature"},
}


@dataclass
class OnDemandEvidenceResult:
    chunks: list[dict] = field(default_factory=list)
    known_paths: set[str] = field(default_factory=set)
    files_read: list[str] = field(default_factory=list)
    bytes_read: int = 0
    depth_reached: int = 0
    elapsed_ms: int = 0
    status: str = "not_needed"
    trigger_reason: str = ""
    rejected: list[str] = field(default_factory=list)
    rounds: list[dict] = field(default_factory=list)

    @property
    def rounds_completed(self) -> int:
        return len(self.rounds)


def _professional(context: dict) -> dict:
    value = context.get("professional_evidence") or context.get(
        "professional_analysis"
    ) or context.get("unified_professional_analysis")
    return value if isinstance(value, dict) else {}


def _within(path: str, root: str) -> bool:
    return not root or root == "." or path == root or path.startswith(f"{root}/")


def _primary_surface_roots(context: dict) -> tuple[str, ...]:
    selection = context.get("surface_selection") or {}
    selected_id = str(selection.get("selected_surface_id") or "")
    if selected_id:
        for candidate in selection.get("candidate_surfaces") or []:
            if (
                isinstance(candidate, dict)
                and str(candidate.get("surface_id") or "") == selected_id
            ):
                root = normalize_repo_path(candidate.get("root")) or "."
                return (root,)

    model = _professional(context)
    coverage = model.get("architecture_coverage") or {}
    roots: list[str] = []
    for runtime in coverage.get("runtime_tracks") or []:
        if not isinstance(runtime, dict):
            continue
        runtime_id = str(runtime.get("runtime_id") or "")
        if runtime_id.startswith("runtime:"):
            root = normalize_repo_path(runtime_id.split(":", 1)[1]) or "."
            if root not in roots:
                roots.append(root)
    return tuple(roots[:3]) or (".",)


def _anchor_paths(context: dict) -> list[str]:
    output: list[str] = []
    selection = context.get("surface_selection") or {}
    selected_id = str(selection.get("selected_surface_id") or "")
    for candidate in selection.get("candidate_surfaces") or []:
        if not isinstance(candidate, dict):
            continue
        if selected_id and str(candidate.get("surface_id") or "") != selected_id:
            continue
        for anchor in candidate.get("verified_anchors") or []:
            if isinstance(anchor, dict):
                path = normalize_repo_path(anchor.get("path"))
                if path and path not in output:
                    output.append(path)
    model = _professional(context)
    architecture = model.get("architecture_summary") or {}
    for runtime in architecture.get("runtime_units") or []:
        if not isinstance(runtime, dict):
            continue
        for value in runtime.get("entry_points") or []:
            path = normalize_repo_path(value)
            if path and path not in output:
                output.append(path)
    coverage = model.get("architecture_coverage") or {}
    for runtime in coverage.get("runtime_tracks") or []:
        if not isinstance(runtime, dict):
            continue
        for value in runtime.get("anchor_paths") or []:
            path = normalize_repo_path(value)
            if path and path not in output:
                output.append(path)
    return output


def _repository_identity(context: dict) -> str:
    model = _professional(context)
    brief = model.get("project_brief") or {}
    parts = [
        str(brief.get(key) or "").strip()
        for key in ("identity", "behavior", "users_and_triggers")
    ]
    return " ".join(part for part in parts if part)


def _tree_paths(tree: dict) -> tuple[set[str], dict[str, int]]:
    paths: set[str] = set()
    sizes: dict[str, int] = {}
    for item in tree.get("tree") or []:
        if not isinstance(item, dict) or item.get("type") != "blob":
            continue
        path = normalize_repo_path(item.get("path"))
        if not path:
            continue
        paths.add(path)
        try:
            sizes[path] = max(0, int(item.get("size") or 0))
        except (TypeError, ValueError):
            sizes[path] = 0
    return paths, sizes


def _tokens(value: str) -> set[str]:
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    expanded = expanded.replace("_", " ").replace("-", " ")
    return {
        token.casefold()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", expanded)
        if token.casefold() not in {
            "does", "from", "how", "implemented", "implementation", "project",
            "repository", "the", "this", "what", "where", "which", "with",
        }
    }


def _expanded_tokens(value: str) -> set[str]:
    tokens = _tokens(value)
    expanded = set(tokens)
    for token in tokens:
        expanded.update(ACQUISITION_CONCEPTS.get(token, set()))
        if token.endswith("s") and len(token) > 3:
            expanded.add(token[:-1])
    return expanded


def _is_auxiliary(path: str) -> bool:
    parts = {part.casefold() for part in path.split("/")}
    lowered = path.casefold()
    return bool(parts.intersection(AUXILIARY_SEGMENTS)) or any(
        marker in lowered for marker in (".spec.", ".test.", "_test.py")
    )


def _candidate_score(
    path: str,
    *,
    question: str,
    intent: str,
    symbols: tuple[str, ...],
    explicit_paths: set[str],
    anchors: set[str],
    roots: tuple[str, ...],
    size: int,
) -> tuple[int, int, int, str]:
    lowered = path.casefold()
    basename = lowered.rsplit("/", 1)[-1]
    stem = basename.rsplit(".", 1)[0]
    score = 0
    if path in explicit_paths:
        score += 1000
    if path in anchors:
        score += 40 if intent in {"exact_file", "exact_symbol"} else 240
    if any(_within(path, root) for root in roots):
        score += 120
    raw_question_tokens = _tokens(question)
    question_tokens = _expanded_tokens(question)
    raw_path_tokens = _tokens(path.replace("/", " "))
    path_tokens = _expanded_tokens(path.replace("/", " "))
    score += 22 * len(question_tokens.intersection(path_tokens))
    score += 70 * len(raw_question_tokens.intersection(raw_path_tokens))
    for symbol in symbols:
        symbol_tokens = _expanded_tokens(symbol)
        ordered_symbol_tokens = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", symbol)
        compound_symbol_tokens = {
            "".join(ordered_symbol_tokens[index:index + 2]).casefold()
            for index in range(max(0, len(ordered_symbol_tokens) - 1))
        }
        symbol_tokens.update(compound_symbol_tokens)
        if stem == symbol.casefold() or symbol.casefold() in path_tokens:
            score += 380
        score += 55 * len(symbol_tokens.intersection(path_tokens))
        score += 100 * len(compound_symbol_tokens.intersection(path_tokens))
        path_segments = [
            segment.rsplit(".", 1)[0].casefold()
            for segment in path.split("/")
        ]
        score += 160 * sum(
            max(0, path_segments.count(token) - 1)
            for token in compound_symbol_tokens
        )
        if "model" in symbol_tokens and stem in {"main", "model", "models"}:
            score += 75
        if symbol[:1].isupper() and stem in {"model", "models"}:
            score += 180

    if intent == "routing" or question_tokens.intersection({"route", "router", "routing"}):
        if any(term in lowered for term in ("route", "router", "routing", "urls.py")):
            score += 150
    if intent == "authentication":
        if any(term in lowered for term in ("auth", "session", "login", "token")):
            score += 130
    if intent == "data_layer":
        if any(term in lowered for term in ("model", "database", "repository", "/db")):
            score += 130
    if intent == "configuration":
        if any(term in lowered for term in ("config", "settings", "environment", "env")):
            score += 130
    if intent in ARCHITECTURE_INTENTS:
        if basename in {
            "__init__.py", "__main__.py", "app.py", "application.py", "main.py",
            "server.py", "cli.py", "index.ts", "index.tsx", "main.ts", "server.ts",
            "route.ts", "routes.ts",
        }:
            score += 90
    if intent == "exact_symbol" and basename in {"__init__.py", "index.ts", "index.tsx"}:
        score += 120
    if intent == "exact_symbol" and basename in {"base.py", "core.py"}:
        score += 90
    if intent == "general_repository_purpose" and (
        basename.startswith("readme") or basename in ORIENTATION_NAMES
    ):
        score += 700 if "/" not in path else 250
    if _is_auxiliary(path) and path not in explicit_paths:
        score -= 500
    if size > MAX_ON_DEMAND_FILE_BYTES and not symbols:
        score -= 1000
    return (-score, path.count("/"), len(path), path)


def _candidate_paths(
    all_paths: set[str],
    sizes: dict[str, int],
    *,
    question: str,
    intent: str,
    roots: tuple[str, ...],
    anchors: Iterable[str],
    allow_repository_wide_exact: bool,
    permitted_paths: set[str] | None = None,
) -> list[str]:
    symbols = tuple(requested_symbols(question))
    explicit = {
        path for value in explicit_path_mentions(question)
        if (path := normalize_repo_path(value)) in all_paths
    }
    anchor_set = set(anchors).intersection(all_paths)
    exact = intent in {"exact_file", "exact_symbol"}
    eligible: list[str] = []
    for path in all_paths:
        basename = path.casefold().rsplit("/", 1)[-1]
        extension = os.path.splitext(path)[1].casefold()
        if extension not in SUPPORTED_SOURCE_EXTENSIONS and basename not in ORIENTATION_NAMES:
            continue
        in_scope = (
            path in permitted_paths
            if permitted_paths is not None
            else any(_within(path, root) for root in roots)
        )
        if not in_scope and not (exact and allow_repository_wide_exact):
            continue
        eligible.append(path)
    return sorted(
        eligible,
        key=lambda path: _candidate_score(
            path,
            question=question,
            intent=intent,
            symbols=symbols,
            explicit_paths=explicit,
            anchors=anchor_set,
            roots=roots,
            size=sizes.get(path, 0),
        ),
    )


def _query_aligned_anchors(question: str, anchors: set[str]) -> set[str]:
    """Retain anchor priority only when the question targets that runtime."""
    question_terms = _expanded_tokens(question)
    operational = question_terms.intersection({
        "adapter", "addon", "api", "authentication", "command", "data",
        "database", "document", "handler", "http", "plugin", "procedure",
        "proxy", "router", "routing", "server", "signing", "storage", "web",
    })
    if not operational:
        return set(anchors)
    return {
        path for path in anchors
        if operational.intersection(_expanded_tokens(path.replace("/", " ")))
    }


async def _read_batch(
    owner: str,
    repo: str,
    ref: str,
    paths: list[str],
    *,
    sizes: dict[str, int] | None = None,
    symbol_aware: bool = False,
) -> list[dict]:
    declared_sizes = sizes or {}

    async def read(path: str) -> dict | None:
        declared = declared_sizes.get(path, 0)
        if symbol_aware and declared > MAX_ON_DEMAND_FILE_BYTES:
            return await fetch_query_source_content(
                owner,
                repo,
                ref,
                path,
                max_size=MAX_SYMBOL_SOURCE_FILE_BYTES,
            )
        return await fetch_file_content(
            owner,
            repo,
            ref,
            path,
            max_size=MAX_ON_DEMAND_FILE_BYTES,
        )

    async with shared_file_content_client():
        results = await asyncio.gather(*(read(path) for path in paths))
    output: list[dict] = []
    for path, result in zip(paths, results):
        if not isinstance(result, dict) or result.get("ok") is not True:
            continue
        content = str(result.get("content") or "")
        size = len(content.encode("utf-8"))
        allowed_size = (
            MAX_SYMBOL_SOURCE_FILE_BYTES
            if symbol_aware
            else MAX_ON_DEMAND_FILE_BYTES
        )
        if not content or size > allowed_size:
            continue
        output.append({"path": path, "content": content, "size": size})
    return output


async def _bounded_tree(owner: str, repo: str, ref: str) -> dict:
    key = (owner.casefold(), repo.casefold(), ref)
    now = time.monotonic()
    cached = _TREE_CACHE.get(key)
    if cached and now - cached[0] <= TREE_CACHE_TTL_SECONDS:
        _TREE_CACHE.move_to_end(key)
        return cached[1]
    tree = await fetch_file_tree(owner, repo, ref)
    _TREE_CACHE[key] = (now, tree)
    _TREE_CACHE.move_to_end(key)
    while len(_TREE_CACHE) > TREE_CACHE_MAX_ENTRIES:
        _TREE_CACHE.popitem(last=False)
    return tree


def _saved_orientation_contents(context: dict, allowed: set[str]) -> list[dict]:
    output: list[dict] = []
    seen: set[str] = set()
    for key in (
        "important_files_content", "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            if path in seen or path not in allowed:
                continue
            basename = path.casefold().rsplit("/", 1)[-1]
            if basename not in ORIENTATION_NAMES:
                continue
            content = str(
                item.get("content") or item.get("content_preview")
                or item.get("preview") or ""
            )
            if content:
                output.append({"path": path, "content": content, "size": len(content.encode("utf-8"))})
                seen.add(path)
    return output


def _saved_source_contents(context: dict, allowed: set[str]) -> list[dict]:
    output: list[dict] = []
    seen: set[str] = set()
    for key in (
        "important_files_content", "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            if path in seen or path not in allowed:
                continue
            if os.path.splitext(path)[1].casefold() not in SUPPORTED_SOURCE_EXTENSIONS:
                continue
            content = str(
                item.get("content") or item.get("content_preview")
                or item.get("preview") or ""
            )
            size = len(content.encode("utf-8"))
            if not content or size > MAX_ON_DEMAND_FILE_BYTES:
                continue
            output.append({"path": path, "content": content, "size": size})
            seen.add(path)
    return output


def _verified_context_neighbors(
    context: dict,
    seed_paths: set[str],
    allowed_paths: set[str],
) -> list[str]:
    """Return bounded caller/callee candidates from already verified edges.

    These edges guide reads only. The newly read syntax must independently pass
    Evidence IR contracts before any record is exposed to synthesis.
    """
    output: list[str] = []
    raw_edges: list[dict] = []
    for key in ("import_relationships", "import_relationships_sample"):
        value = context.get(key) or []
        if isinstance(value, list):
            raw_edges.extend(item for item in value if isinstance(item, dict))
    flow = context.get("execution_flow") or {}
    if isinstance(flow, dict):
        raw_edges.extend(
            item for item in (flow.get("edges") or [])
            if isinstance(item, dict)
        )
    for edge in raw_edges[:240]:
        if edge.get("resolved") is False:
            continue
        evidence_type = str(edge.get("evidence_type") or "")
        relationship = str(edge.get("relationship") or edge.get("type") or "")
        if edge.get("resolved") is not True and evidence_type not in {
            "direct_call", "direct_syntax", "resolved_internal_import",
        } and relationship not in {
            "internal_import", "resolved_internal_import", "import",
        }:
            continue
        source = normalize_repo_path(edge.get("source") or edge.get("source_file"))
        target = normalize_repo_path(edge.get("target") or edge.get("target_file"))
        if source in seed_paths and target in allowed_paths and target not in output:
            output.append(target)
        if target in seed_paths and source in allowed_paths and source not in output:
            output.append(source)
    return output


def _line_excerpt(content: str, start: int, end: int, radius: int = 2) -> str:
    lines = content.splitlines()
    if not lines:
        return ""
    low = max(1, start - radius)
    high = min(len(lines), max(end, start) + radius)
    return "\n".join(
        f"{index}: {lines[index - 1]}" for index in range(low, high + 1)
    )[:2400]


def _ir_chunks(raw: list[dict], known_paths: set[str], question: str) -> list[dict]:
    ir = build_evidence_ir(raw, known_paths=known_paths)
    content_by_path = {normalize_repo_path(item.get("path")): str(item.get("content") or "") for item in raw}
    requested = {value.casefold() for value in requested_symbols(question)}
    output: list[dict] = []
    for symbol in ir.symbols:
        exact = symbol.name.casefold() in requested
        output.append({
            "file_path": symbol.file,
            "chunk_index": 2_000_000 + len(output),
            "text": (
                f"Verified {symbol.kind} definition {symbol.name} in {symbol.file} "
                f"at lines {symbol.start_line}-{symbol.end_line}.\n"
                + _line_excerpt(
                    content_by_path.get(symbol.file, ""),
                    symbol.start_line,
                    symbol.start_line,
                    radius=0,
                )
            ),
            "score": 0.98 if exact else 0.68,
            "source_type": "verified_symbol",
            "line_start": symbol.start_line,
            # Definition/location claims are owned by the declaration line.
            # Behavior uses a separate licensed source slice below.
            "line_end": symbol.start_line,
            "symbol": symbol.name,
            "matched_symbol": symbol.name if exact else "",
            "symbols": [symbol.name],
            "symbol_lines": {symbol.name: symbol.start_line},
            "structured_evidence": True,
            "evidence_direct": True,
            "evidence_confidence": "high",
            "semantic_state": "semantically_verified",
            "exact_symbol_match": exact,
            "on_demand_verified": True,
            "evidence_id": symbol.symbol_id,
        })
    for relation in ir.relationships:
        if relation.semantic_state != "semantically_verified" or not relation.direct:
            continue
        output.append({
            "file_path": relation.source_file,
            "chunk_index": 2_000_000 + len(output),
            "text": (
                f"Verified relationship at {relation.source_file}:{relation.source_line}: "
                f"{relation.source_symbol or relation.source_file} "
                f"{relation.relationship_type} "
                f"{relation.target_symbol or relation.target_file or relation.external_target}.\n"
                f"{relation.evidence_text}"
            ),
            "score": 0.92,
            "source_type": "verified_relationship",
            "line_start": relation.source_line,
            "line_end": relation.source_line,
            "symbol": relation.source_symbol or "",
            "structured_evidence": True,
            "evidence_direct": True,
            "evidence_confidence": relation.confidence,
            "semantic_state": relation.semantic_state,
            "semantic_contract": relation.semantic_contract,
            "relationship_type": relation.relationship_type,
            "relationship_target_path": relation.target_file or "",
            "relationship_target": relation.target_symbol or relation.external_target or "",
            "on_demand_verified": True,
            "evidence_id": relation.evidence_id,
            "structural_match": True,
        })
    return output


def _identity_chunks(raw: list[dict], identity: str, question: str) -> list[dict]:
    output: list[dict] = []
    for item in raw:
        path = normalize_repo_path(item.get("path"))
        basename = path.casefold().rsplit("/", 1)[-1]
        if basename not in ORIENTATION_NAMES:
            continue
        content = str(item.get("content") or "")
        question_terms = _tokens(question)
        best_line = 0
        best_line_end = 0
        best_text = ""
        best_score = -10_000
        lines = content.splitlines()[:240]
        paragraphs: list[tuple[int, int, str]] = []
        index = 0
        while index < len(lines):
            if not lines[index].strip():
                index += 1
                continue
            if lines[index].lstrip().startswith("#"):
                index += 1
                continue
            low = index
            block: list[str] = []
            while (
                index < len(lines)
                and lines[index].strip()
                and not lines[index].lstrip().startswith("#")
                and len(block) < 4
            ):
                block.append(lines[index])
                index += 1
            cleaned = " ".join(
                re.sub(r"<[^>]+>", " ", value).strip(" #>*_`-\t")
                for value in block
            ).strip()
            paragraphs.append((low + 1, low + len(block), cleaned))

        for line_start, line_end, stripped in paragraphs:
            lowered = stripped.casefold()
            if (
                not stripped
                or stripped.startswith(("![", ".. image::", "<!--"))
                or "srcset=" in lowered
                or "img alt=" in lowered
                or lowered.startswith(("import ", "from ", "with ", "```"))
            ):
                continue
            tokens = _tokens(stripped)
            score = 2 * len(question_terms.intersection(tokens))
            if any(marker in lowered for marker in (
                " is a ", " is an ", " provides ", " enables ", " lets ",
                " makes ", " get reliable ", " built on ", " for interacting ",
                " implementing the ", "accessible to ai", "accessible for ai",
            )):
                score += 8
            if line_start <= 50:
                score += 3
            if line_start <= 5 and not stripped.lstrip().startswith("#"):
                score += 3
            if any(marker in lowered for marker in (
                "benchmark", "sponsor", "changelog", "comparison", "when to choose",
                "pydanticai", "contributing", "license", "installation",
            )):
                score -= 12
            if score > best_score:
                best_line = line_start
                best_line_end = line_end
                best_text = stripped
                best_score = score
        if best_score < 4 or not best_text:
            continue
        output.append({
            "file_path": path,
            "chunk_index": 2_900_000 + len(output),
            "text": (
                f"Canonical repository identity: {identity}\n"
                f"Source text at {path}:{best_line}: {best_text}"
            ),
            "score": 0.99,
            "source_type": "repository_identity",
            "line_start": best_line,
            "line_end": best_line_end,
            "structured_evidence": True,
            "evidence_direct": True,
            "evidence_confidence": "high",
            "semantic_state": "semantically_verified",
            "structural_match": True,
            "structural_priority": True,
            "on_demand_verified": True,
            "evidence_excerpt": best_text,
        })
        break
    return output


def _exact_file_chunks(
    raw: list[dict],
    question: str,
    known_paths: set[str],
) -> list[dict]:
    requested_file_set = set(requested_paths(question, known_paths))
    requested_file_set.update({
        path for value in explicit_path_mentions(question)
        if (path := normalize_repo_path(value)) in known_paths
    })
    output: list[dict] = []
    for item in raw:
        path = normalize_repo_path(item.get("path"))
        if path not in requested_file_set:
            continue
        content = str(item.get("content") or "")
        output.append({
            "file_path": path,
            "chunk_index": 2_800_000 + len(output),
            "text": "\n".join(
                f"{index}: {line}"
                for index, line in enumerate(content.splitlines()[:120], 1)
            )[:6000],
            "score": 0.98,
            "source_type": "implementation",
            "line_start": 1 if content else 0,
            "line_end": min(120, len(content.splitlines())),
            "structured_evidence": False,
            "evidence_direct": True,
            "semantic_state": "syntactically_direct",
            "exact_path_match": True,
            "on_demand_verified": True,
        })
    return output


def _symbol_declaration_match(
    content: str,
    extension: str,
    name: str,
) -> tuple[re.Match[str], str] | None:
    parts = name.split(".", 1)
    owner = parts[0] if len(parts) == 2 else ""
    declaration_name = parts[-1]
    search_start = 0
    search_end = len(content)
    if owner:
        owner_pattern = re.compile(
            rf"^[ \t]*(?:(?:export|default|declare|abstract)[ \t]+)*class[ \t]+{re.escape(owner)}\b",
            re.MULTILINE,
        )
        owner_match = owner_pattern.search(content)
        if not owner_match:
            return None
        search_start = owner_match.end()

    escaped = re.escape(declaration_name)
    if extension == ".py":
        if owner:
            pattern = re.compile(
                rf"^[ \t]+(?:async[ \t]+)?(?P<kind>def)[ \t]+{escaped}\b",
                re.MULTILINE,
            )
        else:
            pattern = re.compile(
                rf"^[ \t]*(?:async[ \t]+)?(?P<kind>def|class)[ \t]+{escaped}\b",
                re.MULTILINE,
            )
    elif extension in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
        if owner:
            pattern = re.compile(
                rf"^[ \t]+(?:(?:public|private|protected|static|readonly|override|abstract)[ \t]+)*"
                rf"(?:async[ \t]+)?{escaped}(?:<[^>]+>)?[ \t]*\(",
                re.MULTILINE,
            )
        else:
            pattern = re.compile(
                rf"^[ \t]*(?:(?:export|default|declare|abstract)[ \t]+)*"
                rf"(?P<kind>const|let|var|function|class|interface|type|enum)[ \t]+{escaped}\b",
                re.MULTILINE,
            )
    else:
        return None
    match = pattern.search(content, search_start, search_end)
    if not match:
        return None
    kind = "method" if owner and extension != ".py" else match.group("kind")
    return match, kind


def _exact_symbol_chunks(raw: list[dict], question: str) -> list[dict]:
    """Resolve exact declarations missed by the general-purpose extractors.

    This deliberately supports declarations only. It cannot create a role,
    relationship, component, or architecture claim.
    """
    requested = list(dict.fromkeys(requested_symbols(question)))
    if not requested:
        return []
    output: list[dict] = []
    seen: set[tuple[str, str, int]] = set()
    for item in raw:
        path = normalize_repo_path(item.get("path"))
        extension = os.path.splitext(path)[1].casefold()
        content = str(item.get("content") or "")
        for name in requested:
            found = _symbol_declaration_match(content, extension, name)
            if not found:
                continue
            match, kind = found
            line = content.count("\n", 0, match.start()) + 1
            key = (path, name.casefold(), line)
            if key in seen:
                continue
            seen.add(key)
            declaration = content.splitlines()[line - 1].strip()
            evidence_id = "OD" + hashlib.sha1(
                f"{path}:{name}:{line}".encode("utf-8")
            ).hexdigest()[:14]
            output.append({
                "file_path": path,
                "chunk_index": 2_700_000 + len(output),
                "text": (
                    f"Verified {kind} declaration {name} in "
                    f"{path} at line {line}.\n{line}: {declaration}"
                ),
                "score": 0.99,
                "source_type": "verified_symbol",
                "line_start": line,
                "line_end": line,
                "symbol": name,
                "matched_symbol": name,
                "symbols": [name],
                "symbol_lines": {name: line},
                "structured_evidence": True,
                "evidence_direct": True,
                "evidence_confidence": "high",
                "semantic_state": "semantically_verified",
                "exact_symbol_match": True,
                "on_demand_verified": True,
                "evidence_id": evidence_id,
            })
    return output


def _wildcard_reexport_chunks(
    raw: list[dict],
    question: str,
    known_paths: set[str],
) -> list[dict]:
    """Bind a wildcard compatibility export to a verified target definition."""
    wanted = requested_symbols(question)
    if not wanted:
        return []
    definitions = _exact_symbol_chunks(raw, question)
    definition_paths = {
        normalize_repo_path(item.get("file_path")) for item in definitions
    }
    if not definition_paths:
        return []
    output: list[dict] = []
    pattern = re.compile(
        r"^[ \t]*from[ \t]+([A-Za-z_][A-Za-z0-9_.]*)[ \t]+import[ \t]+\*",
        re.MULTILINE,
    )
    for item in raw:
        source = normalize_repo_path(item.get("path"))
        content = str(item.get("content") or "")
        for match in pattern.finditer(content):
            module = match.group(1).replace(".", "/")
            candidates = {f"{module}.py", f"{module}/__init__.py"}
            target = min(candidates.intersection(known_paths), default="")
            if target not in definition_paths:
                continue
            line = content.count("\n", 0, match.start()) + 1
            raw_line = content.splitlines()[line - 1].strip()
            for symbol in wanted:
                output.append({
                    "file_path": source,
                    "chunk_index": 2_650_000 + len(output),
                    "text": (
                        f"Verified wildcard compatibility re-export: {source} "
                        f"re-exports {symbol} from {target}.\n{line}: {raw_line}"
                    ),
                    "score": 0.99,
                    "source_type": "verified_relationship",
                    "line_start": line,
                    "line_end": line,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "evidence_confidence": "high",
                    "semantic_state": "semantically_verified",
                    "relationship_type": "re_exports",
                    "relationship_target_path": target,
                    "relationship_target": symbol,
                    "exact_symbol_match": True,
                    "on_demand_verified": True,
                    "evidence_id": "ODR" + hashlib.sha1(
                        f"{source}:{target}:{symbol}:{line}".encode("utf-8")
                    ).hexdigest()[:13],
                })
    return output


def _definition_extent(lines: list[str], start_index: int, extension: str) -> int:
    """Return a conservative end index for one declaration body."""
    if extension == ".py":
        declaration = lines[start_index]
        indent = len(declaration) - len(declaration.lstrip(" \t"))
        header_end = start_index
        paren_depth = 0
        for index in range(start_index, len(lines)):
            paren_depth += lines[index].count("(") - lines[index].count(")")
            if paren_depth <= 0 and lines[index].rstrip().endswith(":"):
                header_end = index
                break
        for index in range(header_end + 1, len(lines)):
            raw = lines[index]
            stripped = raw.strip()
            if not stripped:
                continue
            current = len(raw) - len(raw.lstrip(" \t"))
            if current <= indent and not stripped.startswith(("#", "@")):
                return index - 1
        return len(lines) - 1

    depth = 0
    opened = False
    for index in range(start_index, len(lines)):
        line = re.sub(r"//.*$", "", lines[index])
        depth += line.count("{") - line.count("}")
        opened = opened or "{" in line
        if opened and depth <= 0:
            return index
    return min(len(lines) - 1, start_index + 160)


def _merge_windows(windows: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for low, high in sorted(windows):
        if merged and low <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return [(low, high) for low, high in merged]


def _symbol_source_chunks(raw: list[dict], question: str) -> list[dict]:
    """Create exact, line-owned source slices around requested declarations.

    Large files are fetched under the closure byte budget, but only the
    declaration and query-relevant windows enter the prompt.
    """
    requested = list(dict.fromkeys(requested_symbols(question)))
    if not requested:
        return []
    question_terms = _expanded_tokens(question).difference({
        "class", "component", "does", "function", "implemented", "implementation",
        "responsibility", "symbol", "what", "where", "which",
    })
    output: list[dict] = []
    for item in raw:
        path = normalize_repo_path(item.get("path"))
        extension = os.path.splitext(path)[1].casefold()
        content = str(item.get("content") or "")
        lines = content.splitlines()
        for name in requested:
            found = _symbol_declaration_match(content, extension, name)
            if not found:
                continue
            match, _kind = found
            start = content.count("\n", 0, match.start())
            end = _definition_extent(lines, start, extension)
            windows = [(start, min(end, start + 44))]
            relevant_indexes = []
            for index in range(start, end + 1):
                if question_terms.intersection(_expanded_tokens(lines[index])):
                    relevant_indexes.append(index)
            for index in relevant_indexes[:4]:
                windows.append((max(start, index - 4), min(end, index + 8)))
            for low, high in _merge_windows(windows)[:3]:
                excerpt_lines = lines[low:high + 1]
                text = "\n".join(
                    f"{line_number}: {line}"
                    for line_number, line in enumerate(excerpt_lines, low + 1)
                )[:6000]
                if not text:
                    continue
                output.append({
                    "file_path": path,
                    "chunk_index": 2_600_000 + len(output),
                    "text": text,
                    "score": 0.995,
                    "source_type": "licensed_source_slice",
                    "line_start": low + 1,
                    "line_end": low + len(excerpt_lines),
                    "symbol": name,
                    "matched_symbol": name,
                    "symbols": [name],
                    "symbol_lines": {name: start + 1},
                    "structured_evidence": False,
                    "evidence_direct": True,
                    "evidence_confidence": "high",
                    "semantic_state": "syntactically_direct",
                    "exact_symbol_match": True,
                    "on_demand_verified": True,
                    "source_slice": True,
                    "evidence_id": "ODS" + hashlib.sha1(
                        f"{path}:{name}:{low + 1}:{high + 1}".encode("utf-8")
                    ).hexdigest()[:13],
                })
    return output


FRONTIER_RELATIONSHIP_TYPES = {
    "auth_dependency",
    "auth_usage",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "imports",
    "invokes",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "re_exports",
    "route_registration",
    "workflow_registration",
}


def _dedupe_chunks(chunks: Iterable[dict]) -> list[dict]:
    output: list[dict] = []
    seen: set[tuple[str, int, str, str, str]] = set()
    for chunk in chunks:
        path = normalize_repo_path(chunk.get("file_path"))
        key = (
            path,
            int(chunk.get("line_start", 0) or 0),
            str(chunk.get("source_type") or ""),
            str(chunk.get("symbol") or ""),
            str(chunk.get("relationship_target_path") or ""),
        )
        if path and key not in seen:
            output.append(chunk)
            seen.add(key)
    return output


def _acquired_chunks(
    *,
    admitted: list[dict],
    orientation: list[dict],
    known_paths: set[str],
    question: str,
    intent: str,
    exact_file_lookup: bool,
    identity: str,
    query_mode: str = "",
) -> list[dict]:
    by_path: dict[str, dict] = {}
    for item in (*orientation, *admitted):
        path = normalize_repo_path(item.get("path"))
        if path:
            by_path[path] = item
    inputs = list(by_path.values())
    chunks = _ir_chunks(inputs, known_paths, question)
    if intent == "exact_symbol" or query_mode == "code_behavior":
        chunks.extend(_exact_symbol_chunks(admitted, question))
    if intent == "exact_symbol":
        chunks.extend(_wildcard_reexport_chunks(
            admitted,
            question,
            known_paths,
        ))
    if query_mode == "code_behavior":
        chunks.extend(_symbol_source_chunks(admitted, question))
    chunks.extend(_identity_chunks(inputs, identity, question))
    if exact_file_lookup:
        chunks.extend(_exact_file_chunks(admitted, question, known_paths))
    if intent == "exact_symbol" and query_mode != "code_behavior":
        exact_symbols = {value.casefold() for value in requested_symbols(question)}
        definition_paths = {
            normalize_repo_path(item.get("file_path"))
            for item in chunks
            if item.get("source_type") == "verified_symbol"
            and str(item.get("symbol") or "").casefold() in exact_symbols
        }
        normalized: list[dict] = []
        for item in chunks:
            if (
                item.get("source_type") == "verified_relationship"
                and item.get("relationship_type") == "imports"
                and normalize_repo_path(item.get("relationship_target_path"))
                in definition_paths
                and "import *" in str(item.get("text") or "")
            ):
                for symbol_name in requested_symbols(question):
                    normalized.append({
                        **item,
                        "relationship_type": "re_exports",
                        "relationship_target": symbol_name,
                        "exact_symbol_match": True,
                    })
            else:
                normalized.append(item)
        chunks = normalized
        chunks = [
            item for item in chunks
            if str(item.get("symbol") or "").casefold() in exact_symbols
            or item.get("source_type") == "verified_relationship"
            and (
                str(item.get("symbol") or "").casefold() in exact_symbols
                or str(item.get("relationship_target") or "").casefold()
                in exact_symbols
            )
        ]
    return _dedupe_chunks(chunks)


def _verified_frontier_paths(
    *,
    chunks: list[dict],
    context: dict,
    read_paths: set[str],
    scoped_paths: set[str],
    path_depths: dict[str, int],
    question: str,
) -> list[tuple[str, int, str]]:
    """Return the smallest unread frontier licensed by direct evidence.

    Relationship records and the saved resolved-edge registry may guide which
    file is read next. A path name can only break ties; it never licenses the
    resulting claim.
    """
    candidates: dict[str, tuple[int, int, str]] = {}
    question_terms = _expanded_tokens(question)
    for chunk in chunks:
        if not (
            chunk.get("source_type") == "verified_relationship"
            and chunk.get("semantic_state") == "semantically_verified"
            and chunk.get("evidence_direct") is True
            and chunk.get("relationship_type") in FRONTIER_RELATIONSHIP_TYPES
        ):
            continue
        source = normalize_repo_path(chunk.get("file_path"))
        target = normalize_repo_path(chunk.get("relationship_target_path"))
        if not target or target not in scoped_paths or target in read_paths:
            continue
        depth = path_depths.get(source, 0) + 1
        if depth > MAX_ON_DEMAND_DEPTH:
            continue
        relationship = str(chunk.get("relationship_type") or "")
        relationship_score = {
            "invokes": 100,
            "route_registration": 98,
            "dependency_injection": 94,
            "middleware_registration": 92,
            "module_registration": 90,
            "plugin_registration": 90,
            "workflow_registration": 90,
            "loader_composition": 88,
            "database_query": 86,
            "database_read": 86,
            "database_write": 86,
            "auth_dependency": 86,
            "auth_usage": 86,
            "config_read": 82,
            "re_exports": 76,
            "imports": 70,
        }.get(relationship, 60)
        relevance = len(question_terms.intersection(_expanded_tokens(
            " ".join((
                target,
                str(chunk.get("relationship_target") or ""),
                str(chunk.get("symbol") or ""),
            ))
        )))
        value = (relationship_score + relevance * 20, -depth, relationship)
        if target not in candidates or value > candidates[target]:
            candidates[target] = value

    # Already-resolved context edges support both caller and callee lookup.
    # They select a read but do not themselves become answer evidence.
    for path in _verified_context_neighbors(context, read_paths, scoped_paths):
        if path in read_paths:
            continue
        neighbor_depth = min(
            (path_depths.get(seed, 0) for seed in read_paths),
            default=0,
        ) + 1
        if neighbor_depth > MAX_ON_DEMAND_DEPTH:
            continue
        candidates.setdefault(path, (65, -neighbor_depth, "resolved_context_edge"))

    ranked = sorted(
        candidates,
        key=lambda path: (
            -candidates[path][0],
            -len(question_terms.intersection(_expanded_tokens(path))),
            path.count("/"),
            path.casefold(),
        ),
    )
    return [
        (path, -candidates[path][1], candidates[path][2]) for path in ranked
    ]


def _query_relevant_execution_chunks(
    question: str,
    chunks: list[dict],
    anchor_paths: set[str],
) -> list[dict]:
    """Keep only verified execution records that answer part of the question."""
    verified_relationships = [
        item for item in chunks
        if item.get("source_type") == "verified_relationship"
        and item.get("semantic_state") == "semantically_verified"
        and item.get("evidence_direct") is True
    ]
    relationships = [
        item for item in verified_relationships
        if item.get("relationship_type") not in {"imports", "re_exports"}
    ]
    if not relationships:
        return []
    lowered = question.casefold()
    terms = _expanded_tokens(question).difference({
        "application", "architecture", "component", "connect", "execution",
        "flow", "from", "how", "object", "primary", "public",
        "relationship", "repository", "request", "runtime", "surface",
        "verified", "what", "work", "works", "entry",
    })
    operational = terms.intersection({
        "adapter", "addon", "authentication", "authorization", "billing",
        "command", "configuration", "data", "database", "document",
        "graphql", "handler", "http", "middleware", "payment", "plugin",
        "procedure", "proxy", "router", "routing", "server", "signing",
        "storage", "transport", "worker", "workflow",
    })
    target_groups = _target_concept_groups(question)
    required = operational or terms
    def matches_target(item: dict) -> bool:
        evidence_terms = _expanded_tokens(" ".join(
            str(item.get(key) or "")
            for key in (
                "file_path", "text", "symbol", "relationship_target",
                "relationship_target_path",
            )
        ))
        if target_groups:
            return any(group.intersection(evidence_terms) for group in target_groups)
        return not required or bool(required.intersection(evidence_terms))

    relevant = [item for item in relationships if matches_target(item)]
    requires_anchor = any(marker in lowered for marker in (
        "verified public entry", "public interface", "public api surface",
        "verified server api surface", "verified web", "api entry",
        "command-line entry", "runtime entry",
        "\u0646\u0642\u0637\u0629 \u0627\u0644\u062f\u062e\u0648\u0644",
        "\u0648\u0627\u062c\u0647\u0629 \u0627\u0644\u0648\u064a\u0628",
    ))
    if not requires_anchor:
        return relevant

    reachable = set(anchor_paths)
    connected: list[dict] = []
    for _depth in range(MAX_ON_DEMAND_DEPTH + 1):
        added = False
        # Verified imports/re-exports may establish reachability for the read
        # frontier, but are never returned as execution evidence and therefore
        # cannot license an architectural claim.
        for item in verified_relationships:
            source = normalize_repo_path(item.get("file_path"))
            target = normalize_repo_path(item.get("relationship_target_path"))
            if source not in reachable or item in connected:
                continue
            connected.append(item)
            if target and target not in reachable:
                reachable.add(target)
                added = True
        if not added:
            break
    return [item for item in relevant if item in connected]


def _target_concept_groups(question: str) -> list[set[str]]:
    """Return distinct requested execution-side concepts.

    Raw question terms define the groups so broad aliases such as ``app ->
    server`` cannot make an unrelated application helper look like routing
    evidence. Expanded evidence terms are still used to match spelling and
    framework variants within each requested group.
    """
    lowered = question.casefold()
    groups: list[set[str]] = []
    if any(term in lowered for term in ("router", "routing", "route", "procedure")):
        groups.append({"route", "router", "routing", "url", "procedure"})
    if any(term in lowered for term in ("adapter", "handler", "http")):
        groups.append({"adapter", "handler", "http", "transport", "request"})
    if any(term in lowered for term in ("data", "database", "storage")):
        groups.append(ACQUISITION_CONCEPTS["data"])
    proxy = "proxy" in lowered
    addon = "addon" in lowered
    if proxy or addon:
        proxy_group = set()
        if proxy:
            proxy_group.update(ACQUISITION_CONCEPTS["proxy"])
        if addon:
            proxy_group.update(ACQUISITION_CONCEPTS["addon"])
        groups.append(proxy_group)
    return groups


def acquisition_needed(
    intent: str,
    chunks: list[dict],
    question: str,
    *,
    anchor_paths: set[str] | None = None,
    query_mode: str = "",
) -> tuple[bool, str]:
    if intent in {"unsupported_hypothetical_feature", "feature_existence"}:
        return False, "unsupported_or_existence_question"
    if intent == "exact_symbol":
        wanted = {value.casefold() for value in requested_symbols(question)}
        if not any(
            item.get("source_type") == "verified_symbol"
            and item.get("evidence_direct") is True
            and item.get("semantic_state") == "semantically_verified"
            and int(item.get("line_start", 0) or 0) > 0
            and str(item.get("symbol") or item.get("matched_symbol") or "").casefold()
            in wanted
            for item in chunks
        ):
            return True, "exact_symbol_missing"
    if query_mode == "code_behavior" and requested_symbols(question) and not any(
        item.get("source_type") == "licensed_source_slice"
        and item.get("evidence_direct") is True
        and int(item.get("line_start", 0) or 0) > 0
        for item in chunks
    ):
        return True, "symbol_source_slice_missing"
    if intent == "exact_file" and not any(
        item.get("exact_path_match") is True
        and item.get("evidence_direct") is True
        and int(item.get("line_start", 0) or 0) > 0
        and (
            item.get("on_demand_verified") is True
            or item.get("source_type") == "implementation"
        )
        for item in chunks
    ):
        return True, "exact_file_missing"
    explicit_paths = {
        normalize_repo_path(value) for value in explicit_path_mentions(question)
        if normalize_repo_path(value)
    }
    if explicit_paths and any(
        marker in question.casefold()
        for marker in ("where", "which file", "implemented", "implementation", "file", "\u0623\u064a\u0646", "\u0645\u0644\u0641")
    ) and not any(
        item.get("exact_path_match") is True
        and normalize_repo_path(item.get("file_path")) in explicit_paths
        for item in chunks
    ):
        return True, "exact_file_missing"
    if intent == "general_repository_purpose" and not any(
        item.get("source_type") == "repository_identity"
        and int(item.get("line_start", 0) or 0) > 0
        for item in chunks
    ):
        return True, "identity_evidence_missing_or_unbound"
    if intent in ARCHITECTURE_INTENTS:
        verified_relationships = [
            item for item in chunks
            if item.get("source_type") == "verified_relationship"
            and item.get("semantic_state") == "semantically_verified"
            and item.get("evidence_direct") is True
        ]
        relationships = [
            item for item in verified_relationships
            if item.get("relationship_type") not in {"imports", "re_exports"}
        ]
        query_terms = _expanded_tokens(question).difference({
            "application", "architecture", "component", "connect", "execution",
            "flow", "from", "how", "object", "primary", "relationship",
            "repository", "request", "runtime", "surface", "verified", "what",
            "work", "works", "entry", "public",
        })
        operational_terms = query_terms.intersection({
            "adapter", "addon", "authentication", "authorization", "billing",
            "command", "configuration", "data", "database", "document",
            "graphql", "handler", "http", "middleware", "payment", "plugin",
            "procedure", "proxy", "router", "routing", "server", "signing",
            "storage", "transport", "worker", "workflow",
        })
        required_terms = operational_terms or query_terms
        relevant = []
        for item in relationships:
            evidence_terms = _expanded_tokens(" ".join(str(item.get(key) or "") for key in (
                "file_path", "text", "symbol", "relationship_target",
                "relationship_target_path",
            )))
            if not required_terms or required_terms.intersection(evidence_terms):
                relevant.append(item)
        requires_anchor = any(
            marker in question.casefold()
            for marker in (
                "verified public entry", "public interface", "public api surface",
                "verified server api surface", "verified web", "api entry",
                "command-line entry", "runtime entry",
                "\u0646\u0642\u0637\u0629 \u0627\u0644\u062f\u062e\u0648\u0644",
                "\u0648\u0627\u062c\u0647\u0629 \u0627\u0644\u0648\u064a\u0628",
            )
        )
        if requires_anchor and not anchor_paths:
            return True, "verified_execution_anchor_missing"
        if requires_anchor and anchor_paths:
            reachable_paths = set(anchor_paths)
            for _depth in range(MAX_ON_DEMAND_DEPTH + 1):
                next_paths = {
                    normalize_repo_path(item.get("relationship_target_path"))
                    for item in verified_relationships
                    if normalize_repo_path(item.get("file_path")) in reachable_paths
                    and normalize_repo_path(item.get("relationship_target_path"))
                }
                if next_paths.issubset(reachable_paths):
                    break
                reachable_paths.update(next_paths)
            anchor_relevant = [
                item for item in relevant
                if normalize_repo_path(item.get("file_path")) in reachable_paths
            ]
            lowered_question = question.casefold()
            if any(term in lowered_question for term in ("web", "api", "routing", "router")):
                anchor_concepts = {
                    "web", "api", "route", "router", "routing", "request",
                    "application", "app",
                }
            elif any(term in lowered_question for term in ("command-line", "command line", "cli")):
                anchor_concepts = {"command-line", "command", "cli", "main", "run"}
            else:
                anchor_concepts = set()
            if anchor_concepts:
                anchor_relevant = [
                    item for item in anchor_relevant
                    if anchor_concepts.intersection(_tokens(" ".join(
                        str(item.get(key) or "") for key in (
                            "file_path", "symbol", "relationship_target",
                            "relationship_target_path",
                        )
                    )))
                ]
            if not anchor_relevant:
                return True, "verified_execution_anchor_missing"
        if not relevant:
            return True, "verified_execution_evidence_missing"
        lowered_question = question.casefold()
        required_depth = 1
        if "downstream" in lowered_question or "execution flow" in lowered_question:
            required_depth = 2
        path_edges = [
            (
                normalize_repo_path(item.get("file_path")),
                normalize_repo_path(item.get("relationship_target_path")),
            )
            for item in verified_relationships
            if normalize_repo_path(item.get("file_path"))
            and normalize_repo_path(item.get("relationship_target_path"))
        ]
        if requires_anchor and anchor_paths:
            frontier = set(anchor_paths)
            reached_depth = 0
            for depth in range(1, required_depth + 1):
                next_frontier = {
                    target
                    for source, target in path_edges
                    if source in frontier and target
                }
                if not next_frontier:
                    break
                reached_depth = depth
                frontier = next_frontier
            if reached_depth < required_depth:
                return True, "verified_execution_path_incomplete"

        target_concept_groups = _target_concept_groups(question)
        evidence_concepts = [
            _expanded_tokens(" ".join(
                str(item.get(key) or "")
                for key in (
                    "file_path", "text", "relationship_target",
                    "relationship_target_path",
                )
            ))
            for item in relevant
        ]
        if any(
            not any(group.intersection(concepts) for concepts in evidence_concepts)
            for group in target_concept_groups
        ):
            return True, "verified_target_semantics_missing"
    return False, "saved_evidence_sufficient"


async def acquire_on_demand_evidence(
    *,
    owner: str,
    repo: str,
    ref: str,
    question: str,
    intent: str,
    context: dict,
    current_chunks: list[dict],
    verified_boundary_paths: set[str] | None = None,
    verified_frontier_chunks: list[dict] | None = None,
    query_mode: str = "",
) -> OnDemandEvidenceResult:
    """Close a deterministic evidence gap with at most three small frontiers."""
    if query_mode == "architecture":
        return OnDemandEvidenceResult(
            status="not_needed",
            trigger_reason="architecture_professional_evidence_only",
        )
    anchor_paths = set(_anchor_paths(context))
    needed, reason = acquisition_needed(
        intent,
        current_chunks,
        question,
        anchor_paths=anchor_paths,
        query_mode=query_mode,
    )
    result = OnDemandEvidenceResult(status="not_needed", trigger_reason=reason)
    if not needed:
        return result
    if not owner or not repo or not ref:
        result.status = "unavailable"
        result.rejected.append("Repository identity or pinned revision is unavailable.")
        return result

    selection = context.get("surface_selection") or {}
    mode = str(selection.get("analysis_mode") or "automatic")
    selected_id = str(selection.get("selected_surface_id") or "")
    exact_file_lookup = intent == "exact_file" or reason == "exact_file_missing"
    exact = exact_file_lookup or intent == "exact_symbol"
    symbol_aware = bool(requested_symbols(question)) and query_mode in {
        "factual_lookup", "code_behavior",
    }
    explicit_files = set(requested_paths(question, analysis_known_paths(context)))
    explicit_files.update({
        path for value in explicit_path_mentions(question)
        if (path := normalize_repo_path(value))
    })
    if mode == "surface_selection_required" and not selected_id:
        if not (exact_file_lookup and explicit_files):
            result.status = "scope_required"
            result.rejected.append(
                "Evidence acquisition requires a selected product surface."
            )
            return result

    started = time.perf_counter()
    try:
        async with asyncio.timeout(MAX_ON_DEMAND_LATENCY_SECONDS):
            roots = _primary_surface_roots(context)
            saved_known = analysis_known_paths(context)
            saved_raw_all = _saved_source_contents(context, saved_known)
            saved_by_path = {
                normalize_repo_path(item.get("path")): item
                for item in saved_raw_all
            }

            try:
                tree = await _bounded_tree(owner, repo, ref)
                all_paths, sizes = _tree_paths(tree)
            except Exception as exc:
                all_paths = set(saved_known)
                sizes = {
                    path: int(item.get("size") or 0)
                    for path, item in saved_by_path.items()
                }
                result.rejected.append(f"tree:{type(exc).__name__}")
            if not all_paths:
                all_paths = set(saved_known)

            roots = tuple(
                root for root in roots
                if root == "." or any(_within(path, root) for path in all_paths)
            ) or (".",)
            if selected_id:
                scoped_paths = {
                    path for path in all_paths
                    if any(_within(path, root) for root in roots)
                }
                scoped_paths.update(
                    set(verified_boundary_paths or set()).intersection(all_paths)
                )
            elif exact:
                scoped_paths = set(all_paths)
            else:
                scoped_paths = {
                    path for path in all_paths
                    if any(_within(path, root) for root in roots)
                }
            scoped_paths.update({
                path for path in all_paths
                if "/" not in path
                and path.casefold().rsplit("/", 1)[-1] in ORIENTATION_NAMES
            })
            if mode == "surface_selection_required" and not selected_id:
                scoped_paths.intersection_update(explicit_files)
            result.known_paths = set(scoped_paths)

            orientation = _saved_orientation_contents(context, scoped_paths)
            saved_by_path = {
                path: item for path, item in saved_by_path.items()
                if path in scoped_paths
            }
            candidates = _candidate_paths(
                scoped_paths,
                sizes,
                question=question,
                intent="exact_file" if exact_file_lookup else intent,
                roots=roots,
                anchors=(
                    _query_aligned_anchors(question, anchor_paths)
                    if intent in ARCHITECTURE_INTENTS
                    else anchor_paths
                ),
                allow_repository_wide_exact=exact and not bool(selected_id),
                permitted_paths=scoped_paths,
            )

            current_gap_chunks = [
                item for item in current_chunks
                if normalize_repo_path(item.get("file_path")) in scoped_paths
                and item.get("evidence_direct") is True
                and item.get("semantic_state") == "semantically_verified"
            ]
            current_verified = _dedupe_chunks([
                *current_gap_chunks,
                *(
                    item for item in (verified_frontier_chunks or [])
                    if normalize_repo_path(item.get("file_path")) in scoped_paths
                    and item.get("evidence_direct") is True
                    and item.get("semantic_state") == "semantically_verified"
                ),
            ])
            verified_seeds = set(anchor_paths).intersection(scoped_paths)
            for chunk in current_verified:
                for key in ("file_path", "relationship_target_path"):
                    path = normalize_repo_path(chunk.get(key))
                    if path in scoped_paths:
                        verified_seeds.add(path)
            context_seed_neighbors = _verified_context_neighbors(
                context,
                verified_seeds,
                scoped_paths,
            )
            verified_seeds.update(context_seed_neighbors)

            if exact_file_lookup:
                initial_paths = [path for path in candidates if path in explicit_files]
            elif intent == "general_repository_purpose":
                initial_paths = [
                    path for path in candidates
                    if path.casefold().rsplit("/", 1)[-1] in ORIENTATION_NAMES
                ]
            elif intent == "exact_symbol":
                initial_paths = list(candidates)
            else:
                aligned_anchor_paths = (
                    _query_aligned_anchors(question, anchor_paths)
                    if intent in ARCHITECTURE_INTENTS
                    else set()
                )
                initial_paths = [
                    path for path in candidates if path in aligned_anchor_paths
                ]
                initial_paths.extend(
                    path for path in candidates
                    if path in verified_seeds and path not in initial_paths
                )
                neighbor_seeds = _verified_context_neighbors(
                    context,
                    verified_seeds,
                    scoped_paths,
                )
                initial_paths.extend(
                    path for path in neighbor_seeds if path not in initial_paths
                )

            admitted_by_path: dict[str, dict] = {}
            path_depths = {path: 0 for path in verified_seeds}
            path_depths.update({path: 1 for path in context_seed_neighbors})
            acquired_chunks: list[dict] = []
            combined: list[dict] = list(current_gap_chunks)
            remaining_lookup_paths = list(initial_paths)
            gap_reason = reason

            for round_index in range(1, MAX_ON_DEMAND_ROUNDS + 1):
                read_paths = set(admitted_by_path)
                frontier: list[tuple[str, int, str]] = []
                if round_index == 1:
                    frontier = [
                        (
                            path,
                            0,
                            "exact_lookup" if exact else
                            "repository_orientation" if intent == "general_repository_purpose"
                            else "verified_anchor",
                        )
                        for path in initial_paths
                    ]
                else:
                    frontier = _verified_frontier_paths(
                        chunks=_dedupe_chunks([*current_verified, *acquired_chunks]),
                        context=context,
                        read_paths=read_paths,
                        scoped_paths=scoped_paths,
                        path_depths=path_depths,
                        question=question,
                    )
                    if intent == "exact_symbol":
                        frontier.extend(
                            (path, 0, "surface_scoped_symbol_candidate")
                            for path in remaining_lookup_paths
                            if path not in read_paths
                            and path not in {item[0] for item in frontier}
                        )
                    elif intent == "general_repository_purpose":
                        frontier.extend(
                            (path, 0, "repository_orientation")
                            for path in remaining_lookup_paths
                            if path not in read_paths
                            and path not in {item[0] for item in frontier}
                        )

                remaining_count = MAX_ON_DEMAND_FILES - len(admitted_by_path)
                remaining_bytes = MAX_ON_DEMAND_TOTAL_BYTES - sum(
                    int(item.get("size") or 0)
                    for item in admitted_by_path.values()
                )
                selected_frontier: list[tuple[str, int, str]] = []
                planned_bytes = 0
                for path, depth, frontier_type in frontier:
                    candidate_size = int(sizes.get(path, 0) or 0)
                    per_file_limit = (
                        MAX_SYMBOL_SOURCE_FILE_BYTES
                        if symbol_aware
                        else MAX_ON_DEMAND_FILE_BYTES
                    )
                    # A missing tree size cannot be treated as free: reserve
                    # the complete per-file allowance before issuing a read.
                    candidate_budget = candidate_size or per_file_limit
                    if (
                        path in read_paths
                        or path not in scoped_paths
                        or depth > MAX_ON_DEMAND_DEPTH
                        or candidate_budget > min(
                            per_file_limit,
                            max(remaining_bytes - planned_bytes, 0),
                        )
                    ):
                        continue
                    selected_frontier.append((path, depth, frontier_type))
                    planned_bytes += candidate_budget
                    if len(selected_frontier) >= min(INITIAL_BATCH_SIZE, remaining_count):
                        break
                if not selected_frontier:
                    break

                selected_paths = [item[0] for item in selected_frontier]
                refreshed = await _read_batch(
                    owner,
                    repo,
                    ref,
                    selected_paths,
                    sizes=sizes,
                    symbol_aware=symbol_aware,
                )
                refreshed_by_path = {
                    normalize_repo_path(item.get("path")): item
                    for item in refreshed
                }
                before_evidence = len(acquired_chunks)
                admitted_this_round: list[str] = []
                bytes_this_round = 0
                for path, depth, _frontier_type in selected_frontier:
                    item = refreshed_by_path.get(path) or saved_by_path.get(path)
                    if not item or path in admitted_by_path:
                        continue
                    size = len(str(item.get("content") or "").encode("utf-8"))
                    if (
                        not size
                        or size > (
                            MAX_SYMBOL_SOURCE_FILE_BYTES
                            if symbol_aware
                            else MAX_ON_DEMAND_FILE_BYTES
                        )
                        or result.bytes_read + size > MAX_ON_DEMAND_TOTAL_BYTES
                    ):
                        continue
                    admitted_by_path[path] = {
                        **item,
                        "path": path,
                        "size": size,
                    }
                    path_depths[path] = depth
                    admitted_this_round.append(path)
                    bytes_this_round += size
                    result.bytes_read += size
                    if path in remaining_lookup_paths:
                        remaining_lookup_paths.remove(path)

                acquired_chunks = _acquired_chunks(
                    admitted=list(admitted_by_path.values()),
                    orientation=orientation,
                    known_paths=scoped_paths,
                    question=question,
                    intent=intent,
                    exact_file_lookup=exact_file_lookup,
                    identity=_repository_identity(context),
                    query_mode=query_mode,
                )
                combined = _dedupe_chunks([*current_gap_chunks, *acquired_chunks])
                still_needed, gap_reason = acquisition_needed(
                    intent,
                    combined,
                    question,
                    anchor_paths=anchor_paths,
                    query_mode=query_mode,
                )
                result.rounds.append({
                    "round": round_index,
                    "frontier_type": sorted({item[2] for item in selected_frontier}),
                    "frontier": selected_paths,
                    "files_read": admitted_this_round,
                    "bytes_read": bytes_this_round,
                    "evidence_added": max(0, len(acquired_chunks) - before_evidence),
                    "gap_before": reason if round_index == 1 else result.rounds[-1]["gap_after"],
                    "gap_after": gap_reason,
                    "sufficient": not still_needed,
                })
                if admitted_this_round:
                    result.depth_reached = max(
                        result.depth_reached,
                        max(path_depths[path] for path in admitted_this_round),
                    )
                if not still_needed and acquired_chunks:
                    if (
                        intent in ARCHITECTURE_INTENTS
                        and query_mode != "code_behavior"
                    ):
                        result.chunks = _query_relevant_execution_chunks(
                            question,
                            combined,
                            anchor_paths,
                        )
                        if not result.chunks:
                            still_needed = True
                            gap_reason = "verified_query_relationship_missing"
                            result.rounds[-1]["gap_after"] = gap_reason
                            result.rounds[-1]["sufficient"] = False
                            continue
                    else:
                        result.chunks = acquired_chunks
                    result.status = "completed"
                    break
                if not admitted_this_round:
                    break

            result.files_read = list(admitted_by_path)
            if result.status != "completed":
                partial = _query_relevant_execution_chunks(
                    question,
                    combined,
                    anchor_paths,
                ) if (
                    intent in ARCHITECTURE_INTENTS
                    and query_mode != "code_behavior"
                ) else []
                if partial:
                    result.chunks = partial
                    result.status = "partial"
                else:
                    result.status = (
                        "bounds_exhausted"
                        if len(result.rounds) >= MAX_ON_DEMAND_ROUNDS
                        or len(result.files_read) >= MAX_ON_DEMAND_FILES
                        or result.bytes_read >= MAX_ON_DEMAND_TOTAL_BYTES
                        else "no_verified_evidence"
                    )
                result.rejected.append(gap_reason)
    except TimeoutError:
        result.status = "timed_out"
        result.rejected.append("The bounded evidence-acquisition latency limit was reached.")
    except Exception as exc:
        result.status = "unavailable"
        result.rejected.append(type(exc).__name__)
    result.elapsed_ms = round((time.perf_counter() - started) * 1000)
    return result
