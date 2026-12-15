"""Bounded post-read ranking, symbols, and verified execution-flow evidence."""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict

from app.analyzers.evidence import extract_symbol_records, normalize_repo_path, source_type
from app.analyzers.file_filter import _importance_score, importance_signals

MAX_PRESENTED_IMPORTANT_FILES = 6
MIN_PRESENTED_IMPORTANCE_SCORE = 80
MAX_SYMBOL_RECORDS = 120
MAX_FLOW_NODES = 40
MAX_FLOW_EDGES = 80
MAX_FLOW_CHAINS = 8
MAX_CHAIN_FILES = 6

TEST_MARKERS = {"test", "tests", "__tests__", "spec"}
CONFIG_NAMES = {
    "dockerfile", "docker-compose.yml", "docker-compose.yaml", "tsconfig.json",
    "vite.config.ts", "vite.config.js", "next.config.ts", "next.config.js",
}


def _parts(path: str) -> list[str]:
    return [part.lower() for part in normalize_repo_path(path).split("/") if part]


def _basename(path: str) -> str:
    return os.path.basename(normalize_repo_path(path)).lower()


def _is_test(path: str) -> bool:
    basename = _basename(path)
    return any(part in TEST_MARKERS for part in _parts(path)) or any(
        marker in basename for marker in (".spec.", ".test.", "_test.")
    )


def _is_private_helper(path: str) -> bool:
    basename = _basename(path)
    return basename.startswith("_") and basename not in {"__init__.py", "__main__.py"}


def _is_lint_config(path: str) -> bool:
    basename = _basename(path)
    return (
        "lint" in basename
        or basename.startswith((".eslint", ".prettier"))
        or basename in {"jest-e2e.json", "playwright.config.ts"}
    )


def _is_nested_manifest(path: str) -> bool:
    return _basename(path) in {
        "package.json", "pyproject.toml", "cargo.toml", "go.mod", "pom.xml"
    } and len(_parts(path)) > 1


def _role(path: str, content: str, entries: set[str]) -> str:
    normalized = normalize_repo_path(path)
    basename = _basename(path)
    lowered = content.lower()
    parts = _parts(path)
    if normalized in entries:
        return "entry"
    if _is_test(path):
        return "test"
    if basename.startswith("readme") or basename == "readme":
        return "documentation"
    if basename in CONFIG_NAMES or "config" in basename or _is_lint_config(path):
        return "configuration"
    if (
        any(part in {"routes", "controllers", "api"} for part in parts)
        or ".controller." in basename
        or re.search(r"@(app|router)\.(get|post|put|patch|delete)\b", lowered)
    ):
        return "router"
    if any(part in {"models", "schemas", "migrations", "database", "db"} for part in parts) or basename in {
        "models.py", "model.py", "schema.py", "schemas.py"
    }:
        return "data"
    if "auth" in basename or any(part in {"auth", "authentication"} for part in parts):
        return "auth"
    if (
        any(part in {"services", "service", "core"} for part in parts)
        or ".service." in basename
        or basename in {"service.py", "services.py", "core.py"}
    ):
        return "service"
    if any(part in {"components", "pages", "views", "app"} for part in parts) and basename.endswith(
        (".tsx", ".jsx", ".vue")
    ):
        return "ui"
    if any(token in lowered for token in ("createclient(", "httpx.", "fetch(", "axios.", "requests.")):
        return "adapter"
    return source_type(path)


def build_symbol_index(raw_contents: list[dict]) -> list[dict]:
    records: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in raw_contents:
        path = normalize_repo_path(item.get("path"))
        content = str(item.get("content") or item.get("content_preview") or "")
        if not path or not content or _is_test(path):
            continue
        for record in extract_symbol_records(content):
            key = (path, record["name"], record["kind"])
            if key in seen:
                continue
            seen.add(key)
            records.append({"path": path, **record})
            if len(records) >= MAX_SYMBOL_RECORDS:
                return records
    return records


def build_execution_flow(
    raw_contents: list[dict],
    relationships: list[dict],
    structure: dict | None,
    known_files: set[str],
) -> dict:
    content_by_path = {
        normalize_repo_path(item.get("path")): str(item.get("content") or item.get("content_preview") or "")
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    }
    entries = {
        normalize_repo_path(path)
        for path in (structure or {}).get("entry_points", [])
        if normalize_repo_path(path) in known_files
    }
    roles = {path: _role(path, content, entries) for path, content in content_by_path.items()}
    edges: list[dict] = []
    adjacency: dict[str, list[str]] = defaultdict(list)
    seen_edges: set[tuple[str, str]] = set()
    for relationship in relationships:
        source = normalize_repo_path(relationship.get("source"))
        target = normalize_repo_path(relationship.get("target"))
        if (
            relationship.get("type") != "internal_import"
            or source not in content_by_path
            or target not in content_by_path
            or (source, target) in seen_edges
        ):
            continue
        seen_edges.add((source, target))
        adjacency[source].append(target)
        edges.append(
            {
                "source": source,
                "target": target,
                "relationship": "imports",
                "evidence_type": "resolved_internal_import",
                "evidence_strength": "strong",
            }
        )
        if len(edges) >= MAX_FLOW_EDGES:
            break

    chains: list[dict] = []
    chain_seen: set[tuple[str, ...]] = set()
    starts = list(entries) or [source for source in adjacency if not _is_test(source)]
    role_order = {"entry": 0, "router": 1, "ui": 1, "auth": 2, "service": 2, "adapter": 3, "data": 4}
    for start in sorted(starts, key=lambda path: (path not in entries, path)):
        chain = [start]
        visited = {start}
        current = start
        while len(chain) < MAX_CHAIN_FILES:
            candidates = [path for path in adjacency.get(current, []) if path not in visited and not _is_test(path)]
            if not candidates:
                break
            current_role = role_order.get(roles.get(current, ""), 2)
            candidates.sort(
                key=lambda path: (
                    role_order.get(roles.get(path, ""), 3) < current_role,
                    abs(role_order.get(roles.get(path, ""), 3) - current_role),
                    path,
                )
            )
            current = candidates[0]
            visited.add(current)
            chain.append(current)
        if len(chain) >= 2 and tuple(chain) not in chain_seen:
            chain_seen.add(tuple(chain))
            chains.append(
                {
                    "files": chain,
                    "roles": [roles.get(path, "implementation") for path in chain],
                    "evidence_strength": "strong",
                }
            )
        if len(chains) >= MAX_FLOW_CHAINS:
            break

    participating = {path for edge in edges for path in (edge["source"], edge["target"])} | entries
    nodes = [
        {"path": path, "role": roles.get(path, "implementation"), "was_read": True}
        for path in sorted(participating, key=lambda path: (path not in entries, path))[:MAX_FLOW_NODES]
    ]
    return {"nodes": nodes, "edges": edges, "chains": chains}


def rerank_important_files(
    important_files: list[str],
    raw_contents: list[dict],
    relationships: list[dict],
    structure: dict | None,
    execution_flow: dict | None = None,
) -> list[str]:
    """Rerank already-discovered candidates using evidence; never expand read scope."""
    candidates = list(dict.fromkeys(normalize_repo_path(path) for path in important_files if normalize_repo_path(path)))
    read_paths = {normalize_repo_path(item.get("path")) for item in raw_contents}
    content_by_path = {
        normalize_repo_path(item.get("path")): str(item.get("content") or item.get("content_preview") or "")
        for item in raw_contents
    }
    entries = {normalize_repo_path(path) for path in (structure or {}).get("entry_points", [])}
    entry_order = {
        normalize_repo_path(path): index
        for index, path in enumerate((structure or {}).get("entry_points", []))
    }
    primary_entries = {
        path for path, index in entry_order.items()
        if index == 0
    }
    incoming: Counter[str] = Counter()
    outgoing: Counter[str] = Counter()
    public_exports: Counter[str] = Counter()
    entry_dependencies: Counter[str] = Counter()
    for relationship in relationships:
        if relationship.get("type") != "internal_import":
            continue
        source = normalize_repo_path(relationship.get("source"))
        target = normalize_repo_path(relationship.get("target"))
        if source and target:
            outgoing[source] += 1
            incoming[target] += 1
            if len(entries) <= 4 and source in primary_entries:
                entry_dependencies[target] += 1
            if _basename(source) in {"__init__.py", "index.js", "index.jsx", "index.ts", "index.tsx"}:
                public_exports[target] += 1
    flow_paths = {
        normalize_repo_path(path)
        for chain in (execution_flow or {}).get("chains", [])
        for path in chain.get("files", [])
    }
    entry_roots: set[str] = set()
    for entry in entries:
        parts = entry.split("/")
        if "src" in parts:
            entry_roots.add("/".join(parts[: parts.index("src")]))
        elif len(parts) > 1:
            entry_roots.add(parts[0])

    def score(path: str) -> tuple[int, int, str]:
        value = _importance_score(path)
        content = content_by_path.get(path, "")
        role = _role(path, content, entries)
        basename = _basename(path)
        parts = _parts(path)
        if path in read_paths:
            value += 5
        if basename.startswith("readme") and len(parts) == 1:
            value += 60
        if basename in {"package.json", "pyproject.toml", "cargo.toml", "go.mod"} and len(parts) == 1:
            value += 20
        if basename in {"pnpm-workspace.yaml", "lerna.json", "nx.json"} and len(parts) == 1:
            value += 18
        if path in entries:
            value += max(12, 36 - entry_order.get(path, 4) * 6)
        if path in flow_paths:
            value += 18
        value += min(incoming[path] * 5, 20) + min(outgoing[path] * 3, 9)
        value += min(public_exports[path] * 12, 24)
        value += min(entry_dependencies[path] * 18, 30)
        if any(path.startswith(f"{entry.rsplit('/', 1)[0]}/") for entry in entries if "/" in entry):
            value += 14
        if role in {"router", "service", "data", "auth", "adapter"}:
            value += 14
        elif role == "ui":
            value += 8
        if any(signal in importance_signals(path) for signal in ("framework_route", "api_boundary", "authentication_role", "data_role")):
            value += 8
        if content and extract_symbol_records(content):
            value += 7
        if re.search(r"\bexport\s+(?:default\s+)?(?:function|class|const|\{)", content):
            value += 8
        if any(part in {"examples", "example", "playground", "fixtures", "fixture", "templates", "template"} for part in parts):
            value -= 55
        if _is_test(path):
            value -= 80
        if _is_lint_config(path):
            value -= 48
        if _is_private_helper(path):
            value -= 28
        if basename in {"utils.py", "utils.ts", "utils.tsx", "globals.py", "compat.py"} and incoming[path] < 2 and not public_exports[path]:
            value -= 18
        if basename in {"setup.py", "__version__.py"}:
            value -= 22
        if basename.startswith("readme") and len(parts) > 1:
            value -= 14
        if _is_nested_manifest(path):
            root = "/".join(path.split("/")[:-1])
            value += 16 if root in entry_roots else -14
        if basename.startswith("layout.") and path not in entries and len(parts) > 2:
            value -= 18
        if basename in {"dockerfile", "docker-compose.yml", "docker-compose.yaml", "tsconfig.json"}:
            value -= 22
        if basename.startswith("tsconfig.") or basename.endswith(".lint.json"):
            value -= 45
        return (-value, path.count("/"), path.lower())

    ranked = sorted(candidates, key=score)
    confident = [path for path in ranked if -score(path)[0] >= MIN_PRESENTED_IMPORTANCE_SCORE]
    return confident[:MAX_PRESENTED_IMPORTANT_FILES]
