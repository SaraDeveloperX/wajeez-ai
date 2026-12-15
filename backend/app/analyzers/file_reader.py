"""Select and read the most important files from a repository."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import json
import math
import os
import re

from app.analyzers.python_packages import PythonPackageModel, build_python_package_model
from app.analyzers.python_acquisition import MAX_STRUCTURAL_SOURCE_BYTES, python_evidence_frontier, structural_python_source
from app.analyzers.file_filter import _importance_score
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.repository_anchors import (
    MAX_README_INDIRECTION_DEPTH,
    RepositoryAnchorModel,
    anchor_metadata_for_path,
    anchor_probe_paths,
    build_repository_anchor_model,
    build_repository_identity,
    discover_readme_indirection,
    manifest_anchor_bindings,
)
from app.analyzers.repository_map import (
    build_repository_map,
    primary_runtime_records,
)
from app.analyzers.repository_map_models import RepositoryMap
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.surface_selection import (
    derive_surface_selection,
    scope_repository_map,
)
from app.services.github_service import (
    MAX_FILE_SIZE_BYTES,
    fetch_file_content,
    fetch_code_index_source_content,
    shared_file_content_client,
)

LEGACY_MAX_FILES_TO_READ = 30
MAX_ORIENTATION_FILES = 36
MAX_ORIENTATION_BYTES = 384 * 1024
INITIAL_DEEP_FILES = 24
MAX_ANCHOR_COMPLETION_BATCHES = 2
MAX_ANCHOR_COMPLETION_FILES_PER_SURFACE = 4
ANCHOR_COMPLETION_BATCH_FILES_PER_SURFACE = 2
ADAPTIVE_EXPANSION_BATCH_FILES = 8
MAX_ADAPTIVE_EXPANSION_BATCHES = 3
MAX_DEEP_FILES = 48
MAX_DEEP_SOURCE_BYTES = 2 * 1024 * 1024
# Compatibility name used by older safety checks.  Phase 8A replaces the
# historical global 30-file cap with separate bounded orientation and deep-code
# budgets; this is now the absolute combined file ceiling.
MAX_FILES_TO_READ = MAX_ORIENTATION_FILES + MAX_DEEP_FILES
MAX_CONCURRENT_FILE_DOWNLOADS = 5
MAX_FILE_READING_STAGE_SECONDS = 45.0
CONTENT_PREVIEW_LENGTH = 1000

PRIMARY_RUNTIME_SHARE = 0.65
MAX_AUXILIARY_ARCHITECTURE_FILES = 2

AUXILIARY_RUNTIME_TOKENS: set[str] = {
    "acceptance",
    "bench",
    "benches",
    "benchmark",
    "benchmarks",
    "build",
    "ci",
    "devcontainer",
    "dev",
    "demo",
    "docs",
    "documentation",
    "doclint",
    "example",
    "examples",
    "generated",
    "help",
    "idea",
    "playground",
    "playwright",
    "release",
    "samples",
    "scaffolding",
    "storybook",
    "script",
    "scripts",
    "test",
    "tests",
    "vendor",
    "vendored",
    "vscode",
    "website",
    "worktree",
    "www",
}

PRIMARY_RUNTIME_TOKENS: set[str] = {
    "api",
    "app",
    "backend",
    "cli",
    "core",
    "engine",
    "frontend",
    "main",
    "parser",
    "runtime",
    "scheduler",
    "server",
    "web",
    "worker",
}

RUNTIME_BOUNDARY_PREFIXES: set[str] = {
    "apps",
    "cmd",
    "crates",
    "packages",
    "services",
}

IDENTITY_STOPWORDS: set[str] = {
    "about",
    "application",
    "build",
    "built",
    "code",
    "development",
    "framework",
    "github",
    "open",
    "package",
    "platform",
    "project",
    "repository",
    "source",
    "system",
    "tools",
    "using",
}


@dataclass(frozen=True)
class RuntimeCandidate:
    """Deterministic repository-level runtime or package boundary."""

    runtime_id: str
    root: str
    runtime_type: str
    score: int
    reasons: tuple[str, ...]
    auxiliary: bool
    primary: bool
    connected: bool
    entry_points: tuple[str, ...]
    manifests: tuple[str, ...]
    source_files: int
    surface_class: str = "secondary_supporting"

ARCHITECTURE_BUCKET_ORDER: tuple[str, ...] = (
    "routes",
    "services",
    "authentication",
    "data",
    "configuration",
    "external_integration",
    "core_runtime",
    "ui",
    "other",
)

ARCHITECTURE_BUCKET_LIMITS: dict[str, int] = {
    "routes": 5,
    "services": 4,
    "authentication": 3,
    "data": 4,
    "configuration": 2,
    "external_integration": 2,
    "core_runtime": 12,
    "ui": 0,
    "other": 0,
}

PRIMARY_MANIFESTS: set[str] = {
    "build.gradle",
    "cargo.toml",
    "composer.json",
    "go.mod",
    "package.json",
    "pipfile",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
}

WORKSPACE_MANIFESTS: set[str] = {
    "lerna.json",
    "nx.json",
    "pnpm-workspace.yaml",
    "turbo.json",
}

RUNTIME_CONFIG_BASENAMES: set[str] = {
    ".env",
    ".env.example",
    "alembic.ini",
    "angular.json",
    "dockerfile",
    "docker-compose.yaml",
    "docker-compose.yml",
    "drizzle.config.js",
    "drizzle.config.ts",
    "nest-cli.json",
}

LOW_VALUE_PATH_PARTS: set[str] = {
    ".agents",
    ".claude",
    ".devcontainer",
    ".github",
    "__fixtures__",
    "__snapshots__",
    "__tests__",
    "assets",
    "benchmark",
    "benchmarks",
    "coverage",
    "demo",
    "demos",
    "dist",
    "docs",
    "example",
    "examples",
    "fixtures",
    "generated",
    "images",
    "node_modules",
    "playground",
    "playwright",
    "public",
    "samples",
    "scripts",
    "snapshots",
    "static",
    "target",
    "templates",
    "test",
    "tests",
    "vendor",
}

SOURCE_EXTENSIONS: set[str] = {
    ".c",
    ".cjs",
    ".cpp",
    ".cs",
    ".go",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".mjs",
    ".mts",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".ts",
    ".tsx",
}

TEXT_EXTENSIONS: set[str] = {
    ".c",
    ".cjs",
    ".conf",
    ".cpp",
    ".cs",
    ".css",
    ".env",
    ".go",
    ".gradle",
    ".h",
    ".html",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".md",
    ".mdx",
    ".mjs",
    ".mts",
    ".php",
    ".properties",
    ".py",
    ".rb",
    ".rs",
    ".scss",
    ".sh",
    ".sql",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}

TEXT_BASENAMES: set[str] = {
    ".dockerignore",
    ".env.example",
    ".eslintrc",
    ".prettierrc",
    "cargo.lock",
    "dockerfile",
    "go.mod",
    "go.sum",
    "makefile",
    "pipfile",
    "pnpm-lock.yaml",
    "poetry.lock",
    "yarn.lock",
}

EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".cjs": "javascript",
    ".css": "css",
    ".go": "go",
    ".gradle": "gradle",
    ".html": "html",
    ".java": "java",
    ".js": "javascript",
    ".json": "json",
    ".jsx": "jsx",
    ".md": "markdown",
    ".mdx": "markdown",
    ".mjs": "javascript",
    ".mts": "typescript",
    ".py": "python",
    ".rs": "rust",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
}


def guess_language(path: str) -> str:
    """Return a simple language hint based on the file extension."""
    _, ext = os.path.splitext(path)
    basename = os.path.basename(path).lower()
    if basename == "dockerfile":
        return "dockerfile"
    return EXTENSION_LANGUAGE_MAP.get(ext.lower(), "text")


def _is_supported_text_path(path: str) -> bool:
    basename = os.path.basename(path).lower()
    _, ext = os.path.splitext(path)
    if basename.startswith("readme"):
        return True
    return basename in TEXT_BASENAMES or ext.lower() in TEXT_EXTENSIONS


def _normalise_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/")


def _path_parts(path: str) -> list[str]:
    return [part.lower() for part in _normalise_path(path).split("/") if part]


def _basename(path: str) -> str:
    parts = _path_parts(path)
    return parts[-1] if parts else ""


def _extension(path: str) -> str:
    return os.path.splitext(_basename(path))[1]


def _is_primary_documentation(path: str) -> bool:
    parts = _path_parts(path)
    basename = _basename(path)
    if len(parts) == 1 and basename.startswith("readme"):
        return True
    return len(parts) <= 2 and basename in {
        "architecture.md",
        "architecture.mdx",
        "overview.md",
        "overview.mdx",
    }


def _is_manifest(path: str) -> bool:
    parts = _path_parts(path)
    basename = _basename(path)
    return basename in PRIMARY_MANIFESTS or (
        "requirements" in parts
        and basename in {"base.txt", "common.txt", "prod.txt", "production.txt"}
    )


def _is_workspace_manifest(path: str) -> bool:
    return _basename(path) in WORKSPACE_MANIFESTS


def _is_runtime_config(path: str) -> bool:
    basename = _basename(path)
    return (
        basename in RUNTIME_CONFIG_BASENAMES
        or basename.startswith(
            (
                "docker-compose.",
                "next.config.",
                "vite.config.",
                "webpack.config.",
            )
        )
    )


def _is_low_value_path(path: str) -> bool:
    parts = _path_parts(path)
    basename = _basename(path)
    if _is_primary_documentation(path):
        return False
    if any(
        part in LOW_VALUE_PATH_PARTS
        or part.startswith(("__test", "example-", "fixture-", "template-", "test-", "test_"))
        for part in parts
    ):
        return True
    return (
        basename.endswith((".map", ".min.css", ".min.js", ".snap"))
        or ".spec." in basename
        or ".test." in basename
        or ".stories." in basename
        or ".e2e." in basename
        or basename.startswith("playwright.")
        or basename.startswith("test_")
        or basename.endswith("_test.py")
        or basename.endswith((".d.ts", ".gen.ts", ".generated.ts"))
        or basename in {
            ".editorconfig",
            ".pre-commit-config.yaml",
            ".pre-commit-config.yml",
            "cargo.lock",
            "go.sum",
            "package-lock.json",
            "pnpm-lock.yaml",
            "poetry.lock",
            "testing.py",
            "yarn.lock",
        }
    )


def _candidate_universe(
    important_files: list[str],
    candidate_files: list[str] | set[str] | tuple[str, ...] | dict[str, int] | None,
) -> list[str]:
    ranked = [_normalise_path(path) for path in important_files]
    raw_available = (
        candidate_files.keys()
        if isinstance(candidate_files, dict)
        else (candidate_files or important_files)
    )
    available = [_normalise_path(path) for path in raw_available]
    candidate_sizes = (
        {
            _normalise_path(path): int(size or 0)
            for path, size in candidate_files.items()
        }
        if isinstance(candidate_files, dict)
        else {}
    )
    important_rank = {path: index for index, path in enumerate(ranked) if path}
    paths = {
        path
        for path in available + ranked
        if path
        and _is_supported_text_path(path)
        and not _is_low_value_path(path)
        and (
            not candidate_sizes.get(path)
            or candidate_sizes[path] <= MAX_FILE_SIZE_BYTES
        )
    }
    return sorted(
        paths,
        key=lambda path: (
            important_rank.get(path, len(important_rank) + 1),
            -_importance_score(path),
            path.count("/"),
            path.lower(),
        ),
    )


def _entry_candidate_rank(path: str) -> tuple[int, int, str] | None:
    normalized = _normalise_path(path)
    lowered = normalized.lower()
    parts = _path_parts(normalized)
    basename = _basename(normalized)
    if _is_low_value_path(normalized):
        return None
    if lowered in {
        "app/layout.jsx",
        "app/layout.tsx",
        "app/page.jsx",
        "app/page.tsx",
        "manage.py",
    }:
        return (0, len(parts), lowered)
    if lowered.endswith(
        ("/app/layout.jsx", "/app/layout.tsx", "/app/page.jsx", "/app/page.tsx")
    ):
        return (0, len(parts), lowered)
    if basename in {"__main__.py", "app.py", "asgi.py", "wsgi.py"}:
        return (1, len(parts), lowered)
    if basename in {"cli.js", "cli.py", "cli.ts"} and (
        len(parts) <= 3
        or any(part in {"bin", "cli", "cmd"} or part.endswith("-cli") for part in parts[:-1])
    ):
        return (1, len(parts), lowered)
    if basename in {"server.js", "server.py", "server.ts"} and (
        len(parts) <= 3 or (len(parts) >= 2 and parts[-2] in {"app", "src"})
    ):
        return (1, len(parts), lowered)
    if basename in {
        "main.go",
        "main.js",
        "main.jsx",
        "main.py",
        "main.rs",
        "main.ts",
        "main.tsx",
    } and (
        len(parts) == 1
        or (len(parts) >= 2 and parts[-2] in {"app", "bin", "cli", "cmd", "src"})
    ):
        return (1, len(parts), lowered)
    if basename in {"index.js", "index.py", "index.ts", "index.tsx"} and (
        len(parts) >= 3 and parts[-2] == "src"
    ):
        return (2, len(parts), lowered)
    if lowered.endswith(("/src/node/cli.ts", "/src/node/index.ts", "/src/bin/main.rs")):
        return (2, len(parts), lowered)
    if basename in {"__init__.py", "api.py", "client.py", "core.py", "sessions.py"} and (
        parts[:1] == ["src"] and len(parts) == 3
    ):
        public_order = {
            "__init__.py": 0,
            "api.py": 1,
            "client.py": 2,
            "sessions.py": 3,
            "core.py": 4,
        }
        return (3 + public_order[basename], len(parts), lowered)
    if basename in {"layout.jsx", "layout.tsx", "page.jsx", "page.tsx"} and parts[:1] == ["app"]:
        return (10, len(parts), lowered)
    return None


def _runtime_roots(entry_points: list[str]) -> set[str]:
    roots: set[str] = set()
    for path in entry_points:
        parts = _normalise_path(path).split("/")
        if len(parts) >= 3 and parts[0] == "packages":
            roots.add("/".join(parts[:2]))
        elif len(parts) >= 3 and parts[0] == "src":
            roots.add("/".join(parts[:2]))
        elif len(parts) >= 2 and parts[0] in {"backend", "frontend", "client", "server", "web"}:
            roots.add(parts[0])
        elif parts:
            roots.add(parts[0])
    return roots


def _canonical_identity_token(value: str) -> str:
    token = re.sub(r"[^a-z0-9]+", "", value.lower())
    if token.endswith("s") and len(token) > 5:
        token = token[:-1]
    return token


def _identity_tokens(value: str) -> set[str]:
    return {
        canonical
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9]{2,}", value.lower())
        if (canonical := _canonical_identity_token(token))
        and len(canonical) >= 3
        and canonical not in IDENTITY_STOPWORDS
    }


def _raw_name_tokens(value: str) -> set[str]:
    return {
        token.lower()
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9]*", value)
        if len(token) >= 2
    }


def _repository_identity_weights(repository: str, items: list[dict]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for token in _identity_tokens(repository.split("/")[-1]):
        counts[token] += 8
    for item in items:
        path = _normalise_path(item.get("path"))
        if not _is_primary_documentation(path):
            continue
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{3,}", str(item.get("content") or "")[:12_000]):
            canonical = _canonical_identity_token(token)
            if canonical and canonical not in IDENTITY_STOPWORDS and len(canonical) >= 4:
                counts[canonical] += 1
    return {
        token: min(12, 2 + int(math.log2(count + 1)) * 3)
        for token, count in counts.items()
    }


def _path_identity_bonus(path: str, weights: dict[str, int]) -> int:
    path_tokens = _raw_name_tokens(_normalise_path(path))
    canonical = {_canonical_identity_token(token) for token in path_tokens}
    return min(28, sum(weights.get(token, 0) for token in canonical))


def _runtime_root_contains(root: str, path: str) -> bool:
    return root == "." or path == root or path.startswith(f"{root}/")


def _runtime_root_for_path(path: str, roots: set[str]) -> str | None:
    normalized = _normalise_path(path)
    parts = normalized.split("/")
    for depth in range(len(parts) - 1, 0, -1):
        root = "/".join(parts[:depth])
        if root in roots:
            return root
    return "." if "." in roots else None


def _runtime_root_for_entry(
    path: str,
    manifest_roots: set[str],
    repository_tokens: set[str],
) -> str:
    containing = _runtime_root_for_path(path, manifest_roots)
    if containing:
        return containing
    parts = _normalise_path(path).split("/")
    if len(parts) >= 3 and parts[0].lower() == "src":
        return "/".join(parts[:2])
    if len(parts) >= 3 and parts[0].lower() in RUNTIME_BOUNDARY_PREFIXES:
        return "/".join(parts[:2])
    if len(parts) >= 2:
        first = _canonical_identity_token(parts[0])
        if first in repository_tokens or parts[0].lower() in {
            "api",
            "backend",
            "client",
            "frontend",
            "server",
            "web",
        }:
            return parts[0]
    return "."


def _orientation_content(items: list[dict]) -> dict[str, str]:
    return {
        _normalise_path(item.get("path")): str(item.get("content") or "")
        for item in items
        if _normalise_path(item.get("path"))
    }


def _package_name_from_content(path: str, content: str) -> str:
    if not content:
        return ""
    if _basename(path) == "package.json":
        try:
            value = json.loads(content)
        except (TypeError, ValueError):
            return ""
        return str(value.get("name") or "") if isinstance(value, dict) else ""
    match = re.search(r"(?m)^\s*name\s*=\s*[\"']([^\"']+)[\"']", content)
    return match.group(1) if match else ""


def _runtime_type(root: str, entry_points: list[str], source_paths: list[str]) -> str:
    tokens = _identity_tokens(root)
    if tokens.intersection({"docs", "documentation", "storybook", "website", "www"}):
        return "documentation"
    if tokens.intersection({"cli", "cmd", "command"}) or any(
        _basename(path).startswith(("cli.", "main.")) for path in entry_points
    ):
        return "cli"
    if tokens.intersection({"worker", "job", "queue"}):
        return "worker"
    if tokens.intersection({"server", "backend", "api"}):
        return "backend"
    if tokens.intersection({"web", "frontend", "client", "dashboard", "admin"}) or any(
        path.endswith((".tsx", ".jsx")) for path in source_paths[:20]
    ):
        return "frontend"
    if tokens.intersection({"database", "data", "model", "schema"}):
        return "data"
    if tokens.intersection({"auth", "authentication", "identity"}):
        return "authentication"
    if tokens.intersection({"runtime", "core", "engine", "main", "parser", "scheduler", "compiler"}):
        return "core_runtime"
    return "package"


def _runtime_candidate_records(candidates: list[RuntimeCandidate]) -> list[dict]:
    return [
        {
            "runtime_id": item.runtime_id,
            "root": item.root,
            "type": item.runtime_type,
            "score": item.score,
            "reasons": list(item.reasons),
            "auxiliary": item.auxiliary,
            "primary": item.primary,
            "connected": item.connected,
            "entry_points": list(item.entry_points),
            "manifests": list(item.manifests),
            "source_files": item.source_files,
            "surface_class": item.surface_class,
        }
        for item in candidates
    ]


def _runtime_candidates_from_repository_map(
    repository_map: RepositoryMap,
) -> list[RuntimeCandidate]:
    """Adapt product-surface ranking to the existing selector contract."""
    return [
        RuntimeCandidate(
            runtime_id=str(record["runtime_id"]),
            root=str(record["root"]),
            runtime_type=str(record["runtime_type"]),
            score=int(record["score"]),
            reasons=tuple(str(value) for value in record["reasons"]),
            auxiliary=bool(record["auxiliary"]),
            primary=bool(record["primary"]),
            connected=bool(record["connected_to_primary"]),
            entry_points=tuple(str(value) for value in record["entry_points"]),
            manifests=tuple(str(value) for value in record["manifest_paths"]),
            source_files=next(
                (
                    node.source_file_count
                    for node in repository_map.packages
                    if f"runtime:{node.root}" == record["runtime_id"]
                ),
                0,
            ),
            surface_class=str(record.get("surface_class") or "secondary_supporting"),
        )
        for record in primary_runtime_records(repository_map)
    ]


def _reconcile_runtime_candidates_with_anchors(
    candidates: list[RuntimeCandidate],
    anchor_model: RepositoryAnchorModel,
) -> list[RuntimeCandidate]:
    """Let a verified product-facing anchor correct an uncovered runtime rank.

    This is deliberately conservative: a current primary runtime with any
    structurally verified anchor is preserved. Reconciliation occurs only when
    all current primaries are anchorless and another runtime owns a strong
    public/runtime anchor.
    """
    primary_ids = {item.runtime_id for item in candidates if item.primary}
    anchored_primary_ids = {
        item.runtime_id
        for item in anchor_model.anchors
        if item.runtime_id in primary_ids and not item.auxiliary
    }
    if anchored_primary_ids:
        return candidates
    product_anchor_types = {
        "api_router_root",
        "cli_dispatcher",
        "framework_application",
        "graphql_root",
        "http_server",
        "primary_package_entry",
        "public_library_api",
        "server_startup",
        "user_facing_web_runtime",
        "worker_runtime",
        "workflow_engine",
    }
    runtime_anchor_scores: dict[str, int] = {}
    for anchor in anchor_model.anchors:
        if (
            anchor.runtime_id
            and not anchor.auxiliary
            and anchor.anchor_type in product_anchor_types
            and anchor.score >= 100
        ):
            runtime_anchor_scores[anchor.runtime_id] = max(
                runtime_anchor_scores.get(anchor.runtime_id, 0),
                anchor.score,
            )
    if not runtime_anchor_scores:
        return candidates
    best_score = max(runtime_anchor_scores.values())
    promoted_ids = {
        runtime_id
        for runtime_id, score in runtime_anchor_scores.items()
        if score >= best_score - 12
    }
    output: list[RuntimeCandidate] = []
    for runtime in candidates:
        promoted = runtime.runtime_id in promoted_ids
        if promoted:
            output.append(
                replace(
                    runtime,
                    primary=True,
                    connected=False,
                    score=runtime.score + 45,
                    reasons=tuple(
                        dict.fromkeys(
                            (*runtime.reasons, "promoted by a structurally verified product-facing anchor")
                        )
                    ),
                )
            )
        elif runtime.primary:
            output.append(
                replace(
                    runtime,
                    primary=False,
                    connected=True,
                    reasons=tuple(
                        dict.fromkeys(
                            (*runtime.reasons, "rebalanced after primary runtime lacked a verified public/runtime anchor")
                        )
                    ),
                )
            )
        else:
            output.append(runtime)
    return sorted(output, key=lambda item: (-item.score, item.root))


def detect_runtime_candidates(
    repository: str,
    candidates: list[str],
    important_files: list[str],
    verified_entry_points: list[str],
    orientation_items: list[dict] | None = None,
) -> list[RuntimeCandidate]:
    """Detect and rank runtime/package candidates without asserting architecture."""
    normalized_repo = repository.split("/")[-1].lower()
    repository_tokens = _identity_tokens(normalized_repo)
    normalized_candidates = [_normalise_path(path) for path in candidates]
    content_by_path = _orientation_content(orientation_items or [])
    manifest_paths = [path for path in normalized_candidates if _is_manifest(path)]
    manifest_roots = {
        path.rsplit("/", 1)[0]
        for path in manifest_paths
        if "/" in path
    }
    entries = list(
        dict.fromkeys(
            _normalise_path(path)
            for path in verified_entry_points
            if _normalise_path(path) in normalized_candidates
        )
    )
    if not entries:
        ranked_entries: list[tuple[tuple[int, int, str], str]] = []
        for path in normalized_candidates:
            rank = _entry_candidate_rank(path)
            if rank is not None:
                ranked_entries.append((rank, path))
        entries = [
            path
            for _, path in sorted(ranked_entries, key=lambda item: item[0])
        ]

    roots = set(manifest_roots)
    roots.update(
        _runtime_root_for_entry(path, manifest_roots, repository_tokens)
        for path in entries
    )
    top_source_counts: dict[str, int] = {}
    for path in normalized_candidates:
        if _extension(path) not in SOURCE_EXTENSIONS:
            continue
        parts = path.split("/")
        if parts:
            top_source_counts[parts[0]] = top_source_counts.get(parts[0], 0) + 1
    for top, count in top_source_counts.items():
        canonical = _canonical_identity_token(top)
        if count >= 2 and canonical in repository_tokens:
            roots.add(top)
    if not roots:
        roots.add(".")

    paths_by_root: dict[str, list[str]] = {root: [] for root in roots}
    manifests_by_root: dict[str, list[str]] = {root: [] for root in roots}
    entries_by_root: dict[str, list[str]] = {root: [] for root in roots}
    for path in normalized_candidates:
        owner = _runtime_root_for_path(path, roots)
        if owner and _extension(path) in SOURCE_EXTENSIONS:
            paths_by_root[owner].append(path)
    for path in manifest_paths:
        owner = _runtime_root_for_path(path, roots)
        if owner:
            manifests_by_root[owner].append(path)
    for path in entries:
        owner = _runtime_root_for_path(path, roots)
        if owner:
            entries_by_root[owner].append(path)

    root_docs = "\n".join(
        content
        for path, content in content_by_path.items()
        if _is_primary_documentation(path)
    )[:20_000]
    root_manifests = "\n".join(
        content
        for path, content in content_by_path.items()
        if path.count("/") == 0 and (_is_manifest(path) or _is_workspace_manifest(path))
    )[:80_000]
    identity_tokens = repository_tokens | _identity_tokens(root_docs[:8_000])
    important_rank = {
        _normalise_path(path): index
        for index, path in enumerate(important_files)
        if _normalise_path(path)
    }

    provisional: list[dict] = []
    for root in sorted(roots):
        source_paths = paths_by_root[root]
        runtime_entries = sorted(entries_by_root[root])
        runtime_manifests = sorted(manifests_by_root[root])
        root_tokens = _identity_tokens(root)
        leaf_tokens = _identity_tokens(root.split("/")[-1])
        raw_root_tokens = _raw_name_tokens(root)
        raw_leaf_tokens = _raw_name_tokens(root.split("/")[-1])
        runtime_type = _runtime_type(root, runtime_entries, source_paths)
        reasons: list[str] = []
        score = 10
        if runtime_manifests:
            score += 10
            reasons.append("package manifest")
        if runtime_entries:
            score += 28
            reasons.append("verified or structural entry point")
        if source_paths:
            score += min(12, 3 + int(math.log2(len(source_paths) + 1)))
            reasons.append("substantive source package")

        shared_identity = leaf_tokens.intersection(repository_tokens)
        exact_identity = bool(leaf_tokens) and (
            _canonical_identity_token(root.split("/")[-1])
            == _canonical_identity_token(normalized_repo)
        )
        if exact_identity:
            score += 40
            reasons.append("package name matches repository identity")
        elif shared_identity:
            score += min(20, 10 * len(shared_identity))
            reasons.append("package name matches product identity")

        brand_tokens = repository_tokens - {"core", "project", "repository"}
        product_runtime_tokens = {"cli", "engine", "main", "python", "runtime", "server", "web"}
        if (
            brand_tokens
            and brand_tokens.issubset(raw_leaf_tokens)
            and raw_leaf_tokens - brand_tokens <= product_runtime_tokens
        ):
            score += 24
            reasons.append("product-branded runtime package")

        strong_tokens = root_tokens.intersection(PRIMARY_RUNTIME_TOKENS)
        if strong_tokens:
            score += min(24, 8 + 4 * len(strong_tokens))
            reasons.append("runtime or execution boundary signal")
        if "scheduler" in root_tokens:
            score += 20
            reasons.append("core execution subsystem signal")
        elif root_tokens.intersection({"adapter", "compilation", "compiler", "parser"}):
            score += 10
            reasons.append("core execution subsystem signal")
        if "core" in raw_leaf_tokens and raw_leaf_tokens.intersection(
            {"clap", "index", "lineage", "task", "tasks"}
        ):
            score -= 10
            reasons.append("qualified core package")
        readme_matches = leaf_tokens.intersection(identity_tokens - repository_tokens)
        if readme_matches:
            score += min(12, 4 * len(readme_matches))
            reasons.append("primary README identity signal")
        important_hits = sum(
            1 for path in important_rank if _runtime_root_contains(root, path)
        )
        if important_hits:
            score += min(10, important_hits * 2)
            reasons.append("repository importance candidates")

        reference_count = root_manifests.lower().count(root.lower()) if root != "." else 0
        if reference_count:
            score += min(12, reference_count * 3)
            reasons.append("root build or workspace reference")
        package_names = {
            _package_name_from_content(path, content_by_path.get(path, ""))
            for path in runtime_manifests
        }
        package_name_tokens = set().union(
            *(_identity_tokens(name) for name in package_names if name)
        ) if any(package_names) else set()
        if package_name_tokens.intersection(repository_tokens):
            score += 18
            reasons.append("manifest package metadata matches product")

        auxiliary = bool(
            root_tokens.intersection(AUXILIARY_RUNTIME_TOKENS)
            or raw_root_tokens.intersection(AUXILIARY_RUNTIME_TOKENS)
        )
        model_heavy = bool(source_paths) and (
            sum("/models/" in f"/{path.lower()}/" for path in source_paths)
            / len(source_paths)
            >= 0.65
        ) and len(source_paths) >= 8 and not runtime_entries
        if model_heavy:
            auxiliary = True
            reasons.append("generated-model-heavy package")
        if auxiliary:
            score -= 45
            reasons.append("auxiliary runtime penalty")
        extra_cli_tokens = raw_leaf_tokens - repository_tokens - PRIMARY_RUNTIME_TOKENS
        if runtime_type == "cli" and extra_cli_tokens:
            score -= 24
            reasons.append("qualified CLI package")
        provisional.append(
            {
                "root": root,
                "runtime_type": runtime_type,
                "score": score,
                "reasons": reasons,
                "auxiliary": auxiliary,
                "entry_points": tuple(runtime_entries),
                "manifests": tuple(runtime_manifests),
                "source_files": len(source_paths),
                "exact_identity": exact_identity,
            }
        )

    has_exact_identity = any(item["exact_identity"] for item in provisional)
    if has_exact_identity:
        for item in provisional:
            root_tokens = _raw_name_tokens(item["root"])
            if not item["exact_identity"] and (
                item["runtime_type"] == "cli"
                or "admin" in root_tokens
                or "design" in root_tokens
                or "storybook" in root_tokens
            ):
                item["score"] -= 24
                item["auxiliary"] = True
                item["reasons"].append("secondary to product-identity runtime")

    eligible = sorted(
        (item for item in provisional if not item["auxiliary"]),
        key=lambda item: (-item["score"], item["root"]),
    )
    best_score = eligible[0]["score"] if eligible else 0
    primary_roots: set[str] = set()
    for item in eligible:
        root_tokens = _identity_tokens(item["root"])
        primary_signal = bool(
            item["exact_identity"]
            or "product-branded runtime package" in item["reasons"]
            or root_tokens.intersection({"main", "runtime", "server", "backend", "web"})
        )
        allowed_gap = (
            20
            if "product-branded runtime package" in item["reasons"]
            else 12
        )
        if not primary_roots or item["exact_identity"] or (
            primary_signal and item["score"] >= best_score - allowed_gap
        ):
            primary_roots.add(item["root"])
        if len(primary_roots) >= 4:
            break

    primary_manifest_content = "\n".join(
        content_by_path.get(path, "")
        for item in provisional
        if item["root"] in primary_roots
        for path in item["manifests"]
    ).lower()
    ranked: list[RuntimeCandidate] = []
    for item in provisional:
        root = item["root"]
        leaf = root.split("/")[-1].lower()
        connected = False
        if root not in primary_roots and not item["auxiliary"] and primary_manifest_content:
            connected = (
                root.lower() in primary_manifest_content
                or (
                    len(leaf) >= 5
                    and re.search(rf"(?<![a-z0-9]){re.escape(leaf)}(?![a-z0-9])", primary_manifest_content)
                    is not None
                )
            )
        reasons = list(item["reasons"])
        score = item["score"]
        if connected:
            score += 12
            reasons.append("referenced by a primary runtime manifest")
        if root in primary_roots:
            reasons.append("ranked as a primary repository runtime")
        ranked.append(
            RuntimeCandidate(
                runtime_id=f"runtime:{root}",
                root=root,
                runtime_type=item["runtime_type"],
                score=score,
                reasons=tuple(dict.fromkeys(reasons)),
                auxiliary=item["auxiliary"],
                primary=root in primary_roots,
                connected=connected,
                entry_points=item["entry_points"],
                manifests=item["manifests"],
                source_files=item["source_files"],
            )
        )
    return sorted(ranked, key=lambda item: (-item.score, item.root))


def _runtime_for_path(
    path: str,
    runtime_candidates: list[RuntimeCandidate],
) -> RuntimeCandidate | None:
    matches = [
        item
        for item in runtime_candidates
        if _runtime_root_contains(item.root, path)
    ]
    if not matches:
        return None
    return max(matches, key=lambda item: (item.root.count("/"), len(item.root), item.score))


def _runtime_priority(item: RuntimeCandidate | None) -> str:
    if item is None:
        return "repository"
    if item.primary:
        return "primary"
    if item.auxiliary:
        return "auxiliary"
    if item.connected:
        return "connected"
    return "secondary"


def _is_auxiliary_evidence_path(path: str) -> bool:
    expanded = re.sub(
        r"(?<=[a-z0-9])(?=[A-Z])",
        " ",
        _normalise_path(path),
    )
    tokens = set(re.findall(r"[a-z0-9]+", expanded.lower()))
    return bool(tokens.intersection(AUXILIARY_RUNTIME_TOKENS))


def _is_primary_runtime_path(
    path: str,
    runtime_candidates: list[RuntimeCandidate],
) -> bool:
    runtime = _runtime_for_path(path, runtime_candidates)
    return bool(runtime and runtime.primary)


def _shares_runtime_root(path: str, runtime_roots: set[str]) -> bool:
    return any(path == root or path.startswith(f"{root}/") for root in runtime_roots)


def _manifest_sort_key(
    path: str,
    runtime_roots: set[str],
    important_rank: dict[str, int],
) -> tuple[int, int, int, str]:
    depth = path.count("/")
    if depth == 0:
        scope_rank = 0
    elif _shares_runtime_root(path, runtime_roots):
        scope_rank = 1
    elif _path_parts(path)[:1] and _path_parts(path)[0] in {
        "backend",
        "client",
        "frontend",
        "server",
        "web",
    }:
        scope_rank = 2
    else:
        scope_rank = 3
    return (
        scope_rank,
        important_rank.get(path, len(important_rank) + 1),
        depth,
        path.lower(),
    )


def _selection_record(
    path: str,
    *,
    reason: str,
    role: str,
    selection_pass: int,
    dependency_expanded: bool = False,
    source_entry_point: str | None = None,
    runtime: RuntimeCandidate | None = None,
) -> dict:
    record = {
        "path": path,
        "selection_reason": reason,
        "detected_role": role,
        "selection_pass": selection_pass,
        "dependency_expanded": dependency_expanded,
        "source_entry_point": source_entry_point,
    }
    if runtime is not None:
        record.update(
            {
                "runtime_id": runtime.runtime_id,
                "runtime_type": runtime.runtime_type,
                "runtime_priority": _runtime_priority(runtime),
                "runtime_score": runtime.score,
            }
        )
    else:
        record.update(
            {
                "runtime_id": None,
                "runtime_type": None,
                "runtime_priority": "repository",
                "runtime_score": 0,
            }
        )
    return record


def _append_record(records: list[dict], record: dict, limit: int) -> bool:
    if len(records) >= limit:
        return False
    if any(item["path"] == record["path"] for item in records):
        return False
    records.append(record)
    return True


def _apply_anchor_metadata(
    records: list[dict],
    anchor_model: RepositoryAnchorModel,
) -> None:
    """Attach selection-only anchor provenance without creating relationships."""
    for record in records:
        record.update(anchor_metadata_for_path(anchor_model, record["path"]))
        if record.get("primary_anchor"):
            record.update(
                {
                    "detected_role": "entry_point",
                    "selection_reason": (
                        f"Structurally verified primary {record['anchor_type'].replace('_', ' ')} "
                        "anchor reserved before role-balanced architecture selection."
                    ),
                }
            )
        elif str(record.get("selection_reason", "")).startswith("Primary-runtime anchor probe"):
            record["selection_pass"] = 2
            record["selection_reason"] = (
                "Bounded anchor probe was not promoted; retained as role evidence "
                "and remains eligible for evidence-closure rebalance."
            )


def _anchor_completion_candidates_by_runtime(
    *,
    known_paths: set[str],
    items: list[dict],
    runtime_candidates: list[RuntimeCandidate],
    repository_map: RepositoryMap,
    anchor_model: RepositoryAnchorModel,
    attempted_by_runtime: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Return bounded probe candidates independently for each unanchored surface.

    Candidate filenames only determine which files are safe and economical to
    inspect. A candidate becomes an anchor exclusively through manifest binding
    or positive source-syntax verification in ``build_repository_anchor_model``.
    """
    read_paths = {item["path"] for item in items}
    anchored_runtime_ids = {
        anchor.runtime_id
        for anchor in anchor_model.anchors
        if anchor.primary and anchor.runtime_id
    }
    manifest_targets = {
        record["path"]
        for records in manifest_anchor_bindings(items, known_paths).values()
        for record in records
    }
    structural_rank = {
        path: index
        for index, path in enumerate(repository_map.structural_anchor_candidates)
    }
    result: dict[str, list[str]] = {}
    for runtime in runtime_candidates:
        if not runtime.primary or runtime.runtime_id in anchored_runtime_ids:
            continue
        owned_paths = {
            path
            for path in known_paths
            if (owner := _runtime_for_path(path, runtime_candidates))
            and owner.runtime_id == runtime.runtime_id
        }
        surface_probes = anchor_probe_paths(owned_paths, items, runtime_candidates)
        probe_rank = {
            probe["path"]: index for index, probe in enumerate(surface_probes)
        }
        proposed = set(runtime.entry_points).intersection(owned_paths)
        proposed.update(manifest_targets.intersection(owned_paths))
        proposed.update(set(structural_rank).intersection(owned_paths))
        proposed.update(probe_rank)
        attempted = attempted_by_runtime.get(runtime.runtime_id, set())
        eligible = [
            path
            for path in proposed
            if path not in read_paths
            and path not in attempted
            and path in known_paths
            and (
                not _is_auxiliary_evidence_path(path)
                or path in manifest_targets
            )
        ]
        result[runtime.runtime_id] = sorted(
            eligible,
            key=lambda path: (
                0 if path in manifest_targets else 1,
                0 if path in runtime.entry_points else 1,
                structural_rank.get(path, 10_000),
                probe_rank.get(path, 10_000),
                path.count("/"),
                path,
            ),
        )
    return result


def _anchor_completion_batch(
    *,
    candidates_by_runtime: dict[str, list[str]],
    runtime_candidates: list[RuntimeCandidate],
    admitted_by_runtime: dict[str, int],
    maximum_files: int,
) -> list[dict]:
    """Round-robin completion reads so one surface cannot consume another's quota."""
    runtimes = {
        runtime.runtime_id: runtime
        for runtime in runtime_candidates
        if runtime.primary
    }
    batch: list[dict] = []
    for depth in range(ANCHOR_COMPLETION_BATCH_FILES_PER_SURFACE):
        for runtime_id in sorted(candidates_by_runtime):
            if len(batch) >= maximum_files:
                return batch
            if admitted_by_runtime.get(runtime_id, 0) >= MAX_ANCHOR_COMPLETION_FILES_PER_SURFACE:
                continue
            paths = candidates_by_runtime[runtime_id]
            if depth >= len(paths):
                continue
            path = paths[depth]
            runtime = runtimes.get(runtime_id)
            if runtime is None:
                continue
            batch.append(
                _selection_record(
                    path,
                    reason=(
                        "Bounded structural-anchor completion probe for this "
                        "independently unanchored primary product surface."
                    ),
                    role=detect_selection_role(path, list(runtime.entry_points)),
                    selection_pass=1,
                    runtime=runtime,
                )
            )
            admitted_by_runtime[runtime_id] = admitted_by_runtime.get(runtime_id, 0) + 1
    return batch


def _select_orientation_records(
    important_files: list[str],
    candidates: list[str],
    verified_entry_points: list[str],
    runtime_candidates: list[RuntimeCandidate] | None = None,
) -> list[dict]:
    important_rank = {
        _normalise_path(path): index
        for index, path in enumerate(important_files)
        if _normalise_path(path)
    }
    verified = [
        _normalise_path(path)
        for path in verified_entry_points
        if _normalise_path(path) in candidates
        and _entry_candidate_rank(_normalise_path(path)) is not None
    ]
    provisional = sorted(
        (
            (rank, path)
            for path in candidates
            if (rank := _entry_candidate_rank(path)) is not None
        ),
        key=lambda item: item[0],
    )
    runtime_candidates = runtime_candidates or []
    verified_set = set(verified)
    entries = list(dict.fromkeys(verified + [path for _, path in provisional]))
    entries.sort(
        key=lambda path: (
            {
                "primary": 0,
                "connected": 1,
                "secondary": 2,
                "repository": 3,
                "auxiliary": 4,
            }[_runtime_priority(_runtime_for_path(path, runtime_candidates))],
            -(
                _runtime_for_path(path, runtime_candidates).score
                if _runtime_for_path(path, runtime_candidates)
                else 0
            ),
            path not in verified_set,
            _entry_candidate_rank(path) or (99, path.count("/"), path.lower()),
        )
    )
    primary_roots = {item.root for item in runtime_candidates if item.primary}
    runtime_roots = primary_roots or _runtime_roots(entries)
    records: list[dict] = []

    documents = sorted(
        (path for path in candidates if _is_primary_documentation(path)),
        key=lambda path: (path.count("/"), path.lower()),
    )
    if documents:
        _append_record(
            records,
            _selection_record(
                documents[0],
                reason="Primary repository documentation for project purpose and vocabulary.",
                role="documentation",
                selection_pass=1,
                runtime=_runtime_for_path(documents[0], runtime_candidates),
            ),
            MAX_ORIENTATION_FILES,
        )

    workspaces = sorted(
        (path for path in candidates if _is_workspace_manifest(path)),
        key=lambda path: (
            path.count("/") != 0,
            {
                "primary": 0,
                "connected": 1,
                "repository": 2,
                "secondary": 3,
                "auxiliary": 4,
            }[_runtime_priority(_runtime_for_path(path, runtime_candidates))],
            path.count("/"),
            path.lower(),
        ),
    )
    if any(_is_manifest(path) and path.count("/") == 0 for path in candidates):
        workspaces = [
            path
            for path in workspaces
            if _runtime_priority(_runtime_for_path(path, runtime_candidates)) != "auxiliary"
        ]
    for path in workspaces[:1]:
        _append_record(
            records,
            _selection_record(
                path,
                reason="Workspace definition that identifies repository package boundaries.",
                role="workspace",
                selection_pass=1,
                runtime=_runtime_for_path(path, runtime_candidates),
            ),
            MAX_ORIENTATION_FILES,
        )

    manifests = sorted(
        (path for path in candidates if _is_manifest(path)),
        key=lambda path: (
            {
                "primary": 0,
                "connected": 1,
                "repository": 2,
                "secondary": 3,
                "auxiliary": 4,
            }[_runtime_priority(_runtime_for_path(path, runtime_candidates))],
            -(
                _runtime_for_path(path, runtime_candidates).score
                if _runtime_for_path(path, runtime_candidates)
                else 0
            ),
            _manifest_sort_key(path, runtime_roots, important_rank),
        ),
    )
    scoped_manifests: list[str] = [path for path in manifests if path.count("/") == 0][:2]
    scoped_manifests.extend(
        path
        for path in manifests
        if _path_parts(path)[:1] == ["requirements"]
        and path not in scoped_manifests
    )
    for root in sorted(runtime_roots):
        matching = [
            path
            for path in manifests
            if path.startswith(f"{root}/") and path not in scoped_manifests
        ]
        if matching:
            scoped_manifests.append(matching[0])
    for path in list(dict.fromkeys(scoped_manifests))[:4]:
        _append_record(
            records,
            _selection_record(
                path,
                reason="Primary package or runtime manifest for dependencies and execution units.",
                role="manifest",
                selection_pass=1,
                runtime=_runtime_for_path(path, runtime_candidates),
            ),
            MAX_ORIENTATION_FILES,
        )

    configs = sorted(
        (path for path in candidates if _is_runtime_config(path)),
        key=lambda path: (
            {
                "primary": 0,
                "connected": 1,
                "repository": 2,
                "secondary": 3,
                "auxiliary": 4,
            }[_runtime_priority(_runtime_for_path(path, runtime_candidates))],
            not _shares_runtime_root(path, runtime_roots),
            important_rank.get(path, len(important_rank) + 1),
            path.count("/"),
            path.lower(),
        ),
    )
    if runtime_candidates and any(item.primary for item in runtime_candidates):
        configs = [
            path
            for path in configs
            if _runtime_priority(_runtime_for_path(path, runtime_candidates)) != "auxiliary"
        ]
    for path in configs[:2]:
        _append_record(
            records,
            _selection_record(
                path,
                reason="Framework or runtime configuration used to establish execution assumptions.",
                role="configuration",
                selection_pass=1,
                runtime=_runtime_for_path(path, runtime_candidates),
            ),
            MAX_ORIENTATION_FILES,
        )

    ui_entries = 0
    secondary_entries = 0
    for path in entries:
        runtime = _runtime_for_path(path, runtime_candidates)
        runtime_priority = _runtime_priority(runtime)
        if runtime_candidates and any(item.primary for item in runtime_candidates) and (
            runtime is not None and runtime.auxiliary
        ):
            continue
        if runtime_priority != "primary" and _basename(path) in {
            "index.js",
            "index.py",
            "index.ts",
            "index.tsx",
        }:
            continue
        if runtime_priority in {"connected", "secondary"}:
            if secondary_entries >= 2:
                continue
            secondary_entries += 1
        is_ui_entry = _basename(path) in {"layout.jsx", "layout.tsx", "page.jsx", "page.tsx"}
        if is_ui_entry and ui_entries >= 2:
            continue
        added = _append_record(
            records,
            _selection_record(
                path,
                reason="Verified runtime or public entry point selected before dependency expansion.",
                role="entry_point",
                selection_pass=1,
                runtime=runtime,
            ),
            MAX_ORIENTATION_FILES,
        )
        if added and is_ui_entry:
            ui_entries += 1
        if len(records) >= MAX_ORIENTATION_FILES:
            break

    return records


def detect_selection_role(path: str, verified_entry_points: list[str] | None = None) -> str:
    """Classify a repository path into an explainable selection bucket."""
    normalized = _normalise_path(path)
    parts = _path_parts(normalized)
    basename = _basename(normalized)
    lowered = normalized.lower()
    verified = {_normalise_path(item) for item in (verified_entry_points or [])}
    if normalized in verified:
        return "entry_point"
    if _is_primary_documentation(normalized):
        return "documentation"
    if _is_workspace_manifest(normalized):
        return "workspace"
    if _is_manifest(normalized):
        return "manifest"
    if basename.endswith((".jsx", ".tsx", ".vue")):
        return "ui"
    if (
        any(part in {"api", "controller", "controllers", "handler", "handlers", "routes"} for part in parts)
        or basename in {"router.py", "routes.py", "urls.py"}
        or basename.startswith("route.")
        or ".controller." in basename
    ):
        return "routes"
    if (
        any(part in {"auth", "authentication", "identity"} for part in parts)
        or any(token in basename for token in ("auth", "login", "oauth", "permission", "security"))
    ):
        return "authentication"
    if (
        any(part in {"database", "db", "migrations", "models", "repositories", "schemas"} for part in parts)
        or basename in {
            "crud.py",
            "database.py",
            "db.py",
            "model.py",
            "models.py",
            "queries.py",
            "repository.py",
            "schema.py",
            "schemas.py",
        }
    ):
        return "data"
    if (
        any(part in {"domain", "service", "services", "use_cases", "usecases"} for part in parts)
        or basename in {"actions.py", "service.py", "services.py", "use_case.py"}
        or ".service." in basename
    ):
        return "services"
    if _is_runtime_config(normalized) or (
        any(part in {"config", "configuration", "settings"} for part in parts)
        or any(token in basename for token in ("config", "environment", "settings"))
        or basename in {"env.py", "env.ts"}
        or basename.startswith(".env")
    ):
        return "configuration"
    if (
        any(part in {"adapters", "integrations", "payments", "transports"} for part in parts)
        or lowered.startswith(("client/", "frontend/src/client/"))
        or any(
            token in basename
            for token in (
                "adapter",
                "integration",
                "payment",
                "stripe",
            )
        )
    ):
        return "external_integration"
    if (
        any(part in {"core", "runtime", "server"} for part in parts)
        or any(
            token in basename
            for token in (
                "build",
                "command",
                "context",
                "core",
                "decorator",
                "invoke",
                "modulegraph",
                "parameter",
                "parser",
                "plugin",
                "runtime",
                "session",
                "termui",
                "transform",
            )
        )
        or basename in {"api.py", "index.js", "index.py", "index.ts", "index.tsx"}
    ):
        return "core_runtime"
    if any(part in {"components", "pages", "views"} for part in parts):
        return "ui"
    if _extension(normalized) in SOURCE_EXTENSIONS:
        return "core_runtime"
    return "other"


def _semantic_rank(path: str, role: str) -> int:
    basename = _basename(path)
    preferred = {
        "main.py": 0,
        "main.go": 0,
        "main.ts": 0,
        "main.tsx": 0,
        "__init__.py": 1,
        "index.py": 1,
        "index.ts": 1,
        "api.py": 2,
        "api.ts": 2,
        "router.py": 2,
        "routes.py": 2,
        "urls.py": 2,
        "core.py": 3,
        "sessions.py": 3,
        "session.ts": 0,
        "auth.py": 0,
        "auth.ts": 0,
        "client.ts": 2,
        "prisma-adapter.ts": 3,
        "models.py": 3,
        "schema.py": 3,
        "schemas.py": 3,
        "adapters.py": 4,
        "decorators.py": 4,
        "parser.py": 4,
        "termui.py": 4,
        "build.ts": 4,
        "config.ts": 1,
        "config.py": 1,
        "environment.ts": 2,
        "env.py": 2,
        "env.ts": 2,
        "settings.py": 1,
        "middlewares.ts": 2,
        "authenticate-middleware.ts": 0,
        "plugin.ts": 4,
        "plug-in.ts": 4,
        "modulegraph.ts": 4,
        "plugincontainer.ts": 4,
        "transformrequest.ts": 4,
        "request.ts": 5,
        "actions.ts": 5,
        "actions.py": 5,
        "queries.ts": 5,
        "queries.py": 5,
        "stripe.ts": 5,
    }
    rank = preferred.get(basename.replace("_", ""), preferred.get(basename, 20))
    if "loaders" in _path_parts(path):
        rank = min(rank, 0 if basename in {"api.ts", "index.ts"} else 5)
    if basename == "middlewares.ts" and len(_path_parts(path)) >= 2 and _path_parts(path)[-2] == "api":
        rank = 0
    if path.count("/") == 0 and _extension(path) in SOURCE_EXTENSIONS:
        rank = min(rank, 1)
    if "migrations" in _path_parts(path) or "migration" in _path_parts(path):
        rank += 30
    if role == "configuration" and basename.startswith(
        ("eslint", "playwright", "postcss", "prettier", "tailwind", "tsconfig")
    ):
        rank += 40
    if role == "routes" and basename in {"__init__.py", "index.ts"}:
        rank += 8
    if role == "routes" and basename in {"private.py", "utils.py"}:
        rank += 6
    if role == "data" and "migration" in path.lower():
        rank += 12
    return rank


def _framework_bonus(path: str, project_type: str, runtime_roots: set[str]) -> int:
    lowered = path.lower()
    project = project_type.lower()
    bonus = 0
    if _shares_runtime_root(path, runtime_roots):
        bonus += 30
    if "next.js" in project and (lowered.startswith("app/api/") or lowered.startswith("lib/")):
        bonus += 24
    if "fastapi" in project and lowered.startswith("backend/app/"):
        bonus += 24
    if "vite" in project and lowered.startswith("packages/vite/src/node/"):
        bonus += 28
    if "python library" in project and lowered.startswith("src/"):
        bonus += 20
    return bonus


def _dependency_sources(
    relationships: list[dict],
    orientation_paths: set[str],
    verified_entry_points: list[str],
) -> dict[str, tuple[str, str | None]]:
    entries = {_normalise_path(path) for path in verified_entry_points}
    sources: dict[str, tuple[str, str | None]] = {}
    for relationship in relationships:
        if relationship.get("type") != "internal_import":
            continue
        source = _normalise_path(relationship.get("source"))
        target = _normalise_path(relationship.get("target"))
        if not source or not target or source not in orientation_paths:
            continue
        source_entry = source if source in entries else None
        candidate = (source, source_entry)
        if target not in sources or candidate < sources[target]:
            sources[target] = candidate
    return sources


def _select_architecture_records(
    important_files: list[str],
    candidates: list[str],
    selected_records: list[dict],
    verified_entry_points: list[str],
    relationships: list[dict],
    project_type: str,
    runtime_candidates: list[RuntimeCandidate] | None = None,
    identity_weights: dict[str, int] | None = None,
    anchor_model: RepositoryAnchorModel | None = None,
    maximum_selected_files: int = MAX_FILES_TO_READ,
    budgeted_selected_records: list[dict] | None = None,
    strict_primary_scope: bool = False,
) -> list[dict]:
    runtime_candidates = runtime_candidates or []
    identity_weights = identity_weights or {}
    runtime_by_path = {
        path: _runtime_for_path(path, runtime_candidates) for path in candidates
    }

    def runtime_for(path: str) -> RuntimeCandidate | None:
        return runtime_by_path.get(path)

    selected = {item["path"] for item in selected_records}
    orientation_paths = set(selected)
    important_rank = {
        _normalise_path(path): index
        for index, path in enumerate(important_files)
        if _normalise_path(path)
    }
    runtime_roots = {
        item.root for item in runtime_candidates if item.primary and item.root != "."
    } or _runtime_roots(verified_entry_points)
    dependency_sources = _dependency_sources(
        relationships,
        orientation_paths,
        verified_entry_points,
    )
    anchor_reachable = (
        set(anchor_model.anchor_reachable_paths) if anchor_model else set()
    )
    primary_anchors = (
        set(anchor_model.primary_anchor_paths) if anchor_model else set()
    )
    pools: dict[str, list[str]] = {role: [] for role in ARCHITECTURE_BUCKET_ORDER}
    for path in candidates:
        runtime = runtime_for(path)
        if (
            path in selected
            or _is_primary_documentation(path)
            or _is_manifest(path)
            or _is_workspace_manifest(path)
            or _is_auxiliary_evidence_path(path)
            or (strict_primary_scope and not bool(runtime and runtime.primary))
        ):
            continue
        role = detect_selection_role(path, verified_entry_points)
        if role == "entry_point":
            role = "core_runtime"
        if role not in pools:
            continue
        pools[role].append(path)

    for role, paths in pools.items():
        paths.sort(
            key=lambda path: (
                path not in primary_anchors,
                path not in anchor_reachable,
                {
                    "primary": 0,
                    "connected": 1,
                    "secondary": 2,
                    "repository": 3,
                    "auxiliary": 4,
                }[_runtime_priority(runtime_for(path))],
                path not in dependency_sources,
                -(
                    runtime_for(path).score
                    if runtime_for(path)
                    else 0
                ),
                -_framework_bonus(path, project_type, runtime_roots),
                _semantic_rank(path, role),
                -_path_identity_bonus(path, identity_weights),
                important_rank.get(path, len(important_rank) + 1),
                -_importance_score(path),
                path.count("/"),
                path.lower(),
            )
        )

    budget_records = budgeted_selected_records if budgeted_selected_records is not None else selected_records
    remaining = max(0, maximum_selected_files - len(budget_records))
    records: list[dict] = []
    counts = {role: 0 for role in ARCHITECTURE_BUCKET_ORDER}
    role_limits = dict(ARCHITECTURE_BUCKET_LIMITS)
    project_type_lower = project_type.lower()
    has_backend_python_entry = any(
        path.startswith("backend/") and path.endswith(".py")
        for path in verified_entry_points
    )
    is_vite_tooling = (
        "vite" in project_type_lower
        and not has_backend_python_entry
        and any("/packages/vite/" in f"/{path}" for path in verified_entry_points)
    )
    if is_vite_tooling:
        role_limits["configuration"] = 0
        role_limits["external_integration"] = 0
    if "fastapi" in project_type_lower or has_backend_python_entry:
        role_limits["external_integration"] = 0
        role_limits["authentication"] = 1
        role_limits["routes"] = max(role_limits["routes"], 7)

    primary_runtimes = [item for item in runtime_candidates if item.primary]
    primary_core_paths = sum(
        1
        for path in pools["core_runtime"]
        if bool(runtime_for(path) and runtime_for(path).primary)
    )
    if len(primary_runtimes) >= 2 and primary_core_paths >= 16:
        role_limits["core_runtime"] = max(role_limits["core_runtime"], 18)

    primary_already_selected = sum(
        1
        for record in selected_records
        if bool(runtime_for(record["path"]) and runtime_for(record["path"]).primary)
    )
    primary_target = min(
        maximum_selected_files,
        math.ceil(maximum_selected_files * PRIMARY_RUNTIME_SHARE),
    )
    primary_needed = max(0, primary_target - primary_already_selected)
    runtime_counts: Counter[str] = Counter(
        str(record.get("runtime_id"))
        for record in budget_records
        if record.get("runtime_id")
    )

    def take_for_priorities(
        allowed: set[str],
        maximum: int,
        role_order: tuple[str, ...] = ARCHITECTURE_BUCKET_ORDER,
    ) -> int:
        nonlocal remaining
        taken = 0
        while remaining > 0 and taken < maximum:
            progressed = False
            for role in role_order:
                if remaining <= 0 or taken >= maximum:
                    break
                if counts[role] >= role_limits[role] or not pools[role]:
                    continue
                eligible_indexes = [
                    index
                    for index, candidate_path in enumerate(pools[role])
                        if _runtime_priority(
                            runtime_for(candidate_path)
                    )
                    in allowed
                ]
                match_index = (
                    min(
                        eligible_indexes,
                        key=lambda index: (
                            runtime_counts[
                                (
                                    runtime_for(pools[role][index]).runtime_id
                                    if runtime_for(pools[role][index])
                                    else "repository"
                                )
                            ],
                            index,
                        ),
                    )
                    if eligible_indexes
                    else None
                )
                if match_index is None:
                    continue
                path = pools[role].pop(match_index)
                source, source_entry = dependency_sources.get(path, ("", None))
                runtime = runtime_for(path)
                if source:
                    reason = (
                        f"Resolved internal dependency from verified entry point {source_entry}."
                        if source_entry
                        else f"Resolved internal dependency from orientation file {source}."
                    )
                elif runtime is not None:
                    reason = (
                        f"Role-balanced {role.replace('_', ' ')} evidence from "
                        f"{_runtime_priority(runtime)} runtime {runtime.root}."
                    )
                else:
                    reason = (
                        f"Role-balanced {role.replace('_', ' ')} evidence from a "
                        "verified repository path."
                    )
                records.append(
                    _selection_record(
                        path,
                        reason=reason,
                        role=role,
                        selection_pass=2,
                        dependency_expanded=bool(source),
                        source_entry_point=source_entry,
                        runtime=runtime,
                    )
                )
                counts[role] += 1
                runtime_counts[runtime.runtime_id if runtime else "repository"] += 1
                remaining -= 1
                taken += 1
                progressed = True
            if not progressed:
                break
        return taken

    take_for_priorities({"primary"}, primary_needed)
    connected_boundary_order = (
        "authentication",
        "data",
        "services",
        "external_integration",
        "configuration",
    )
    take_for_priorities(
        {"connected"},
        min(remaining, max(3, math.ceil(remaining * 0.6))),
        connected_boundary_order,
    )
    take_for_priorities(
        {"connected"},
        remaining,
        (
            "core_runtime",
            "routes",
            "services",
            "authentication",
            "data",
            "configuration",
            "external_integration",
            "ui",
            "other",
        ),
    )

    cross_cutting_roles = {
        "authentication",
        "data",
        "configuration",
        "external_integration",
    }
    while remaining > 0:
        progressed = False
        for role in ARCHITECTURE_BUCKET_ORDER:
            if remaining <= 0:
                break
            if counts[role] >= role_limits[role] or not pools[role]:
                continue
            match_index = next(
                (
                    index
                    for index, candidate_path in enumerate(pools[role])
                    if _runtime_priority(
                        runtime_for(candidate_path)
                    )
                    != "auxiliary"
                    and (
                        role in cross_cutting_roles
                        or _runtime_priority(
                            runtime_for(candidate_path)
                        )
                        in {"primary", "connected", "secondary", "repository"}
                    )
                ),
                None,
            )
            if match_index is None:
                continue
            path = pools[role].pop(match_index)
            runtime = runtime_for(path)
            source, source_entry = dependency_sources.get(path, ("", None))
            reason = (
                f"Resolved internal dependency from orientation file {source}."
                if source
                else f"Role-balanced {role.replace('_', ' ')} evidence from "
                f"{_runtime_priority(runtime)} runtime {runtime.root}."
                if runtime
                else f"Role-balanced {role.replace('_', ' ')} evidence from a verified repository path."
            )
            records.append(
                _selection_record(
                    path,
                    reason=reason,
                    role=role,
                    selection_pass=2,
                    dependency_expanded=bool(source),
                    source_entry_point=source_entry,
                    runtime=runtime,
                )
            )
            counts[role] += 1
            runtime_counts[runtime.runtime_id if runtime else "repository"] += 1
            remaining -= 1
            progressed = True
        if not progressed:
            break

    if remaining > 0:
        take_for_priorities({"auxiliary"}, min(remaining, MAX_AUXILIARY_ARCHITECTURE_FILES))

    return records


def select_priority_files(
    important_files: list[str],
    *,
    candidate_files: list[str] | set[str] | tuple[str, ...] | dict[str, int] | None = None,
    folders: list[str] | None = None,
    repository: str = "",
) -> list[str]:
    """Plan a deterministic two-pass selection without dependency content."""
    candidates = _candidate_universe(important_files, candidate_files)
    structure = analyze_structure(folders or [], candidates, [])
    runtime_candidates = detect_runtime_candidates(
        repository,
        candidates,
        important_files,
        structure.get("entry_points", []),
    )
    orientation = _select_orientation_records(
        important_files,
        candidates,
        structure.get("entry_points", []),
        runtime_candidates,
    )
    architecture = _select_architecture_records(
        important_files,
        candidates,
        orientation,
        structure.get("entry_points", []),
        [],
        structure.get("project_type", ""),
        runtime_candidates,
        _repository_identity_weights(repository, []),
    )
    return [item["path"] for item in (orientation + architecture)][:MAX_FILES_TO_READ]


async def _fetch_file_batch(
    owner: str,
    repo: str,
    branch: str,
    paths: list[str],
    semaphore: asyncio.Semaphore,
    deadline: float,
) -> tuple[list[dict], list[dict]]:
    async def fetch_with_limit(path: str) -> tuple[str, dict | None]:
        async with semaphore:
            try:
                result = await fetch_file_content(owner, repo, branch, path)
            except Exception:
                result = {
                    "content": "",
                    "size": 0,
                    "ok": False,
                    "skip_reason": "fetch_error",
                }
            return path, result

    if not paths:
        return [], []

    tasks = [asyncio.create_task(fetch_with_limit(path)) for path in paths]
    timeout = max(0.0, deadline - asyncio.get_running_loop().time())
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    results_by_path: dict[str, dict | None] = {}
    for task in done:
        path, result = task.result()
        results_by_path[path] = result

    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    items: list[dict] = []
    skipped: list[dict] = []
    completed_paths = set(results_by_path)
    for path in paths:
        if path not in completed_paths:
            skipped.append({"path": path, "reason": "timeout"})
            continue
        result = results_by_path.get(path)
        if result is None:
            skipped.append({"path": path, "reason": "non_200"})
            continue
        if not result.get("ok", True):
            skipped.append(
                {
                    "path": path,
                    "reason": result.get("skip_reason") or "non_200",
                    "status_code": result.get("status_code"),
                    "size": result.get("size", 0),
                }
            )
            continue
        content = result.get("content", "")
        items.append(
            {
                "path": path,
                "size": result.get("size", len(content.encode("utf-8"))),
                "language_hint": guess_language(path),
                "content_preview": content[:CONTENT_PREVIEW_LENGTH],
                "content": content,
            }
        )
    return items, skipped


async def _fetch_paths_with_byte_budget(
    owner: str,
    repo: str,
    branch: str,
    paths: list[str],
    semaphore: asyncio.Semaphore,
    deadline: float,
    *,
    maximum_bytes: int,
    current_bytes: int = 0,
    candidate_sizes: dict[str, int] | None = None,
    structural_paths: set[str] | None = None,
    package_model: PythonPackageModel | None = None,
) -> tuple[list[dict], list[dict], int]:
    """Fetch ordered paths without allowing selected content past a byte cap."""
    sizes = candidate_sizes or {}
    admitted: list[dict] = []
    skipped: list[dict] = []
    used = current_bytes
    pending: list[str] = []
    planned = current_bytes
    for path in paths:
        declared_size = max(0, int(sizes.get(path, 0) or 0))
        estimate = declared_size or min(32 * 1024, MAX_FILE_SIZE_BYTES)
        if declared_size > MAX_FILE_SIZE_BYTES:
            if path not in (structural_paths or set()) or package_model is None or not path.endswith('.py'):
                skipped.append({"path": path, "reason": "too_large", "size": declared_size})
                continue
            if declared_size > MAX_STRUCTURAL_SOURCE_BYTES or planned + declared_size > maximum_bytes:
                skipped.append({"path": path, "reason": "structural_byte_budget", "size": declared_size})
                continue
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                skipped.append({"path": path, "reason": "timeout"})
                continue
            # Reserve transfer bytes even when a read/parse fails. This is a
            # bounded structural scan, not an increase to the full-read limit.
            used += declared_size
            planned += declared_size
            try:
                result = await asyncio.wait_for(fetch_code_index_source_content(owner, repo, branch, path, max_size=declared_size), timeout=remaining)
                if not result or not result.get('ok', True):
                    skipped.append({"path": path, "reason": "structural_fetch_failed"})
                    continue
                body = str(result.get('content') or '')
                if len(body.encode('utf-8')) > declared_size:
                    skipped.append({"path": path, "reason": "structural_byte_budget"})
                    continue
                admitted.append(structural_python_source(path, body, package_model))
            except asyncio.TimeoutError:
                skipped.append({"path": path, "reason": "timeout"})
            except (SyntaxError, ValueError):
                skipped.append({"path": path, "reason": "structural_parse_failed"})
            except Exception:
                skipped.append({"path": path, "reason": "structural_fetch_failed"})
            continue
        if planned + estimate > maximum_bytes:
            skipped.append({"path": path, "reason": "source_byte_budget", "size": declared_size})
            continue
        pending.append(path)
        planned += estimate

    for offset in range(0, len(pending), MAX_CONCURRENT_FILE_DOWNLOADS):
        if used >= maximum_bytes:
            skipped.extend(
                {"path": path, "reason": "source_byte_budget", "size": sizes.get(path, 0)}
                for path in pending[offset:]
            )
            break
        batch = pending[offset : offset + MAX_CONCURRENT_FILE_DOWNLOADS]
        fetched, fetch_skips = await _fetch_file_batch(
            owner, repo, branch, batch, semaphore, deadline
        )
        skipped.extend(fetch_skips)
        by_path = {item["path"]: item for item in fetched}
        for path in batch:
            item = by_path.get(path)
            if item is None:
                continue
            size = max(0, int(item.get("size", 0) or 0))
            if used + size > maximum_bytes:
                skipped.append({"path": path, "reason": "source_byte_budget", "size": size})
                continue
            admitted.append(item)
            used += size
    return admitted, skipped, used


def _applicable_selection_roles(
    identity_kind: str,
    candidates: list[str],
    runtime_candidates: list[RuntimeCandidate],
    verified_entry_points: list[str],
) -> dict[str, set[str]]:
    """Infer evidence-acquisition goals without asserting architecture facts."""
    result: dict[str, set[str]] = {}
    kind = identity_kind.lower()
    for runtime in runtime_candidates:
        if not runtime.primary:
            continue
        roles = {"core_runtime"}
        role_counts: Counter[str] = Counter()
        for path in candidates:
            if _runtime_for_path(path, [runtime]) is runtime:
                role_counts[detect_selection_role(path, verified_entry_points)] += 1
        if runtime.runtime_type in {"backend", "backend_api", "deployable_application", "frontend"} or kind in {
            "application",
            "application/product",
            "application/platform",
            "backend/api",
            "platform",
        }:
            if role_counts["routes"]:
                roles.add("routes")
        for role in ("services", "authentication", "data", "configuration", "external_integration"):
            if role_counts[role]:
                roles.add(role)
        result[runtime.runtime_id] = roles
    return result


def _python_library_frontier(candidates, items, runtime_candidates, repository_map):
    primary = {r.root for r in runtime_candidates if r.primary and r.runtime_type in {"public_library", "framework", "library", "library_package"}}
    model = build_python_package_model(candidates, items)
    if not primary or not any(model.owners.get(p) in primary for p in model.public_modules):
        return None
    dependency_names = {name for p in repository_map.packages if p.root in primary for name in p.dependencies}
    allowed = primary | {p.root for p in repository_map.packages if p.name in dependency_names and not p.auxiliary}
    return python_evidence_frontier(model, items, primary, allowed)


def _python_frontier_records(frontier, selection_details, runtime_candidates, limit):
    if limit <= 0:
        return []
    attempted = {r['path'] for r in selection_details}
    records = []
    for request in frontier['requests']:
        if request['path'] in attempted:
            continue
        record = _selection_record(request['path'], reason="Verified Python structural evidence: " + request['reason'],
                                   role=detect_selection_role(request['path']), selection_pass=4,
                                   dependency_expanded=True, source_entry_point=request['source'],
                                   runtime=_runtime_for_path(request['path'], runtime_candidates))
        record.update({'structural_verified': request['reason'] != 'public_module',
                       'structural_source': request['source'], 'structural_symbol': request['symbol']})
        records.append(record)
        if len(records) >= limit:
            break
    return records


def _adaptive_expansion_records(
    *,
    candidates: list[str],
    candidate_sizes: dict[str, int],
    selection_details: list[dict],
    items: list[dict],
    runtime_candidates: list[RuntimeCandidate],
    verified_entry_points: list[str],
    anchor_model: RepositoryAnchorModel,
    repository_map: RepositoryMap,
    identity_kind: str,
) -> tuple[list[dict], dict]:
    """Rank one deterministic evidence-acquisition batch around product anchors."""
    python_frontier = _python_library_frontier(set(candidates) | set(candidate_sizes), items, runtime_candidates, repository_map)
    if python_frontier is not None:
        records = _python_frontier_records(python_frontier, selection_details, runtime_candidates, ADAPTIVE_EXPANSION_BATCH_FILES)
        return records, {"python_export_gaps": python_frontier['export_gaps'], "candidate_count": len(python_frontier['requests'])}
    selected = {record["path"] for record in selection_details}
    read_paths = {item["path"] for item in items}
    imports = analyze_imports(items, known_paths=set(candidates))
    dependency_sources: dict[str, str] = {}
    selected_primary_sources = {
        record["path"]
        for record in selection_details
        if record.get("runtime_priority") == "primary"
        and (
            record.get("primary_anchor")
            or record.get("anchor_distance") is not None
            or record["path"] in verified_entry_points
        )
    }
    selected_primary_sources.update(anchor_model.primary_anchor_paths)
    for relationship in imports:
        if relationship.get("type") != "internal_import":
            continue
        source = _normalise_path(relationship.get("source"))
        target = _normalise_path(relationship.get("target"))
        if source in selected_primary_sources and target and target not in selected:
            dependency_sources.setdefault(target, source)

    for anchor in anchor_model.anchors:
        if not anchor.primary:
            continue
        for target in anchor.implementation_targets:
            if target not in selected:
                dependency_sources.setdefault(target, anchor.path)

    expected = _applicable_selection_roles(
        identity_kind, candidates, runtime_candidates, verified_entry_points
    )
    verified: dict[str, set[str]] = defaultdict(set)
    for record in selection_details:
        if record.get("was_read", record["path"] in read_paths) and record.get("runtime_id"):
            verified[str(record["runtime_id"])].add(str(record.get("detected_role") or "other"))
    missing = {
        runtime_id: sorted(roles - verified.get(runtime_id, set()))
        for runtime_id, roles in expected.items()
        if roles - verified.get(runtime_id, set())
    }
    structural = set(repository_map.structural_anchor_candidates)
    ranked: list[tuple[tuple, dict]] = []
    for path in candidates:
        if path in selected:
            continue
        if (
            _extension(path) not in SOURCE_EXTENSIONS
            or _is_auxiliary_evidence_path(path)
        ):
            continue
        runtime = _runtime_for_path(path, runtime_candidates)
        if not runtime or not runtime.primary:
            continue
        role = detect_selection_role(path, verified_entry_points)
        is_dependency = path in dependency_sources
        fills_gap = role in set(missing.get(runtime.runtime_id, ()))
        is_structural = path in structural
        if not (is_dependency or fills_gap or is_structural):
            continue
        source = dependency_sources.get(path)
        reason = (
            f"Adaptive anchor expansion: resolved internal implementation from {source}."
            if source
            else f"Adaptive product-surface expansion: unresolved {role.replace('_', ' ')} evidence for {runtime.root}."
            if fills_gap
            else f"Adaptive structural-anchor evidence for primary product surface {runtime.root}."
        )
        record = _selection_record(
            path,
            reason=reason,
            role=role,
            selection_pass=4,
            dependency_expanded=is_dependency,
            source_entry_point=source if source in anchor_model.primary_anchor_paths else None,
            runtime=runtime,
        )
        record.update(
            {
                "adaptive_expansion": True,
                "anchor_driven": bool(source or is_structural),
                "adaptive_priority": (
                    "anchor_implementation"
                    if source
                    else "missing_primary_surface"
                    if fills_gap
                    else "structural_anchor"
                ),
            }
        )
        ranked.append(
            (
                (
                    not is_dependency,
                    not is_structural,
                    not fills_gap,
                    _semantic_rank(path, role),
                    candidate_sizes.get(path, 0) or 32 * 1024,
                    path.count("/"),
                    path,
                ),
                record,
            )
        )
    ranked.sort(key=lambda item: item[0])
    # Allocate each adaptive batch across the verified primary surface set.
    # The per-runtime round robin happens after semantic priority ordering, so
    # every admitted file is still a valid high-value expansion target while a
    # large surface cannot consume the whole batch.
    by_runtime: dict[str, list[tuple[tuple, dict]]] = defaultdict(list)
    for item in ranked:
        runtime = _runtime_for_path(item[1]["path"], runtime_candidates)
        by_runtime[runtime.runtime_id if runtime else "repository"].append(item)
    primary_runtime_order = [
        item.runtime_id
        for item in sorted(
            (runtime for runtime in runtime_candidates if runtime.primary),
            key=lambda runtime: (-runtime.score, runtime.root),
        )
    ]
    selected_ranked: list[tuple[tuple, dict]] = []
    depth = 0
    while len(selected_ranked) < ADAPTIVE_EXPANSION_BATCH_FILES:
        progressed = False
        for runtime_id in primary_runtime_order:
            group = by_runtime.get(runtime_id, [])
            if depth < len(group):
                selected_ranked.append(group[depth])
                progressed = True
                if len(selected_ranked) >= ADAPTIVE_EXPANSION_BATCH_FILES:
                    break
        if not progressed:
            break
        depth += 1
    if len(selected_ranked) < ADAPTIVE_EXPANSION_BATCH_FILES:
        selected_paths = {item[1]["path"] for item in selected_ranked}
        selected_ranked.extend(
            item
            for item in ranked
            if item[1]["path"] not in selected_paths
        )
    selected_ranked = selected_ranked[:ADAPTIVE_EXPANSION_BATCH_FILES]
    diagnostics = {
        "expected_roles": {key: sorted(value) for key, value in expected.items()},
        "verified_roles": {key: sorted(value) for key, value in verified.items()},
        "unresolved_roles": missing,
        "dependency_targets": sorted(dependency_sources),
        "candidate_count": len(ranked),
        "runtime_candidate_counts": {
            runtime_id: len(records)
            for runtime_id, records in sorted(by_runtime.items())
        },
        "selected_runtime_ids": [
            (
                _runtime_for_path(item[1]["path"], runtime_candidates).runtime_id
                if _runtime_for_path(item[1]["path"], runtime_candidates)
                else None
            )
            for item in selected_ranked
        ],
    }
    return [record for _, record in selected_ranked], diagnostics


async def _apply_evidence_closure(
    *,
    owner: str,
    repo: str,
    branch: str,
    known_paths: set[str],
    candidates: list[str],
    runtime_candidates: list[RuntimeCandidate],
    verified_entry_points: list[str],
    selection_details: list[dict],
    items: list[dict],
    semaphore: asyncio.Semaphore,
    deadline: float,
    anchor_model: RepositoryAnchorModel,
    maximum_source_bytes: int | None = None,
    current_source_bytes: int = 0,
    strict_primary_scope: bool = False,
) -> dict:
    """Use verified first-pass evidence for at most two bounded closure depths."""
    # Lazy imports avoid the Evidence IR -> file_reader role-classification cycle.
    from app.analyzers.evidence_closure import (
        MAX_EVIDENCE_CLOSURE_DEPTH,
        MAX_EVIDENCE_CLOSURE_FILES,
        MAX_EVIDENCE_CLOSURE_FILES_PER_DEPTH,
        MIN_REPLACEMENT_VALUE_MARGIN,
        discover_evidence_closure_targets,
        evidence_supported_target_role,
        rank_evidence_closure_evictions,
    )
    from app.analyzers.evidence_ir import build_evidence_ir
    from app.analyzers.flow_ranking_context import build_flow_ranking_context
    from app.analyzers.semantic_architecture import build_semantic_architecture

    closure = {
        "maximum_depth": MAX_EVIDENCE_CLOSURE_DEPTH,
        "maximum_files": MAX_EVIDENCE_CLOSURE_FILES,
        "discovered_targets": [],
        "admitted_targets": [],
        "replacements": [],
        "rejected_targets": [],
        "deferred_targets": [],
        "source_bytes_before": current_source_bytes,
        "source_bytes_after": current_source_bytes,
    }
    eligible_internal_paths = set(candidates)
    primary_runtime_roots = tuple(
        item.root for item in runtime_candidates if item.primary and item.root
    )
    if not primary_runtime_roots:
        return closure

    attempted: set[str] = set()
    admitted_count = 0
    discovered_paths: set[str] = set()
    for depth in range(1, MAX_EVIDENCE_CLOSURE_DEPTH + 1):
        if admitted_count >= MAX_EVIDENCE_CLOSURE_FILES:
            break
        item_by_path = {item["path"]: item for item in items}
        for detail in selection_details:
            detail["was_read"] = detail["path"] in item_by_path
        ordered_items = [
            item_by_path[detail["path"]]
            for detail in selection_details
            if detail["path"] in item_by_path
        ]
        ir = build_evidence_ir(
            ordered_items,
            selection_details=selection_details,
            known_paths=known_paths,
        )
        context = build_flow_ranking_context(
            ordered_items,
            selection_details,
            repository=f"{owner}/{repo}",
            anchor_model=anchor_model,
        )
        architecture = build_semantic_architecture(
            ir,
            flow_ranking_context=context,
        )
        potential_paths = {
            relationship.target_file
            for relationship in ir.relationships
            if relationship.target_file
            and relationship.target_file in eligible_internal_paths
            and (
                not strict_primary_scope
                or bool(
                    (
                        target_runtime := _runtime_for_path(
                            relationship.target_file, runtime_candidates
                        )
                    )
                    and target_runtime.primary
                )
            )
        }
        target_relationship_types: dict[str, set[str]] = defaultdict(set)
        for relationship in ir.relationships:
            if relationship.target_file in potential_paths:
                target_relationship_types[relationship.target_file].add(
                    relationship.relationship_type
                )
        target_roles = {
            path: evidence_supported_target_role(
                detect_selection_role(path, verified_entry_points),
                target_relationship_types[path],
            )
            for path in potential_paths
        }
        targets = discover_evidence_closure_targets(
            ir=ir,
            architecture=architecture,
            selection_details=selection_details,
            eligible_internal_paths=eligible_internal_paths,
            target_roles=target_roles,
            primary_runtime_roots=primary_runtime_roots,
            depth=depth,
        )
        for target in targets:
            if target["path"] not in discovered_paths:
                closure["discovered_targets"].append(target)
                discovered_paths.add(target["path"])

        depth_admissions = 0
        for target in targets:
            if (
                target["path"] in attempted
                or admitted_count >= MAX_EVIDENCE_CLOSURE_FILES
                or depth_admissions >= MAX_EVIDENCE_CLOSURE_FILES_PER_DEPTH
            ):
                continue
            attempted.add(target["path"])
            eviction = None
            if len(selection_details) >= MAX_FILES_TO_READ:
                evictions = rank_evidence_closure_evictions(
                    ir=ir,
                    architecture=architecture,
                    selection_details=selection_details,
                )
                eviction = evictions[0] if evictions else None
                if (
                    not eviction
                    or target["value"]
                    < eviction["value"] + MIN_REPLACEMENT_VALUE_MARGIN
                ):
                    closure["rejected_targets"].append(
                        {
                            **target,
                            "reason": (
                                "No unprotected selected file had sufficiently lower "
                                "architectural value for a safe replacement."
                            ),
                        }
                    )
                    continue

            existing_item = next(
                (item for item in items if item["path"] == target["path"]),
                None,
            )
            if existing_item is None:
                fetched, fetch_skips = await _fetch_file_batch(
                    owner,
                    repo,
                    branch,
                    [target["path"]],
                    semaphore,
                    deadline,
                )
                if not fetched:
                    closure["rejected_targets"].append(
                        {
                            **target,
                            "reason": "The verified target could not be read safely.",
                            "read_failures": fetch_skips,
                        }
                    )
                    continue
                existing_item = fetched[0]
            target_size = max(0, int(existing_item.get("size", 0) or 0))
            if (
                maximum_source_bytes is not None
                and current_source_bytes + target_size > maximum_source_bytes
            ):
                closure["rejected_targets"].append(
                    {
                        **target,
                        "reason": "The verified target exceeded the bounded deep-source byte budget.",
                        "size": target_size,
                    }
                )
                continue

            runtime = _runtime_for_path(target["path"], runtime_candidates)
            source_entry_point = next(
                iter(target["source_entry_points"]), None
            )
            relationship_label = ", ".join(target["relationship_types"])
            record = _selection_record(
                target["path"],
                reason=(
                    f"Evidence closure depth {depth}: verified {relationship_label} "
                    "extends a primary-runtime principal flow to this unread "
                    f"{target['role']} implementation."
                ),
                role=target["role"],
                selection_pass=3,
                dependency_expanded=True,
                source_entry_point=source_entry_point,
                runtime=runtime,
            )
            record.update(
                {
                    "was_read": True,
                    "evidence_closure_admitted": True,
                    "evidence_closure_depth": depth,
                    "source_evidence_ids": target["evidence_ids"],
                    "principal_flow_ids": target["flow_ids"],
                }
            )
            record.update(anchor_metadata_for_path(anchor_model, target["path"]))

            replacement = None
            if eviction:
                replacement_index = next(
                    index
                    for index, detail in enumerate(selection_details)
                    if detail["path"] == eviction["path"]
                )
                selection_details[replacement_index] = record
                items[:] = [
                    item for item in items if item["path"] != eviction["path"]
                ]
                evicted_item = item_by_path.get(eviction["path"])
                if evicted_item:
                    current_source_bytes = max(
                        0,
                        current_source_bytes
                        - max(0, int(evicted_item.get("size", 0) or 0)),
                    )
                replacement = {
                    "admitted_file": target["path"],
                    "evicted_file": eviction["path"],
                    "target_value": target["value"],
                    "evicted_value": eviction["value"],
                    "reason": (
                        f"Replaced lowest-value unprotected {eviction['role']} "
                        f"evidence from the {eviction['runtime_priority']} runtime; "
                        "it did not participate in a principal flow or protected "
                        "auth/data/config/external boundary, and the verified target "
                        f"scored {target['value']} versus {eviction['value']}."
                    ),
                    "evicted_file_metrics": eviction,
                    "source_evidence_ids": target["evidence_ids"],
                }
                closure["replacements"].append(replacement)
            else:
                selection_details.append(record)

            items.append(existing_item)
            current_source_bytes += target_size
            closure["source_bytes_after"] = current_source_bytes
            closure["admitted_targets"].append(
                {
                    **target,
                    "selection_reason": record["selection_reason"],
                    "evicted_file": replacement["evicted_file"] if replacement else None,
                }
            )
            admitted_count += 1
            depth_admissions += 1

        if depth_admissions == 0:
            break
    resolved_paths = {
        item["path"]
        for key in ("admitted_targets", "rejected_targets")
        for item in closure[key]
    }
    closure["deferred_targets"] = [
        {
            **target,
            "reason": (
                "Not admitted within the bounded closure: higher-value targets "
                "used the per-depth budget or the target no longer extended a "
                "selected principal flow after rebalance."
            ),
        }
        for target in closure["discovered_targets"]
        if target["path"] not in resolved_paths
    ]
    return closure


async def read_important_files(
    owner: str,
    repo: str,
    branch: str,
    important_files: list[str],
    *,
    candidate_files: list[str] | set[str] | tuple[str, ...] | dict[str, int] | None = None,
    folders: list[str] | None = None,
    enable_evidence_closure: bool = True,
    selected_surface_id: str | None = None,
) -> dict:
    """Read a bounded orientation pass followed by role-balanced evidence."""
    return await _read_important_files_adaptive(
        owner,
        repo,
        branch,
        important_files,
        candidate_files=candidate_files,
        folders=folders,
        enable_evidence_closure=enable_evidence_closure,
        selected_surface_id=selected_surface_id,
    )

    # Historical Phase 1-7 orchestration is intentionally retained below for
    # regression comparison. Phase 8A no longer executes this fixed-30 path.
    raw_known_paths = (
        candidate_files.keys()
        if isinstance(candidate_files, dict)
        else (candidate_files or important_files)
    )
    known_paths = {
        _normalise_path(path)
        for path in raw_known_paths
        if _normalise_path(path)
    }
    candidates = _candidate_universe(important_files, candidate_files)
    preliminary_structure = analyze_structure(folders or [], candidates, [])
    preliminary_runtime_candidates = detect_runtime_candidates(
        repo,
        candidates,
        important_files,
        preliminary_structure.get("entry_points", []),
    )
    orientation_records = _select_orientation_records(
        important_files,
        candidates,
        preliminary_structure.get("entry_points", []),
        preliminary_runtime_candidates,
    )

    deadline = asyncio.get_running_loop().time() + MAX_FILE_READING_STAGE_SECONDS
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FILE_DOWNLOADS)
    skipped: list[dict] = []
    items: list[dict] = []
    async with shared_file_content_client():
        orientation_items, orientation_skipped = await _fetch_file_batch(
            owner,
            repo,
            branch,
            [item["path"] for item in orientation_records],
            semaphore,
            deadline,
        )
        items.extend(orientation_items)
        skipped.extend(orientation_skipped)

        # A root README may deliberately delegate canonical project identity to
        # another repository-local README. Follow only a short, unambiguous
        # chain and keep every fetched document inside the 30-file budget.
        canonical_source = next(
            (
                item["path"]
                for item in orientation_records
                if item.get("detected_role") == "documentation"
                and item["path"] in {entry["path"] for entry in items}
            ),
            None,
        )
        for depth in range(1, MAX_README_INDIRECTION_DEPTH + 1):
            if not canonical_source or len(orientation_records) >= MAX_FILES_TO_READ:
                break
            source_item = next(
                (item for item in items if item["path"] == canonical_source),
                None,
            )
            if not source_item:
                break
            target = discover_readme_indirection(
                canonical_source,
                str(source_item.get("content") or ""),
                known_paths,
            )
            if not target or any(record["path"] == target for record in orientation_records):
                break
            fetched, fetch_skips = await _fetch_file_batch(
                owner,
                repo,
                branch,
                [target],
                semaphore,
                deadline,
            )
            skipped.extend(fetch_skips)
            if not fetched:
                break
            items.extend(fetched)
            orientation_records.append(
                _selection_record(
                    target,
                    reason=(
                        f"Canonical repository documentation resolved from {canonical_source} "
                        f"at bounded indirection depth {depth}."
                    ),
                    role="documentation",
                    selection_pass=1,
                )
            )
            canonical_source = target

        confirmed_structure = analyze_structure(folders or [], candidates, items)
        confirmed_entry_points = [
            _normalise_path(path)
            for path in confirmed_structure.get("entry_points", [])
            if _entry_candidate_rank(_normalise_path(path)) is not None
        ]
        runtime_candidates = detect_runtime_candidates(
            repo,
            candidates,
            important_files,
            confirmed_entry_points,
            items,
        )
        verified_set = set(confirmed_entry_points)
        for record in orientation_records:
            if record["path"] in verified_set:
                record.update(
                    {
                        "selection_reason": (
                            "Verified runtime or public entry point selected before "
                            "dependency expansion."
                        ),
                        "detected_role": "entry_point",
                    }
                )

        confirmed_orientation = _select_orientation_records(
            important_files,
            candidates,
            confirmed_entry_points,
            runtime_candidates,
        )
        already_selected = {item["path"] for item in orientation_records}
        added_entry_records = [
            record
            for record in confirmed_orientation
            if record["path"] not in already_selected
            and record["detected_role"] == "entry_point"
        ][: max(0, MAX_ORIENTATION_FILES - len(orientation_records))]
        if added_entry_records:
            added_items, added_skipped = await _fetch_file_batch(
                owner,
                repo,
                branch,
                [item["path"] for item in added_entry_records],
                semaphore,
                deadline,
            )
            orientation_records.extend(added_entry_records)
            items.extend(added_items)
            skipped.extend(added_skipped)

        runtime_candidates = detect_runtime_candidates(
            repo,
            candidates,
            important_files,
            confirmed_entry_points,
            items,
        )

        # Probe only a bounded set of manifest-bound or structurally plausible
        # anchor candidates. A probe becomes an anchor only after source syntax
        # or an explicit manifest binding verifies it.
        probes = anchor_probe_paths(candidates, items, runtime_candidates)
        probe_records = [
            _selection_record(
                probe["path"],
                reason=f"Primary-runtime anchor probe: {probe['reason']}.",
                role=detect_selection_role(probe["path"], confirmed_entry_points),
                selection_pass=1,
                runtime=_runtime_for_path(probe["path"], runtime_candidates),
            )
            for probe in probes
            if not any(record["path"] == probe["path"] for record in orientation_records)
        ][: max(0, MAX_FILES_TO_READ - len(orientation_records))]
        if probe_records:
            probe_items, probe_skipped = await _fetch_file_batch(
                owner,
                repo,
                branch,
                [item["path"] for item in probe_records],
                semaphore,
                deadline,
            )
            orientation_records.extend(probe_records)
            items.extend(probe_items)
            skipped.extend(probe_skipped)

        confirmed_structure = analyze_structure(folders or [], candidates, items)
        confirmed_entry_points = list(
            dict.fromkeys(
                _normalise_path(path)
                for path in confirmed_structure.get("entry_points", [])
                if _entry_candidate_rank(_normalise_path(path)) is not None
            )
        )
        runtime_candidates = detect_runtime_candidates(
            repo,
            candidates,
            important_files,
            confirmed_entry_points,
            items,
        )
        identity = build_repository_identity(
            f"{owner}/{repo}",
            items,
            known_paths,
            runtime_candidates,
        )
        anchor_imports = analyze_imports(items, known_paths=known_paths)
        anchor_model = build_repository_anchor_model(
            identity,
            items,
            known_paths,
            runtime_candidates,
            anchor_imports,
        )
        reconciled_runtime_candidates = _reconcile_runtime_candidates_with_anchors(
            runtime_candidates,
            anchor_model,
        )
        if reconciled_runtime_candidates != runtime_candidates:
            runtime_candidates = reconciled_runtime_candidates
            identity = build_repository_identity(
                f"{owner}/{repo}",
                items,
                known_paths,
                runtime_candidates,
            )
            anchor_model = build_repository_anchor_model(
                identity,
                items,
                known_paths,
                runtime_candidates,
                anchor_imports,
            )
        _apply_anchor_metadata(orientation_records, anchor_model)
        for record in orientation_records:
            runtime = _runtime_for_path(record["path"], runtime_candidates)
            record.update(
                {
                    "runtime_id": runtime.runtime_id if runtime else None,
                    "runtime_type": runtime.runtime_type if runtime else None,
                    "runtime_priority": _runtime_priority(runtime),
                    "runtime_score": runtime.score if runtime else 0,
                }
            )

        verified_entry_points = [
            record["path"]
            for record in orientation_records
            if record["detected_role"] == "entry_point"
        ]

        orientation_imports = anchor_imports
        architecture_records = _select_architecture_records(
            important_files,
            candidates,
            orientation_records,
            verified_entry_points,
            orientation_imports,
            confirmed_structure.get("project_type", ""),
            runtime_candidates,
            _repository_identity_weights(repo, items),
            anchor_model,
        )
        _apply_anchor_metadata(architecture_records, anchor_model)
        architecture_items, architecture_skipped = await _fetch_file_batch(
            owner,
            repo,
            branch,
            [item["path"] for item in architecture_records],
            semaphore,
            deadline,
        )
        items.extend(architecture_items)
        skipped.extend(architecture_skipped)

        # Architecture-pass files can themselves prove stronger public/runtime
        # anchors (for example a verified route root selected from a primary
        # runtime). Refresh the model before closure so later expansion inherits
        # those anchors instead of remaining tied to the smaller probe set.
        complete_anchor_imports = analyze_imports(items, known_paths=known_paths)
        anchor_model = build_repository_anchor_model(
            identity,
            items,
            known_paths,
            runtime_candidates,
            complete_anchor_imports,
        )
        _apply_anchor_metadata(orientation_records, anchor_model)
        _apply_anchor_metadata(architecture_records, anchor_model)

        selection_details = (
            orientation_records + architecture_records
        )[:MAX_FILES_TO_READ]
        item_by_path = {item["path"]: item for item in items}
        for detail in selection_details:
            detail["was_read"] = detail["path"] in item_by_path
        if enable_evidence_closure:
            evidence_closure = await _apply_evidence_closure(
                owner=owner,
                repo=repo,
                branch=branch,
                known_paths=known_paths,
                candidates=candidates,
                runtime_candidates=runtime_candidates,
                verified_entry_points=verified_entry_points,
                selection_details=selection_details,
                items=items,
                semaphore=semaphore,
                deadline=deadline,
                anchor_model=anchor_model,
            )
        else:
            evidence_closure = {
                "maximum_depth": 0,
                "maximum_files": 0,
                "discovered_targets": [],
                "admitted_targets": [],
                "replacements": [],
                "rejected_targets": [],
                "deferred_targets": [],
                "disabled": True,
            }

    selection_details = selection_details[:MAX_FILES_TO_READ]
    selected_paths = [item["path"] for item in selection_details]
    item_by_path = {item["path"]: item for item in items}
    ordered_items = [item_by_path[path] for path in selected_paths if path in item_by_path]
    read_paths = set(item_by_path)
    for detail in selection_details:
        detail["was_read"] = detail["path"] in read_paths
    skipped = [item for item in skipped if item.get("path") in set(selected_paths)]

    return {
        "selected_paths": selected_paths,
        "selection_details": selection_details,
        "files": ordered_items,
        "skipped": skipped,
        "runtime_candidates": _runtime_candidate_records(runtime_candidates),
        "primary_runtimes": [
            item.runtime_id for item in runtime_candidates if item.primary
        ],
        "evidence_closure": evidence_closure,
        "repository_identity": anchor_model.identity.to_dict(),
        "anchor_model": anchor_model.to_dict(),
        "_anchor_model_object": anchor_model,
    }


def _orientation_selection_record(path: str) -> dict:
    role = (
        "documentation"
        if _is_primary_documentation(path)
        else "workspace"
        if _is_workspace_manifest(path)
        else "manifest"
        if _is_manifest(path)
        else "configuration"
    )
    return _selection_record(
        path,
        reason=(
            "Canonical repository orientation document read outside the deep-code budget."
            if role == "documentation"
            else "Repository-map metadata for package, workspace, entry, and runtime declarations."
            if role in {"workspace", "manifest"}
            else "Bounded framework/runtime orientation metadata."
        ),
        role=role,
        selection_pass=0,
    )


async def _read_important_files_adaptive(
    owner: str,
    repo: str,
    branch: str,
    important_files: list[str],
    *,
    candidate_files: list[str] | set[str] | tuple[str, ...] | dict[str, int] | None,
    folders: list[str] | None,
    enable_evidence_closure: bool,
    selected_surface_id: str | None,
) -> dict:
    """Phase 8A repository-map-first adaptive evidence acquisition."""
    raw_known_paths = (
        candidate_files.keys()
        if isinstance(candidate_files, dict)
        else (candidate_files or important_files)
    )
    known_paths = {
        _normalise_path(path)
        for path in raw_known_paths
        if _normalise_path(path)
    }
    candidates = _candidate_universe(important_files, candidate_files)
    candidate_sizes = {
        _normalise_path(path): max(0, int(size or 0))
        for path, size in (candidate_files.items() if isinstance(candidate_files, dict) else [])
        if _normalise_path(path)
    }
    repository_name = f"{owner}/{repo}"
    repository_map = build_repository_map(
        repository_name,
        known_paths,
        candidate_sizes=candidate_sizes,
        folders=folders or [],
    )
    orientation_records = [
        _orientation_selection_record(path)
        for path in repository_map.orientation_candidates[:MAX_ORIENTATION_FILES]
    ]
    deadline = asyncio.get_running_loop().time() + MAX_FILE_READING_STAGE_SECONDS
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FILE_DOWNLOADS)
    skipped: list[dict] = []
    items: list[dict] = []
    orientation_bytes = 0
    deep_bytes = 0
    initial_deep_records: list[dict] = []
    anchor_completion_records: list[dict] = []
    anchor_completion_batches: list[dict] = []
    anchor_completion_attempted: dict[str, set[str]] = defaultdict(set)
    anchor_completion_planned: dict[str, int] = defaultdict(int)
    adaptive_records: list[dict] = []
    expansion_diagnostics: list[dict] = []

    async with shared_file_content_client():
        orientation_items, orientation_skipped, orientation_bytes = (
            await _fetch_paths_with_byte_budget(
                owner,
                repo,
                branch,
                [record["path"] for record in orientation_records],
                semaphore,
                deadline,
                maximum_bytes=MAX_ORIENTATION_BYTES,
                candidate_sizes=candidate_sizes,
            )
        )
        items.extend(orientation_items)
        skipped.extend(orientation_skipped)

        canonical_source = next(
            (
                record["path"]
                for record in orientation_records
                if record.get("detected_role") == "documentation"
                and record["path"] in {item["path"] for item in items}
            ),
            None,
        )
        for depth in range(1, MAX_README_INDIRECTION_DEPTH + 1):
            if not canonical_source or len(orientation_records) >= MAX_ORIENTATION_FILES:
                break
            source_item = next(
                (item for item in items if item["path"] == canonical_source), None
            )
            if not source_item:
                break
            target = discover_readme_indirection(
                canonical_source,
                str(source_item.get("content") or ""),
                known_paths,
            )
            if not target or any(record["path"] == target for record in orientation_records):
                break
            fetched, fetch_skips, orientation_bytes = await _fetch_paths_with_byte_budget(
                owner,
                repo,
                branch,
                [target],
                semaphore,
                deadline,
                maximum_bytes=MAX_ORIENTATION_BYTES,
                current_bytes=orientation_bytes,
                candidate_sizes=candidate_sizes,
            )
            skipped.extend(fetch_skips)
            if not fetched:
                break
            items.extend(fetched)
            orientation_records.append(
                _selection_record(
                    target,
                    reason=(
                        f"Canonical repository documentation resolved from {canonical_source} "
                        f"at bounded indirection depth {depth}."
                    ),
                    role="documentation",
                    selection_pass=0,
                )
            )
            canonical_source = target

        # Enrich the whole-tree map from bounded metadata, derive identity, and
        # rerank product surfaces before probing source.
        repository_map = build_repository_map(
            repository_name,
            known_paths,
            candidate_sizes=candidate_sizes,
            folders=folders or [],
            orientation_items=items,
        )
        preliminary_runtimes = _runtime_candidates_from_repository_map(repository_map)
        identity = build_repository_identity(
            repository_name, items, known_paths, preliminary_runtimes
        )
        repository_map = build_repository_map(
            repository_name,
            known_paths,
            candidate_sizes=candidate_sizes,
            folders=folders or [],
            orientation_items=items,
            repository_identity=identity,
        )

        already_orientation = {record["path"] for record in orientation_records}
        metadata_delta = [
            path
            for path in repository_map.orientation_candidates
            if path not in already_orientation
        ][: max(0, MAX_ORIENTATION_FILES - len(orientation_records))]
        if metadata_delta:
            delta_items, delta_skipped, orientation_bytes = (
                await _fetch_paths_with_byte_budget(
                    owner,
                    repo,
                    branch,
                    metadata_delta,
                    semaphore,
                    deadline,
                    maximum_bytes=MAX_ORIENTATION_BYTES,
                    current_bytes=orientation_bytes,
                    candidate_sizes=candidate_sizes,
                )
            )
            orientation_records.extend(
                _orientation_selection_record(path) for path in metadata_delta
            )
            items.extend(delta_items)
            skipped.extend(delta_skipped)
            repository_map = build_repository_map(
                repository_name,
                known_paths,
                candidate_sizes=candidate_sizes,
                folders=folders or [],
                orientation_items=items,
                repository_identity=identity,
            )
            preliminary_runtimes = _runtime_candidates_from_repository_map(repository_map)
            identity = build_repository_identity(
                repository_name, items, known_paths, preliminary_runtimes
            )
            repository_map = build_repository_map(
                repository_name,
                known_paths,
                candidate_sizes=candidate_sizes,
                folders=folders or [],
                orientation_items=items,
                repository_identity=identity,
            )

        surface_selection = derive_surface_selection(
            repository_map,
            items,
            known_paths,
            selected_surface_id=selected_surface_id,
        )
        if surface_selection.analysis_mode == "surface_selection_required":
            item_by_path = {item["path"]: item for item in items}
            for detail in orientation_records:
                detail["was_read"] = detail["path"] in item_by_path
            selected_paths = [record["path"] for record in orientation_records]
            ordered_items = [
                item_by_path[path] for path in selected_paths if path in item_by_path
            ]
            selected_set = set(selected_paths)
            return {
                "selected_paths": selected_paths,
                "selection_details": orientation_records,
                "files": ordered_items,
                "skipped": [
                    record for record in skipped if record.get("path") in selected_set
                ],
                "runtime_candidates": _runtime_candidate_records(
                    _runtime_candidates_from_repository_map(repository_map)
                ),
                "primary_runtimes": [],
                "evidence_closure": {
                    "disabled": True,
                    "reason": "Deep evidence acquisition awaits a verified product-surface choice.",
                },
                "repository_identity": identity.to_dict(),
                "repository_map": repository_map.to_dict(),
                "surface_selection": surface_selection.to_dict(),
                "adaptive_acquisition": {
                    "model": "hierarchical_repository_map_adaptive_evidence_v1",
                    "status": "awaiting_surface_selection",
                    "orientation_files_read": [item["path"] for item in ordered_items],
                    "orientation_file_count": len(ordered_items),
                    "orientation_bytes": orientation_bytes,
                    "deep_file_count": 0,
                    "deep_source_bytes": 0,
                    "total_read_files": len(ordered_items),
                    "total_selected_bytes": orientation_bytes,
                    "selected_primary_product_surfaces": [],
                },
            }
        if surface_selection.selected_surface_id:
            repository_map = scope_repository_map(
                repository_map,
                surface_selection.selected_surface_id,
            )

        runtime_candidates = _runtime_candidates_from_repository_map(repository_map)
        structure = analyze_structure(folders or [], candidates, items)
        structure_entries = [
            _normalise_path(path)
            for path in structure.get("entry_points", [])
            if _entry_candidate_rank(_normalise_path(path)) is not None
            and bool(
                (runtime := _runtime_for_path(_normalise_path(path), runtime_candidates))
                and runtime.primary
            )
        ]
        declared_entries = [
            path
            for runtime in runtime_candidates
            if runtime.primary
            for path in runtime.entry_points
            if path in known_paths
        ]
        verified_entry_points = list(dict.fromkeys(declared_entries + structure_entries))

        legacy_probes = anchor_probe_paths(candidates, items, runtime_candidates)
        explicit_manifest_anchor_paths = {
            record["path"]
            for records in manifest_anchor_bindings(items, known_paths).values()
            for record in records
        }
        python_model = build_python_package_model(known_paths, items)
        library_frontier = _python_library_frontier(known_paths, items, runtime_candidates, repository_map)
        python_probes = library_frontier['public_modules'] if library_frontier is not None else []
        probe_paths = list(
            dict.fromkeys(
                python_probes + list(repository_map.structural_anchor_candidates)
                + [
                    probe["path"]
                    for probe in legacy_probes
                    if not _is_auxiliary_evidence_path(probe["path"])
                    or probe["path"] in explicit_manifest_anchor_paths
                ]
            )
        )
        probe_paths = [
            path
            for path in probe_paths
            if bool(
                (runtime := _runtime_for_path(path, runtime_candidates))
                and runtime.primary
            ) and (library_frontier is None or candidate_sizes.get(path, 0) <= MAX_FILE_SIZE_BYTES)
        ][: min(16, INITIAL_DEEP_FILES)]
        probe_records = [
            _selection_record(
                path,
                reason="Primary product-surface structural anchor probe from the full repository map.",
                role=detect_selection_role(path, verified_entry_points),
                selection_pass=1,
                runtime=_runtime_for_path(path, runtime_candidates),
            )
            for path in probe_paths
            if path not in {record["path"] for record in orientation_records}
        ]
        probe_items, probe_skipped, deep_bytes = await _fetch_paths_with_byte_budget(
            owner,
            repo,
            branch,
            [record["path"] for record in probe_records],
            semaphore,
            deadline,
            maximum_bytes=MAX_DEEP_SOURCE_BYTES,
            candidate_sizes=candidate_sizes,
        )
        initial_deep_records.extend(probe_records)
        items.extend(probe_items)
        skipped.extend(probe_skipped)

        anchor_imports = analyze_imports(items, known_paths=known_paths)
        anchor_model = build_repository_anchor_model(
            identity, items, known_paths, runtime_candidates, anchor_imports
        )
        _apply_anchor_metadata(initial_deep_records, anchor_model)

        # A verified anchor belongs to exactly one product surface. Give every
        # still-unanchored primary surface its own small, round-robin probe
        # budget before generic role-balanced selection can consume the initial
        # allocation. Each fetched file is still required to pass the positive
        # manifest/source-syntax contracts in the anchor model.
        for completion_batch_index in range(1, MAX_ANCHOR_COMPLETION_BATCHES + 1):
            remaining_initial_budget = max(
                0, INITIAL_DEEP_FILES - len(initial_deep_records)
            )
            if remaining_initial_budget <= 0 or deep_bytes >= MAX_DEEP_SOURCE_BYTES:
                break
            candidates_by_runtime = _anchor_completion_candidates_by_runtime(
                known_paths=known_paths,
                items=items,
                runtime_candidates=runtime_candidates,
                repository_map=repository_map,
                anchor_model=anchor_model,
                attempted_by_runtime=anchor_completion_attempted,
            )
            if library_frontier is not None:
                candidates_by_runtime = {key: [p for p in paths if candidate_sizes.get(p, 0) <= MAX_FILE_SIZE_BYTES]
                                         for key, paths in candidates_by_runtime.items()}
            completion_batch = _anchor_completion_batch(
                candidates_by_runtime=candidates_by_runtime,
                runtime_candidates=runtime_candidates,
                admitted_by_runtime=anchor_completion_planned,
                maximum_files=remaining_initial_budget,
            )
            if not completion_batch:
                break
            for record in completion_batch:
                runtime_id = str(record.get("runtime_id") or "")
                anchor_completion_attempted[runtime_id].add(record["path"])
            completion_items, completion_skipped, deep_bytes = (
                await _fetch_paths_with_byte_budget(
                    owner,
                    repo,
                    branch,
                    [record["path"] for record in completion_batch],
                    semaphore,
                    deadline,
                    maximum_bytes=MAX_DEEP_SOURCE_BYTES,
                    current_bytes=deep_bytes,
                    candidate_sizes=candidate_sizes,
                )
            )
            initial_deep_records.extend(completion_batch)
            anchor_completion_records.extend(completion_batch)
            items.extend(completion_items)
            skipped.extend(completion_skipped)
            anchor_imports = analyze_imports(items, known_paths=known_paths)
            anchor_model = build_repository_anchor_model(
                identity, items, known_paths, runtime_candidates, anchor_imports
            )
            _apply_anchor_metadata(initial_deep_records, anchor_model)
            read_in_batch = {item["path"] for item in completion_items}
            anchor_completion_batches.append(
                {
                    "batch": completion_batch_index,
                    "planned_files": [record["path"] for record in completion_batch],
                    "read_files": sorted(read_in_batch),
                    "skipped_files": [
                        record.get("path") for record in completion_skipped
                    ],
                }
            )

        verified_entry_points = list(
            dict.fromkeys(list(anchor_model.primary_anchor_paths) + verified_entry_points)
        )
        for record in orientation_records + initial_deep_records:
            runtime = _runtime_for_path(record["path"], runtime_candidates)
            record.update(
                {
                    "runtime_id": runtime.runtime_id if runtime else None,
                    "runtime_type": runtime.runtime_type if runtime else None,
                    "runtime_priority": _runtime_priority(runtime),
                    "runtime_score": runtime.score if runtime else 0,
                }
            )

        architecture_records = _select_architecture_records(
            important_files,
            candidates,
            orientation_records + initial_deep_records,
            verified_entry_points,
            anchor_imports,
            f"{identity.project_kind} {identity.purpose}",
            runtime_candidates,
            _repository_identity_weights(repo, items),
            anchor_model,
            maximum_selected_files=INITIAL_DEEP_FILES,
            budgeted_selected_records=initial_deep_records,
            strict_primary_scope=bool(surface_selection.selected_surface_id),
        )
        library_frontier = _python_library_frontier(known_paths, items, runtime_candidates, repository_map)
        if library_frontier is not None:
            architecture_records = _python_frontier_records(library_frontier, orientation_records + initial_deep_records, runtime_candidates, max(0, INITIAL_DEEP_FILES - len(initial_deep_records)))
            if surface_selection.selected_surface_id:
                architecture_records = [r for r in architecture_records if r.get('runtime_priority') == 'primary']
        _apply_anchor_metadata(architecture_records, anchor_model)
        architecture_items, architecture_skipped, deep_bytes = (
            await _fetch_paths_with_byte_budget(
                owner,
                repo,
                branch,
                [record["path"] for record in architecture_records],
                semaphore,
                deadline,
                maximum_bytes=MAX_DEEP_SOURCE_BYTES,
                current_bytes=deep_bytes,
                candidate_sizes=candidate_sizes,
                structural_paths={r["path"] for r in architecture_records if r.get("structural_verified")},
                package_model=python_model,
            )
        )
        initial_deep_records.extend(architecture_records)
        items.extend(architecture_items)
        skipped.extend(architecture_skipped)

        complete_imports = analyze_imports(items, known_paths=known_paths)
        anchor_model = build_repository_anchor_model(
            identity, items, known_paths, runtime_candidates, complete_imports
        )
        _apply_anchor_metadata(initial_deep_records, anchor_model)
        selection_details = orientation_records + initial_deep_records
        item_by_path = {item["path"]: item for item in items}
        for detail in selection_details:
            detail["was_read"] = detail["path"] in item_by_path

        closure_reserve = 0 if library_frontier is not None else 4
        batch_limit = MAX_DEEP_FILES if library_frontier is not None else MAX_ADAPTIVE_EXPANSION_BATCHES
        for batch_index in range(1, batch_limit + 1):
            deep_count = len(initial_deep_records) + len(adaptive_records)
            if (
                deep_count >= MAX_DEEP_FILES - closure_reserve
                or deep_bytes >= MAX_DEEP_SOURCE_BYTES
            ):
                break
            expansion, batch_diagnostics = _adaptive_expansion_records(
                candidates=candidates,
                candidate_sizes=candidate_sizes,
                selection_details=selection_details,
                items=items,
                runtime_candidates=runtime_candidates,
                verified_entry_points=verified_entry_points,
                anchor_model=anchor_model,
                repository_map=repository_map,
                identity_kind=identity.project_kind,
            )
            if surface_selection.selected_surface_id:
                expansion = [
                    record
                    for record in expansion
                    if bool(
                        (
                            runtime := _runtime_for_path(
                                record["path"], runtime_candidates
                            )
                        )
                        and runtime.primary
                    )
                ]
            expansion = expansion[: max(0, MAX_DEEP_FILES - closure_reserve - deep_count)]
            batch_diagnostics.update(
                {
                    "batch": batch_index,
                    "planned_files": [record["path"] for record in expansion],
                }
            )
            if not expansion:
                expansion_diagnostics.append(batch_diagnostics)
                break
            expanded_items, expanded_skipped, deep_bytes = (
                await _fetch_paths_with_byte_budget(
                    owner,
                    repo,
                    branch,
                    [record["path"] for record in expansion],
                    semaphore,
                    deadline,
                    maximum_bytes=MAX_DEEP_SOURCE_BYTES,
                    current_bytes=deep_bytes,
                    candidate_sizes=candidate_sizes,
                    structural_paths={r["path"] for r in expansion if r.get("structural_verified")},
                    package_model=python_model,
                )
            )
            skipped.extend(expanded_skipped)
            adaptive_records.extend(expansion)
            selection_details.extend(expansion)
            if not expanded_items:
                expansion_diagnostics.append(batch_diagnostics)
                if asyncio.get_running_loop().time() >= deadline:
                    break
                continue
            items.extend(expanded_items)
            complete_imports = analyze_imports(items, known_paths=known_paths)
            anchor_model = build_repository_anchor_model(
                identity, items, known_paths, runtime_candidates, complete_imports
            )
            _apply_anchor_metadata(adaptive_records, anchor_model)
            item_by_path = {item["path"]: item for item in items}
            for detail in selection_details:
                detail["was_read"] = detail["path"] in item_by_path
            batch_diagnostics["read_files"] = [item["path"] for item in expanded_items]
            expansion_diagnostics.append(batch_diagnostics)

        if enable_evidence_closure:
            evidence_closure = await _apply_evidence_closure(
                owner=owner,
                repo=repo,
                branch=branch,
                known_paths=known_paths,
                candidates=candidates,
                runtime_candidates=runtime_candidates,
                verified_entry_points=verified_entry_points,
                selection_details=selection_details,
                items=items,
                semaphore=semaphore,
                deadline=deadline,
                anchor_model=anchor_model,
                maximum_source_bytes=MAX_DEEP_SOURCE_BYTES,
                current_source_bytes=deep_bytes,
                strict_primary_scope=bool(surface_selection.selected_surface_id),
            )
            deep_bytes = int(evidence_closure.get("source_bytes_after", deep_bytes))
        else:
            evidence_closure = {
                "maximum_depth": 0,
                "maximum_files": 0,
                "discovered_targets": [],
                "admitted_targets": [],
                "replacements": [],
                "rejected_targets": [],
                "deferred_targets": [],
                "disabled": True,
            }

    orientation_details = selection_details[: len(orientation_records)]
    if surface_selection.selected_surface_id:
        canonical_document_path = identity.canonical_document_path
        orientation_details = [
            detail
            for detail in orientation_details
            if detail["path"].count("/") == 0
            or detail["path"] == canonical_document_path
            or bool(
                (
                    runtime := _runtime_for_path(detail["path"], runtime_candidates)
                )
                and runtime.primary
            )
        ]
    deep_details = selection_details[len(orientation_records) :][:MAX_DEEP_FILES]
    selection_details = orientation_details[:MAX_ORIENTATION_FILES] + deep_details
    item_by_path = {item["path"]: item for item in items}
    selected_paths = [record["path"] for record in selection_details]
    ordered_items = [item_by_path[path] for path in selected_paths if path in item_by_path]
    read_paths = set(item_by_path)
    for detail in selection_details:
        detail["was_read"] = detail["path"] in read_paths
    selected_set = set(selected_paths)
    skipped = [record for record in skipped if record.get("path") in selected_set]

    expected_roles = _applicable_selection_roles(
        identity.project_kind, candidates, runtime_candidates, verified_entry_points
    )
    read_roles: dict[str, set[str]] = defaultdict(set)
    for detail in selection_details:
        if detail.get("was_read") and detail.get("runtime_id"):
            read_roles[str(detail["runtime_id"])].add(
                str(detail.get("detected_role") or "other")
            )
    unresolved = {
        runtime_id: sorted(roles - read_roles.get(runtime_id, set()))
        for runtime_id, roles in expected_roles.items()
        if roles - read_roles.get(runtime_id, set())
    }
    read_deep = [detail for detail in deep_details if detail.get("was_read")]
    primary_deep = [
        detail for detail in read_deep if detail.get("runtime_priority") == "primary"
    ]
    auxiliary_deep = [
        detail
        for detail in read_deep
        if detail.get("runtime_priority") == "auxiliary"
        or _is_auxiliary_evidence_path(detail["path"])
    ]
    primary_surface_allocation: list[dict] = []
    anchor_completion_surface_statuses: list[dict] = []
    for surface in repository_map.primary_surfaces:
        runtime_id = f"runtime:{surface.root}"
        surface_details = [
            detail
            for detail in read_deep
            if detail.get("runtime_id") == runtime_id
        ]
        surface_paths = {detail["path"] for detail in surface_details}
        surface_bytes = sum(
            int(item_by_path[path].get("size") or len(str(item_by_path[path].get("content") or "").encode("utf-8")))
            for path in surface_paths
            if path in item_by_path
        )
        surface_anchor_paths = [
            anchor.path
            for anchor in anchor_model.anchors
            if anchor.primary and anchor.runtime_id == runtime_id
        ]
        primary_surface_allocation.append(
            {
                "surface_id": surface.node_id,
                "runtime_id": runtime_id,
                "root": surface.root,
                "kind": surface.kind,
                "score": surface.score,
                "deep_files": sorted(surface_paths),
                "deep_file_count": len(surface_paths),
                "deep_source_bytes": surface_bytes,
                "deep_budget_percentage": round(
                    100 * len(surface_paths) / max(1, len(read_deep)), 2
                ),
                "structural_anchors": sorted(surface_anchor_paths),
                "roles_covered": sorted(read_roles.get(runtime_id, set())),
                "unresolved_roles": unresolved.get(runtime_id, []),
            }
        )
        completion_paths = sorted(
            record["path"]
            for record in anchor_completion_records
            if record.get("runtime_id") == runtime_id and record.get("was_read")
        )
        attempted_paths = sorted(anchor_completion_attempted.get(runtime_id, set()))
        anchor_completion_surface_statuses.append(
            {
                "surface_id": surface.node_id,
                "runtime_id": runtime_id,
                "root": surface.root,
                "status": "verified" if surface_anchor_paths else "unanchored",
                "verified_anchor_paths": sorted(surface_anchor_paths),
                "files_added": completion_paths,
                "files_added_count": len(completion_paths),
                "candidates_attempted": attempted_paths,
                "reason": (
                    "Positive manifest binding or source syntax verified an anchor owned by this surface."
                    if surface_anchor_paths
                    else "No positive structural anchor contract was verified within the bounded per-surface probe budget."
                ),
            }
        )
    orientation_path_set = {record["path"] for record in orientation_details}
    acquisition = {
        "model": "hierarchical_repository_map_adaptive_evidence_v1",
        "bounds": {
            "maximum_orientation_files": MAX_ORIENTATION_FILES,
            "maximum_orientation_bytes": MAX_ORIENTATION_BYTES,
            "initial_deep_files": INITIAL_DEEP_FILES,
            "adaptive_batch_files": ADAPTIVE_EXPANSION_BATCH_FILES,
            "maximum_adaptive_batches": MAX_ADAPTIVE_EXPANSION_BATCHES,
            "maximum_deep_files": MAX_DEEP_FILES,
            "maximum_deep_source_bytes": MAX_DEEP_SOURCE_BYTES,
            "maximum_anchor_completion_batches": MAX_ANCHOR_COMPLETION_BATCHES,
            "maximum_anchor_completion_files_per_surface": MAX_ANCHOR_COMPLETION_FILES_PER_SURFACE,
        },
        "canonical_identity_source": identity.canonical_document_path,
        "repository_kind": identity.project_kind,
        "selected_primary_product_surfaces": list(repository_map.primary_surface_ids),
        "secondary_supporting_surfaces": list(repository_map.secondary_surface_ids),
        "auxiliary_tooling_surfaces": list(repository_map.auxiliary_surface_ids),
        "surface_uncertainties": [dict(item) for item in repository_map.surface_uncertainties],
        "surface_selection": surface_selection.to_dict(),
        "primary_surface_allocation": primary_surface_allocation,
        "anchor_completion": {
            "model": "independent_primary_surface_structural_anchor_completion_v1",
            "surface_statuses": anchor_completion_surface_statuses,
            "files_read": sorted(
                record["path"]
                for record in anchor_completion_records
                if record.get("was_read")
            ),
            "batches": anchor_completion_batches,
        },
        "rejected_high_scoring_surfaces": [
            {
                "id": node.node_id,
                "root": node.root,
                "kind": node.kind,
                "score": node.score,
                "reasons": list(
                    dict.fromkeys(node.score_reasons + node.rejection_reasons)
                ),
            }
            for node in repository_map.packages
            if not node.primary
        ][:8],
        "structural_anchors": list(anchor_model.primary_anchor_paths),
        "orientation_files_read": [
            item["path"] for item in ordered_items if item["path"] in orientation_path_set
        ],
        "orientation_file_count": sum(
            bool(detail.get("was_read")) for detail in orientation_details
        ),
        "orientation_bytes": orientation_bytes,
        "initial_deep_files": [
            record["path"] for record in initial_deep_records if record.get("was_read")
        ],
        "adaptive_expansion_files": [
            record["path"] for record in adaptive_records if record.get("was_read")
        ],
        "adaptive_batches": expansion_diagnostics,
        "deep_file_count": len(read_deep),
        "deep_source_bytes": deep_bytes,
        "total_read_files": len(ordered_items),
        "total_selected_bytes": orientation_bytes + deep_bytes,
        "primary_runtime_deep_percentage": round(
            100 * len(primary_deep) / max(1, len(read_deep)), 2
        ),
        "auxiliary_file_rate": round(
            len(auxiliary_deep) / max(1, len(read_deep)), 4
        ),
        "unresolved_primary_surfaces": unresolved,
    }
    return {
        "selected_paths": selected_paths,
        "selection_details": selection_details,
        "files": ordered_items,
        "skipped": skipped,
        "runtime_candidates": _runtime_candidate_records(runtime_candidates),
        "primary_runtimes": [
            item.runtime_id for item in runtime_candidates if item.primary
        ],
        "evidence_closure": evidence_closure,
        "repository_identity": anchor_model.identity.to_dict(),
        "anchor_model": anchor_model.to_dict(),
        "repository_map": repository_map.to_dict(),
        "surface_selection": surface_selection.to_dict(),
        "adaptive_acquisition": acquisition,
        "python_package_model": python_model.to_dict(),
        "python_acquisition": _python_library_frontier(known_paths, ordered_items, runtime_candidates, repository_map) or {},
        "_anchor_model_object": anchor_model,
    }
