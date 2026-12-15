"""Build a compact architecture graph from Phase 2 and Phase 3 evidence only.

No source parsing, path-role inference, architecture templates, or LLM calls are
performed here.  The old public graph builders remain independent and unchanged.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict

from app.analyzers.evidence_ir_models import (
    EvidenceIR,
    EvidenceRelationship,
    stable_record_id,
)
from app.analyzers.evidence_semantics import (
    endpoint_is_licensed,
    relationship_is_projectable,
    symbol_matches,
)
from app.analyzers.semantic_component_contracts import (
    component_owns_endpoint,
    component_role_projection_is_licensed,
    endpoint_key,
)
from app.analyzers.evidence_architecture_graph_models import (
    ArchitectureGraphEdge,
    ArchitectureGraphFlow,
    ArchitectureGraphGroup,
    ArchitectureGraphNode,
    EvidenceArchitectureGraph,
    GraphPruningSummary,
)
from app.analyzers.semantic_architecture_models import (
    FlowStep,
    PrincipalFlow,
    SemanticArchitecture,
    SemanticComponent,
    VerifiedInterface,
)


HARD_MAX_GRAPH_NODES = 24
HARD_MAX_GRAPH_EDGES = 40
SMALL_GRAPH_NODE_LIMIT = 8
SMALL_GRAPH_EDGE_LIMIT = 10
NORMAL_GRAPH_NODE_LIMIT = 18
NORMAL_GRAPH_EDGE_LIMIT = 28

COMPONENT_NODE_TYPES = {
    "authentication": "authentication",
    "cli": "cli_subsystem",
    "configuration": "configuration",
    "data_access": "data_access",
    "external_integration": "external_integration",
    "models_schema": "models_schema",
    "plugin_system": "plugin_runtime_subsystem",
    "public_library_api": "entry_point",
    "route_controller": "route_controller",
    "runtime_subsystem": "runtime_subsystem",
    "server": "server",
    "service_domain": "service_domain",
    "ui_page": "ui_page",
    "worker_job": "worker_job",
}

EDGE_LABELS = {
    "authenticates_with": "authenticates with",
    "authorizes": "authorizes through",
    "consumes": "consumes",
    "delegates_to": "delegates to",
    "invokes": "invokes",
    "loads_config_from": "loads configuration from",
    "publishes": "publishes to",
    "queries": "queries",
    "reads_env": "reads environment from",
    "reads_from": "reads from",
    "renders": "renders",
    "returns": "returns to",
    "routes_to": "routes to",
    "sends_request_to": "sends requests to",
    "transforms": "transforms through",
    "writes_to": "writes to",
}


def _component_node_id(component_id: str) -> str:
    return stable_record_id("GN", record_type="component", component_id=component_id)


def _runtime_node_id(unit_id: str) -> str:
    return stable_record_id("GN", record_type="runtime", unit_id=unit_id)


def _interface_node_id(interface_id: str) -> str:
    return stable_record_id("GN", record_type="interface", interface_id=interface_id)


def _flow_step_node_id(flow_id: str, step_id: str) -> str:
    return stable_record_id(
        "GN", record_type="flow_step", flow_id=flow_id, step_id=step_id
    )


def _boundary_key(relationship: EvidenceRelationship) -> tuple[str, str]:
    target = (
        relationship.external_target
        or relationship.target_symbol
        or relationship.target_file
        or "unknown"
    )
    lowered = target.lower()
    if relationship.relationship_type.startswith("database_"):
        node_type = "database_storage"
    elif relationship.relationship_type == "config_read":
        node_type = "configuration"
    elif relationship.relationship_type in {"auth_dependency", "auth_usage", "authorization"}:
        node_type = "authentication"
    elif relationship.relationship_type in {
        "event_consumption",
        "event_publication",
        "event_registration",
    }:
        node_type = "event_boundary"
    else:
        node_type = "external_service"

    if lowered.startswith(("environment:", "process.env.", "os.environ")):
        root = "environment"
    else:
        root = target.split(".", 1)[0].split(":", 1)[0]
    return node_type, root or target


def _boundary_label(node_type: str, root: str) -> str:
    if node_type == "configuration" and root.lower() == "environment":
        return "Environment"
    if node_type == "database_storage":
        return f"{root} data boundary"
    if node_type == "authentication":
        return f"{root} authentication boundary"
    if node_type == "event_boundary":
        return f"{root} event boundary"
    return root


def _boundary_responsibility(node_type: str, label: str) -> str:
    descriptions = {
        "authentication": f"Verified authentication mechanism represented by {label}.",
        "configuration": f"Verified configuration or environment boundary represented by {label}.",
        "database_storage": f"Verified persistence boundary represented by {label}.",
        "event_boundary": f"Verified event registration or consumption boundary represented by {label}.",
        "external_service": f"Verified outbound integration boundary represented by {label}.",
    }
    return descriptions[node_type]


def _relationship_target_name(relationship: EvidenceRelationship) -> str | None:
    return relationship.external_target or relationship.target_symbol


def _graph_relationship_type(
    relationship: EvidenceRelationship,
    source_node_type: str,
    target_node_type: str,
) -> str | None:
    kind = relationship.relationship_type
    if kind == "route_registration":
        return "routes_to"
    if kind == "database_read":
        return "reads_from"
    if kind == "database_write":
        return "writes_to"
    if kind == "database_query":
        return "queries"
    if kind == "auth_dependency":
        return "authorizes"
    if kind == "authorization":
        return "authorizes"
    if kind == "auth_usage":
        if target_node_type == "authentication":
            return "authenticates_with"
        if target_node_type in {"external_integration", "service_domain"}:
            return "delegates_to"
        return "invokes"
    if kind == "config_read":
        target = (_relationship_target_name(relationship) or "").lower()
        return (
            "reads_env"
            if target.startswith(("environment:", "process.env.", "os.environ"))
            else "loads_config_from"
        )
    if kind == "external_api_call":
        return "sends_request_to"
    if kind == "event_registration":
        return None
    if kind == "event_publication":
        return "publishes"
    if kind == "event_consumption":
        return "consumes"
    if kind in {
        "event_registration",
        "loader_composition",
        "middleware_registration",
        "module_registration",
        "plugin_registration",
        "workflow_registration",
    }:
        return None
    if kind == "renders":
        return "renders"
    if kind == "dependency_injection":
        return "delegates_to"
    if kind == "invokes":
        if source_node_type in {"route_controller", "route_handler"} and (
            target_node_type
            in {
                "authentication",
                "data_access",
                "database_storage",
                "external_integration",
                "service_domain",
            }
        ):
            return "delegates_to"
        return "invokes"
    return "invokes"


def _node_endpoint_is_licensed(
    node: dict | ArchitectureGraphNode,
    relationship: EvidenceRelationship,
    *,
    endpoint: str,
) -> bool:
    def value(name: str, default):
        return node.get(name, default) if isinstance(node, dict) else getattr(node, name)

    node_type = value("type", "")
    owned_files = value("owned_files", ())
    owned_symbols = value("owned_symbols", ())
    owned_endpoints = value("owned_endpoints", ())
    if endpoint == "target" and node_type in {
        "authentication",
        "configuration",
        "database_storage",
        "event_boundary",
        "external_service",
    }:
        target = _relationship_target_name(relationship)
        return bool(target and symbol_matches(owned_symbols, target))
    if relationship.relationship_type == "route_registration":
        if endpoint == "source" and node_type == "route_handler":
            return component_owns_endpoint(
                owned_files=owned_files,
                owned_endpoints=owned_endpoints,
                relationship=relationship,
                endpoint="target",
            )
        if endpoint == "source":
            return component_owns_endpoint(
                owned_files=owned_files,
                owned_endpoints=owned_endpoints,
                relationship=relationship,
                endpoint="source",
            )
        return bool(
            component_owns_endpoint(
                owned_files=owned_files,
                owned_endpoints=owned_endpoints,
                relationship=relationship,
                endpoint="target",
            )
        )
    if owned_endpoints:
        return component_owns_endpoint(
            owned_files=owned_files,
            owned_endpoints=owned_endpoints,
            relationship=relationship,
            endpoint=endpoint,
        )
    return endpoint_is_licensed(
        owned_files=owned_files,
        owned_symbols=owned_symbols,
        relationship=relationship,
        endpoint=endpoint,
    )


def _projection_is_licensed(
    source_node: dict | ArchitectureGraphNode,
    target_node: dict | ArchitectureGraphNode,
    relationship: EvidenceRelationship,
    graph_type: str | None,
) -> bool:
    if not graph_type or not relationship_is_projectable(relationship):
        return False
    if not _node_endpoint_is_licensed(
        source_node, relationship, endpoint="source"
    ) or not _node_endpoint_is_licensed(
        target_node, relationship, endpoint="target"
    ):
        return False
    target_type = (
        target_node.get("type", "")
        if isinstance(target_node, dict)
        else target_node.type
    )
    type_targets = {
        "auth_dependency": {"authentication"},
        "auth_usage": {"authentication"},
        "authorization": {"authentication"},
        "config_read": {"configuration"},
        "database_query": {"data_access", "database_storage", "models_schema"},
        "database_read": {"data_access", "database_storage", "models_schema"},
        "database_write": {"data_access", "database_storage", "models_schema"},
        "external_api_call": {"external_integration", "external_service"},
        "route_registration": {"route_controller", "route_handler"},
    }
    allowed_targets = type_targets.get(relationship.relationship_type)
    if allowed_targets is not None and target_type not in allowed_targets:
        return False
    source_type = (
        source_node.get("type", "")
        if isinstance(source_node, dict)
        else source_node.type
    )
    return component_role_projection_is_licensed(
        source_type, target_type, relationship
    )


def _confidence(values: list[str]) -> str:
    return "high" if values and all(value == "high" for value in values) else "medium"


def _component_for_file(
    components: list[SemanticComponent], path: str | None
) -> SemanticComponent | None:
    if not path:
        return None
    matches = [item for item in components if path in item.files]
    return matches[0] if len(matches) == 1 else None


def _component_for_relationship_endpoint(
    components: list[SemanticComponent],
    relationship: EvidenceRelationship,
    endpoint: str,
) -> SemanticComponent | None:
    matches = [
        item
        for item in components
        if component_owns_endpoint(
            owned_files=item.files,
            owned_endpoints=item.owned_endpoints,
            relationship=relationship,
            endpoint=endpoint,  # type: ignore[arg-type]
        )
    ]
    return matches[0] if len(matches) == 1 else None


def _selected_interfaces(
    architecture: SemanticArchitecture,
) -> list[VerifiedInterface]:
    first_transition_ids = {
        transition.evidence_ids[0]
        for flow in architecture.principal_flows
        for transition in flow.transitions[:1]
        if transition.evidence_ids
    }
    selected: list[VerifiedInterface] = []
    for interface in architecture.interfaces:
        if interface.type in {"cli_command", "event_handler"} or (
            interface.type == "http_route"
            and bool(first_transition_ids.intersection(interface.evidence_ids))
        ):
            selected.append(interface)
    return selected


def _interface_flow_ids(
    interface: VerifiedInterface, architecture: SemanticArchitecture
) -> tuple[str, ...]:
    evidence = set(interface.evidence_ids)
    return tuple(
        flow.flow_id
        for flow in architecture.principal_flows
        if evidence.intersection(flow.evidence_ids)
    )


def _flow_participation(
    architecture: SemanticArchitecture,
) -> dict[str, set[str]]:
    participation: dict[str, set[str]] = defaultdict(set)
    for flow in architecture.principal_flows:
        for step in flow.steps:
            if step.component_id:
                participation[step.component_id].add(flow.flow_id)
    return participation


def build_evidence_architecture_graph(
    architecture: SemanticArchitecture,
    ir: EvidenceIR,
) -> EvidenceArchitectureGraph:
    """Build the independent Phase 4 graph from approved internal records."""
    relationship_by_id = {
        relationship.evidence_id: relationship for relationship in ir.relationships
    }
    nodes: dict[str, dict] = {}
    node_add_attempts = 0
    component_node_ids: dict[str, str] = {}
    runtime_node_ids: dict[str, str] = {}
    interface_node_ids: dict[str, str] = {}
    interface_by_evidence: dict[str, str] = {}
    flow_step_overrides: dict[tuple[str, str], str] = {}
    subsystem_group_labels: dict[str, str] = {}
    flow_participation = _flow_participation(architecture)
    flow_ids_by_evidence: dict[str, set[str]] = defaultdict(set)
    for flow in architecture.principal_flows:
        for evidence_id in flow.evidence_ids:
            flow_ids_by_evidence[evidence_id].add(flow.flow_id)

    def add_node(value: dict) -> str:
        nonlocal node_add_attempts
        node_add_attempts += 1
        node_id = value["node_id"]
        existing = nodes.get(node_id)
        if existing is None:
            value["owned_files"] = set(value.get("owned_files", ()))
            value["owned_symbols"] = set(value.get("owned_symbols", ()))
            value["owned_endpoints"] = set(value.get("owned_endpoints", ()))
            value["group_ids"] = set(value.get("group_ids", ()))
            value["principal_flow_ids"] = set(value.get("principal_flow_ids", ()))
            value["evidence_ids"] = set(value.get("evidence_ids", ()))
            nodes[node_id] = value
        else:
            for key in (
                "owned_files",
                "owned_symbols",
                "owned_endpoints",
                "group_ids",
                "principal_flow_ids",
                "evidence_ids",
            ):
                existing[key].update(value.get(key, ()))
            existing["rank_score"] = max(
                existing["rank_score"], value.get("rank_score", 0)
            )
            if value.get("confidence") == "medium":
                existing["confidence"] = "medium"
        return node_id

    for unit in architecture.runtime_units:
        node_id = _runtime_node_id(unit.unit_id)
        runtime_node_ids[unit.unit_id] = node_id
        add_node(
            {
                "node_id": node_id,
                "type": "runtime_deployable",
                "label": unit.name,
                "responsibility": unit.responsibility,
                "owned_files": unit.entry_points,
                "owned_symbols": (),
                "owned_endpoints": tuple(
                    endpoint_key(path, None) for path in unit.entry_points
                ),
                "runtime_unit_id": unit.unit_id,
                "group_ids": (
                    stable_record_id("GG", record_type="runtime", unit_id=unit.unit_id),
                ),
                "principal_flow_ids": tuple(
                    flow.flow_id
                    for flow in architecture.principal_flows
                    if any(
                        step.component_id in unit.owned_component_ids
                        for step in flow.steps
                    )
                ),
                "evidence_ids": unit.evidence_ids,
                "confidence": unit.confidence,
                "rank_score": 9_000,
            }
        )

    component_position = {
        component.component_id: index
        for index, component in enumerate(architecture.components)
    }
    for component in architecture.components:
        node_id = _component_node_id(component.component_id)
        component_node_ids[component.component_id] = node_id
        runtime_unit_id = component.runtime_unit_ids[0] if component.runtime_unit_ids else None
        group_ids = (
            (
                stable_record_id(
                    "GG", record_type="runtime", unit_id=runtime_unit_id
                ),
            )
            if runtime_unit_id
            else ()
        )
        add_node(
            {
                "node_id": node_id,
                "type": COMPONENT_NODE_TYPES.get(component.type, component.type),
                "label": component.name,
                "responsibility": component.responsibility,
                "owned_files": component.files,
                "owned_symbols": component.symbols,
                "owned_endpoints": component.owned_endpoints,
                "runtime_unit_id": runtime_unit_id,
                "group_ids": group_ids,
                "principal_flow_ids": flow_participation.get(
                    component.component_id, set()
                ),
                "evidence_ids": component.evidence_ids,
                "confidence": component.confidence,
                "rank_score": (
                    6_000
                    - component_position[component.component_id] * 25
                    + len(flow_participation.get(component.component_id, ())) * 1_000
                ),
            }
        )

    selected_interfaces = _selected_interfaces(architecture)
    for interface in selected_interfaces:
        node_id = _interface_node_id(interface.interface_id)
        interface_node_ids[interface.interface_id] = node_id
        flow_ids = _interface_flow_ids(interface, architecture)
        relationship_evidence = [
            relationship_by_id[evidence_id]
            for evidence_id in interface.evidence_ids
            if evidence_id in relationship_by_id
        ]
        # An interface node owns its verified handler, not every symbol touched
        # by downstream evidence attached for inspection. Treating downstream
        # targets as owned is what licensed the rejected Pretix projections.
        symbols = {interface.handler_symbol} if interface.handler_symbol else set()
        node_type = {
            "cli_command": "cli_entry",
            "event_handler": "event_handler",
            "http_route": "route_handler",
        }.get(interface.type, "entry_point")
        add_node(
            {
                "node_id": node_id,
                "type": node_type,
                "label": interface.name,
                "responsibility": (
                    f"Verified {interface.type.replace('_', ' ')} owned by "
                    f"{interface.handler_file}:{interface.handler_symbol or 'module entry'}."
                ),
                "owned_files": (interface.handler_file,),
                "owned_symbols": symbols,
                "owned_endpoints": (
                    endpoint_key(interface.handler_file, interface.handler_symbol),
                ),
                "runtime_unit_id": interface.runtime_unit_id,
                "group_ids": (
                    stable_record_id(
                        "GG",
                        record_type="runtime",
                        unit_id=interface.runtime_unit_id,
                    ),
                ),
                "principal_flow_ids": flow_ids,
                "evidence_ids": interface.evidence_ids,
                "confidence": interface.confidence,
                "rank_score": 9_500 + len(flow_ids) * 1_000,
            }
        )
        if interface.type in {"cli_command", "http_route"}:
            for evidence_id in interface.evidence_ids:
                relationship = relationship_by_id.get(evidence_id)
                if relationship is None:
                    continue
                if interface.type == "http_route" and (
                    relationship.relationship_type != "route_registration"
                ):
                    continue
                interface_by_evidence[evidence_id] = node_id

    def base_step_node_id(
        flow: PrincipalFlow,
        step: FlowStep,
        transition_evidence_id: str | None = None,
        *,
        source: bool = False,
    ) -> str | None:
        override = flow_step_overrides.get((flow.flow_id, step.step_id))
        if override:
            return override
        if source and transition_evidence_id in interface_by_evidence:
            return interface_by_evidence[transition_evidence_id]
        if step.component_id:
            return component_node_ids.get(step.component_id)
        return None

    # When a whole principal flow lives inside one semantic component, retain
    # only its architecturally meaningful verified steps so the flow remains
    # visible instead of becoming an unsupported self-edge.
    for flow in architecture.principal_flows:
        mapped = {
            component_node_ids.get(step.component_id)
            for step in flow.steps
            if step.component_id
        }
        mapped.discard(None)
        has_interface_start = bool(
            flow.transitions
            and flow.transitions[0].evidence_ids
            and flow.transitions[0].evidence_ids[0] in interface_by_evidence
        )
        if (
            len(mapped) != 1
            or any(step.component_id is None for step in flow.steps)
            or has_interface_start
            or len(flow.transitions) < 2
        ):
            continue
        parent_component_id = next(
            step.component_id for step in flow.steps if step.component_id
        )
        parent = next(
            item
            for item in architecture.components
            if item.component_id == parent_component_id
        )
        runtime_unit_id = (
            parent.runtime_unit_ids[0] if parent.runtime_unit_ids else None
        )
        subsystem_group_id = stable_record_id(
            "GG",
            record_type="subsystem",
            component_id=parent_component_id,
            flow_id=flow.flow_id,
        )
        subsystem_group_labels[subsystem_group_id] = parent.name
        for index, step in enumerate(flow.steps):
            incident_ids = set()
            if index > 0:
                incident_ids.update(flow.transitions[index - 1].evidence_ids)
            if index < len(flow.transitions):
                incident_ids.update(flow.transitions[index].evidence_ids)
            node_id = _flow_step_node_id(flow.flow_id, step.step_id)
            flow_step_overrides[(flow.flow_id, step.step_id)] = node_id
            add_node(
                {
                    "node_id": node_id,
                    "type": "runtime_subsystem_step",
                    "label": step.symbol or step.label,
                    "responsibility": (
                        f"Verified step in the principal flow: {flow.name}."
                    ),
                    "owned_files": (step.file,) if step.file else (),
                    "owned_symbols": (step.symbol,) if step.symbol else (),
                    "owned_endpoints": (
                        (endpoint_key(step.file, step.symbol),) if step.file else ()
                    ),
                    "runtime_unit_id": runtime_unit_id,
                    "group_ids": tuple(
                        group_id
                        for group_id in (
                            (
                                stable_record_id(
                                    "GG",
                                    record_type="runtime",
                                    unit_id=runtime_unit_id,
                                )
                                if runtime_unit_id
                                else None
                            ),
                            subsystem_group_id,
                        )
                        if group_id
                    ),
                    "principal_flow_ids": (flow.flow_id,),
                    "evidence_ids": incident_ids,
                    "confidence": flow.confidence,
                    "rank_score": 10_000,
                    "parent_component_id": parent_component_id,
                    "subsystem_group_id": subsystem_group_id,
                }
            )

    boundary_node_ids: dict[tuple[str, str], str] = {}

    def ensure_boundary_node(
        relationship: EvidenceRelationship,
        *,
        flow_ids: tuple[str, ...] = (),
    ) -> str:
        key = _boundary_key(relationship)
        node_type, root = key
        node_id = boundary_node_ids.get(key)
        if node_id is None:
            node_id = stable_record_id(
                "GN", record_type="boundary", node_type=node_type, root=root.lower()
            )
            boundary_node_ids[key] = node_id
        label = _boundary_label(node_type, root)
        named_target = _relationship_target_name(relationship)
        add_node(
            {
                "node_id": node_id,
                "type": node_type,
                "label": label,
                "responsibility": _boundary_responsibility(node_type, label),
                "owned_files": (
                    (relationship.target_file,) if relationship.target_file else ()
                ),
                "owned_symbols": ((named_target,) if named_target else ()),
                "owned_endpoints": (),
                "runtime_unit_id": None,
                "group_ids": (
                    stable_record_id("GG", record_type="external_boundaries"),
                ),
                "principal_flow_ids": flow_ids,
                "evidence_ids": (relationship.evidence_id,),
                "confidence": relationship.confidence,
                "rank_score": 5_500 + len(flow_ids) * 1_000,
            }
        )
        return node_id

    edges: dict[tuple[str, str, str], dict] = {}
    edge_add_attempts = 0

    def add_edge(
        source_node_id: str | None,
        target_node_id: str | None,
        relationship: EvidenceRelationship,
        *,
        flow_ids: tuple[str, ...] = (),
        rank_score: int,
    ) -> str | None:
        nonlocal edge_add_attempts
        if (
            not source_node_id
            or not target_node_id
            or source_node_id == target_node_id
            or source_node_id not in nodes
            or target_node_id not in nodes
        ):
            return None
        graph_type = _graph_relationship_type(
            relationship,
            nodes[source_node_id]["type"],
            nodes[target_node_id]["type"],
        )
        if not _projection_is_licensed(
            nodes[source_node_id],
            nodes[target_node_id],
            relationship,
            graph_type,
        ):
            return None
        edge_add_attempts += 1
        assert graph_type is not None
        key = (source_node_id, target_node_id, graph_type)
        existing = edges.get(key)
        if existing is None:
            edge_id = stable_record_id(
                "GE",
                source_node_id=source_node_id,
                target_node_id=target_node_id,
                relationship_type=graph_type,
            )
            existing = {
                "edge_id": edge_id,
                "source_node_id": source_node_id,
                "target_node_id": target_node_id,
                "relationship_type": graph_type,
                "label": EDGE_LABELS[graph_type],
                "evidence_ids": set(),
                "principal_flow_ids": set(),
                "direct": True,
                "confidence_values": [],
                "rank_score": rank_score,
            }
            edges[key] = existing
        existing["evidence_ids"].add(relationship.evidence_id)
        existing["principal_flow_ids"].update(flow_ids)
        existing["direct"] = existing["direct"] and relationship.direct
        existing["confidence_values"].append(relationship.confidence)
        existing["rank_score"] = max(existing["rank_score"], rank_score)
        nodes[source_node_id]["evidence_ids"].add(relationship.evidence_id)
        nodes[target_node_id]["evidence_ids"].add(relationship.evidence_id)
        nodes[source_node_id]["principal_flow_ids"].update(flow_ids)
        nodes[target_node_id]["principal_flow_ids"].update(flow_ids)
        return existing["edge_id"]

    collapsed_by_flow: dict[str, set[str]] = defaultdict(set)
    provisional_flow_nodes: dict[str, list[str]] = defaultdict(list)

    for flow in architecture.principal_flows:
        steps_by_id = {step.step_id: step for step in flow.steps}
        for transition in flow.transitions:
            if not transition.evidence_ids:
                continue
            evidence_id = transition.evidence_ids[0]
            relationship = relationship_by_id.get(evidence_id)
            # A caller handoff or method ownership is a documented boundary,
            # not a direct source relationship to project as a graph edge.
            if relationship is None or transition.relationship_type != relationship.relationship_type:
                continue
            source_step = steps_by_id.get(transition.source_step_id)
            target_step = steps_by_id.get(transition.target_step_id)
            if source_step is None or target_step is None:
                continue
            source_node_id = base_step_node_id(
                flow,
                source_step,
                evidence_id,
                source=True,
            )
            target_node_id = base_step_node_id(flow, target_step)
            if target_node_id is None and (
                relationship.external_target or not relationship.target_file
            ):
                target_node_id = ensure_boundary_node(
                    relationship, flow_ids=(flow.flow_id,)
                )
            if source_node_id == target_node_id and source_node_id:
                collapsed_by_flow[flow.flow_id].update(transition.evidence_ids)
                nodes[source_node_id]["evidence_ids"].update(
                    transition.evidence_ids
                )
            else:
                add_edge(
                    source_node_id,
                    target_node_id,
                    relationship,
                    flow_ids=(flow.flow_id,),
                    rank_score=10_000,
                )
            for node_id in (source_node_id, target_node_id):
                if node_id and (
                    not provisional_flow_nodes[flow.flow_id]
                    or provisional_flow_nodes[flow.flow_id][-1] != node_id
                ):
                    provisional_flow_nodes[flow.flow_id].append(node_id)

    # Add deduplicated component-level transitions, ranked after principal flows.
    for position, transition in enumerate(architecture.semantic_transitions):
        source_node_id = component_node_ids.get(transition.source_component_id)
        target_node_id = component_node_ids.get(transition.target_component_id)
        for evidence_id in transition.evidence_ids:
            if evidence_id in interface_by_evidence:
                continue
            relationship = relationship_by_id.get(evidence_id)
            if relationship:
                add_edge(
                    source_node_id,
                    target_node_id,
                    relationship,
                    rank_score=4_000 - min(position, 500),
                )

    # Cross-cutting concerns may expose a verified named boundary not owned by
    # a semantic component, such as environment, database session, or urllib3.
    for concern in architecture.cross_cutting_concerns:
        for evidence_id in concern.evidence_ids:
            relationship = relationship_by_id.get(evidence_id)
            if relationship is None:
                continue
            source_component = _component_for_relationship_endpoint(
                architecture.components, relationship, "source"
            )
            target_component = _component_for_relationship_endpoint(
                architecture.components, relationship, "target"
            )
            source_node_id = (
                component_node_ids.get(source_component.component_id)
                if source_component
                else None
            )
            target_node_id = (
                component_node_ids.get(target_component.component_id)
                if target_component
                else None
            )
            boundary_worthy = (
                relationship.relationship_type
                in {
                    "config_read",
                    "event_consumption",
                    "event_registration",
                    "external_api_call",
                }
                or evidence_id in flow_ids_by_evidence
            )
            if (
                target_node_id is None
                and boundary_worthy
                and (relationship.external_target or not relationship.target_file)
                and (relationship.external_target or relationship.target_symbol)
            ):
                target_node_id = ensure_boundary_node(relationship)
            add_edge(
                source_node_id,
                target_node_id,
                relationship,
                rank_score=3_000,
            )

    # Selected verified interfaces become graph entry nodes. HTTP entries expose
    # only route-registration evidence; CLI entries expose their direct dispatch;
    # event registration points from the owner to the verified handler.
    for interface in selected_interfaces:
        interface_node_id = interface_node_ids[interface.interface_id]
        for evidence_id in interface.evidence_ids:
            relationship = relationship_by_id.get(evidence_id)
            if relationship is None:
                continue
            if interface.type == "http_route" and (
                relationship.relationship_type != "route_registration"
            ):
                continue
            relationship_flow_ids = tuple(
                sorted(flow_ids_by_evidence.get(evidence_id, ()))
            )
            if interface.type == "cli_command" and not relationship_flow_ids:
                continue
            source_component = _component_for_relationship_endpoint(
                architecture.components, relationship, "source"
            )
            target_component = _component_for_relationship_endpoint(
                architecture.components, relationship, "target"
            )
            source_component_node = (
                component_node_ids.get(source_component.component_id)
                if source_component
                else None
            )
            target_component_node = (
                component_node_ids.get(target_component.component_id)
                if target_component
                else None
            )
            if interface.type == "event_handler":
                add_edge(
                    source_component_node,
                    interface_node_id,
                    relationship,
                    flow_ids=relationship_flow_ids,
                    rank_score=7_000,
                )
                continue
            target_node_id = target_component_node
            if target_node_id is None and (
                relationship.external_target or not relationship.target_file
            ) and (
                relationship.external_target or relationship.target_symbol
            ):
                target_node_id = ensure_boundary_node(
                    relationship, flow_ids=relationship_flow_ids
                )
            add_edge(
                interface_node_id,
                target_node_id,
                relationship,
                flow_ids=relationship_flow_ids,
                rank_score=8_000,
            )

    candidate_node_count = len(nodes)
    candidate_edge_count = len(edges)
    small_graph = architecture.raw_relationship_count < 100
    node_limit = min(
        HARD_MAX_GRAPH_NODES,
        SMALL_GRAPH_NODE_LIMIT if small_graph else NORMAL_GRAPH_NODE_LIMIT,
    )
    edge_limit = min(
        HARD_MAX_GRAPH_EDGES,
        SMALL_GRAPH_EDGE_LIMIT if small_graph else NORMAL_GRAPH_EDGE_LIMIT,
    )

    degree: dict[str, int] = defaultdict(int)
    for edge in edges.values():
        degree[edge["source_node_id"]] += 1
        degree[edge["target_node_id"]] += 1
    for node_id, node in nodes.items():
        node["rank_score"] += degree[node_id] * 10

    required_flow_nodes = {
        node_id
        for values in provisional_flow_nodes.values()
        for node_id in values
    }
    required_runtime_nodes = set(runtime_node_ids.values())
    shadowed_component_ids = {
        interface.component_id for interface in selected_interfaces
    }
    shadowed_component_node_ids = {
        component_node_ids[component_id]
        for component_id in shadowed_component_ids
        if component_id in component_node_ids
        and degree[component_node_ids[component_id]] == 0
    }
    ranked_node_ids = sorted(
        (node_id for node_id in nodes if node_id not in shadowed_component_node_ids),
        key=lambda node_id: (
            node_id not in required_flow_nodes,
            node_id not in required_runtime_nodes,
            -nodes[node_id]["rank_score"],
            nodes[node_id]["label"].lower(),
            node_id,
        ),
    )
    visible_node_ids = set(ranked_node_ids[:node_limit])

    ranked_edges = sorted(
        (
            edge
            for edge in edges.values()
            if edge["source_node_id"] in visible_node_ids
            and edge["target_node_id"] in visible_node_ids
        ),
        key=lambda edge: (
            -edge["rank_score"],
            -len(edge["principal_flow_ids"]),
            -len(edge["evidence_ids"]),
            edge["edge_id"],
        ),
    )
    visible_edge_values = ranked_edges[:edge_limit]
    visible_edge_ids = {edge["edge_id"] for edge in visible_edge_values}
    evidence_to_edges: dict[str, list[str]] = defaultdict(list)
    for edge in visible_edge_values:
        for evidence_id in edge["evidence_ids"]:
            evidence_to_edges[evidence_id].append(edge["edge_id"])

    visible_nodes = [
        ArchitectureGraphNode(
            node_id=value["node_id"],
            type=value["type"],
            label=value["label"],
            responsibility=value["responsibility"],
            owned_files=tuple(sorted(value["owned_files"])),
            owned_symbols=tuple(sorted(value["owned_symbols"])),
            runtime_unit_id=value.get("runtime_unit_id"),
            group_ids=tuple(sorted(value["group_ids"])),
            principal_flow_ids=tuple(sorted(value["principal_flow_ids"])),
            evidence_ids=tuple(sorted(value["evidence_ids"])),
            confidence=value["confidence"],
            rank_score=value["rank_score"],
            owned_endpoints=tuple(sorted(value["owned_endpoints"])),
        )
        for node_id in ranked_node_ids
        if node_id in visible_node_ids
        for value in (nodes[node_id],)
    ]
    visible_edges = [
        ArchitectureGraphEdge(
            edge_id=value["edge_id"],
            source_node_id=value["source_node_id"],
            target_node_id=value["target_node_id"],
            relationship_type=value["relationship_type"],
            label=value["label"],
            evidence_ids=tuple(sorted(value["evidence_ids"])),
            principal_flow_ids=tuple(sorted(value["principal_flow_ids"])),
            direct=value["direct"],
            confidence=_confidence(value["confidence_values"]),
            rank_score=value["rank_score"],
        )
        for value in visible_edge_values
    ]

    graph_flows: list[ArchitectureGraphFlow] = []
    for flow in architecture.principal_flows:
        edge_ids = {
            edge_id
            for evidence_id in flow.evidence_ids
            for edge_id in evidence_to_edges.get(evidence_id, ())
            if edge_id in visible_edge_ids
        }
        represented = {
            evidence_id
            for evidence_id in flow.evidence_ids
            if evidence_to_edges.get(evidence_id)
            or evidence_id in collapsed_by_flow[flow.flow_id]
        }
        node_ids = tuple(
            node_id
            for node_id in provisional_flow_nodes[flow.flow_id]
            if node_id in visible_node_ids
        )
        total = len(flow.transitions)
        if total and not represented:
            continue
        graph_flows.append(
            ArchitectureGraphFlow(
                flow_id=flow.flow_id,
                name=flow.name,
                node_ids=node_ids,
                edge_ids=tuple(sorted(edge_ids)),
                collapsed_evidence_ids=tuple(
                    sorted(collapsed_by_flow[flow.flow_id])
                ),
                represented_transition_count=len(represented),
                total_transition_count=total,
                coverage=(len(represented) / total if total else 1.0),
                confidence=flow.confidence,
            )
        )

    groups: list[ArchitectureGraphGroup] = []
    for unit in architecture.runtime_units:
        group_id = stable_record_id(
            "GG", record_type="runtime", unit_id=unit.unit_id
        )
        group_nodes = tuple(
            node.node_id for node in visible_nodes if group_id in node.group_ids
        )
        if group_nodes:
            groups.append(
                ArchitectureGraphGroup(
                    group_id=group_id,
                    type=unit.type,
                    label=unit.name,
                    runtime_unit_id=unit.unit_id,
                    node_ids=group_nodes,
                    evidence_ids=unit.evidence_ids,
                    confidence=unit.confidence,
                )
            )
    external_group_id = stable_record_id("GG", record_type="external_boundaries")
    external_nodes = tuple(
        node.node_id for node in visible_nodes if external_group_id in node.group_ids
    )
    if external_nodes:
        groups.append(
            ArchitectureGraphGroup(
                group_id=external_group_id,
                type="external_boundaries",
                label="External and environment boundaries",
                runtime_unit_id=None,
                node_ids=external_nodes,
                evidence_ids=tuple(
                    sorted(
                        {
                            evidence_id
                            for node in visible_nodes
                            if node.node_id in external_nodes
                            for evidence_id in node.evidence_ids
                        }
                    )
                ),
                confidence=(
                    "high"
                    if all(
                        node.confidence == "high"
                        for node in visible_nodes
                        if node.node_id in external_nodes
                    )
                    else "medium"
                ),
            )
        )
    subsystem_groups: dict[str, list[ArchitectureGraphNode]] = defaultdict(list)
    for node in visible_nodes:
        for group_id in node.group_ids:
            if group_id not in {group.group_id for group in groups}:
                subsystem_groups[group_id].append(node)
    for group_id, group_nodes in sorted(subsystem_groups.items()):
        if len(group_nodes) < 2:
            continue
        groups.append(
            ArchitectureGraphGroup(
                group_id=group_id,
                type="major_subsystem",
                label=subsystem_group_labels.get(
                    group_id, f"{group_nodes[0].label} flow subsystem"
                ),
                runtime_unit_id=group_nodes[0].runtime_unit_id,
                node_ids=tuple(node.node_id for node in group_nodes),
                evidence_ids=tuple(
                    sorted(
                        {
                            evidence_id
                            for node in group_nodes
                            for evidence_id in node.evidence_ids
                        }
                    )
                ),
                confidence=(
                    "high"
                    if all(node.confidence == "high" for node in group_nodes)
                    else "medium"
                ),
            )
        )

    visible_degree: dict[str, int] = defaultdict(int)
    for edge in visible_edges:
        visible_degree[edge.source_node_id] += 1
        visible_degree[edge.target_node_id] += 1
    disconnected_components = [
        component.component_id
        for component in architecture.components
        if component_node_ids.get(component.component_id) in visible_node_ids
        and visible_degree[component_node_ids[component.component_id]] == 0
    ]

    graph = EvidenceArchitectureGraph(
        profile=architecture.profile,
        nodes=visible_nodes,
        edges=visible_edges,
        groups=groups,
        principal_flows=graph_flows,
        pruning=GraphPruningSummary(
            candidate_node_count=candidate_node_count,
            candidate_edge_count=candidate_edge_count,
            visible_node_count=len(visible_nodes),
            visible_edge_count=len(visible_edges),
            duplicate_nodes_collapsed=max(0, node_add_attempts - candidate_node_count),
            duplicate_edges_collapsed=max(0, edge_add_attempts - candidate_edge_count),
            low_value_nodes_pruned=max(0, candidate_node_count - len(visible_nodes)),
            low_value_edges_pruned=max(0, candidate_edge_count - len(visible_edges)),
            node_limit=node_limit,
            edge_limit=edge_limit,
        ),
        missing_architecture_evidence=[
            asdict(item) for item in architecture.missing_architecture_evidence
        ],
        disconnected_valid_component_ids=disconnected_components,
    )
    graph.validation_errors = validate_evidence_architecture_graph(graph, ir)
    return graph


def _node_supports_source(
    node: ArchitectureGraphNode, relationship: EvidenceRelationship
) -> bool:
    return _node_endpoint_is_licensed(node, relationship, endpoint="source")


def _node_supports_target(
    node: ArchitectureGraphNode, relationship: EvidenceRelationship
) -> bool:
    return _node_endpoint_is_licensed(node, relationship, endpoint="target")


def validate_evidence_architecture_graph(
    graph: EvidenceArchitectureGraph,
    ir: EvidenceIR,
) -> list[str]:
    """Reject any visible edge not traceable to concrete Phase 2 evidence."""
    errors: list[str] = []
    registry = ir.evidence_registry
    relationships = {
        relationship.evidence_id: relationship for relationship in ir.relationships
    }
    nodes = {node.node_id: node for node in graph.nodes}
    if len(nodes) != len(graph.nodes):
        errors.append("graph:duplicate_node_id")
    if len(graph.nodes) > HARD_MAX_GRAPH_NODES:
        errors.append("graph:node_limit_exceeded")
    if len(graph.edges) > HARD_MAX_GRAPH_EDGES:
        errors.append("graph:edge_limit_exceeded")
    for node in graph.nodes:
        if not node.evidence_ids:
            errors.append(f"{node.node_id}:missing_evidence")
        for evidence_id in node.evidence_ids:
            if evidence_id not in registry:
                errors.append(f"{node.node_id}:unknown_evidence:{evidence_id}")

    seen_edges: set[str] = set()
    for edge in graph.edges:
        if edge.edge_id in seen_edges:
            errors.append(f"{edge.edge_id}:duplicate_edge_id")
        seen_edges.add(edge.edge_id)
        source = nodes.get(edge.source_node_id)
        target = nodes.get(edge.target_node_id)
        if source is None or target is None:
            errors.append(f"{edge.edge_id}:unknown_endpoint")
            continue
        if not edge.evidence_ids:
            errors.append(f"{edge.edge_id}:missing_evidence")
        if not edge.direct:
            errors.append(f"{edge.edge_id}:inferred_visible_edge")
        for evidence_id in edge.evidence_ids:
            relationship = relationships.get(evidence_id)
            if relationship is None:
                errors.append(f"{edge.edge_id}:unknown_relationship:{evidence_id}")
                continue
            expected_type = _graph_relationship_type(
                relationship, source.type, target.type
            )
            if expected_type != edge.relationship_type:
                errors.append(f"{edge.edge_id}:type_mismatch:{evidence_id}")
            if not _projection_is_licensed(
                source, target, relationship, expected_type
            ):
                errors.append(f"{edge.edge_id}:unlicensed_projection:{evidence_id}")
            if not relationship.direct:
                errors.append(f"{edge.edge_id}:indirect_evidence:{evidence_id}")
            if not _node_supports_source(source, relationship):
                errors.append(f"{edge.edge_id}:source_mismatch:{evidence_id}")
            if not _node_supports_target(target, relationship):
                errors.append(f"{edge.edge_id}:target_mismatch:{evidence_id}")

    edge_ids = {edge.edge_id for edge in graph.edges}
    node_ids = set(nodes)
    for flow in graph.principal_flows:
        if any(node_id not in node_ids for node_id in flow.node_ids):
            errors.append(f"{flow.flow_id}:unknown_flow_node")
        if any(edge_id not in edge_ids for edge_id in flow.edge_ids):
            errors.append(f"{flow.flow_id}:unknown_flow_edge")
        if flow.represented_transition_count > flow.total_transition_count:
            errors.append(f"{flow.flow_id}:invalid_coverage")
        if not 0.0 <= flow.coverage <= 1.0:
            errors.append(f"{flow.flow_id}:invalid_coverage_rate")
    return sorted(set(errors))


def evidence_architecture_graph_summary(
    graph: EvidenceArchitectureGraph,
) -> dict:
    evidence_count = sum(len(edge.evidence_ids) for edge in graph.edges)
    return {
        "profile": graph.profile,
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "node_type_diversity": len({node.type for node in graph.nodes}),
        "principal_flow_coverage_rate": (
            sum(flow.coverage for flow in graph.principal_flows)
            / len(graph.principal_flows)
            if graph.principal_flows
            else 1.0
        ),
        "edge_evidence_coverage_rate": (
            sum(bool(edge.evidence_ids) for edge in graph.edges) / len(graph.edges)
            if graph.edges
            else 1.0
        ),
        "edge_evidence_count": evidence_count,
        "direct_edge_count": sum(edge.direct for edge in graph.edges),
        "inferred_edge_count": sum(not edge.direct for edge in graph.edges),
        "unsupported_edge_count": len(graph.validation_errors),
        "disconnected_valid_component_count": len(
            graph.disconnected_valid_component_ids
        ),
        "missing_architecture_count": len(graph.missing_architecture_evidence),
        "pruning": asdict(graph.pruning) if graph.pruning else {},
    }
