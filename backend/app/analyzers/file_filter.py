"""Filter and summarise a GitHub file tree."""

from __future__ import annotations

IGNORED_PATTERNS: set[str] = {
    ".git",
    ".next",
    ".turbo",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "generated",
    "htmlcov",
    "node_modules",
    "target",
    "vendor",
    "venv",
}

IMPORTANT_EXACT_NAMES: set[str] = {
    ".dockerignore",
    ".eslintrc",
    ".eslintrc.cjs",
    ".eslintrc.js",
    ".eslintrc.json",
    ".prettierrc",
    "angular.json",
    "build.gradle",
    "cargo.toml",
    "composer.json",
    "dockerfile",
    "go.mod",
    "gradle.properties",
    "manage.py",
    "package-lock.json",
    "package.json",
    "pipfile",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "tsconfig.json",
    "yarn.lock",
}

IMPORTANT_PREFIXES: tuple[str, ...] = (
    "docker-compose.",
    "next.config.",
    "postcss.config.",
    "tailwind.config.",
    "vite.config.",
    "webpack.config.",
)

LOW_VALUE_LOCKFILES: set[str] = {
    "cargo.lock",
    "go.sum",
    "package-lock.json",
    "pnpm-lock.yaml",
    "poetry.lock",
    "yarn.lock",
}

PRIMARY_MANIFESTS: set[str] = {
    "angular.json",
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

PUBLIC_API_BASENAMES: set[str] = {
    "__init__.py",
    "api.py",
    "client.py",
    "clients.py",
    "session.py",
    "sessions.py",
    "core.py",
    "models.py",
    "model.py",
    "schemas.py",
    "schema.py",
    "types.py",
    "adapters.py",
    "adapter.py",
    "transport.py",
    "transports.py",
    "service.py",
    "services.py",
    "exceptions.py",
    "utils.py",
}

LOW_VALUE_PARTS: set[str] = {
    "cert",
    "certs",
    "certificate",
    "certificates",
    "fixtures",
    "snapshot",
    "snapshots",
}

ENTRY_POINT_PATTERNS: tuple[str, ...] = (
    "app/main.",
    "app/page.",
    "cmd/",
    "index.",
    "main.",
    "pages/index.",
    "server.",
    "src/app.",
    "src/app/",
    "src/index.",
    "src/main.",
    "src/server.",
)

SOURCE_DIRS: set[str] = {
    "app",
    "backend",
    "client",
    "components",
    "frontend",
    "lib",
    "pages",
    "src",
}

CORE_DIRS: set[str] = {
    "api",
    "controllers",
    "models",
    "routes",
    "schemas",
    "services",
    "utils",
}

TEST_DIRS: set[str] = {
    "__tests__",
    "spec",
    "test",
    "tests",
}

IMPORTANT_EXTENSIONS: set[str] = {
    ".cjs",
    ".css",
    ".go",
    ".html",
    ".java",
    ".js",
    ".jsx",
    ".md",
    ".mjs",
    ".mts",
    ".py",
    ".rs",
    ".tsx",
    ".ts",
    ".yaml",
    ".yml",
}

MAX_IMPORTANT_FILES = 120


def _normalise_path(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _path_parts(path: str) -> list[str]:
    return [part.lower() for part in _normalise_path(path).split("/") if part]


def _basename(path: str) -> str:
    parts = _path_parts(path)
    return parts[-1] if parts else ""


def _extension(path: str) -> str:
    basename = _basename(path)
    dot = basename.rfind(".")
    return basename[dot:] if dot >= 0 else ""


def _is_ignored(path: str) -> bool:
    return any(part in IGNORED_PATTERNS for part in _path_parts(path))


def _is_low_value_support_path(parts: list[str]) -> bool:
    return any(part in LOW_VALUE_PARTS for part in parts)


def _is_root_path(parts: list[str]) -> bool:
    return len(parts) == 1


def _is_primary_manifest(path: str, parts: list[str], basename: str) -> bool:
    if basename not in PRIMARY_MANIFESTS:
        return False
    if _is_low_value_support_path(parts) or _is_example_or_fixture(parts):
        return False
    if parts and parts[0] in {"docs", "test", "tests", "__tests__"}:
        return False
    return True


def _is_example_or_fixture(parts: list[str]) -> bool:
    low_value_parts = {
        "demo", "demos", "example", "examples", "fixture", "fixtures",
        ".fixtures", "__fixtures__", "__utils__", "playground", "sample", "samples", "snapshot", "snapshots",
        "benchmark", "benchmarks", "ecosystem-e2e", "integrated-benchmark",
        "micro-benchmark", "registry-mock", "pnpr",
    }
    return any(
        part in low_value_parts
        or part.startswith(("template-", "template_", "example-", "fixture-", "playground-"))
        for part in parts
    )


def _is_python_public_surface(path: str, parts: list[str], basename: str) -> bool:
    if basename not in PUBLIC_API_BASENAMES or _extension(path) != ".py":
        return False
    if _is_low_value_support_path(parts) or _is_example_or_fixture(parts):
        return False
    if any(part in TEST_DIRS for part in parts):
        return False

    if parts[:1] == ["src"] and len(parts) >= 3 and basename != "__init__.py":
        return True

    if len(parts) == 2 and parts[0] not in {"docs", ".github"} and basename != "__init__.py":
        return True

    if basename == "__init__.py" and parts[:1] == ["src"] and len(parts) == 3:
        return True

    return False


def _public_surface_score(basename: str) -> int:
    if basename == "__init__.py":
        return 82
    if basename in {"api.py", "client.py", "clients.py"}:
        return 91
    if basename in {"session.py", "sessions.py", "core.py"}:
        return 90
    if basename in {"models.py", "model.py", "schemas.py", "schema.py", "types.py"}:
        return 87
    if basename in {"adapters.py", "adapter.py", "transport.py", "transports.py"}:
        return 86
    if basename in {"service.py", "services.py"}:
        return 85
    if basename in {"exceptions.py", "utils.py"}:
        return 78
    return 76


def _matches_entry_point(path: str) -> bool:
    lowered = _normalise_path(path).lower()
    basename = _basename(path)
    parts = _path_parts(path)
    if _is_example_or_fixture(parts) or any(part in TEST_DIRS for part in parts):
        return False
    if basename in {
        "app.py", "asgi.py", "cli.py", "cli.ts", "cli.js", "main.py",
        "main.ts", "main.tsx", "main.js", "main.jsx", "main.rs", "manage.py",
        "server.py", "server.ts", "server.js", "wsgi.py",
    }:
        return True
    if basename in {"page.tsx", "page.ts", "layout.tsx", "layout.ts", "route.ts", "route.js"}:
        return any(part in {"app", "pages"} for part in parts)
    if lowered.endswith(("/src/node/index.ts", "/src/node/cli.ts", "/src/bin/main.rs")):
        return True
    if _is_python_public_surface(path, parts, basename):
        return True
    return any(lowered == pattern.rstrip(".") or lowered.startswith(pattern) for pattern in ENTRY_POINT_PATTERNS)


def _manifest_score(parts: list[str]) -> int:
    if _is_example_or_fixture(parts):
        return 36
    if len(parts) == 1:
        return 96
    if len(parts) == 2 and parts[0] in {"backend", "frontend", "client", "server", "web", "api"}:
        return 91
    if len(parts) <= 3:
        return 79
    return 66


def _config_score(parts: list[str]) -> int:
    if _is_example_or_fixture(parts):
        return 34
    if len(parts) == 1:
        return 90
    if len(parts) == 2 and parts[0] in {"backend", "frontend", "client", "server", "web", "api"}:
        return 84
    return 62


def _importance_score(path: str) -> int:
    """Return a bounded multi-signal score for globally ranked first-pass review."""
    path = _normalise_path(path)
    lowered = path.lower()
    parts = _path_parts(path)
    basename = _basename(path)

    if not path or _is_ignored(path):
        return 0
    if basename.endswith((".min.js", ".min.css", ".map")):
        return 0

    if _is_low_value_support_path(parts):
        if basename.startswith("readme"):
            return 34
        if _extension(path) in IMPORTANT_EXTENSIONS:
            return 28
        return 0

    if basename.startswith("readme"):
        if len(parts) == 1:
            return 100
        if _is_example_or_fixture(parts):
            return 32
        return 77 if len(parts) <= 3 else 64

    if _is_primary_manifest(path, parts, basename):
        return _manifest_score(parts)

    if basename in LOW_VALUE_LOCKFILES:
        return 0
    if basename in {".dockerignore", ".eslintignore", ".prettierignore", ".prettierrc"}:
        return 0

    if basename in {"pnpm-workspace.yaml", "turbo.json", "nx.json", "lerna.json"}:
        return 94 if len(parts) == 1 else 72

    if basename in IMPORTANT_EXACT_NAMES:
        return _config_score(parts)

    if any(basename.startswith(prefix) for prefix in IMPORTANT_PREFIXES):
        return _config_score(parts)

    if lowered.startswith(".github/workflows/"):
        return 42

    if parts and parts[0] == "docs":
        if basename in {"index.md", "index.mdx", "index.rst", "quickstart.md", "quickstart.rst"}:
            return 66
        return 50 if _extension(path) in {".md", ".mdx", ".rst"} else 34

    if _matches_entry_point(path):
        return _public_surface_score(basename) if _is_python_public_surface(path, parts, basename) else 93

    if basename in {"urls.py", "routes.py", "router.py", "app.module.ts"}:
        return 88

    if basename in {"models.py", "schema.py", "schemas.py", "service.py", "services.py"}:
        return 85

    if any(part in TEST_DIRS for part in parts):
        if basename == "__init__.py":
            return 28
        return 48

    if any(part in CORE_DIRS for part in parts):
        return 82 if not _is_example_or_fixture(parts) else 38

    if any(part in SOURCE_DIRS for part in parts):
        return 78 if _extension(path) in IMPORTANT_EXTENSIONS and not _is_example_or_fixture(parts) else 34

    if any(part in TEST_DIRS for part in parts):
        if basename == "__init__.py":
            return 28
        return 48

    if "requirements" in parts and _extension(path) == ".txt":
        return 89 if basename in {"base.txt", "common.txt", "prod.txt", "production.txt"} else 70

    return 0


def importance_signals(path: str) -> list[str]:
    """Expose the deterministic signals used to explain an importance rank."""
    normalized = _normalise_path(path)
    parts = _path_parts(normalized)
    basename = _basename(normalized)
    signals: list[str] = []
    if basename.startswith("readme"):
        signals.append("root_documentation" if len(parts) == 1 else "nested_documentation")
    if _is_primary_manifest(normalized, parts, basename):
        signals.append("primary_manifest" if len(parts) <= 2 else "package_manifest")
    if basename in {"pnpm-workspace.yaml", "turbo.json", "nx.json", "lerna.json"}:
        signals.append("workspace_manifest")
    if _matches_entry_point(normalized):
        signals.append("entry_point")
    if basename in {"page.tsx", "page.ts", "route.ts", "route.js", "urls.py", "routes.py", "router.py"}:
        signals.append("framework_route")
    if any(part in {"api", "controllers", "routes"} for part in parts):
        signals.append("api_boundary")
    if any(part in {"models", "schemas", "migrations", "database", "db"} for part in parts):
        signals.append("data_role")
    if any(part in {"auth", "authentication"} for part in parts) or "auth" in basename:
        signals.append("authentication_role")
    if any(part in {"service", "services", "core"} for part in parts):
        signals.append("core_service")
    if any(part in TEST_DIRS for part in parts):
        signals.append("test_relationship")
    if any(basename.startswith(prefix) for prefix in IMPORTANT_PREFIXES) or "config" in basename:
        signals.append("configuration_role")
    return list(dict.fromkeys(signals or ["source_location"]))


def importance_evidence(
    path: str,
    *,
    was_read: bool,
    internal_dependents: int = 0,
    internal_imports: int = 0,
) -> dict:
    signals = importance_signals(path)
    if internal_dependents:
        signals.append("high_internal_connectivity" if internal_dependents >= 2 else "internal_dependent")
    if internal_imports:
        signals.append("internal_imports")
    score = _importance_score(path) + min(internal_dependents * 4, 12) + min(internal_imports * 2, 6)
    if was_read:
        signals.append("file_read")
    grounding = "strong" if was_read and len(signals) >= 2 else "partial" if signals else "insufficient"
    reason_signal = signals[0].replace("_", " ")
    return {
        "path": _normalise_path(path),
        "reason": f"Selected from verified repository evidence for its {reason_signal} signal.",
        "signals": list(dict.fromkeys(signals)),
        "was_read": was_read,
        "grounding": grounding,
        "score": min(score, 120),
    }


def _is_important(path: str) -> bool:
    return _importance_score(path) > 0


def filter_tree(tree_items: list[dict]) -> dict:
    """Process raw GitHub tree items and return a file-tree summary."""
    folders: set[str] = set()
    scored_files: list[tuple[int, str]] = []
    ignored_count = 0
    analyzed_paths: list[str] = []

    for item in tree_items:
        path: str = _normalise_path(item.get("path", ""))
        kind: str = item.get("type", "")

        if not path:
            continue

        if _is_ignored(path):
            if kind == "blob":
                ignored_count += 1
            continue

        if kind == "tree":
            depth = path.count("/")
            if depth <= 1:
                folders.add(path)
            continue

        if kind != "blob":
            continue

        analyzed_paths.append(path)
        score = _importance_score(path)
        if score > 0:
            scored_files.append((score, path))

    scored_files.sort(key=lambda item: (-item[0], item[1].count("/"), item[1].lower()))
    important_files = [path for _, path in scored_files[:MAX_IMPORTANT_FILES]]

    return {
        "total_files": sum(1 for i in tree_items if i.get("type") == "blob"),
        "analyzed_files": len(analyzed_paths),
        "ignored_files_count": ignored_count,
        "folders": sorted(folders),
        "important_files": important_files,
    }
