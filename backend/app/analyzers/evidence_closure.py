"""Deterministic, bounded evidence closure after the initial smart-selection pass."""

from __future__ import annotations

from collections import Counter, defaultdict

from app.analyzers.evidence_ir_models import EvidenceIR, EvidenceRelationship
from app.analyzers.semantic_architecture_models import SemanticArchitecture


MAX_EVIDENCE_CLOSURE_DEPTH = 2
MAX_EVIDENCE_CLOSURE_FILES = 4
MAX_EVIDENCE_CLOSURE_FILES_PER_DEPTH = 2
MIN_REPLACEMENT_VALUE_MARGIN = 60

CLOSURE_RELATIONSHIP_TYPES = {
    "auth_dependency",
    "auth_usage",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "invokes",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "re_exports",
    "route_registration",
    "workflow_registration",
}

RELATIONSHIP_VALUES = {
    "route_registration": 100,
    "re_exports": 90,
    "auth_dependency": 90,
    "auth_usage": 90,
    "database_query": 90,
    "database_read": 90,
    "database_write": 90,
    "dependency_injection": 80,
    "workflow_registration": 80,
    "module_registration": 75,
    "middleware_registration": 75,
    "plugin_registration": 75,
    "loader_composition": 70,
    "invokes": 65,
}

ROLE_VALUES = {
    "entry_point": 110,
    "authentication": 100,
    "data": 100,
    "external_integration": 95,
    "routes": 95,
    "services": 90,
    "configuration": 80,
    "core_runtime": 55,
    "manifest": 110,
    "workspace": 110,
    "documentation": 100,
}

PROTECTED_BOUNDARY_ROLES = {
    "authentication",
    "configuration",
    "data",
    "external_integration",
}

HIGH_VALUE_TARGET_ROLES = {
    "authentication",
    "configuration",
    "data",
    "external_integration",
    "services",
}

BOUNDARY_CONTINUITY_TYPES = {
    "auth_dependency",
    "auth_usage",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "re_exports",
    "route_registration",
    "workflow_registration",
}


def evidence_supported_target_role(
    detected_role: str,
    relationship_types: set[str],
) -> str:
    """Refine a closure target role only from explicit relationship semantics."""
    if relationship_types.intersection({"auth_dependency", "auth_usage"}):
        return "authentication"
    if relationship_types.intersection(
        {"database_query", "database_read", "database_write"}
    ):
        return "data"
    if "config_read" in relationship_types:
        return "configuration"
    if relationship_types.intersection({"re_exports", "route_registration"}):
        return "routes"
    if relationship_types.intersection(
        {"module_registration", "workflow_registration"}
    ):
        return "services"
    return detected_role


def _under_root(path: str, root: str) -> bool:
    return root == "." or path == root or path.startswith(f"{root}/")


def _flow_context(
    architecture: SemanticArchitecture,
) -> tuple[dict[str, set[str]], dict[tuple[str, str | None], set[str]], dict[str, str]]:
    by_evidence: dict[str, set[str]] = defaultdict(set)
    by_endpoint: dict[tuple[str, str | None], set[str]] = defaultdict(set)
    entry_by_flow: dict[str, str] = {}
    for flow in architecture.principal_flows:
        entry = next((step.file for step in flow.steps if step.file), "")
        entry_by_flow[flow.flow_id] = entry
        for evidence_id in flow.evidence_ids:
            by_evidence[evidence_id].add(flow.flow_id)
        terminal = flow.steps[-1] if flow.steps else None
        if terminal and terminal.file and terminal.symbol:
            by_endpoint[(terminal.file, terminal.symbol)].add(flow.flow_id)
    return by_evidence, by_endpoint, entry_by_flow


def _target_flow_ids(
    relationship: EvidenceRelationship,
    by_evidence: dict[str, set[str]],
    by_endpoint: dict[tuple[str, str | None], set[str]],
) -> set[str]:
    flow_ids = set(by_evidence.get(relationship.evidence_id, ()))
    if relationship.source_symbol:
        flow_ids.update(
            by_endpoint.get(
                (relationship.source_file, relationship.source_symbol), ()
            )
        )
    return flow_ids


def discover_evidence_closure_targets(
    *,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    selection_details: list[dict],
    eligible_internal_paths: set[str],
    target_roles: dict[str, str],
    primary_runtime_roots: tuple[str, ...],
    depth: int,
) -> list[dict]:
    """Find unread internal targets that directly extend current principal flows."""
    selected = {item["path"] for item in selection_details}
    by_evidence, by_endpoint, entry_by_flow = _flow_context(architecture)
    grouped: dict[str, dict] = {}
    for relationship in ir.relationships:
        target = relationship.target_file
        if (
            not relationship.direct
            or relationship.relationship_type not in CLOSURE_RELATIONSHIP_TYPES
            or not target
            or target in selected
            or target not in eligible_internal_paths
            or not any(_under_root(target, root) for root in primary_runtime_roots)
        ):
            continue
        flow_ids = _target_flow_ids(relationship, by_evidence, by_endpoint)
        if not flow_ids:
            continue
        role = target_roles.get(target, "core_runtime")
        if (
            role not in HIGH_VALUE_TARGET_ROLES
            and relationship.relationship_type not in BOUNDARY_CONTINUITY_TYPES
        ):
            continue
        relationship_value = RELATIONSHIP_VALUES.get(
            relationship.relationship_type, 0
        )
        value = (
            50
            + ROLE_VALUES.get(role, 45)
            + 120
            + relationship_value
            - max(0, depth - 1) * 25
        )
        if relationship.relationship_type in {
            "route_registration",
            "auth_dependency",
            "auth_usage",
            "database_query",
            "database_read",
            "database_write",
            "workflow_registration",
            "module_registration",
            "middleware_registration",
            "plugin_registration",
        }:
            value += 30
        current = grouped.setdefault(
            target,
            {
                "path": target,
                "role": role,
                "depth": depth,
                "value": value,
                "flow_ids": set(),
                "source_entry_points": set(),
                "source_files": set(),
                "relationship_types": set(),
                "evidence_ids": set(),
            },
        )
        current["value"] = max(current["value"], value)
        current["flow_ids"].update(flow_ids)
        current["source_entry_points"].update(
            entry_by_flow[flow_id]
            for flow_id in flow_ids
            if entry_by_flow.get(flow_id)
        )
        current["source_files"].add(relationship.source_file)
        current["relationship_types"].add(relationship.relationship_type)
        current["evidence_ids"].add(relationship.evidence_id)

    targets: list[dict] = []
    for value in grouped.values():
        value["value"] += min(30, max(0, len(value["evidence_ids"]) - 1) * 10)
        targets.append(
            {
                **value,
                "flow_ids": sorted(value["flow_ids"]),
                "source_entry_points": sorted(value["source_entry_points"]),
                "source_files": sorted(value["source_files"]),
                "relationship_types": sorted(value["relationship_types"]),
                "evidence_ids": sorted(value["evidence_ids"]),
            }
        )
    return sorted(
        targets,
        key=lambda item: (-item["value"], item["path"].lower()),
    )


def _relationship_paths(
    ir: EvidenceIR, relationship_types: set[str] | None = None
) -> set[str]:
    return {
        path
        for item in ir.relationships
        if relationship_types is None or item.relationship_type in relationship_types
        for path in (item.source_file, item.target_file)
        if path
    }


def protected_selection_paths(
    *,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    selection_details: list[dict],
) -> set[str]:
    protected = {
        item["path"]
        for item in selection_details
        if item.get("selection_pass") == 1
        or item.get("primary_anchor")
        or item.get("anchor_distance") == 1
        or item.get("detected_role") in PROTECTED_BOUNDARY_ROLES
        or (
            item.get("detected_role") == "entry_point"
            and item.get("runtime_priority") == "primary"
        )
        or item.get("evidence_closure_admitted")
    }
    protected.update(
        step.file
        for flow in architecture.principal_flows
        for step in flow.steps
        if step.file
    )
    protected.update(
        _relationship_paths(
            ir,
            {
                "auth_dependency",
                "auth_usage",
                "config_read",
                "database_query",
                "database_read",
                "database_write",
                "external_api_call",
            },
        )
    )
    return protected


def rank_evidence_closure_evictions(
    *,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    selection_details: list[dict],
) -> list[dict]:
    """Rank only unprotected selected files from safest to hardest to evict."""
    protected = protected_selection_paths(
        ir=ir,
        architecture=architecture,
        selection_details=selection_details,
    )
    role_counts = Counter(
        (item.get("runtime_id"), item.get("detected_role"))
        for item in selection_details
    )
    relationship_counts = Counter()
    architectural_counts = Counter()
    for relationship in ir.relationships:
        for path in (relationship.source_file, relationship.target_file):
            if not path:
                continue
            relationship_counts[path] += 1
            if relationship.relationship_type not in {"imports", "re_exports"}:
                architectural_counts[path] += 1
    symbol_counts = Counter(item.file for item in ir.symbols)

    values: list[dict] = []
    for detail in selection_details:
        path = detail["path"]
        if path in protected:
            continue
        role = detail.get("detected_role") or "core_runtime"
        runtime_priority = detail.get("runtime_priority") or "repository"
        value = {
            "primary": 50,
            "connected": 30,
            "secondary": 20,
            "repository": 25,
            "auxiliary": 0,
        }.get(runtime_priority, 20)
        value += 90 if detail.get("primary_anchor") else 45 if detail.get("anchor_distance") == 1 else 0
        value += ROLE_VALUES.get(role, 45)
        value += min(45, architectural_counts[path] * 15)
        value += min(20, symbol_counts[path] * 2)
        if relationship_counts[path] == 0:
            value -= 25
        if path.rsplit("/", 1)[-1].lower().startswith("index."):
            value -= 25
        if "/ui/" in f"/{path.lower()}/" or "/components/" in f"/{path.lower()}/":
            value -= 30
        duplicate_count = role_counts[(detail.get("runtime_id"), role)]
        if duplicate_count > 2:
            value -= min(30, (duplicate_count - 2) * 10)
        if detail.get("was_read") is False:
            value -= 50
        values.append(
            {
                "path": path,
                "value": value,
                "role": role,
                "runtime_priority": runtime_priority,
                "duplicate_role_coverage": duplicate_count,
                "architectural_relationships": architectural_counts[path],
                "symbol_count": symbol_counts[path],
            }
        )
    return sorted(values, key=lambda item: (item["value"], item["path"].lower()))
