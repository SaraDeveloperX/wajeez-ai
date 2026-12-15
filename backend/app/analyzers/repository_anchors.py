"""Deterministic repository identity, public/runtime anchors, and coverage.

This module supplies selection and ranking signals only.  Documentation may
describe repository identity and importance, but it never creates code
relationships.  An anchor is verified only by a manifest binding or concrete
source syntax.
"""

from __future__ import annotations

from app.analyzers.python_packages import PythonPackageModel, build_python_package_model

from collections import Counter
from dataclasses import asdict, dataclass, replace
import ast
import hashlib
import json
import os
import posixpath
import re
from typing import Any, Iterable

from app.analyzers.evidence import normalize_repo_path


MAX_README_INDIRECTION_DEPTH = 2
MAX_ANCHOR_PROBES = 6
MAX_PRIMARY_ANCHORS_PER_RUNTIME = 3

_README_NAMES = {"readme", "readme.md", "readme.mdx", "readme.rst", "readme.txt"}
_MANIFEST_NAMES = {
    "package.json", "pyproject.toml", "setup.cfg", "setup.py", "cargo.toml",
    "go.mod", "pnpm-workspace.yaml", "turbo.json", "nx.json",
}
_AUXILIARY_PARTS = {
    "acceptance", "admin", "bench", "benches", "benchmark", "benchmarks", "build", "doclint", "docs", "documentation", "example",
    "dev", "devcontainer", "examples", "fixtures", "idea", "migrations", "playground", "release", "samples",
    "help", "scaffolding", "script", "scripts", "storybook", "test", "tests", "vendor", "vendored", "vscode", "website", "worktree",
}
_SOURCE_EXTENSIONS = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".go", ".rs"}
_IDENTITY_STOPWORDS = {
    "a", "an", "and", "application", "build", "built", "code", "for", "from",
    "github", "is", "of", "open", "project", "repository", "source", "the",
    "this", "to", "using", "with",
}


@dataclass(frozen=True)
class RepositoryIdentity:
    project_name: str
    purpose: str
    project_kind: str
    runtime_surfaces: tuple[str, ...]
    canonical_document_path: str | None
    source_paths: tuple[str, ...]
    source_hierarchy: tuple[str, ...]
    confidence: str
    limitations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RepositoryAnchor:
    anchor_id: str
    path: str
    anchor_type: str
    runtime_id: str | None
    symbol: str | None
    score: int
    primary: bool
    public: bool
    evidence: tuple[str, ...]
    implementation_targets: tuple[str, ...]
    confidence: str
    auxiliary: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimeAnchorCoverage:
    runtime_id: str
    identity_known: bool
    primary_manifest_known: bool
    primary_anchor_known: bool
    anchor_implementation_read: bool
    downstream_component_reached: bool
    meaningful_boundary_reached: bool
    principal_flow_obtained: bool
    selected_files: int
    selected_budget_percentage: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RepositoryAnchorModel:
    identity: RepositoryIdentity
    anchors: tuple[RepositoryAnchor, ...]
    primary_anchor_ids: tuple[str, ...]
    primary_anchor_paths: tuple[str, ...]
    anchor_reachable_paths: tuple[str, ...]
    diagnostics: tuple[str, ...] = ()

    def anchor_for_path(self, path: str | None) -> RepositoryAnchor | None:
        normalized = normalize_repo_path(path)
        return next((item for item in self.anchors if item.path == normalized), None)

    def is_primary_anchor(self, path: str | None) -> bool:
        return normalize_repo_path(path) in self.primary_anchor_paths

    def is_anchor_aligned(self, path: str | None) -> bool:
        normalized = normalize_repo_path(path)
        return normalized in self.primary_anchor_paths or normalized in self.anchor_reachable_paths

    def to_dict(self) -> dict[str, Any]:
        return {
            "identity": self.identity.to_dict(),
            "anchors": [item.to_dict() for item in self.anchors],
            "primary_anchor_ids": list(self.primary_anchor_ids),
            "primary_anchor_paths": list(self.primary_anchor_paths),
            "anchor_reachable_paths": list(self.anchor_reachable_paths),
            "diagnostics": list(self.diagnostics),
        }


def _content_map(items: Iterable[dict]) -> dict[str, str]:
    return {
        normalize_repo_path(item.get("path")): str(item.get("content") or "")
        for item in items
        if normalize_repo_path(item.get("path")) and item.get("content") is not None
    }


def _runtime_value(runtime: Any, field: str, default: Any = None) -> Any:
    if isinstance(runtime, dict):
        return runtime.get(field, default)
    return getattr(runtime, field, default)


def _runtime_for_path(path: str, runtimes: Iterable[Any]) -> Any | None:
    normalized = normalize_repo_path(path)
    matches = []
    for runtime in runtimes:
        root = str(_runtime_value(runtime, "root", ".") or ".").strip("/") or "."
        if root == "." or normalized == root or normalized.startswith(f"{root}/"):
            matches.append((0 if root == "." else len(root.split("/")), runtime))
    return max(matches, key=lambda item: item[0])[1] if matches else None


def _root_readmes(known_paths: Iterable[str]) -> list[str]:
    return sorted(
        {
            normalize_repo_path(path)
            for path in known_paths
            if "/" not in normalize_repo_path(path)
            and os.path.basename(normalize_repo_path(path).lower()) in _README_NAMES
        },
        key=lambda path: (path.lower() != "readme.md", path.lower()),
    )


def _safe_local_target(source_path: str, raw_target: str, known: set[str]) -> str | None:
    target = raw_target.strip().strip("`'").replace("\\", "/")
    target = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not target or re.match(r"^[a-z]+://", target, re.IGNORECASE) or target.startswith(("/", "#")):
        return None
    normalized = normalize_repo_path(posixpath.normpath(posixpath.join(posixpath.dirname(source_path), target)))
    if not normalized or normalized.startswith("../") or normalized not in known:
        return None
    basename = os.path.basename(normalized.lower())
    parts = normalized.lower().split("/")
    documentation_target = (
        any(part in {"docs", "documentation"} for part in parts[:-1])
        and os.path.splitext(basename)[1] in {".md", ".mdx", ".rst", ".txt"}
    )
    if basename not in _README_NAMES and "readme" not in basename and not documentation_target:
        return None
    return normalized


def discover_readme_indirection(
    source_path: str,
    content: str,
    known_paths: Iterable[str],
) -> str | None:
    """Resolve one unambiguous repository-local README indirection."""
    known = {normalize_repo_path(path) for path in known_paths if normalize_repo_path(path)}
    stripped = content.strip()
    candidates: set[str] = set()
    if stripped and "\n" not in stripped and len(stripped) <= 240:
        target = _safe_local_target(source_path, stripped, known)
        if target:
            candidates.add(target)
    for match in re.finditer(r"\[[^\]]*(?:readme|documentation|overview)[^\]]*\]\(([^)]+)\)", content, re.IGNORECASE):
        target = _safe_local_target(source_path, match.group(1), known)
        if target:
            candidates.add(target)
    explicit = re.search(
        r"(?im)^\s*(?:canonical\s+)?(?:readme|documentation|project\s+overview)\s*:\s*([^\s]+)\s*$",
        content,
    )
    if explicit:
        target = _safe_local_target(source_path, explicit.group(1), known)
        if target:
            candidates.add(target)
    return next(iter(candidates)) if len(candidates) == 1 else None


def resolve_canonical_document_chain(
    items: Iterable[dict], known_paths: Iterable[str]
) -> tuple[str | None, tuple[str, ...]]:
    content_by_path = _content_map(items)
    roots = _root_readmes(known_paths)
    if not roots:
        return None, ()
    current = roots[0]
    chain = [current]
    for _ in range(MAX_README_INDIRECTION_DEPTH):
        content = content_by_path.get(current)
        if content is None:
            break
        target = discover_readme_indirection(current, content, known_paths)
        if not target or target in chain:
            break
        chain.append(target)
        current = target
    return current, tuple(chain)


_NON_IDENTITY_HEADINGS = {
    "community",
    "contributing",
    "documentation",
    "getting started",
    "installation",
    "navigation",
    "roadmap",
    "sponsors",
    "sponsorship",
    "support",
}


def normalize_identity_document(text: str) -> str:
    """Remove common README chrome before choosing identity prose.

    This is deliberately structural rather than repository-specific.  Badges,
    image wrappers, RST image directives, sponsor blocks, and link-only
    navigation clusters should not outrank a real product description merely
    because they appear first in a canonical README.
    """
    value = text[:64_000]
    value = re.sub(r"<!--.*?-->", "\n", value, flags=re.DOTALL)
    value = re.sub(r"```.*?```", "\n", value, flags=re.DOTALL)
    value = re.sub(
        r"(?ms)^\.\.\s+(?:image|figure)::[^\n]*(?:\n[ \t]+:[^\n]*)*(?:\n[ \t]+[^\n]*)?",
        "\n",
        value,
    )
    value = re.sub(r"(?is)<(?:picture|svg|table)[^>]*>.*?</(?:picture|svg|table)>", "\n", value)
    value = re.sub(r"(?is)<p[^>]*(?:align\s*=\s*['\"]?(?:center|right)|class\s*=\s*['\"][^'\"]*(?:badge|sponsor))[^>]*>.*?</p>", "\n", value)
    value = re.sub(r"<img\b[^>]*>", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", value)
    value = re.sub(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)", " ", value)

    lines = value.splitlines()
    retained: list[str] = []
    skip_section_level: int | None = None
    for line in lines:
        heading = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", line)
        if heading:
            level = len(heading.group(1))
            title = _plain_markdown(heading.group(2)).strip().lower()
            if title in _NON_IDENTITY_HEADINGS or any(
                title.startswith(f"{prefix} ")
                for prefix in ("sponsor", "support", "installation", "community")
            ):
                skip_section_level = level
                continue
            if skip_section_level is not None and level <= skip_section_level:
                skip_section_level = None
        if skip_section_level is not None:
            continue
        stripped = line.strip()
        if not stripped:
            retained.append("")
            continue
        markdown_links = re.findall(r"\[[^\]]+\]\([^)]+\)", stripped)
        prose_without_links = re.sub(r"\[[^\]]+\]\([^)]+\)", "", stripped)
        if len(markdown_links) >= 2 and not re.search(r"[A-Za-z]{4,}\s+[A-Za-z]{4,}", prose_without_links):
            continue
        if re.search(r"(?:shields\.io|badge|build status|coverage status)", stripped, re.IGNORECASE):
            continue
        retained.append(line)
    return "\n".join(retained)


def _plain_markdown(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", text)
    text = re.sub(r"!\[[^\]]*\]\[[^\]]*\]", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", text)
    text = re.sub(r"(?m)^\s*\[[^\]]+\]:\s*\S+.*$", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[`*_#>|]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _first_description(text: str, repository: str = "", project_name: str = "") -> str:
    normalized = normalize_identity_document(text)
    normalized = re.sub(
        r"(?m)^\s*[^\r\n]{2,120}\r?\n\s*(?:=+|-+)\s*$",
        "\n",
        normalized,
        count=1,
    )
    paragraphs = [
        _plain_markdown(paragraph).strip()
        for paragraph in re.split(r"\n\s*\n", normalized)
    ]
    repo_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", f"{repository.split('/')[-1]} {project_name}".lower())
        if len(token) >= 3
    }
    candidates: list[tuple[int, int, str]] = []
    for index, paragraph in enumerate(paragraphs[:40]):
        if not (35 <= len(paragraph) <= 700):
            continue
        lowered = paragraph.lower()
        if lowered in _NON_IDENTITY_HEADINGS or lowered.startswith(("install ", "run ", "support ")):
            continue
        score = max(0, 80 - index * 5)
        words = set(re.findall(r"[a-z0-9]+", lowered))
        score += min(45, len(words.intersection(repo_tokens)) * 20)
        if re.search(r"\b(?:is|provides|offers|builds|helps|lets|enables|implements)\b", lowered):
            score += 35
        if re.search(r"\b(?:platform|framework|library|application|app|server|backend|tool|cli|runtime|engine|system|product|linter|formatter|runner|manager|orchestrator)\b", lowered):
            score += 20
        if paragraph.rstrip().endswith(":") or re.search(r"\b(?:such as|like):?$", lowered):
            score -= 60
        if len(re.findall(r"https?://|www\.", paragraph)) >= 2:
            score -= 80
        if re.search(r"(?:\[!(?:warning|caution|note|important)\]|\b(?:warning|caution):)", lowered):
            score -= 140
        candidates.append((score, -index, paragraph[:500]))
    return max(candidates)[2] if candidates else ""


def _readme_title(text: str, repository: str = "") -> str:
    text = normalize_identity_document(text)
    matches = [
        (match.start(), match.group(1))
        for match in re.finditer(r"(?m)^\s*#\s+([^#\r\n]+)", text[:12_000])
    ]
    matches.extend(
        (match.start(), match.group(1))
        for match in re.finditer(r"(?is)<h[1-3][^>]*>\s*([^<]{2,100})\s*</h[1-3]>", text[:12_000])
    )
    matches.extend(
        (match.start(), match.group(1))
        for match in re.finditer(
            r"(?m)^[ \t]*([^\r\n]{2,100})\r?\n[ \t]*(?:=+|-+)[ \t]*$",
            text[:12_000],
        )
    )
    repo_leaf = repository.split("/")[-1].lower()
    normalized_leaf = re.sub(r"[^a-z0-9]+", "", repo_leaf)
    ranked: list[tuple[int, int, str]] = []
    for offset, raw in matches:
        value = _plain_markdown(raw).strip()
        lowered = value.lower()
        normalized = re.sub(r"[^a-z0-9]+", "", lowered)
        if (
            not value
            or len(value) > 100
            or lowered in _NON_IDENTITY_HEADINGS
            or any(token in lowered for token in ("warning", "documentation"))
        ):
            continue
        score = 80 if normalized_leaf and normalized_leaf in normalized else 0
        score += max(0, 30 - offset // 500)
        score -= 80 if value.endswith(":") else 0
        score -= 120 if lowered.startswith(("why ", "support ", "in a terminal", "how to", "getting started", "installation")) else 0
        ranked.append((score, -offset, value))
    return max(ranked)[2] if ranked else ""


def _manifest_metadata(path: str, content: str) -> tuple[str, str, set[str]]:
    name = description = ""
    surfaces: set[str] = set()
    basename = os.path.basename(path.lower())
    if basename == "package.json":
        try:
            value = json.loads(content)
        except (TypeError, ValueError):
            value = {}
        if isinstance(value, dict):
            name = str(value.get("name") or "")
            description = str(value.get("description") or "")
            if value.get("bin"):
                surfaces.add("cli")
            if not value.get("private") and (value.get("exports") or value.get("main") or value.get("module")):
                surfaces.add("public package API")
            scripts = value.get("scripts") if isinstance(value.get("scripts"), dict) else {}
            if any(key in scripts for key in ("dev", "start", "serve")):
                surfaces.add("web/server runtime")
    elif basename in {"pyproject.toml", "cargo.toml"}:
        name_match = re.search(r"(?m)^\s*name\s*=\s*['\"]([^'\"]+)", content)
        desc_match = re.search(r"(?m)^\s*description\s*=\s*['\"]([^'\"]+)", content)
        name = name_match.group(1) if name_match else ""
        description = desc_match.group(1) if desc_match else ""
        if re.search(r"(?m)^\s*\[(?:project\.scripts|tool\.poetry\.scripts)\]\s*$", content):
            surfaces.add("cli")
        if basename == "cargo.toml":
            surfaces.add("native package/runtime")
    elif basename == "go.mod":
        module = re.search(r"(?m)^\s*module\s+([^\s]+)", content)
        name = module.group(1).rsplit("/", 1)[-1] if module else ""
        surfaces.add("Go package/runtime")
    return name, description, surfaces


def _project_kind(text: str, surfaces: set[str]) -> str:
    lowered = text.lower()
    if "self-host" in lowered or ("community edition" in lowered and "instance" in lowered):
        return "application/platform"
    product_tokens = (
        "crm",
        "scheduling platform",
        "commerce",
        "experience management",
        "ticketing",
        "home automation",
        "analytics platform",
        "customer feedback",
        "survey platform",
        "workflow orchestration",
    )
    if any(token in lowered for token in product_tokens):
        return "application/product"
    if (
        "cli" in surfaces
        and any(
            token in lowered
            for token in ("dev server", "development server", "bundler", "build tool")
        )
    ):
        return "CLI"
    if (
        "native package/runtime" in surfaces
        and re.search(r"\b(?:proxy\s+(?:process|service)|service\s+that)\b", lowered)
    ):
        return "backend/API"
    if any(
        token in lowered
        for token in (
            "command-line tool",
            "command line tool",
            "dependency manager",
            "dependency management",
            "package manager",
            "task runner",
            "test runner",
            "build tool",
            "developer tool",
            "linter",
            "formatter",
        )
    ):
        return "CLI"
    ordered = (
        ("framework", (" framework", "asgi toolkit", "web toolkit")),
        ("backend/API", ("backend", "api platform", "graphql api", "web api")),
        ("platform", ("platform", "product suite")),
        (
            "application",
            ("application", " app ", "web product", "user interface for"),
        ),
        (
            "library",
            (
                " library",
                "client library",
                "http client",
                "python client",
                "client for python",
                "python package",
                "javascript package",
            ),
        ),
        ("CLI", ("command-line", "command line", " cli ")),
    )
    for kind, tokens in ordered:
        if any(token in f" {lowered} " for token in tokens):
            return kind
    if "web/server runtime" in surfaces and "cli" in surfaces:
        return "application"
    if "cli" in surfaces:
        return "CLI"
    if "public package API" in surfaces:
        return "library/package"
    if "web/server runtime" in surfaces:
        return "application"
    return "software project"


def _canonical_manifest_project_name(
    name: str,
    repository_leaf: str,
    *,
    root_metadata: bool,
) -> str:
    """Avoid exposing a workspace container name as the product identity."""
    if not name or not root_metadata:
        return name
    unscoped = name.rsplit("/", 1)[-1]
    stripped = re.sub(r"(?:[-_.](?:monorepo|workspace))$", "", unscoped, flags=re.IGNORECASE)
    # Workspace-container suffixes describe repository layout, not product
    # identity. Removing them is safe regardless of the GitHub repository
    # slug, which commonly includes deployment/distribution qualifiers.
    if stripped and stripped != unscoped:
        return stripped
    stripped_key = re.sub(r"[^a-z0-9]+", "", stripped.lower())
    repository_key = re.sub(r"[^a-z0-9]+", "", repository_leaf.lower())
    return repository_leaf if stripped_key and stripped_key == repository_key else name


def build_repository_identity(
    repository: str,
    items: Iterable[dict],
    known_paths: Iterable[str],
    runtimes: Iterable[Any] = (),
) -> RepositoryIdentity:
    content_by_path = _content_map(items)
    canonical_path, chain = resolve_canonical_document_chain(items, known_paths)
    source_paths: list[str] = list(chain)
    hierarchy: list[str] = []
    canonical_content = content_by_path.get(canonical_path or "", "")
    if canonical_path:
        hierarchy.append(f"canonical_root_document:{canonical_path}")

    manifest_records: list[tuple[int, str, str, str, set[str]]] = []
    for path, content in content_by_path.items():
        if os.path.basename(path.lower()) not in _MANIFEST_NAMES:
            continue
        runtime = _runtime_for_path(path, runtimes)
        priority = 0 if path.count("/") == 0 else 1 if runtime and _runtime_value(runtime, "primary", False) else 2
        name, description, surfaces = _manifest_metadata(path, content)
        manifest_records.append((priority, path, name, description, surfaces))
    manifest_records.sort(key=lambda item: (item[0], item[1].count("/"), item[1]))

    readme_title = _readme_title(canonical_content, repository)
    project_name = readme_title or repository.split("/")[-1]
    repository_name_key = re.sub(r"[^a-z0-9]+", "", repository.split("/")[-1].lower())
    readme_title_key = re.sub(r"[^a-z0-9]+", "", readme_title.lower())
    promotional_title = bool(
        re.search(
            r"\b(?:for enterprise|sponsor|support|why)\b",
            readme_title.lower(),
        )
    )
    readme_named = bool(
        readme_title
        and repository_name_key
        and repository_name_key in readme_title_key
        and not promotional_title
    )
    purpose = _first_description(canonical_content, repository, project_name)
    surfaces: set[str] = set()
    root_metadata_named_project = False
    for priority, path, name, description, manifest_surfaces in manifest_records:
        name = _canonical_manifest_project_name(
            name,
            repository.split("/")[-1],
            root_metadata=priority == 0,
        )
        if (
            name
            and not readme_named
            and (
                priority == 0
                or (
                    project_name == repository.split("/")[-1]
                    and not root_metadata_named_project
                )
            )
        ):
            project_name = name
            root_metadata_named_project = priority == 0
        if not purpose and description:
            purpose = description
        if priority <= 1:
            surfaces.update(manifest_surfaces)
        source_paths.append(path)
        hierarchy.append(
            f"{'root_metadata' if priority == 0 else 'primary_runtime_metadata' if priority == 1 else 'secondary_metadata'}:{path}"
        )
    for runtime in runtimes:
        if not _runtime_value(runtime, "primary", False):
            continue
        runtime_type = str(_runtime_value(runtime, "runtime_type", _runtime_value(runtime, "type", "runtime")))
        if runtime_type:
            surfaces.add(runtime_type.replace("_", " "))
    if not purpose:
        purpose = f"{project_name} repository"
    combined = f"{project_name} {purpose}"
    kind = _project_kind(combined, surfaces)
    limitations: list[str] = []
    if not canonical_path:
        limitations.append("No canonical root project document was available for repository identity.")
    confidence = "high" if canonical_path and manifest_records else "medium" if canonical_path or manifest_records else "low"
    return RepositoryIdentity(
        project_name=project_name,
        purpose=purpose[:500],
        project_kind=kind,
        runtime_surfaces=tuple(sorted(surfaces)),
        canonical_document_path=canonical_path,
        source_paths=tuple(dict.fromkeys(source_paths)),
        source_hierarchy=tuple(hierarchy),
        confidence=confidence,
        limitations=tuple(limitations),
    )


def _stable_anchor_id(path: str, anchor_type: str, symbol: str | None) -> str:
    raw = f"{path}|{anchor_type}|{symbol or ''}".encode("utf-8")
    return "A" + hashlib.sha1(raw).hexdigest()[:12].upper()


def _path_is_auxiliary(path: str) -> bool:
    expanded = re.sub(
        r"(?<=[a-z0-9])(?=[A-Z])",
        " ",
        normalize_repo_path(path),
    )
    tokens = set(re.findall(r"[a-z0-9]+", expanded.lower()))
    return bool(tokens.intersection(_AUXILIARY_PARTS))


def _resolve_module_target(
    module: str,
    known: set[str],
    *,
    manifest_path: str | None = None,
    package_model: PythonPackageModel | None = None,
) -> str | None:
    model = package_model or build_python_package_model(known)
    return model.resolve(manifest_path or '', module)


def _resolve_js_manifest_target(manifest_path: str, raw: str, known: set[str]) -> str | None:
    raw = raw.strip()
    if (
        not raw
        or posixpath.isabs(raw)
        or re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.IGNORECASE)
        or raw.startswith(("#", "@"))
    ):
        return None
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(manifest_path), raw))
    if joined == ".." or joined.startswith("../"):
        return None
    base = normalize_repo_path(joined)
    candidates = [base]
    for suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        candidates.extend((base + suffix, f"{base}/index{suffix}"))
    return next(
        (
            item
            for item in candidates
            if item in known
            and (
                os.path.splitext(item)[1].lower()
                in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
                # An extensionless executable is a valid structural target only
                # because the package manifest explicitly binds this exact path.
                # The binding, rather than its filename, licenses the anchor.
                or item == base and not os.path.splitext(item)[1]
            )
        ),
        None,
    )


def manifest_anchor_bindings(items: Iterable[dict], known_paths: Iterable[str]) -> dict[str, list[dict[str, str]]]:
    """Return paths explicitly bound by package scripts/bin/exports metadata."""
    known = {normalize_repo_path(path) for path in known_paths if normalize_repo_path(path)}
    items = list(items)
    package_model = build_python_package_model(known, items)
    bindings: dict[str, list[dict[str, str]]] = {}
    for path, content in _content_map(items).items():
        basename = os.path.basename(path.lower())
        records: list[dict[str, str]] = []
        if basename == "package.json":
            try:
                value = json.loads(content)
            except (TypeError, ValueError):
                value = {}
            if isinstance(value, dict):
                raw_targets: list[tuple[str, str, str]] = []
                bin_value = value.get("bin")
                if isinstance(bin_value, str):
                    raw_targets.append(("cli_dispatcher", "bin", bin_value))
                elif isinstance(bin_value, dict):
                    raw_targets.extend(("cli_dispatcher", f"bin:{name}", str(target)) for name, target in bin_value.items())
                if not value.get("private"):
                    for field in ("main", "module"):
                        if isinstance(value.get(field), str):
                            raw_targets.append(("public_library_api", field, value[field]))
                    exports = value.get("exports")
                    if isinstance(exports, str):
                        raw_targets.append(("public_library_api", "exports", exports))
                    elif isinstance(exports, dict):
                        # Only the root export licenses a repository/package
                        # entry anchor. Named subpath exports are public, but
                        # they are not necessarily architecturally primary.
                        root_export = exports.get(".") if "." in exports else (
                            exports if all(not str(key).startswith(".") for key in exports) else None
                        )
                        for name, target in ((".", root_export),):
                            if isinstance(target, str):
                                raw_targets.append(("public_library_api", f"exports:{name}", target))
                            elif isinstance(target, dict):
                                for condition, conditioned_target in target.items():
                                    if isinstance(conditioned_target, str) and condition in {"import", "require", "default", "node"}:
                                        raw_targets.append(("public_library_api", f"exports:{name}:{condition}", conditioned_target))
                scripts = value.get("scripts") if isinstance(value.get("scripts"), dict) else {}
                for name in ("start", "serve", "dev"):
                    command = scripts.get(name)
                    if not isinstance(command, str):
                        continue
                    match = re.search(r"(?:node|tsx|ts-node)\s+([^\s]+)", command)
                    if match:
                        raw_targets.append(("server_startup", f"script:{name}", match.group(1)))
                for anchor_type, source, raw_target in raw_targets:
                    target = _resolve_js_manifest_target(path, raw_target, known)
                    if target:
                        records.append({"path": target, "anchor_type": anchor_type, "evidence": f"{path}:{source}"})
        elif basename == "pyproject.toml":
            in_scripts = False
            for line in content.splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_scripts = stripped in {"[project.scripts]", "[tool.poetry.scripts]"}
                    continue
                if not in_scripts:
                    continue
                match = re.match(r"[A-Za-z0-9_.-]+\s*=\s*['\"]([^'\"]+)", stripped)
                if not match:
                    continue
                qualified = match.group(1).split("[", 1)[0]
                module, _, symbol = qualified.partition(":")
                target = _resolve_module_target(
                    module,
                    known,
                    manifest_path=path,
                    package_model=package_model,
                )
                if target:
                    records.append({"path": target, "anchor_type": "cli_dispatcher", "symbol": symbol, "evidence": f"{path}:project-script"})
        elif basename == "setup.cfg":
            in_entry_points = False
            in_console_scripts = False
            for line in content.splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_entry_points = stripped.lower() == "[options.entry_points]"
                    in_console_scripts = False
                    continue
                if not in_entry_points or not stripped or stripped.startswith(("#", ";")):
                    continue
                if stripped.lower() == "console_scripts =":
                    in_console_scripts = True
                    continue
                if not in_console_scripts:
                    continue
                match = re.match(r"[A-Za-z0-9_.-]+\s*=\s*([A-Za-z0-9_.]+):([A-Za-z0-9_.]+)", stripped)
                if not match:
                    continue
                target = _resolve_module_target(
                    match.group(1), known, manifest_path=path, package_model=package_model
                )
                if target:
                    records.append(
                        {
                            "path": target,
                            "anchor_type": "cli_dispatcher",
                            "symbol": match.group(2),
                            "evidence": f"{path}:console-script",
                        }
                    )
        elif basename == "cargo.toml":
            for raw_target in re.findall(r"(?m)^\s*path\s*=\s*['\"]([^'\"]+\.rs)", content):
                target = normalize_repo_path(posixpath.join(posixpath.dirname(path), raw_target))
                if target in known:
                    records.append({"path": target, "anchor_type": "primary_package_entry", "evidence": f"{path}:bin-path"})
            default_main = normalize_repo_path(posixpath.join(posixpath.dirname(path), "src/main.rs"))
            if default_main in known:
                records.append({"path": default_main, "anchor_type": "primary_package_entry", "evidence": f"{path}:cargo-default-bin"})
        if records:
            bindings[path] = records
    return bindings


def anchor_probe_paths(
    candidates: Iterable[str],
    items: Iterable[dict],
    runtimes: Iterable[Any],
) -> list[dict[str, str]]:
    """Choose a small set of structural candidates to read and verify."""
    known = {normalize_repo_path(path) for path in candidates if normalize_repo_path(path)}
    already_read = set(_content_map(items))
    proposed: dict[str, tuple[int, str, str, str]] = {}
    for manifest, records in manifest_anchor_bindings(items, known).items():
        for record in records:
            path = record["path"]
            runtime = _runtime_for_path(path, runtimes)
            priority = 0 if runtime and _runtime_value(runtime, "primary", False) else 1
            runtime_key = str(
                _runtime_value(runtime, "id", "")
                or _runtime_value(runtime, "root", "")
                or "repository"
            )
            proposed[path] = min(
                proposed.get(path, (99, "", "", runtime_key)),
                (priority, record["anchor_type"], record["evidence"], runtime_key),
            )
    for path in known:
        if path in already_read or os.path.splitext(path)[1].lower() not in _SOURCE_EXTENSIONS or _path_is_auxiliary(path):
            continue
        runtime = _runtime_for_path(path, runtimes)
        if runtime and not _runtime_value(runtime, "primary", False):
            continue
        lowered = path.lower()
        basename = os.path.basename(lowered)
        anchor_type = ""
        rank = 99
        if basename in {"__main__.py", "asgi.py", "wsgi.py", "main.go", "main.rs"}:
            anchor_type, rank = "primary_package_entry", 2
        elif basename in {"cli.py", "_main.py", "cli.ts", "cli.js"}:
            anchor_type, rank = "cli_dispatcher", 3
        elif basename in {"server.ts", "server.js", "server.py", "app.py", "applications.py"}:
            anchor_type, rank = "server_startup", 4
        elif basename in {"schema.py", "schema.ts", "schema.tsx"} and path.count("/") <= 4:
            anchor_type, rank = "graphql_root", 5
        elif basename in {"urls.py", "routing.py", "router.py", "routes.py"} and path.count("/") <= 4:
            anchor_type, rank = "api_router_root", 6
        elif basename == "__init__.py" and (
            (lowered.startswith("src/") and len(path.split("/")) == 3)
            or (not lowered.startswith("src/") and len(path.split("/")) == 2)
        ):
            anchor_type, rank = "public_library_api", 7
        elif re.search(r"(?:^|/)app/(?:api/)?(?:[^/]+/)*route\.(?:ts|tsx|js|jsx)$", lowered):
            anchor_type, rank = "api_router_root", 8
        if anchor_type:
            runtime_key = str(
                _runtime_value(runtime, "id", "")
                or _runtime_value(runtime, "root", "")
                or "repository"
            )
            proposed.setdefault(path, (rank, anchor_type, "bounded structural anchor probe", runtime_key))

    # Probe for architectural diversity rather than spending the bounded budget
    # on several same-kind candidates from one runtime (for example, a large
    # Django tree with many subordinate ``urls.py`` files). The candidate still
    # has to prove itself after it is read; this only determines which structural
    # forms receive that opportunity.
    selected: list[dict[str, str]] = []
    seen_runtime_types: set[tuple[str, str]] = set()
    for path, value in sorted(
        proposed.items(),
        key=lambda item: (item[1][0], item[0].count("/"), item[0]),
    ):
        if path in already_read:
            continue
        group = (value[3], value[1])
        if group in seen_runtime_types:
            continue
        seen_runtime_types.add(group)
        selected.append({"path": path, "candidate_type": value[1], "reason": value[2]})
        if len(selected) >= MAX_ANCHOR_PROBES:
            break
    return selected


def _module_scope_statements(
    statements: Iterable[ast.stmt],
) -> Iterable[ast.stmt]:
    """Yield statements executed at module scope without entering definitions."""
    for statement in statements:
        yield statement
        nested_groups: list[Iterable[ast.stmt]] = []
        if isinstance(statement, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            nested_groups.extend((statement.body, statement.orelse))
        elif isinstance(statement, (ast.With, ast.AsyncWith)):
            nested_groups.append(statement.body)
        elif isinstance(statement, (ast.Try, ast.TryStar)):
            nested_groups.extend(
                [statement.body, statement.orelse, statement.finalbody]
                + [handler.body for handler in statement.handlers]
            )
        elif isinstance(statement, ast.Match):
            nested_groups.extend(case.body for case in statement.cases)
        for nested in nested_groups:
            yield from _module_scope_statements(nested)


def _python_anchors(path: str, content: str, package_model: PythonPackageModel | None = None) -> list[tuple[str, str | None, str]]:
    anchors: list[tuple[str, str | None, str]] = []
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return anchors
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or alias.name.split(".")[0]] = alias.name
    for node in _module_scope_statements(tree.body):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            target_names = [item.id for item in node.targets if isinstance(item, ast.Name)]
            call_name = _python_call_name(node.value.func, imports)
            for target_name in target_names:
                if call_name.endswith((".FastAPI", ".Starlette", ".Django", ".Flask", ".Sanic")):
                    anchors.append(("http_server", target_name, f"framework application construction:{call_name}"))
                elif call_name.endswith((".APIRouter", ".Router", ".URLRouter")):
                    anchors.append(("api_router_root", target_name, f"framework router construction:{call_name}"))
                elif (
                    call_name.endswith((".Schema", ".GraphQL", ".GraphQLRouter"))
                    and call_name.split(".", 1)[0]
                    in {"ariadne", "graphene", "graphql", "strawberry"}
                ):
                    anchors.append(("graphql_root", target_name, f"GraphQL schema construction:{call_name}"))
                elif call_name.endswith((".Celery", ".Worker")):
                    anchors.append(("worker_runtime", target_name, f"worker runtime construction:{call_name}"))
                elif call_name.endswith((".get_asgi_application", ".get_wsgi_application")):
                    anchors.append(("http_server", target_name, f"framework application binding:{call_name}"))
            if "application" in target_names:
                nested_application_calls = {
                    _python_call_name(child.func, imports)
                    for child in ast.walk(node.value)
                    if isinstance(child, ast.Call)
                }
                framework_binding = next(
                    (
                        name
                        for name in sorted(nested_application_calls)
                        if name.endswith(
                            (".get_asgi_application", ".get_wsgi_application")
                        )
                    ),
                    None,
                )
                if framework_binding:
                    anchors.append(
                        (
                            "http_server",
                            "application",
                            f"wrapped framework application binding:{framework_binding}",
                        )
                    )
        elif isinstance(node, ast.FunctionDef) and node.name in {"create_app", "get_application", "main", "cli"}:
            if node.name in {"create_app", "get_application"}:
                anchors.append(("framework_application", node.name, "application factory definition"))
        elif isinstance(node, ast.ClassDef):
            resolved_bases = {_python_call_name(base, imports) for base in node.bases}
            if any(
                (
                    base.startswith("django.views.") and base.endswith(".View")
                )
                or base.endswith("rest_framework.views.APIView")
                or base in {"View", "APIView"}
                and imports.get(base, "").startswith(("django.views", "rest_framework.views"))
                for base in resolved_bases
            ):
                anchors.append(("public_library_api", node.name, "recognized framework public view abstraction"))
            asgi_call = next(
                (
                    child
                    for child in node.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and child.name == "__call__"
                    and {argument.arg for argument in child.args.args}.issuperset({"scope", "receive", "send"})
                ),
                None,
            )
            if asgi_call:
                anchors.append(("framework_application", node.name, "public ASGI application callable"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call_name = _python_call_name(node.func, imports)
        if call_name.endswith(".execute_from_command_line"):
            anchors.append(("cli_dispatcher", None, f"framework command dispatcher:{call_name}"))
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(target, ast.Name) and target.id == "urlpatterns" for target in targets):
            continue
        value = node.value
        registrations = [
            _python_call_name(child.func, imports)
            for child in ast.walk(value)
            if isinstance(child, ast.Call)
        ]
        if any(
            name.startswith("django.urls.")
            and name.rsplit(".", 1)[-1] in {"path", "re_path", "include"}
            for name in registrations
        ):
            anchors.append(("api_router_root", "urlpatterns", "Django URL pattern registration root"))
    defined_entry_functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"main", "run"}
    }
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        is_module_guard = (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
        )
        if not is_module_guard:
            continue
        invoked = {
            child.func.id
            for child in ast.walk(node)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        }
        entry = next(
            (name for name in ("main", "run") if name in defined_entry_functions and name in invoked),
            None,
        )
        entry_doc = ast.get_docstring(defined_entry_functions[entry]) if entry else ""
        explicitly_auxiliary_entry = bool(
            entry_doc
            and re.search(
                r"\b(?:for development|development purposes?|demonstration|example|documentation)\b",
                entry_doc,
                re.IGNORECASE,
            )
        )
        if entry and not explicitly_auxiliary_entry:
            anchors.append(
                (
                    "primary_package_entry",
                    entry,
                    "Python module guard invokes local entry function",
                )
            )
    if os.path.basename(path) == "__main__.py":
        anchors.append(("primary_package_entry", "__main__", "Python module execution entry"))
    parts = normalize_repo_path(path).split("/")
    package_root_init = (
        os.path.basename(path) == "__init__.py"
        and (
            (parts[:1] == ["src"] and len(parts) == 3)
            or (parts[:1] != ["src"] and len(parts) == 2)
        )
    )
    if package_root_init or (package_model and path in package_model.public_modules):
        exported = any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in tree.body) or any(
            isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
            for node in tree.body
        )
        if exported:
            anchors.append(("public_library_api", None, "package public exports"))
    return anchors


def _python_call_name(node: ast.expr, imports: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return imports.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = _python_call_name(node.value, imports)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _js_anchors(path: str, content: str) -> list[tuple[str, str | None, str]]:
    anchors: list[tuple[str, str | None, str]] = []
    if (
        re.search(r"from\s*['\"]@nestjs/core['\"]", content)
        and re.search(r"\bNestFactory\.create(?:<[^>]+>)?\s*\(", content)
    ):
        anchors.append(("server_startup", None, "NestJS application construction"))
    if (
        re.search(r"(?:from\s*['\"]express['\"]|require\s*\(\s*['\"]express['\"]\s*\))", content)
        and re.search(r"\bexpress\s*\(", content)
        and re.search(r"\b[A-Za-z_$][\w$]*\.listen\s*\(", content)
    ):
        anchors.append(("server_startup", None, "Express application construction and listen call"))
    if re.search(r"\b(?:createServer|http\.createServer|https\.createServer)\s*\(", content) and re.search(r"\.listen\s*\(", content):
        anchors.append(("server_startup", None, "server construction and listen call"))
    if re.search(r"\b(?:new\s+)?(?:ApolloServer|GraphQLSchema|createSchema|makeExecutableSchema)\s*\(", content):
        anchors.append(("graphql_root", None, "GraphQL schema/server construction"))
    if re.search(r"\b(?:new\s+)?(?:Command|Program|Cli|CLI)\s*\(", content) and re.search(r"\.(?:parse|run|execute)\s*\(", content):
        anchors.append(("cli_dispatcher", None, "CLI application construction and dispatch"))
    if re.search(r"\b(?:createApp|createServer)\s*\(", content) and re.search(r"\b(?:export\s+default|\.listen\s*\()", content):
        anchors.append(("framework_application", None, "framework application construction"))
    if (
        re.search(r"import\s*\{[^}]*\bcreateApp\b[^}]*\}\s*from\s*['\"]vue['\"]", content)
        and re.search(r"\bcreateApp\s*\(", content)
        and re.search(r"\b[A-Za-z_$][\w$]*\.mount\s*\(", content)
    ):
        anchors.append(("user_facing_web_runtime", None, "Vue application construction and mount"))
    if (
        re.search(r"(?:from\s*['\"]react-dom/client['\"]|\bReactDOM\b)", content)
        and re.search(r"\b(?:createRoot\s*\([\s\S]{0,300}?\)\s*\.render|ReactDOM\.render)\s*\(", content)
    ):
        anchors.append(("user_facing_web_runtime", None, "React application root render"))
    if re.search(r"from\s*['\"]react-dom/client['\"]", content):
        root_bindings = re.findall(
            r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*createRoot\s*\(",
            content,
        )
        if any(
            re.search(rf"\b{re.escape(binding)}\.render\s*\(", content)
            for binding in root_bindings
        ):
            anchors.append(
                ("user_facing_web_runtime", None, "React application root render")
            )
    route_match = re.search(r"\bexport\s+(?:async\s+)?(?:function|const)\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", content)
    reexport_match = re.search(r"\bexport\s*\{[^}]*\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b[^}]*\}\s*from\s*['\"]", content)
    bound_route_method = next(
        (
            method
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
            if re.search(rf"\bimport\s*\{{[^}}]*\b{method}\b[^}}]*\}}\s*from\s*['\"]", content)
            and re.search(rf"\bexport\s*\{{[^}}]*\b{method}\b[^}}]*\}}\s*;?", content)
        ),
        None,
    )
    if route_match or reexport_match or bound_route_method:
        method = (route_match or reexport_match).group(1) if route_match or reexport_match else bound_route_method
        evidence = "bound imported HTTP route export" if bound_route_method and not (route_match or reexport_match) else "exported HTTP route handler"
        anchors.append(("api_router_root", method, evidence))
    if re.search(r"(?m)^\s*['\"]use server['\"]", content) and re.search(r"\bexport\s+(?:async\s+)?function\b", content):
        anchors.append(("user_facing_web_runtime", None, "exported server action surface"))
    local_entry_match = re.search(
        r"(?:\b(?:async\s+)?function\s+(main|run)\s*\(|"
        r"\b(?:const|let|var)\s+(main|run)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)",
        content,
    )
    if local_entry_match:
        local_entry = next(
            value for value in local_entry_match.groups() if value
        )
        invocation = re.search(
            rf"(?m)^\s*(?:void\s+)?{re.escape(local_entry)}\s*\([^;]*\)"
            rf"\s*(?:\.catch\s*\(|;|$)",
            content,
        )
        if invocation:
            anchors.append(
                (
                    "primary_package_entry",
                    local_entry,
                    "JavaScript module invokes local entry function",
                )
            )
    if re.search(r"(?:^|/)app/(?:page|layout)\.(?:ts|tsx|js|jsx)$", path.lower()) and re.search(
        r"\bexport\s+default\s+(?:async\s+)?(?:function|class|[A-Za-z_$][\w$]*)",
        content,
    ):
        anchors.append(("user_facing_web_runtime", None, "exported application root surface"))
    if re.search(
        r"\bmodule\.exports\b|\bexport\s+(?:default\b|\{|\*|class\b|function\b|const\b)",
        content,
    ):
        basename = os.path.basename(path.lower())
        if basename.startswith("index.") and path.count("/") <= 4:
            anchors.append(("public_library_api", None, "package public exports"))
    return anchors


def _native_anchor(path: str, content: str) -> list[tuple[str, str | None, str]]:
    if path.endswith(".go") and re.search(r"(?m)^\s*package\s+main\s*$", content) and re.search(r"\bfunc\s+main\s*\(", content):
        return [("primary_package_entry", "main", "Go package main with func main")]
    if path.endswith(".rs") and re.search(r"\bfn\s+main\s*\(", content):
        return [("primary_package_entry", "main", "Rust fn main")]
    return []


def _identity_tokens(identity: RepositoryIdentity) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z][a-z0-9_-]{2,}", f"{identity.project_name} {identity.purpose}".lower())
        if token not in _IDENTITY_STOPWORDS
    }


def _anchor_score(
    path: str,
    anchor_type: str,
    runtime: Any | None,
    identity: RepositoryIdentity,
    evidence: Iterable[str],
    import_counts: Counter[str],
) -> tuple[int, bool]:
    score = 50
    primary_runtime = bool(runtime and _runtime_value(runtime, "primary", False))
    if primary_runtime:
        score += 90
    if runtime:
        score += min(35, max(0, int(_runtime_value(runtime, "score", 0)) // 4))
    if anchor_type in {"http_server", "server_startup", "api_router_root", "graphql_root", "cli_dispatcher", "primary_package_entry", "workflow_engine", "worker_runtime", "user_facing_web_runtime"}:
        score += 55
    runtime_type = str(
        _runtime_value(runtime, "runtime_type", _runtime_value(runtime, "type", ""))
        if runtime
        else ""
    ).lower()
    surface_is_public_library = any(
        token in runtime_type
        for token in {"library", "framework", "sdk", "package"}
    )
    if anchor_type in {"public_library_api", "framework_application"} and (
        identity.project_kind in {"framework", "library", "library/package"}
        or surface_is_public_library
    ):
        score += 65
    evidence_text = " ".join(evidence)
    if "package.json:" in evidence_text or "pyproject.toml:" in evidence_text or "cargo.toml:" in evidence_text:
        score += 70
    # A verified application root describes the product runtime more reliably
    # than an arbitrary nested route or server action.  These are structural
    # signals from the file itself; documentation still cannot create an
    # anchor or a relationship.
    if any(
        signal in evidence_text
        for signal in ("exported application root surface", "React application root render")
    ):
        score += 90
    if "exported server action surface" in evidence_text:
        score -= 35 + min(60, path.count("/") * 6)
    if "exported HTTP route handler" in evidence_text or "bound imported HTTP route export" in evidence_text:
        score -= min(45, max(0, path.count("/") - 3) * 6)
    # A route that statically binds and re-exports an internal handler is a
    # stronger architecture anchor than a self-contained leaf endpoint: it can
    # seed the bounded evidence-continuity/closure path without inventing what
    # the target does.
    if "bound imported HTTP route export" in evidence_text:
        score += 80
    if (
        anchor_type == "api_router_root"
        and "Django URL pattern registration root" in evidence_text
        and os.path.basename(path.lower())
        not in {"urls.py", "router.py", "routers.py", "routes.py", "routing.py"}
    ):
        score -= 55
    if (
        anchor_type == "public_library_api"
        and identity.project_kind
        not in {"framework", "library", "library/package", "CLI"}
        and not surface_is_public_library
        and "manifest binding:" not in evidence_text
    ):
        score -= 130
    if (
        "Django URL pattern registration root" in evidence_text
        and identity.project_kind in {"framework", "library", "library/package"}
    ):
        score -= 140
    if "recognized framework public view abstraction" in evidence_text:
        if identity.project_kind in {"framework", "library", "library/package"}:
            score += 85
            score -= min(75, max(0, path.count("/") - 1) * 25)
        else:
            score -= 200
    score += min(40, import_counts[path] * 8)
    path_tokens = set(re.findall(r"[a-z][a-z0-9_-]+", path.lower()))
    score += min(30, len(path_tokens.intersection(_identity_tokens(identity))) * 10)
    auxiliary = _path_is_auxiliary(path)
    if auxiliary:
        score -= 180
    if any(token in path_tokens for token in {"adapter", "compat", "loader", "analytics", "bootstrap"}):
        score -= 35
    # Framework middleware remains a useful component, but it is not normally
    # the repository's public framework anchor when a root application/routing
    # surface exists.  A repository whose identity is itself middleware is not
    # penalized by this generic rule.
    if (
        anchor_type == "framework_application"
        and "middleware" in path_tokens
        and "middleware" not in _identity_tokens(identity)
    ):
        score -= 130
    return score, auxiliary


def build_repository_anchor_model(
    identity: RepositoryIdentity,
    items: Iterable[dict],
    known_paths: Iterable[str],
    runtimes: Iterable[Any],
    import_relationships: Iterable[dict] = (),
) -> RepositoryAnchorModel:
    known = {normalize_repo_path(path) for path in known_paths if normalize_repo_path(path)}
    items = list(items)
    content_by_path = _content_map(items)
    package_model = build_python_package_model(known, items)
    language_counts: Counter[str] = Counter()
    for path in known:
        suffix = os.path.splitext(path)[1].lower()
        family = (
            "python" if suffix == ".py"
            else "javascript" if suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts"}
            else "go" if suffix == ".go"
            else "rust" if suffix == ".rs"
            else ""
        )
        if family and not _path_is_auxiliary(path):
            language_counts[family] += 1
    unsupported_primary_language = ""
    supported_max = max(language_counts["python"], language_counts["javascript"], 1)
    for language in ("go", "rust"):
        if language_counts[language] >= 5 and language_counts[language] >= supported_max * 1.5:
            if not unsupported_primary_language or language_counts[language] > language_counts[unsupported_primary_language]:
                unsupported_primary_language = language
    binding_by_path: dict[str, list[dict[str, str]]] = {}
    for records in manifest_anchor_bindings(items, known).values():
        for record in records:
            binding_by_path.setdefault(record["path"], []).append(record)
    incoming_imports: Counter[str] = Counter()
    outgoing_targets: dict[str, set[str]] = {}
    for relationship in import_relationships:
        if relationship.get("type") != "internal_import":
            continue
        source = normalize_repo_path(relationship.get("source"))
        target = normalize_repo_path(relationship.get("target"))
        if source and target:
            incoming_imports[target] += 1
            outgoing_targets.setdefault(source, set()).add(target)

    anchors: list[RepositoryAnchor] = []
    seen: set[tuple[str, str, str | None]] = set()
    for path, content in content_by_path.items():
        syntax_records: list[tuple[str, str | None, str]] = []
        suffix = os.path.splitext(path)[1].lower()
        if suffix == ".py":
            syntax_records.extend(_python_anchors(path, content, package_model))
        elif suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts"}:
            syntax_records.extend(_js_anchors(path, content))
        elif suffix in {".go", ".rs"}:
            syntax_records.extend(_native_anchor(path, content))
        for binding in binding_by_path.get(path, []):
            syntax_records.append((binding["anchor_type"], binding.get("symbol"), f"manifest binding:{binding['evidence']}"))
        runtime = _runtime_for_path(path, runtimes)
        for anchor_type, symbol, evidence in syntax_records:
            key = (path, anchor_type, symbol)
            if key in seen:
                continue
            seen.add(key)
            score, auxiliary = _anchor_score(path, anchor_type, runtime, identity, (evidence,), incoming_imports)
            suffix = os.path.splitext(path)[1].lower()
            if unsupported_primary_language and suffix not in ({".go"} if unsupported_primary_language == "go" else {".rs"}):
                auxiliary = True
                score -= 240
            anchors.append(
                RepositoryAnchor(
                    anchor_id=_stable_anchor_id(path, anchor_type, symbol),
                    path=path,
                    anchor_type=anchor_type,
                    runtime_id=(str(_runtime_value(runtime, "runtime_id")) if runtime else None),
                    symbol=symbol,
                    score=score,
                    primary=False,
                    public=anchor_type not in {"worker_runtime", "event_runtime"},
                    evidence=(evidence,),
                    implementation_targets=tuple(sorted(outgoing_targets.get(path, set()))[:6]),
                    confidence="high",
                    auxiliary=auxiliary,
                )
            )

    anchors.sort(key=lambda item: (-item.score, item.path, item.anchor_type, item.symbol or ""))
    chosen_ids: set[str] = set()
    primary_runtime_ids = {
        str(_runtime_value(runtime, "runtime_id"))
        for runtime in runtimes
        if _runtime_value(runtime, "primary", False)
    }
    for runtime_id in sorted(primary_runtime_ids):
        candidates = [item for item in anchors if item.runtime_id == runtime_id and not item.auxiliary]
        if not candidates:
            continue
        minimum_score = max(120, candidates[0].score - 100)
        chosen_paths: set[str] = set()
        runtime_anchor_limit = 1 if unsupported_primary_language else MAX_PRIMARY_ANCHORS_PER_RUNTIME
        for item in candidates:
            if len(chosen_paths) >= runtime_anchor_limit:
                break
            if item.score < minimum_score or item.path in chosen_paths:
                continue
            chosen_ids.add(item.anchor_id)
            chosen_paths.add(item.path)
    if not chosen_ids:
        chosen_ids.update(
            item.anchor_id
            for item in anchors[:2]
            if not item.auxiliary
            and item.runtime_id in primary_runtime_ids
            and (
                item.score >= 140
                or (
                    item.anchor_type == "primary_package_entry"
                    and item.score >= 100
                    and any("manifest binding:" in evidence for evidence in item.evidence)
                )
            )
        )
    marked = tuple(replace(item, primary=item.anchor_id in chosen_ids) for item in anchors)
    primary = tuple(item for item in marked if item.primary)
    reachable = sorted({target for item in primary for target in item.implementation_targets if target in known})
    diagnostics: list[str] = []
    for runtime_id in sorted(primary_runtime_ids):
        if not any(item.runtime_id == runtime_id for item in primary):
            diagnostics.append(f"No structurally verified primary anchor was found for runtime {runtime_id}.")
    return RepositoryAnchorModel(
        identity=identity,
        anchors=marked,
        primary_anchor_ids=tuple(item.anchor_id for item in primary),
        primary_anchor_paths=tuple(dict.fromkeys(item.path for item in primary)),
        anchor_reachable_paths=tuple(reachable),
        diagnostics=tuple(diagnostics),
    )


def anchor_metadata_for_path(model: RepositoryAnchorModel, path: str) -> dict[str, Any]:
    normalized = normalize_repo_path(path)
    anchor = model.anchor_for_path(normalized)
    if anchor:
        return {
            "anchor_id": anchor.anchor_id,
            "anchor_type": anchor.anchor_type,
            "primary_anchor": anchor.primary,
            "anchor_score": anchor.score,
            "anchor_distance": 0,
            "anchor_source_path": anchor.path,
            "anchor_symbol": anchor.symbol,
            "anchor_evidence": anchor.evidence,
        }
    sources = [item for item in model.anchors if item.primary and normalized in item.implementation_targets]
    if sources:
        source = sorted(sources, key=lambda item: (-item.score, item.path))[0]
        return {
            "anchor_id": source.anchor_id,
            "anchor_type": source.anchor_type,
            "primary_anchor": False,
            "anchor_score": source.score,
            "anchor_distance": 1,
            "anchor_source_path": source.path,
            "anchor_symbol": source.symbol,
            "anchor_evidence": source.evidence,
        }
    return {
        "anchor_id": None,
        "anchor_type": None,
        "primary_anchor": False,
        "anchor_score": 0,
        "anchor_distance": None,
        "anchor_source_path": None,
        "anchor_symbol": None,
        "anchor_evidence": (),
    }


def build_runtime_anchor_coverage(
    model: RepositoryAnchorModel,
    runtimes: Iterable[Any],
    selection_details: Iterable[dict],
    *,
    semantic_components: Iterable[Any] = (),
    principal_flows: Iterable[Any] = (),
    boundary_paths: Iterable[str] = (),
) -> tuple[RuntimeAnchorCoverage, ...]:
    details = list(selection_details)
    components = list(semantic_components)
    flows = list(principal_flows)
    boundary_set = {normalize_repo_path(path) for path in boundary_paths if normalize_repo_path(path)}
    results: list[RuntimeAnchorCoverage] = []
    total = max(1, len(details))
    for runtime in runtimes:
        if not _runtime_value(runtime, "primary", False):
            continue
        runtime_id = str(_runtime_value(runtime, "runtime_id"))
        runtime_details = [item for item in details if str(item.get("runtime_id")) == runtime_id]
        anchors = [item for item in model.anchors if item.primary and item.runtime_id == runtime_id]
        anchor_paths = {item.path for item in anchors}
        implementation_paths = {target for item in anchors for target in item.implementation_targets}
        selected_anchor_reachable = {
            normalize_repo_path(item.get("path"))
            for item in runtime_details
            if normalize_repo_path(item.get("anchor_source_path")) in anchor_paths
            and normalize_repo_path(item.get("path"))
        }
        reachable_paths = anchor_paths | implementation_paths | selected_anchor_reachable
        selected_read = {item.get("path") for item in runtime_details if item.get("was_read", True)}
        component_files = {
            path
            for component in components
            for path in getattr(component, "files", ())
            if path
        }
        flow_files = {
            step.file
            for flow in flows
            for step in getattr(flow, "steps", ())
            if getattr(step, "file", None)
        }
        results.append(
            RuntimeAnchorCoverage(
                runtime_id=runtime_id,
                identity_known=model.identity.confidence != "low",
                primary_manifest_known=any(
                    item.get("detected_role") in {"manifest", "workspace"}
                    and (
                        str(item.get("runtime_id")) == runtime_id
                        or item.get("runtime_priority") == "repository"
                        or "/" not in str(item.get("path") or "")
                    )
                    for item in details
                ),
                primary_anchor_known=bool(anchors),
                anchor_implementation_read=bool(reachable_paths.intersection(selected_read)),
                downstream_component_reached=bool((reachable_paths - anchor_paths).intersection(component_files)),
                meaningful_boundary_reached=bool(reachable_paths.intersection(boundary_set)),
                principal_flow_obtained=bool(reachable_paths.intersection(flow_files)),
                selected_files=len(runtime_details),
                selected_budget_percentage=round(len(runtime_details) * 100 / total, 1),
            )
        )
    return tuple(results)
