"""Deterministic repository identity and Phase 7B runtime context for flow ranking.

This module does not extract or create relationships.  It only supplies ranking
signals for already verified Evidence IR chains.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import os
import re

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.repository_anchors import RepositoryAnchorModel


_IDENTITY_STOPWORDS = {
    "about", "after", "again", "also", "and", "another", "are", "available", "because",
    "before", "being", "between", "build", "built", "code", "community",
    "could", "development", "documentation", "each", "example", "first", "for",
    "from", "github", "has", "have", "into", "its", "latest", "learn", "license", "main",
    "more", "not", "other", "our", "project", "repository", "should", "software", "source", "src",
    "support", "the", "their", "there", "these", "this", "through", "use", "used", "using", "version",
    "what", "when", "where", "which", "with", "would", "your",
}
_AUXILIARY_PATH_TOKENS = (
    "/docs/", "/documentation/", "/storybook/", "/examples/", "/example/",
    "/tests/", "/test/", "/fixtures/", "/benchmarks/", "/playground/",
)


@dataclass(frozen=True)
class FlowFileContext:
    path: str
    detected_role: str
    runtime_id: str | None
    runtime_type: str | None
    runtime_priority: str
    runtime_score: int
    interface_kinds: tuple[str, ...]
    anchor_id: str | None = None
    anchor_type: str | None = None
    primary_anchor: bool = False
    anchor_distance: int | None = None
    anchor_source_path: str | None = None
    manifest_bound_anchor: bool = False


@dataclass(frozen=True)
class FlowRankingContext:
    repository: str
    identity_terms: tuple[str, ...]
    identity_summary: str
    files: tuple[FlowFileContext, ...]
    primary_anchor_paths: tuple[str, ...] = ()
    anchor_reachable_paths: tuple[str, ...] = ()
    primary_surface_runtime_ids: tuple[str, ...] = ()
    primary_anchor_runtime_ids: tuple[tuple[str, str], ...] = ()
    identity_kind: str = ""
    preferred_primary_anchor_paths: tuple[str, ...] = ()
    anchor_model_present: bool = False

    def file(self, path: str | None) -> FlowFileContext | None:
        if not path:
            return None
        return next((item for item in self.files if item.path == path), None)

    def is_anchor_aligned(self, path: str | None) -> bool:
        normalized = normalize_repo_path(path)
        if normalized in self.primary_anchor_paths:
            return True
        file_context = self.file(normalized)
        return bool(
            normalized in self.anchor_reachable_paths
            and file_context
            and file_context.anchor_distance == 1
            and file_context.anchor_source_path in self.primary_anchor_paths
        )

    def is_primary_surface_anchor(self, path: str | None) -> bool:
        normalized = normalize_repo_path(path)
        file_context = self.file(normalized)
        if not file_context or normalized not in self.primary_anchor_paths:
            return False
        return bool(
            file_context.runtime_priority == "primary"
            and file_context.runtime_id in self.primary_surface_runtime_ids
            and (normalized, file_context.runtime_id) in self.primary_anchor_runtime_ids
            and (
                not self.preferred_primary_anchor_paths
                or normalized in self.preferred_primary_anchor_paths
            )
        )


def _readme_rank(path: str) -> tuple[int, int, str]:
    lowered = path.lower()
    basename = os.path.basename(lowered)
    primary = int(not basename.startswith("readme"))
    auxiliary = int(any(token in f"/{lowered}" for token in _AUXILIARY_PATH_TOKENS))
    return auxiliary, primary, path.count("/"), path


def _plain_words(text: str) -> list[str]:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", " ", text)
    return [
        token
        for token in re.findall(r"[a-z][a-z0-9_-]{2,}", text.lower())
        if token not in _IDENTITY_STOPWORDS and not token.isdigit()
    ]


def _manifest_identity(path: str, content: str) -> tuple[str, str]:
    basename = os.path.basename(path.lower())
    if basename == "package.json":
        try:
            value = json.loads(content)
        except (TypeError, ValueError):
            return "", ""
        return str(value.get("name") or ""), str(value.get("description") or "")
    if basename in {"pyproject.toml", "cargo.toml"}:
        name = re.search(r"(?m)^\s*name\s*=\s*['\"]([^'\"]+)['\"]", content)
        description = re.search(
            r"(?m)^\s*description\s*=\s*['\"]([^'\"]+)['\"]", content
        )
        return (
            name.group(1) if name else "",
            description.group(1) if description else "",
        )
    return "", ""


def _identity(raw_contents: list[dict], repository: str) -> tuple[tuple[str, ...], str]:
    readable = [
        (normalize_repo_path(item.get("path")), str(item.get("content") or ""))
        for item in raw_contents
        if normalize_repo_path(item.get("path")) and item.get("content")
    ]
    readmes = sorted(
        ((path, content) for path, content in readable if os.path.basename(path.lower()).startswith("readme")),
        key=lambda item: _readme_rank(item[0]),
    )
    primary_text = readmes[0][1][:12_000] if readmes else ""
    summary_source = re.sub(r"\s+", " ", primary_text).strip()
    summary = summary_source[:360]

    weighted: Counter[str] = Counter()
    for token in _plain_words(primary_text[:6_000]):
        weighted[token] += 2
    for path, content in readable:
        name, description = _manifest_identity(path, content)
        for token in _plain_words(f"{name} {description}"):
            weighted[token] += 5
    for token in _plain_words(repository.replace("/", " ")):
        weighted[token] += 8
    terms = tuple(
        token
        for token, _ in sorted(weighted.items(), key=lambda item: (-item[1], item[0]))[:32]
    )
    return terms, summary


def _interface_kinds(
    path: str,
    content: str,
    role: str,
    runtime_priority: str,
    anchor_type: str | None = None,
) -> tuple[str, ...]:
    lowered = path.lower()
    kinds: set[str] = set()
    if role == "entry_point":
        kinds.add("runtime_entry")
    if os.path.basename(lowered) in {"api.py", "_api.py"}:
        kinds.add("public_library_api")
    if (
        role == "entry_point"
        and (
            "/cli/" in f"/{lowered}"
            or os.path.basename(lowered) in {"cli.py", "_main.py", "main.py", "cli.ts", "cli.js"}
        )
    ):
        kinds.add("cli_entry")
    if (
        runtime_priority == "primary"
        and "/loaders/" in f"/{lowered}"
        and re.search(r"\bexport\s+default\s+(?:async\s+)?(?:function|\()", content)
    ):
        kinds.add("server_runtime_entry")
    if (
        runtime_priority == "primary"
        and "/commands/" in f"/{lowered}"
        and re.search(r"\bexport\s+default\b", content)
    ):
        kinds.add("cli_command")
    if re.search(r"(?m)^\s*['\"]use server['\"]", content):
        kinds.add("server_action")
    anchor_kind = {
        "api_router_root": "http_route",
        "graphql_root": "http_route",
        "http_server": "server_runtime_entry",
        "server_startup": "server_runtime_entry",
        "cli_dispatcher": "cli_entry",
        "public_library_api": "public_library_api",
        "framework_application": "public_library_api",
        "primary_package_entry": "runtime_entry",
        "worker_runtime": "event_or_job",
        "event_runtime": "event_or_job",
        "workflow_engine": "runtime_entry",
        "user_facing_web_runtime": "server_action",
    }.get(anchor_type or "")
    if anchor_kind:
        kinds.add(anchor_kind)
    return tuple(sorted(kinds))


def build_flow_ranking_context(
    raw_contents: list[dict],
    selection_details: list[dict] | None,
    *,
    repository: str = "",
    anchor_model: RepositoryAnchorModel | None = None,
) -> FlowRankingContext:
    """Build ranking-only context without changing selection or evidence edges."""
    content_by_path = {
        normalize_repo_path(item.get("path")): str(item.get("content") or "")
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    }
    detail_by_path = {
        normalize_repo_path(item.get("path")): item
        for item in (selection_details or [])
        if normalize_repo_path(item.get("path"))
    }
    ordered_paths = list(detail_by_path)
    ordered_paths.extend(path for path in content_by_path if path not in detail_by_path)
    files: list[FlowFileContext] = []
    manifest_bound_anchor_paths = {
        item.path
        for item in (anchor_model.anchors if anchor_model else ())
        if any(str(evidence).startswith("manifest binding:") for evidence in item.evidence)
    }
    for path in ordered_paths:
        detail = detail_by_path.get(path, {})
        role = str(detail.get("detected_role") or "other")
        runtime_priority = str(detail.get("runtime_priority") or "repository")
        files.append(
            FlowFileContext(
                path=path,
                detected_role=role,
                runtime_id=(str(detail["runtime_id"]) if detail.get("runtime_id") else None),
                runtime_type=(str(detail["runtime_type"]) if detail.get("runtime_type") else None),
                runtime_priority=runtime_priority,
                runtime_score=int(detail.get("runtime_score") or 0),
                interface_kinds=_interface_kinds(
                    path,
                    content_by_path.get(path, ""),
                    role,
                    runtime_priority,
                    (str(detail["anchor_type"]) if detail.get("anchor_type") else None),
                ),
                anchor_id=(str(detail["anchor_id"]) if detail.get("anchor_id") else None),
                anchor_type=(str(detail["anchor_type"]) if detail.get("anchor_type") else None),
                primary_anchor=bool(detail.get("primary_anchor")),
                anchor_distance=(int(detail["anchor_distance"]) if detail.get("anchor_distance") is not None else None),
                anchor_source_path=(str(detail["anchor_source_path"]) if detail.get("anchor_source_path") else None),
                manifest_bound_anchor=path in manifest_bound_anchor_paths,
            )
        )
    if anchor_model:
        identity_text = (
            f"{anchor_model.identity.project_name} {anchor_model.identity.purpose} "
            f"{anchor_model.identity.project_kind} {' '.join(anchor_model.identity.runtime_surfaces)}"
        )
        identity_terms = tuple(dict.fromkeys(_plain_words(identity_text)))[:32]
        summary = anchor_model.identity.purpose
    else:
        identity_terms, summary = _identity(raw_contents, repository)
    primary_surface_runtime_ids = tuple(
        dict.fromkeys(
            item.runtime_id
            for item in files
            if item.runtime_priority == "primary" and item.runtime_id
        )
    )
    preferred_primary_anchor_paths: list[str] = []
    for runtime_id in primary_surface_runtime_ids:
        candidates = [
            item
            for item in (anchor_model.anchors if anchor_model else ())
            if item.primary and item.runtime_id == runtime_id and not item.auxiliary
        ]
        candidates.sort(
            key=lambda item: (
                -int(any(str(value).startswith("manifest binding:") for value in item.evidence)),
                -int(
                    os.path.basename(item.path.lower())
                    in {"__main__.py", "main.py", "main.ts", "main.js", "index.ts", "index.js"}
                ),
                item.path.count("/"),
                -item.score,
                item.path,
            )
        )
        if candidates:
            preferred_primary_anchor_paths.append(candidates[0].path)
    return FlowRankingContext(
        repository=repository,
        identity_terms=identity_terms,
        identity_summary=summary,
        files=tuple(files),
        primary_anchor_paths=(anchor_model.primary_anchor_paths if anchor_model else ()),
        anchor_reachable_paths=(anchor_model.anchor_reachable_paths if anchor_model else ()),
        primary_surface_runtime_ids=primary_surface_runtime_ids,
        primary_anchor_runtime_ids=tuple(
            sorted(
                (item.path, str(item.runtime_id))
                for item in (anchor_model.anchors if anchor_model else ())
                if item.primary and item.runtime_id
            )
        ),
        identity_kind=(anchor_model.identity.project_kind if anchor_model else ""),
        preferred_primary_anchor_paths=tuple(preferred_primary_anchor_paths),
        anchor_model_present=anchor_model is not None,
    )
