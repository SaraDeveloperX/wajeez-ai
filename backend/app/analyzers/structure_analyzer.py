"""Deterministic project-structure analysis from file tree and file contents."""

from __future__ import annotations

import json

_FOLDER_PURPOSE: dict[str, str] = {
    "app": "Application routes and pages",
    "pages": "Page routes",
    "components": "Reusable UI components",
    "lib": "Shared utilities and helpers",
    "api": "API routes",
    "services": "Business logic and external service integrations",
    "models": "Data models",
    "hooks": "React hooks",
    "utils": "Utility functions",
    "public": "Static assets",
    "styles": "Styling files",
    "tests": "Test files",
    "__tests__": "Test files",
    "test": "Test files",
    "docs": "Documentation",
    "scripts": "Automation or developer scripts",
    "src": "Source code",
    "config": "Configuration files",
    "assets": "Static assets and media",
    "middleware": "Middleware logic",
    "schemas": "Data schemas and validation",
    "analyzers": "Analysis modules",
    "routes": "Route handlers",
    "controllers": "Request controllers",
    "views": "View templates or handlers",
    "templates": "HTML or email templates",
    "migrations": "Database migrations",
    "fixtures": "Test fixtures and seed data",
}

_ENTRY_PATTERNS: tuple[str, ...] = (
    "app/page.",
    "pages/index.",
    "src/main.",
    "src/App.",
    "main.py",
    "app/main.py",
    "index.js",
    "index.ts",
    "index.tsx",
    "src/index.",
    "manage.py",
)

_PYTHON_PUBLIC_API_BASENAMES: set[str] = {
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

_TEST_PATH_PARTS: set[str] = {"test", "tests", "__tests__", "spec"}
_SUPPORT_PATH_PARTS: set[str] = {"cert", "certs", "fixtures", "docs", ".github"}


def _path_parts(path: str) -> list[str]:
    return [part for part in path.replace("\\", "/").strip("/").split("/") if part]


def _basename(path: str) -> str:
    parts = _path_parts(path)
    return parts[-1] if parts else ""


def _is_python_public_surface(path: str) -> bool:
    parts = _path_parts(path)
    lowered_parts = [part.lower() for part in parts]
    basename = _basename(path).lower()

    if basename not in _PYTHON_PUBLIC_API_BASENAMES:
        return False
    if any(part in _TEST_PATH_PARTS or part in _SUPPORT_PATH_PARTS for part in lowered_parts):
        return False

    return (lowered_parts[:1] == ["src"] and len(parts) >= 3) or len(parts) == 2


def _public_surface_rank(path: str) -> tuple[int, int, str]:
    basename = _basename(path).lower()
    order = {
        "__init__.py": 0,
        "api.py": 1,
        "client.py": 2,
        "clients.py": 3,
        "session.py": 4,
        "sessions.py": 5,
        "core.py": 6,
        "models.py": 7,
        "model.py": 8,
        "schemas.py": 9,
        "schema.py": 10,
        "types.py": 11,
        "adapters.py": 12,
        "adapter.py": 13,
        "transport.py": 14,
        "transports.py": 15,
        "exceptions.py": 16,
        "utils.py": 17,
    }
    return (order.get(basename, 99), path.count("/"), path.lower())


def _detect_project_type(
    important_files: list[str],
    files_content: list[dict],
) -> str:
    """Detect project type from file names and content."""
    basenames = {p.rsplit("/", 1)[-1] for p in important_files}

    pkg_json_deps: set[str] = set()
    python_deps_lower = ""

    for item in files_content:
        path = item.get("path", "")
        content = item.get("content") or item.get("content_preview", "")
        basename = path.rsplit("/", 1)[-1]

        if basename == "package.json":
            try:
                data = json.loads(content)
                for key in ("dependencies", "devDependencies"):
                    deps = data.get(key)
                    if isinstance(deps, dict):
                        pkg_json_deps.update(deps.keys())
            except (json.JSONDecodeError, ValueError):
                pass
        elif basename in ("requirements.txt", "pyproject.toml"):
            python_deps_lower += " " + content.lower()

    if "next" in pkg_json_deps:
        return "Next.js application"
    if any(b.startswith("next.config") for b in basenames):
        return "Next.js application"

    if "nuxt" in pkg_json_deps:
        return "Nuxt application"

    if "vite" in pkg_json_deps:
        return "Vite application"
    if any(b.startswith("vite.config") for b in basenames):
        return "Vite application"

    if "react" in pkg_json_deps and "next" not in pkg_json_deps:
        return "React application"

    if "vue" in pkg_json_deps and "nuxt" not in pkg_json_deps:
        return "Vue application"

    if "@angular/core" in pkg_json_deps:
        return "Angular application"

    if "express" in pkg_json_deps:
        return "Express backend"

    if "@nestjs/core" in pkg_json_deps:
        return "NestJS backend"

    if "fastapi" in python_deps_lower:
        return "FastAPI backend"
    if "django" in python_deps_lower:
        return "Django backend"
    if "flask" in python_deps_lower:
        return "Flask backend"

    if "package.json" in basenames:
        return "Node.js project"

    if "requirements.txt" in basenames or "pyproject.toml" in basenames:
        if any(_is_python_public_surface(path) for path in important_files):
            return "Python library"
        return "Python project"

    return "Unknown / General repository"


def _label_folders(
    folders: list[str],
    important_files: list[str],
) -> list[dict]:
    """Label folders with purpose descriptions and file counts."""
    folder_file_counts: dict[str, int] = {}
    for path in important_files:
        parts = path.split("/")
        if len(parts) > 1:
            top = parts[0]
            folder_file_counts[top] = folder_file_counts.get(top, 0) + 1

    result: list[dict] = []
    seen: set[str] = set()

    for folder in folders:
        leaf = folder.rsplit("/", 1)[-1]
        if leaf in seen:
            continue
        seen.add(leaf)

        purpose = _FOLDER_PURPOSE.get(leaf, "Project folder")
        file_count = folder_file_counts.get(folder.split("/")[0], 0)

        result.append(
            {
                "name": folder,
                "purpose": purpose,
                "file_count": file_count,
            }
        )

    return result


def _is_non_core_entry(path: str) -> bool:
    parts = [part.lower() for part in _path_parts(path)]
    basename = _basename(path).lower()
    return (
        any(
            part in _TEST_PATH_PARTS
            or part in {"demo", "demos", "example", "examples", "fixture", "fixtures", ".fixtures", "__fixtures__", "__utils__", "playground", "sample", "samples", "benchmark", "benchmarks", "static", "assets", "public", "pnpr"}
            or part.startswith(("template-", "example-", "fixture-"))
            for part in parts
        )
        or ".spec." in basename
        or ".test." in basename
    )


def _entry_rank(path: str) -> tuple[int, int, str] | None:
    normalized = path.replace("\\", "/").strip("/")
    lowered = normalized.lower()
    parts = _path_parts(normalized)
    basename = _basename(normalized).lower()
    if _is_non_core_entry(normalized):
        return None
    if lowered in {"app/layout.tsx", "app/layout.jsx", "app/page.tsx", "app/page.jsx", "manage.py"}:
        return (0, len(parts), lowered)
    if basename in {"wsgi.py", "asgi.py", "server.py", "server.ts", "server.js", "__main__.py"}:
        return (1, len(parts), lowered)
    if basename in {"main.py", "main.ts", "main.tsx", "main.js", "main.jsx", "main.rs"} and (
        len(parts) == 1 or (len(parts) >= 2 and parts[-2].lower() in {"src", "app"})
    ):
        return (1, len(parts), lowered)
    if lowered.endswith(("/src/node/index.ts", "/src/node/cli.ts", "/src/bin/main.rs")):
        return (2, len(parts), lowered)
    if basename in {"app.module.ts"}:
        return (2, len(parts), lowered)
    if basename in {"page.tsx", "page.jsx"} and parts[:1] == ["app"]:
        return (3, len(parts), lowered)
    if basename in {"layout.tsx", "layout.jsx"} and parts[:1] == ["app"]:
        return (4, len(parts), lowered)
    if basename in {"cli.py", "cli.ts", "cli.js"}:
        return (5, len(parts), lowered)
    return None


def _detect_entry_points(important_files: list[str], project_type: str) -> list[str]:
    """Find verified runtime entries without promoting tests, templates, or examples."""
    entries: list[str] = []
    seen: set[str] = set()
    ranked_entries = sorted(
        ((rank, path) for path in important_files if (rank := _entry_rank(path)) is not None),
        key=lambda item: item[0],
    )
    for _rank, path in ranked_entries[:12]:
        if path not in seen:
            entries.append(path)
            seen.add(path)

    if "python library" in project_type.lower():
        public_surfaces = sorted(
            [path for path in important_files if _is_python_public_surface(path)],
            key=_public_surface_rank,
        )
        for path in public_surfaces[:8]:
            if path not in seen:
                entries.append(path)
                seen.add(path)
    return entries


def analyze_structure(
    folders: list[str],
    important_files: list[str],
    files_content: list[dict],
) -> dict:
    """Analyse project structure and return a summary."""
    project_type = _detect_project_type(important_files, files_content)
    return {
        "project_type": project_type,
        "main_folders": _label_folders(folders, important_files),
        "entry_points": _detect_entry_points(important_files, project_type),
    }
