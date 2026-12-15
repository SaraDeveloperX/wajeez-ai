"""Generate a guided reading path from repository structure signals."""

from __future__ import annotations

from collections.abc import Callable
import os

MAX_FILES_PER_STEP = 6
DEFAULT_START_HERE_FILES = 5
MAX_START_HERE_FILES = 6
OVERVIEW_DOC_BASENAMES = {
    "index.md",
    "index.mdx",
    "index.rst",
    "quickstart.md",
    "quickstart.mdx",
    "quickstart.rst",
    "getting-started.md",
    "getting-started.mdx",
    "getting-started.rst",
    "getting_started.md",
    "getting_started.mdx",
    "getting_started.rst",
    "usage.md",
    "usage.mdx",
    "usage.rst",
}
SUPPORT_DOC_PARTS = {
    "_static",
    "_templates",
    "_themes",
    "cert",
    "certs",
    "fixtures",
    "fixture",
    "requirements",
}
EXAMPLE_PARTS = {"demo", "demos", "example", "examples", "sample", "samples"}
PYTHON_CORE_BASENAME_RANK = {
    "__init__.py": 0,
    "app.py": 1,
    "core.py": 2,
    "api.py": 3,
    "client.py": 4,
    "clients.py": 5,
    "session.py": 6,
    "sessions.py": 7,
    "blueprints.py": 8,
    "routing.py": 9,
    "wrappers.py": 10,
    "ctx.py": 11,
    "config.py": 12,
    "cli.py": 13,
    "testing.py": 14,
    "models.py": 15,
    "schemas.py": 16,
}


def _normalise(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _parts(path: str) -> list[str]:
    return [part.lower() for part in _normalise(path).split("/") if part]


def _basename(path: str) -> str:
    return os.path.basename(path).lower()


def _dedupe(paths: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for path in paths:
        normalised = _normalise(path)
        if normalised and normalised not in seen:
            seen.add(normalised)
            result.append(normalised)
    return result


def _examples(paths: list[str]) -> str:
    if not paths:
        return "these files"
    if len(paths) == 1:
        return paths[0]
    return f"{paths[0]} and {paths[1]}"


def _verb(paths: list[str], singular: str, plural: str) -> str:
    return singular if len(paths) == 1 else plural


def _take(paths: list[str], used: set[str], limit: int = MAX_FILES_PER_STEP) -> list[str]:
    selected: list[str] = []
    for path in _dedupe(paths):
        if path in used:
            continue
        selected.append(path)
        used.add(path)
        if len(selected) >= limit:
            break
    return selected


def _matches_any_part(path: str, names: set[str]) -> bool:
    return any(part in names for part in _parts(path))


def _is_example_path(path: str) -> bool:
    return any(
        part in EXAMPLE_PARTS
        or part in {"fixture", "fixtures", ".fixtures", "__fixtures__", "__utils__", "playground", "benchmark", "benchmarks", "ecosystem-e2e", "integrated-benchmark", "micro-benchmark", "registry-mock", "pnpr"}
        or part.startswith(("template-", "example-", "fixture-", "playground-"))
        for part in _parts(path)
    )


def _is_test_path(path: str) -> bool:
    basename = _basename(path)
    return _matches_any_part(path, {"__tests__", "spec", "test", "tests"}) or any(
        marker in basename for marker in (".spec.", ".test.", "_test.", "test_")
    )


def _is_doc_path(path: str) -> bool:
    return _matches_any_part(path, {"docs"}) or _basename(path).startswith("readme")


def _is_source_path(path: str) -> bool:
    return _basename(path).endswith((".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs"))


def _is_core_source_path(path: str) -> bool:
    return _is_source_path(path) and not (
        _is_example_path(path) or _is_test_path(path) or _is_doc_path(path)
    )


def _has_flask_package(files: list[str]) -> bool:
    lowered = {_normalise(path).lower() for path in files}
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


def _is_flask_path(path: str) -> bool:
    parts = _parts(path)
    return "flask" in parts and _is_core_source_path(path)


def _flask_start_subcategory(path: str) -> tuple[str, int] | None:
    lowered = _normalise(path).lower()
    basename = _basename(path)
    if lowered in {"src/flask/__init__.py", "flask/__init__.py"}:
        return ("flask_public_surface", 10)
    if lowered in {"src/flask/app.py", "flask/app.py"}:
        return ("flask_app_object", 20)
    if lowered in {"src/flask/sansio/app.py", "flask/sansio/app.py"}:
        return ("flask_sansio_app", 25)
    if basename in {"blueprints.py", "routing.py"} and _is_flask_path(path):
        return ("flask_routing", 30)
    if basename in {"wrappers.py", "ctx.py", "globals.py"} and _is_flask_path(path):
        return ("flask_request_response", 35)
    if basename in {"sessions.py", "config.py"} and _is_flask_path(path):
        return ("flask_sessions_config", 40)
    if basename in {"cli.py", "testing.py"} and _is_flask_path(path):
        return ("flask_cli_testing", 60)
    return None


def _overview_rank(path: str) -> int | None:
    parts = _parts(path)
    basename = _basename(path)
    if not parts:
        return None

    if len(parts) == 1 and basename.startswith("readme"):
        return 0

    if parts[0] != "docs":
        return None

    if any(part in SUPPORT_DOC_PARTS for part in parts) or basename.startswith(
        "requirements."
    ):
        return None

    normalised = _normalise(path).lower()
    if basename in {"index.md", "index.mdx", "index.rst"}:
        return 1

    if basename in OVERVIEW_DOC_BASENAMES or normalised in {
        "docs/user/quickstart.rst",
        "docs/user/quickstart.md",
    }:
        return 2

    if len(parts) == 2 and basename.startswith("readme"):
        return 3

    return None


def _is_primary_overview_file(path: str) -> bool:
    return _overview_rank(path) is not None


def _overview_sort_key(path: str) -> tuple[int, int, str]:
    rank = _overview_rank(path)
    return (rank if rank is not None else 99, len(_parts(path)), _normalise(path).lower())


def _is_config_file(path: str) -> bool:
    basename = _basename(path)
    return (
        basename
        in {
            "angular.json",
            "build.gradle",
            "cargo.toml",
            "go.mod",
            "package-lock.json",
            "package.json",
            "pipfile",
            "pnpm-lock.yaml",
            "poetry.lock",
            "pom.xml",
            "pyproject.toml",
            "requirements.txt",
            "tsconfig.json",
            "yarn.lock",
        }
        or basename.startswith("next.config.")
        or basename.startswith("postcss.config.")
        or basename.startswith("tailwind.config.")
        or basename.startswith("vite.config.")
        or basename.startswith("webpack.config.")
    )


def _is_entry_point(path: str, entry_points: set[str]) -> bool:
    lowered = _normalise(path).lower()
    basename = _basename(path)
    if _is_example_path(path) or _is_test_path(path):
        return False
    return (
        path in entry_points
        or lowered in {"app/layout.tsx", "app/layout.jsx", "app/page.tsx", "app/page.jsx"}
        or basename in {
            "app.py", "app.module.ts", "asgi.py", "cli.py", "cli.ts", "cli.js",
            "main.py", "main.ts", "main.tsx", "main.js", "main.jsx", "main.rs",
            "manage.py", "server.py", "server.js", "server.ts", "wsgi.py", "__main__.py",
        }
        or lowered.endswith(("/src/node/index.ts", "/src/node/cli.ts", "/src/bin/main.rs"))
    )


def _is_core_flow_file(path: str) -> bool:
    lowered = _normalise(path).lower()
    basename = _basename(path)
    return (
        _matches_any_part(
            path,
            {
                "api",
                "controllers",
                "routes",
                "services",
                "analyzers",
                "app",
                "pages",
                "views",
            },
        )
        or basename
        in {
            "ai_analysis.py",
            "analyze.py",
            "chat.py",
            "llm_service.py",
            "main.py",
            "server.js",
            "server.ts",
        }
        or "llm" in lowered
    )


def _is_frontend_root_file(path: str) -> bool:
    lowered = _normalise(path).lower()
    basename = _basename(path)
    return (
        lowered
        in {
            "app/page.tsx",
            "app/page.jsx",
            "pages/index.tsx",
            "pages/index.jsx",
            "src/app.tsx",
            "src/app.jsx",
            "src/main.tsx",
            "src/main.jsx",
        }
        or basename in {"app.tsx", "app.jsx", "main.tsx", "main.jsx"}
        or (
            _matches_any_part(path, {"frontend", "client", "components"})
            and _matches_any_part(path, {"app", "pages"})
        )
    )


def _is_api_flow_file(path: str) -> bool:
    basename = _basename(path)
    return (
        _matches_any_part(path, {"api", "controllers", "routes"})
        or basename in {"analyze.py", "chat.py", "routes.ts", "routes.js"}
    )


def _is_service_flow_file(path: str) -> bool:
    basename = _basename(path)
    return (
        _matches_any_part(path, {"services", "analyzers"})
        or basename
        in {
            "ai_analysis.py",
            "architecture_map.py",
            "reading_path.py",
            "llm_service.py",
            "github_service.py",
            "pinecone_service.py",
        }
    )


def _is_data_ai_or_storage_file(path: str) -> bool:
    lowered = _normalise(path).lower()
    basename = _basename(path)
    return (
        any(
            token in lowered
            for token in (
                "auth",
                "database",
                "embedding",
                "llm",
                "model",
                "pinecone",
                "rag",
                "schema",
                "storage",
                "supabase",
                "vector",
            )
        )
        or basename.endswith(".sql")
    )


def _is_supporting_file(path: str) -> bool:
    basename = _basename(path)
    return (
        _matches_any_part(path, {"lib", "models", "schemas", "utils"})
        or _matches_any_part(path, {"__tests__", "test", "tests", ".github"})
        or basename == "dockerfile"
        or basename.startswith("docker-compose.")
    )


def _is_framework_support_file(path: str) -> bool:
    return _basename(path) in {
        "default.tsx", "default.jsx", "error.tsx", "error.jsx", "loading.tsx",
        "loading.jsx", "not-found.tsx", "not-found.jsx", "template.tsx", "template.jsx",
    }


def _start_here_reason(path: str, category: str, subcategory: str = "") -> str:
    normalised = _normalise(path)
    if subcategory == "flask_public_surface":
        return f"{normalised} exposes Flask's public import surface and shows which core classes and helpers users meet first."
    if subcategory == "flask_app_object":
        return f"{normalised} is the central Flask app object, where setup, routing, request dispatch, and response handling connect."
    if subcategory == "flask_sansio_app":
        return f"{normalised} separates core app behavior from the WSGI runtime, which clarifies Flask's framework contract."
    if subcategory == "flask_routing":
        return f"{normalised} shows how routes and blueprints are registered onto an app."
    if subcategory == "flask_request_response":
        return f"{normalised} explains the request context or wrapper objects that handlers use while producing responses."
    if subcategory == "flask_sessions_config":
        return f"{normalised} shows how Flask keeps per-request session/config behavior attached to the app."
    if subcategory == "flask_cli_testing":
        return f"{normalised} shows the developer tooling used to run, inspect, or validate Flask applications."
    if subcategory == "python_package_surface":
        return f"{normalised} exposes the package import surface and points to the objects users are expected to import first."
    if subcategory == "python_core_module":
        return f"{normalised} contains core package behavior, so it is a better early read than examples or setup files."

    if category == "overview":
        return f"Use {normalised} to verify the repository's stated purpose and vocabulary before reading source files."
    if category == "setup":
        return f"Use {normalised} to identify the framework, scripts, dependencies, and runtime assumptions that shape the code you read next."
    if category == "entry_point":
        return f"Trace {normalised} early because it appears to start the app, expose the public surface, or hand control to the main flow."
    if category == "core_flow":
        if _is_api_flow_file(path):
            return f"Read {normalised} to see the main request/API boundary and how work is delegated into the rest of the repository."
        if _is_service_flow_file(path):
            return f"Read {normalised} to follow the core service or analysis logic that coordinates the repository's behavior."
        return f"Read {normalised} to follow the main application flow and the modules it calls into."
    return f"Use {normalised} as supporting context after the main source flow is clear."


def _start_here_notice(path: str, category: str, subcategory: str = "") -> str:
    basename = _basename(path)
    if subcategory == "flask_public_surface":
        return "Notice which app, request, response, blueprint, config, session, and CLI objects are re-exported for users."
    if subcategory == "flask_app_object":
        return "Notice how the Flask app object is created, configured, and connected to routing/request handling."
    if subcategory == "flask_sansio_app":
        return "Notice which app behaviors are runtime-independent and which parts are left to concrete request handling."
    if subcategory == "flask_routing":
        return "Notice how blueprints collect routes and how registration changes the app's URL map."
    if subcategory == "flask_request_response":
        return "Notice how request-local state, wrappers, and response conversion fit around route handlers."
    if subcategory == "flask_sessions_config":
        return "Notice where session data is opened/saved and how configuration affects request behavior."
    if subcategory == "flask_cli_testing":
        return "Notice which helpers are for running commands, creating app contexts, or testing request behavior."
    if subcategory == "python_package_surface":
        return "Notice exported names, imports from sibling modules, and the public concepts the package wants readers to start with."
    if subcategory == "python_core_module":
        return "Notice the main class/function boundaries and how they call into nearby modules."

    if category == "overview":
        return "Notice stated goals, supported usage patterns, setup assumptions, and the names used for core concepts."
    if category == "setup":
        return "Notice framework markers, scripts, dependency groups, environment assumptions, and runtime commands."
    if category == "entry_point":
        if _is_frontend_root_file(path):
            return "Notice how the UI is initialized, which views/components are mounted, and where user actions move next."
        return "Notice what is imported first, what is exported or mounted, and where control moves next."
    if category == "core_flow":
        if _is_api_flow_file(path):
            return "Notice how requests enter, which services are called, how errors are handled, and how responses are assembled."
        if "llm" in _normalise(path).lower() or basename in {"ai_analysis.py", "chat.py"}:
            return "Notice how repository context is prepared, constrained, and passed into AI or chat behavior."
        if _is_data_ai_or_storage_file(path):
            return "Notice the contracts, persistence, retrieval, or AI/storage boundary this file exposes to the main flow."
        return "Notice service boundaries, data flow, and the files this module calls into."
    return "Notice contracts, shared helpers, tests, or operational assumptions that clarify the main behavior."


def build_start_here(
    important_files: list[str],
    folders: list[str],
    structure: dict | None = None,
    execution_flow: dict | None = None,
) -> list[dict]:
    """Create a concise ordered per-file starting path for the focused results."""
    del folders  # Kept for signature symmetry with build_reading_path.

    files = _dedupe(important_files)
    structure = structure or {}
    ordered_entry_points = _dedupe(structure.get("entry_points", []))
    entry_points = set(ordered_entry_points)
    entry_point_order = {path: index for index, path in enumerate(ordered_entry_points)}
    python_library_like = "python library" in str(structure.get("project_type", "")).lower()
    flask_like = _has_flask_package(files)
    max_items = MAX_START_HERE_FILES if flask_like else DEFAULT_START_HERE_FILES
    ranked: list[tuple[int, str, str, str]] = []

    for path in files:
        category = "supporting"
        subcategory = ""
        rank = 500

        if _is_primary_overview_file(path):
            category = "overview"
            subcategory = "overview"
            rank = _overview_rank(path) or 0
        elif _basename(path) == "__init__.py" and not flask_like and not python_library_like:
            category = "supporting"
            subcategory = "package_marker"
            rank = 280
        elif flask_like:
            flask_category = _flask_start_subcategory(path)
            if flask_category:
                subcategory, rank = flask_category
                category = "entry_point" if subcategory in {"flask_public_surface", "flask_app_object"} else "core_flow"
            elif _is_config_file(path):
                category = "setup"
                subcategory = "setup"
                rank = 220
            elif _is_test_path(path) or _is_doc_path(path):
                category = "supporting"
                subcategory = "supporting"
                rank = 260
            elif _is_example_path(path):
                category = "supporting"
                subcategory = "example"
                rank = 320
        elif _is_entry_point(path, entry_points) and _is_core_source_path(path):
            category = "entry_point"
            subcategory = "python_package_surface" if _basename(path) == "__init__.py" else "entry_point"
            rank = 20 + entry_point_order.get(path, PYTHON_CORE_BASENAME_RANK.get(_basename(path), 20))
        elif _is_frontend_root_file(path) and not _is_example_path(path):
            category = "entry_point"
            subcategory = "frontend_entry"
            rank = 35
        elif _is_api_flow_file(path) and _is_core_source_path(path):
            category = "core_flow"
            subcategory = "api_flow"
            rank = 45
        elif _is_service_flow_file(path) and _is_core_source_path(path):
            category = "core_flow"
            subcategory = "service_flow"
            rank = 55
        elif _is_data_ai_or_storage_file(path) and _is_core_source_path(path):
            category = "core_flow"
            subcategory = "data_ai_storage"
            rank = 65
        elif _is_framework_support_file(path):
            category = "supporting"
            subcategory = "framework_support"
            rank = 270
        elif _is_core_flow_file(path) and _is_core_source_path(path):
            category = "core_flow"
            subcategory = "python_core_module" if _basename(path) in PYTHON_CORE_BASENAME_RANK else "core_flow"
            rank = 75 + PYTHON_CORE_BASENAME_RANK.get(_basename(path), 20)
        elif _is_core_source_path(path):
            category = "core_flow"
            subcategory = "core_module"
            rank = 110 + min(len(_parts(path)), 20)
        elif _is_config_file(path):
            category = "setup"
            subcategory = "setup"
            rank = 200
        elif _is_supporting_file(path):
            category = "supporting"
            subcategory = "supporting"
            rank = 240
        elif _is_example_path(path):
            category = "supporting"
            subcategory = "example"
            rank = 320

        ranked.append((rank, path, category, subcategory))

    ranked.sort(key=lambda item: (item[0], _normalise(item[1]).lower()))

    selected: list[tuple[str, str, str]] = []
    used_subcategories: set[str] = set()

    def can_add(path: str, category: str, subcategory: str, allow_fallback: bool = False) -> bool:
        if any(existing_path == path for existing_path, _, _ in selected):
            return False
        if subcategory == "entry_point" and sum(
            existing_subcategory == "entry_point" for _, _, existing_subcategory in selected
        ) >= 2:
            return False
        if subcategory in used_subcategories and subcategory not in {"entry_point", "service_flow", "core_flow", "core_module"}:
            return False
        if _is_example_path(path):
            has_core = any(_is_core_source_path(existing_path) for existing_path, _, _ in selected)
            if has_core or any(_is_example_path(existing_path) for existing_path, _, _ in selected):
                return False
        return True

    for _rank, path, category, subcategory in ranked:
        if category == "supporting" and subcategory == "example" and len(selected) >= 3:
            continue
        if not can_add(path, category, subcategory):
            continue
        selected.append((path, category, subcategory))
        used_subcategories.add(subcategory)
        if len(selected) >= max_items:
            break

    if len(selected) < 3:
        for _rank, path, category, subcategory in ranked:
            if not can_add(path, category, subcategory, allow_fallback=True):
                continue
            selected.append((path, category, subcategory))
            used_subcategories.add(subcategory)
            if len(selected) >= min(3, max_items):
                break

    return [
        {
            "order": index + 1,
            "path": path,
            "reason": _start_here_reason(path, category, subcategory),
            "what_to_notice": _start_here_notice(path, category, subcategory),
            "category": category,
        }
        for index, (path, category, subcategory) in enumerate(selected[:max_items])
    ]


def build_reading_path(
    important_files: list[str],
    folders: list[str],
    structure: dict | None = None,
) -> list[dict]:
    """Create ordered reading steps from real repository files."""
    files = _dedupe(important_files)
    structure = structure or {}
    entry_points = set(_dedupe(structure.get("entry_points", [])))
    used: set[str] = set()
    steps: list[dict] = []

    def add_step(
        title: str,
        description: str,
        candidates: list[str],
        reason: str | Callable[[list[str]], str],
        limit: int = MAX_FILES_PER_STEP,
    ) -> None:
        step_files = _take(candidates, used, limit=limit)
        if not step_files:
            return
        resolved_reason = reason(step_files) if callable(reason) else reason
        steps.append(
            {
                "title": title,
                "description": description,
                "files": step_files,
                "reason": resolved_reason,
            }
        )

    overview_candidates = sorted(
        [p for p in files if _is_primary_overview_file(p)],
        key=_overview_sort_key,
    )

    add_step(
        "Start with the project overview",
        "Read the repository overview and docs before jumping into implementation details.",
        overview_candidates,
        lambda selected: (
            f"{_examples(selected)} should give the project purpose, setup steps, usage context, "
            "or documentation clues before you inspect implementation files."
        ),
        limit=3,
    )

    add_step(
        "Review setup and configuration",
        "Check package manifests, build config, runtime config, and dependency markers.",
        [p for p in files if _is_config_file(p)],
        lambda selected: (
            f"{_examples(selected)} can reveal dependencies, scripts, runtime setup, build tools, "
            "and conventions that shape the rest of the codebase."
        ),
    )

    add_step(
        "Find the main entry points",
        "Open the files that start the application or define the primary public surface.",
        [p for p in files if _is_entry_point(p, entry_points)],
        lambda selected: (
            f"{_examples(selected)} {_verb(selected, 'appears', 'appear')} to be an execution entry point or public API surface, "
            "so it is the best place to trace startup flow, exported behavior, or first imports."
        ),
    )

    add_step(
        "Map the main source areas",
        "Scan the principal application folders to understand the high-level module layout.",
        [
            p
            for p in files
            if _matches_any_part(p, {"app", "src", "pages", "components"})
            and not _matches_any_part(
                p,
                {
                    "__tests__",
                    "api",
                    "controllers",
                    "lib",
                    "models",
                    "routes",
                    "schemas",
                    "services",
                    "test",
                    "tests",
                    "utils",
                },
            )
        ],
        lambda selected: (
            f"{_examples(selected)} represent the main source surface, where user-facing behavior, "
            "features, or application modules are likely implemented."
        ),
    )

    add_step(
        "Follow routes, controllers, and services",
        "Read the backend/API surface and business-logic modules next.",
        [
            p
            for p in files
            if _matches_any_part(p, {"api", "controllers", "routes", "services"})
        ],
        lambda selected: (
            f"{_examples(selected)} should explain how requests, actions, or workflows move through "
            "the project and where core behavior is coordinated."
        ),
    )

    add_step(
        "Inspect shared and core modules",
        "Review reusable utilities, schemas, models, and libraries that support the main flow.",
        [
            p
            for p in files
            if _matches_any_part(p, {"lib", "models", "schemas", "utils"})
        ],
        lambda selected: (
            f"{_examples(selected)} likely defines reusable helpers, data contracts, schemas, or "
            "shared behavior used by other parts of the project."
        ),
    )

    add_step(
        "Check tests and automation",
        "Finish by looking at tests, CI, and container files to understand expected behavior and operations.",
        [
            p
            for p in files
            if _matches_any_part(p, {"__tests__", "test", "tests", ".github"})
            or _basename(p) == "dockerfile"
            or _basename(p).startswith("docker-compose.")
        ],
        lambda selected: (
            f"{_examples(selected)} can show expected behavior, validation coverage, CI checks, "
            "or operational assumptions for running the project safely."
        ),
    )

    if not steps and files:
        steps.append(
            {
                "title": "Read the most informative files first",
                "description": "This repository does not match a common layout, so start with the highest-ranked files Wajeez found.",
                "files": files[:MAX_FILES_PER_STEP],
                "reason": (
                    f"{_examples(files[:MAX_FILES_PER_STEP])} are the strongest available signals "
                    "from the repository tree, so treat this path as a cautious first pass."
                ),
            }
        )

    return steps
