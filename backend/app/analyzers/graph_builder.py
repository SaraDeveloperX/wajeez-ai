"""Build a graph (nodes + edges) from important files and import relationships."""

from __future__ import annotations

import re

MAX_NODES = 300
MAX_EDGES = 500

# Heuristic: bare names that don't start with "." "/" "@/" and have no "/"
# are likely third-party packages.
_PACKAGE_PATTERN = re.compile(r"^[a-zA-Z@][a-zA-Z0-9._-]*$")

# Patterns that indicate a project-internal import
_INTERNAL_PREFIXES = (".", "/", "@/", "~/")


def _classify_target(target: str) -> str:
    """Return node type for an import target string."""
    # Internal / relative imports
    if any(target.startswith(p) for p in _INTERNAL_PREFIXES):
        return "internal_import"

    # Scoped npm packages like @nestjs/core
    if target.startswith("@") and "/" in target:
        return "package"

    # Bare package names (no slashes, no dots-as-path)
    if _PACKAGE_PATTERN.match(target) and "/" not in target:
        return "package"

    # Contains slashes but not a relative path → likely internal
    if "/" in target:
        return "internal_import"

    return "import"


def _make_label(path: str) -> str:
    """Derive a short label from a path or import string."""
    # Strip leading ./ or @/
    cleaned = path.lstrip("./").lstrip("@/").lstrip("~/")
    # Take the last segment
    parts = cleaned.rsplit("/", 1)
    return parts[-1] if parts[-1] else cleaned


def build_graph(
    important_files: list[str],
    import_relationships: list[dict],
) -> dict:
    """Build graph_json from important files and import relationships.

    Parameters
    ----------
    important_files:
        List of file paths from the file-tree summary.
    import_relationships:
        List of relationship dicts with source, target, type, raw_import.

    Returns
    -------
    Dict with ``nodes`` and ``edges`` lists.
    """
    nodes: dict[str, dict] = {}  # id → node dict
    edges: list[dict] = []
    edge_keys: set[tuple[str, str]] = set()

    def _add_node(node_id: str, node_type: str) -> None:
        if node_id in nodes or len(nodes) >= MAX_NODES:
            return
        nodes[node_id] = {
            "id": node_id,
            "label": _make_label(node_id),
            "type": node_type,
        }

    # 1. Add nodes for all important files
    for path in important_files:
        _add_node(path, "file")

    # 2. Process import relationships → nodes + edges
    for rel in import_relationships:
        source: str = rel.get("source", "")
        target: str = rel.get("target", "")
        if not source or not target:
            continue

        # Source is always a file
        _add_node(source, "file")

        # Resolved internal imports already point to verified repository paths.
        relationship_type = str(rel.get("type") or "imports")
        target_type = "file" if relationship_type == "internal_import" else _classify_target(target)
        _add_node(target, target_type)

        # Add edge (deduplicated)
        edge_key = (source, target)
        if edge_key not in edge_keys and len(edges) < MAX_EDGES:
            edges.append({
                "source": source,
                "target": target,
                "type": relationship_type,
            })
            edge_keys.add(edge_key)

    return {
        "nodes": list(nodes.values()),
        "edges": edges,
    }
