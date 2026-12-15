"""Build a compact human-readable architecture map from repository signals."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import os

MAX_ARCHITECTURE_NODES = 6
MAX_EVIDENCE_FILES = 4

APP_NODE_PRIORITY = [
    "ui",
    "api",
    "service",
    "database",
    "auth",
    "llm",
    "storage",
    "external_api",
    "tooling",
]

APP_NODE_LABELS = {
    "ui": "UI",
    "api": "API",
    "service": "Services",
    "database": "Database",
    "external_api": "External APIs",
    "llm": "LLM",
    "auth": "Auth",
    "storage": "Storage",
    "tooling": "Tooling",
}

APP_NODE_DESCRIPTIONS = {
    "ui": "User-facing pages, views, and reusable interface components.",
    "api": "Request handlers, route modules, and backend entry points.",
    "service": "Application logic, analyzers, helpers, and integration services.",
    "database": "Database access, schemas, migrations, or persistence tooling.",
    "external_api": "Modules that call external network APIs or remote services.",
    "llm": "AI analysis, embedding, retrieval, or chat behavior.",
    "auth": "Authentication, user identity, login, or authorization behavior.",
    "storage": "Vector, file, object, upload, or persistence storage integrations.",
    "tooling": "Build, package, test, and runtime configuration.",
}

CONFIG_BASENAMES = {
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

FRONTEND_EXTENSIONS = {
    ".css",
    ".html",
    ".jsx",
    ".mdx",
    ".svelte",
    ".tsx",
    ".vue",
}

SOURCE_EXTENSIONS = {
    ".go",
    ".js",
    ".jsx",
    ".py",
    ".rs",
    ".ts",
    ".tsx",
}

LLM_TOKENS = {
    "ai_analysis",
    "embedding",
    "embeddings",
    "langchain",
    "llm",
    "openai",
    "rag",
    "retrieval",
    "vector_search",
}

AUTH_TOKENS = {
    "auth",
    "authorization",
    "identity",
    "jwt",
    "login",
    "oauth",
    "permission",
    "permissions",
    "signin",
    "signup",
    "user_auth",
}

STORAGE_TOKENS = {
    "blob",
    "bucket",
    "file_storage",
    "pinecone",
    "s3",
    "storage",
    "upload",
    "uploads",
    "vector_store",
}


NodeSpec = tuple[
    str,
    str,
    str,
    str,
    Callable[[str], bool],
    tuple[str, ...],
]


def _normalise(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _parts(path: str) -> list[str]:
    return [part.lower() for part in _normalise(path).split("/") if part]


def _basename(path: str) -> str:
    return os.path.basename(path).lower()


def _is_real_file_path(value: object) -> bool:
    path = _normalise(str(value))
    if not path:
        return False
    lowered = path.lower()
    if "\n" in path or "\r" in path or "\t" in path:
        return False
    if lowered.startswith(("import ", "from ", "require(")):
        return False
    if " " in path:
        return False

    basename = _basename(path)
    return "/" in path or "." in basename or basename in {"dockerfile", "license"}


def _dedupe(values: Iterable[str], known_paths: set[str] | None = None) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalised = _normalise(str(value))
        if not _is_real_file_path(normalised):
            continue
        if known_paths is not None and normalised not in known_paths:
            continue
        if normalised and normalised not in seen:
            seen.add(normalised)
            result.append(normalised)
    return result


def _has_part(path: str, names: set[str]) -> bool:
    return any(part in names for part in _parts(path))


def _has_stack(tech_stack: dict | None, key: str) -> bool:
    value = (tech_stack or {}).get(key)
    return isinstance(value, list) and any(bool(item) for item in value)


def _stack_values(tech_stack: dict | None) -> set[str]:
    values: set[str] = set()
    for items in (tech_stack or {}).values():
        if isinstance(items, list):
            values.update(str(item).lower() for item in items)
    return values


def _project_type(structure: dict | None) -> str:
    return str((structure or {}).get("project_type", "")).lower()


def _structure_folders(structure: dict | None) -> set[str]:
    folders: set[str] = set()
    for folder in (structure or {}).get("main_folders", []) or []:
        if isinstance(folder, dict):
            name = str(folder.get("name", "")).lower()
        else:
            name = str(folder).lower()
        if name:
            folders.update(part for part in name.replace("\\", "/").split("/") if part)
    return folders


def _is_config(path: str) -> bool:
    basename = _basename(path)
    return (
        basename in CONFIG_BASENAMES
        or basename.startswith("docker-compose.")
        or basename.startswith("next.config.")
        or basename.startswith("postcss.config.")
        or basename.startswith("tailwind.config.")
        or basename.startswith("vite.config.")
        or basename.startswith("webpack.config.")
    )


def _is_example_path(path: str) -> bool:
    return _has_part(path, {"demo", "demos", "example", "examples", "sample", "samples"})


def _is_test_or_doc_path(path: str) -> bool:
    basename = _basename(path)
    return (
        _has_part(path, {"docs", "test", "tests", "__tests__"})
        or basename.startswith("readme")
        or any(marker in basename for marker in (".spec.", ".test.", "_test."))
    )


def _extension(path: str) -> str:
    return os.path.splitext(_basename(path))[1].lower()


def _path_contains(path: str, tokens: set[str]) -> bool:
    lowered = _normalise(path).lower()
    return any(token in lowered for token in tokens)


def _is_ui_file(path: str) -> bool:
    basename = _basename(path)
    ext = _extension(path)
    parts = _parts(path)

    if ext not in FRONTEND_EXTENSIONS and basename not in {"index.html"}:
        return False

    if _has_part(path, {"frontend", "client", "components", "pages", "views", "ui"}):
        return True

    if parts[:1] == ["app"] and basename in {
        "layout.tsx",
        "layout.jsx",
        "page.tsx",
        "page.jsx",
    }:
        return True

    return basename in {
        "app.jsx",
        "app.tsx",
        "main.jsx",
        "main.tsx",
        "index.html",
    }


def _is_api_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    basename = _basename(path)
    return (
        _has_part(path, {"api", "controllers", "routes"})
        or ".controller." in basename
        or ".gateway." in basename
        or basename in {"routes.js", "routes.ts", "server.js", "server.ts"}
    )


def _is_backend_entry_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    return _basename(path) in {"app.py", "main.py", "manage.py", "server.js", "server.ts"}


def _is_service_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    basename = _basename(path)
    return (
        _has_part(path, {"analyzers", "core", "lib", "services", "utils"})
        or ".service." in basename
        or ".module." in basename
        or "/src/node/" in f"/{_normalise(path).lower()}"
        or basename
        in {
            "ai_analysis.py",
            "architecture_map.py",
            "github_service.py",
            "llm_service.py",
            "reading_path.py",
        }
    )


def _is_database_file(path: str) -> bool:
    lowered = _normalise(path).lower()
    return (
        _has_part(path, {"db", "database", "migrations", "models", "prisma", "supabase"})
        or lowered.endswith(".sql")
    )


def _is_auth_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    return _path_contains(path, AUTH_TOKENS)


def _is_llm_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    lowered = _normalise(path).lower()
    return _path_contains(lowered, LLM_TOKENS)


def _is_storage_file(path: str) -> bool:
    if _is_example_path(path) or _is_test_or_doc_path(path):
        return False
    return _path_contains(path, STORAGE_TOKENS)


def _config_evidence(files: list[str]) -> list[str]:
    return [path for path in files if _is_config(path)]


def _sort_by_preference(paths: list[str], preferred: tuple[str, ...]) -> list[str]:
    def key(path: str) -> tuple[int, int, str]:
        lowered = _normalise(path).lower()
        for index, token in enumerate(preferred):
            if token in lowered:
                return (index, len(_parts(path)), lowered)
        return (len(preferred) + 1, len(_parts(path)), lowered)

    return sorted(paths, key=key)


def _evidence(
    files: list[str],
    predicate: Callable[[str], bool],
    preferred: tuple[str, ...] = (),
) -> list[str]:
    candidates = [path for path in files if predicate(path)]
    return _sort_by_preference(_dedupe(candidates), preferred)[:MAX_EVIDENCE_FILES]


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


def _is_python_library(files: list[str], structure: dict | None) -> bool:
    if "python library" in _project_type(structure):
        return True
    lowered = {_normalise(path).lower() for path in files}
    return any(
        path.startswith("src/") and path.endswith("/__init__.py")
        for path in lowered
    )


def _has_cli_evidence(files: list[str], structure: dict | None) -> bool:
    project_type = _project_type(structure)
    return (
        "cli" in project_type
        or any(_basename(path) in {"cli.py", "cli.ts", "cli.js", "main.py", "main.ts", "main.js", "main.rs", "__main__.py"} for path in files)
        or any(_has_part(path, {"cli", "commands", "command"}) for path in files)
    )


def _has_ai_evidence(files: list[str], tech_stack: dict | None) -> bool:
    stack = _stack_values(tech_stack)
    return bool(_has_stack(tech_stack, "ai") or stack.intersection({"openai", "langchain", "transformers"})) or any(
        _is_llm_file(path) for path in files
    )


def _has_web_app_evidence(files: list[str], tech_stack: dict | None, structure: dict | None) -> bool:
    folders = _structure_folders(structure)
    return (
        any(_is_ui_file(path) or _is_api_file(path) or _is_backend_entry_file(path) for path in files)
        or _has_stack(tech_stack, "frontend")
        or bool(folders.intersection({"frontend", "client", "pages", "components", "routes", "controllers", "api"}))
    )


def _sources_importing(
    import_relationships: list[dict],
    targets: set[str],
    known_paths: set[str],
) -> list[str]:
    sources: list[str] = []
    for rel in import_relationships:
        if not isinstance(rel, dict):
            continue
        target = str(rel.get("target", "")).lower()
        raw_import = str(rel.get("raw_import", "")).lower()
        if any(token in target or token in raw_import for token in targets):
            sources.append(str(rel.get("source", "")))
    return _dedupe(sources, known_paths=known_paths)


def _evidence_for_node(
    node_type: str,
    important_files: list[str],
    tech_stack: dict | None,
    import_relationships: list[dict],
) -> list[str]:
    files = _dedupe(important_files)
    known_paths = set(files)

    if node_type == "ui":
        return _evidence(files, _is_ui_file, ("frontend/", "client/", "app/page", "pages/", "components/"))

    if node_type == "api":
        candidates = _evidence(files, _is_api_file, ("/api/", "/routes/", "/controllers/"))
        if not candidates:
            candidates = _evidence(files, _is_backend_entry_file, ("main.py", "app.py", "server."))
        return candidates

    if node_type == "service":
        return _evidence(files, _is_service_file, ("/services/", "/analyzers/", "/core/", "/lib/"))

    if node_type == "database":
        database_paths = _evidence(files, _is_database_file, ("migrations/", "database/", "db/", "prisma", "supabase"))
        if database_paths:
            return database_paths
        if _has_stack(tech_stack, "database"):
            return _config_evidence(files)[:MAX_EVIDENCE_FILES]
        return []

    if node_type == "auth":
        return _evidence(files, _is_auth_file, ("auth", "login", "oauth", "jwt", "users"))

    if node_type == "llm":
        llm_paths = _evidence(files, _is_llm_file, ("llm", "ai_analysis", "openai", "embedding", "chat.py"))
        if llm_paths:
            return llm_paths
        if _has_stack(tech_stack, "ai"):
            return _config_evidence(files)[:MAX_EVIDENCE_FILES]
        return []

    if node_type == "storage":
        return _evidence(files, _is_storage_file, ("storage", "pinecone", "vector", "upload", "s3"))

    if node_type == "external_api":
        candidates = [
            path
            for path in files
            if not _is_example_path(path)
            and any(token in _normalise(path).lower() for token in ("github", "external", "http_client"))
        ]
        imported_sources = _sources_importing(
            import_relationships,
            {"httpx", "requests", "axios", "fetch", "urllib", "github"},
            known_paths=known_paths,
        )
        return _dedupe(candidates + imported_sources)[:MAX_EVIDENCE_FILES]

    if node_type == "tooling":
        return _config_evidence(files)[:MAX_EVIDENCE_FILES]

    return []


def _node_types_present(
    important_files: list[str],
    tech_stack: dict | None,
    structure: dict | None,
    import_relationships: list[dict],
) -> list[tuple[str, list[str]]]:
    present: list[tuple[str, list[str]]] = []
    for node_type in APP_NODE_PRIORITY:
        evidence = _evidence_for_node(
            node_type=node_type,
            important_files=important_files,
            tech_stack=tech_stack,
            import_relationships=import_relationships,
        )
        if evidence:
            present.append((node_type, evidence))

    if not present:
        present.append(("unknown", _dedupe(important_files)[:MAX_EVIDENCE_FILES]))

    return present[:MAX_ARCHITECTURE_NODES]


def _nodes_from_specs(files: list[str], specs: list[NodeSpec]) -> list[dict]:
    nodes: list[dict] = []
    for node_id, label, node_type, description, predicate, preferred in specs:
        evidence = _evidence(files, predicate, preferred)
        if not evidence:
            continue
        nodes.append(
            {
                "id": node_id,
                "label": label,
                "type": node_type,
                "description": description,
                "files": evidence,
            }
        )
        if len(nodes) >= MAX_ARCHITECTURE_NODES:
            break
    return nodes


def _flask_framework_nodes(files: list[str]) -> list[dict]:
    specs: list[NodeSpec] = [
        (
            "core_framework",
            "Core Framework",
            "service",
            "The public Flask package surface and framework modules users import first.",
            lambda path: _basename(path) == "__init__.py" and _has_part(path, {"flask"}),
            ("src/flask/__init__.py", "flask/__init__.py"),
        ),
        (
            "app_request_handling",
            "App / Request Handling",
            "service",
            "The Flask app object and Sans-IO app behavior that coordinate setup, dispatch, and responses.",
            lambda path: _normalise(path).lower()
            in {
                "src/flask/app.py",
                "src/flask/sansio/app.py",
                "flask/app.py",
                "flask/sansio/app.py",
            },
            ("src/flask/app.py", "src/flask/sansio/app.py", "flask/app.py"),
        ),
        (
            "routing_blueprints",
            "Routing / Blueprints",
            "service",
            "Route registration and blueprint grouping that connect URL rules to application behavior.",
            lambda path: _basename(path) in {"blueprints.py", "routing.py"},
            ("blueprints.py", "routing.py"),
        ),
        (
            "request_response",
            "Request / Response",
            "service",
            "Request context, globals, and wrapper objects that shape how incoming requests become responses.",
            lambda path: _basename(path) in {"ctx.py", "globals.py", "wrappers.py"},
            ("ctx.py", "wrappers.py", "globals.py"),
        ),
        (
            "sessions_config",
            "Sessions / Config",
            "service",
            "Session handling and configuration helpers that affect app behavior across requests.",
            lambda path: _basename(path) in {"sessions.py", "config.py"},
            ("sessions.py", "config.py"),
        ),
        (
            "cli_testing",
            "CLI / Testing",
            "tooling",
            "Command-line helpers and testing utilities that support running and validating Flask apps.",
            lambda path: _basename(path) in {"cli.py", "testing.py"} or _has_part(path, {"tests"}),
            ("cli.py", "testing.py", "tests/"),
        ),
    ]
    return _nodes_from_specs(files, specs)


def _python_library_nodes(files: list[str]) -> list[dict]:
    specs: list[NodeSpec] = [
        (
            "package_surface",
            "Package Surface",
            "service",
            "The import surface that shows which package objects users encounter first.",
            lambda path: _basename(path) in {"__init__.py", "api.py", "client.py", "clients.py"},
            ("__init__.py", "api.py", "client.py"),
        ),
        (
            "core_logic",
            "Core Logic",
            "service",
            "Primary package behavior and objects that coordinate the library's main work.",
            lambda path: _basename(path)
            in {"core.py", "session.py", "sessions.py", "service.py", "services.py"},
            ("core.py", "sessions.py", "session.py"),
        ),
        (
            "contracts_models",
            "Contracts / Models",
            "service",
            "Data objects, models, schemas, or types shared across the package.",
            lambda path: _basename(path)
            in {"model.py", "models.py", "schema.py", "schemas.py", "types.py"},
            ("models.py", "schemas.py", "types.py"),
        ),
        (
            "transport_integrations",
            "Transport / Integrations",
            "service",
            "Adapters, transports, or integration points that connect core logic to external systems.",
            lambda path: _basename(path)
            in {"adapter.py", "adapters.py", "transport.py", "transports.py"},
            ("adapters.py", "transport.py"),
        ),
        (
            "tests_docs",
            "Tests / Docs",
            "tooling",
            "Documentation and tests that demonstrate expected library usage and behavior.",
            lambda path: _is_test_or_doc_path(path),
            ("README", "docs/", "tests/"),
        ),
    ]
    return _nodes_from_specs(files, specs)


def _cli_nodes(files: list[str]) -> list[dict]:
    specs: list[NodeSpec] = [
        (
            "cli_entry",
            "CLI Entry",
            "tooling",
            "The command-line entry surface where user commands enter the program.",
            lambda path: _basename(path) in {"cli.py", "cli.ts", "cli.js", "main.py", "main.ts", "main.js", "main.rs", "__main__.py"}
            or _has_part(path, {"cli", "commands"}),
            ("cli.py", "__main__.py", "commands/"),
        ),
        (
            "parser",
            "Parser",
            "service",
            "Argument, command, or option parsing before core behavior runs.",
            lambda path: "parser" in _basename(path) or _path_contains(path, {"argparse", "click", "typer"}),
            ("parser", "commands/"),
        ),
        (
            "core_logic",
            "Core Logic",
            "service",
            "Core behavior invoked after command parsing.",
            _is_service_file,
            ("core/", "services/", "lib/"),
        ),
        (
            "output",
            "Output",
            "service",
            "Formatting, reporting, or writing results back to the user.",
            lambda path: _path_contains(path, {"output", "format", "report", "writer"}),
            ("output", "format", "report"),
        ),
    ]
    return _nodes_from_specs(files, specs)


def _ai_nodes(files: list[str]) -> list[dict]:
    specs: list[NodeSpec] = [
        (
            "input",
            "Input",
            "service",
            "Repository, prompt, request, or document inputs accepted by the AI flow.",
            lambda path: _is_api_file(path) or _path_contains(path, {"input", "ingest"}),
            ("input", "ingest", "/api/"),
        ),
        (
            "processing",
            "Processing",
            "service",
            "Context preparation, chunking, parsing, or orchestration before model calls.",
            lambda path: _path_contains(path, {"chunk", "process", "analysis", "analyzer"}),
            ("chunk", "analysis", "analyzer"),
        ),
        (
            "model_llm",
            "Model / LLM",
            "llm",
            "Model, LLM, embedding, or chat calls proven by files or dependencies.",
            _is_llm_file,
            ("llm", "openai", "embedding", "chat.py"),
        ),
        (
            "retrieval_embeddings",
            "Retrieval / Embeddings",
            "storage",
            "Vector retrieval, embeddings, or indexed context used by the AI flow.",
            lambda path: _path_contains(path, {"embedding", "retrieval", "rag", "vector", "pinecone"}),
            ("embedding", "retrieval", "pinecone", "rag"),
        ),
        (
            "output",
            "Output",
            "service",
            "Response assembly, summaries, or generated outputs returned to the caller.",
            lambda path: _path_contains(path, {"response", "summary", "output", "analyze"}),
            ("response", "summary", "analyze"),
        ),
    ]
    return _nodes_from_specs(files, specs)


def _add_edge(
    edges: list[dict],
    available: set[str],
    source: str,
    target: str,
    relationship: str,
    evidence_by_type: dict[str, list[str]],
) -> None:
    if source not in available or target not in available:
        return
    edges.append(
        {
            "source": source,
            "target": target,
            "relationship": relationship,
            "evidence_files": _dedupe(
                evidence_by_type.get(source, [])[:2]
                + evidence_by_type.get(target, [])[:2]
            )[:MAX_EVIDENCE_FILES],
        }
    )


def _add_sequence_edges(
    nodes: list[dict],
    relationships: dict[tuple[str, str], str],
) -> list[dict]:
    evidence_by_type = {node["id"]: node.get("files", []) for node in nodes}
    available = {node["id"] for node in nodes}
    edges: list[dict] = []
    for source_node, target_node in zip(nodes, nodes[1:]):
        source = source_node["id"]
        target = target_node["id"]
        relationship = relationships.get(
            (source, target),
            f"{source_node['label']} provides context for {target_node['label']}.",
        )
        _add_edge(edges, available, source, target, relationship, evidence_by_type)
    return edges


def _summary(nodes: list[dict], repository_kind: str) -> str:
    if not nodes:
        return "Architecture map could not be inferred from the available repository signals."

    labels = [node["label"] for node in nodes]
    if len(labels) == 1:
        return (
            f"Wajeez detected one main architecture area: {labels[0]}. "
            "This map is a cautious human-level summary, not a raw import graph."
        )

    flow = " -> ".join(labels[:5])
    if repository_kind == "flask_framework":
        return (
            f"Wajeez detected a Flask framework-style repository: {', '.join(labels)}. "
            f"The useful reading flow is {flow}, based on core framework files rather than app-only UI/API assumptions."
        )
    if repository_kind == "python_library":
        return (
            f"Wajeez detected a Python library-style repository: {', '.join(labels)}. "
            f"The useful reading flow is {flow}, based on package surfaces and core modules."
        )
    if repository_kind == "cli":
        return (
            f"Wajeez detected a CLI-style repository: {', '.join(labels)}. "
            f"The useful reading flow is {flow}, from command entry through core behavior and output."
        )
    if repository_kind == "ai":
        return (
            f"Wajeez detected an AI-oriented repository: {', '.join(labels)}. "
            f"The useful reading flow is {flow}, from input through processing and output."
        )

    return (
        f"Wajeez detected these main architecture areas: {', '.join(labels)}. "
        f"The likely high-level reading flow starts as {flow}. "
        "This map is a cautious human-level summary derived from files, stack markers, and imports."
    )


def _repository_kind(
    files: list[str],
    tech_stack: dict | None,
    structure: dict | None,
) -> str:
    if _has_flask_package(files):
        return "flask_framework"
    if _is_python_library(files, structure):
        return "python_library"
    if _has_cli_evidence(files, structure) and not _has_web_app_evidence(files, tech_stack, structure):
        return "cli"
    if _has_ai_evidence(files, tech_stack) and not _has_web_app_evidence(files, tech_stack, structure):
        return "ai"
    return "web_app"


def _typed_nodes(
    important_files: list[str],
    tech_stack: dict | None,
    structure: dict | None,
    import_relationships: list[dict],
) -> tuple[str, list[dict], list[dict]]:
    files = _dedupe(important_files)
    kind = _repository_kind(files, tech_stack, structure)

    if kind == "flask_framework":
        nodes = _flask_framework_nodes(files)
        relationships = {
            ("core_framework", "app_request_handling"): "The public framework surface leads into the app object and request dispatch core.",
            ("app_request_handling", "routing_blueprints"): "The app object registers routes and blueprints to define request destinations.",
            ("routing_blueprints", "request_response"): "Routing selects handlers that operate on request and response objects.",
            ("routing_blueprints", "sessions_config"): "Routing and blueprint behavior runs inside app configuration and session handling rules.",
            ("request_response", "sessions_config"): "Request handling depends on session and configuration behavior across requests.",
            ("sessions_config", "cli_testing"): "CLI and testing helpers exercise configured app behavior.",
        }
        return kind, nodes, _add_sequence_edges(nodes, relationships)

    if kind == "python_library":
        nodes = _python_library_nodes(files)
        relationships = {
            ("package_surface", "core_logic"): "The import surface points readers toward the core library objects.",
            ("core_logic", "contracts_models"): "Core logic depends on shared models, schemas, or types.",
            ("contracts_models", "transport_integrations"): "Contracts shape how adapters or integrations exchange data.",
            ("transport_integrations", "tests_docs"): "Tests and docs show how the integration behavior is expected to be used.",
        }
        return kind, nodes, _add_sequence_edges(nodes, relationships)

    if kind == "cli":
        nodes = _cli_nodes(files)
        relationships = {
            ("cli_entry", "parser"): "Commands enter through the CLI surface and are interpreted by parser code.",
            ("parser", "core_logic"): "Parsed commands dispatch into the core logic.",
            ("core_logic", "output"): "Core behavior is formatted or written as user-facing output.",
        }
        return kind, nodes, _add_sequence_edges(nodes, relationships)

    if kind == "ai":
        nodes = _ai_nodes(files)
        relationships = {
            ("input", "processing"): "Inputs are prepared into bounded context before model-facing work.",
            ("processing", "model_llm"): "Processing code prepares the payload sent to model or LLM components.",
            ("model_llm", "retrieval_embeddings"): "Model behavior may be grounded by retrieval or embedding context.",
            ("retrieval_embeddings", "output"): "Retrieved or processed context contributes to the final output.",
        }
        return kind, nodes, _add_sequence_edges(nodes, relationships)

    node_types = _node_types_present(
        important_files=files,
        tech_stack=tech_stack,
        structure=structure,
        import_relationships=import_relationships,
    )
    nodes = [
        {
            "id": node_type,
            "label": APP_NODE_LABELS.get(node_type, "Repository"),
            "type": node_type,
            "description": APP_NODE_DESCRIPTIONS.get(
                node_type,
                "Files that did not provide enough signal for a more specific role.",
            ),
            "files": evidence,
        }
        for node_type, evidence in node_types
    ]

    available = {node["id"] for node in nodes}
    evidence_by_type = {node_type: evidence for node_type, evidence in node_types}
    edges: list[dict] = []
    _add_edge(edges, available, "ui", "api", "UI files call API routes or backend endpoints.", evidence_by_type)
    _add_edge(edges, available, "api", "auth", "API behavior checks authentication or user identity.", evidence_by_type)
    _add_edge(edges, available, "api", "service", "API routes delegate core work to service modules.", evidence_by_type)
    _add_edge(edges, available, "service", "database", "Services read from or write to persistence layers.", evidence_by_type)
    _add_edge(edges, available, "service", "llm", "Services prepare context for model, AI, or chat behavior.", evidence_by_type)
    _add_edge(edges, available, "service", "storage", "Services store or retrieve indexed, uploaded, or persisted data.", evidence_by_type)
    _add_edge(edges, available, "service", "external_api", "Services communicate with external APIs.", evidence_by_type)
    _add_edge(edges, available, "api", "external_api", "API behavior can depend on remote integrations.", evidence_by_type)
    return kind, nodes, edges


def build_architecture_map(
    important_files: list[str],
    tech_stack: dict | None,
    structure: dict | None,
    import_relationships: list[dict],
) -> dict:
    """Return a small architecture map with meaningful product-level nodes."""
    repository_kind, nodes, edges = _typed_nodes(
        important_files=important_files,
        tech_stack=tech_stack,
        structure=structure,
        import_relationships=import_relationships,
    )

    if not nodes:
        nodes = [
            {
                "id": "unknown",
                "label": "Repository",
                "type": "unknown",
                "description": "Files that did not provide enough signal for a more specific architecture role.",
                "files": _dedupe(important_files)[:MAX_EVIDENCE_FILES],
            }
        ]
        edges = []

    return {
        "summary": _summary(nodes, repository_kind),
        "nodes": nodes,
        "edges": edges,
    }
