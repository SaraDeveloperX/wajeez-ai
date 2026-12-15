"""Positive semantic contracts for professional architecture components.

Relationships already pass the Phase 7G semantic boundary before reaching this
module.  A component role still needs a second, independent contract: exact
symbol/file ownership plus role-specific structural or relationship evidence.
Paths and selector buckets may corroborate a role, but never create one.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Literal

from app.analyzers.evidence_ir_models import (
    EvidenceFile,
    EvidenceIR,
    EvidenceRelationship,
    EvidenceSymbol,
)
from app.analyzers.evidence_semantics import relationship_is_projectable


EndpointSide = Literal["source", "target"]


@dataclass(frozen=True)
class ComponentRoleContract:
    """Auditable positive evidence required for one component role."""

    name: str
    component_type: str
    required_structural_evidence: tuple[str, ...]
    allowed_source_contracts: tuple[str, ...]
    allowed_target_contracts: tuple[str, ...]
    allowed_anchor_types: tuple[str, ...]
    allowed_symbol_kinds: tuple[str, ...]
    ownership_rule: str
    disqualifying_conditions: tuple[str, ...]


@dataclass(frozen=True)
class ComponentMembership:
    role: str
    component_type: str
    file: str
    symbol: str | None
    evidence_ids: tuple[str, ...]
    reasons: tuple[str, ...]
    confidence: Literal["high", "medium"]

    @property
    def endpoint(self) -> str:
        return endpoint_key(self.file, self.symbol)


@dataclass(frozen=True)
class ComponentClassification:
    memberships: tuple[ComponentMembership, ...]
    unresolved: tuple[dict, ...]
    rejected: tuple[dict, ...]


def _contract(
    name: str,
    component_type: str,
    structural: tuple[str, ...],
    source: tuple[str, ...],
    target: tuple[str, ...],
    anchors: tuple[str, ...],
    symbols: tuple[str, ...],
    ownership: str,
    disqualifiers: tuple[str, ...],
) -> ComponentRoleContract:
    return ComponentRoleContract(
        name=name,
        component_type=component_type,
        required_structural_evidence=structural,
        allowed_source_contracts=source,
        allowed_target_contracts=target,
        allowed_anchor_types=anchors,
        allowed_symbol_kinds=symbols,
        ownership_rule=ownership,
        disqualifying_conditions=disqualifiers,
    )


COMPONENT_ROLE_CONTRACTS: dict[str, ComponentRoleContract] = {
    "runtime": _contract(
        "runtime",
        "runtime_subsystem",
        ("verified runtime anchor", "resolved runtime call endpoint"),
        (
            "handler_invocation",
            "module_registration",
            "native_runtime_delegation",
            "plugin_registration",
            "service_invocation",
            "workflow_registration",
        ),
        ("service_invocation",),
        (
            "framework_application",
            "http_server",
            "primary_package_entry",
            "server_startup",
            "user_facing_web_runtime",
        ),
        ("class", "function", "method"),
        "Own the exact verified runtime anchor or callable endpoint.",
        ("filename only", "folder only", "auxiliary runtime inherited from repository"),
    ),
    "route_api": _contract(
        "route_api",
        "route_controller",
        ("parsed route handler symbol", "verified route registration endpoint"),
        ("route_registration",),
        ("route_registration", "handler_invocation"),
        ("api_router_root", "graphql_root"),
        ("route_handler", "exported_handler"),
        "Own only the registrar module endpoint or resolved handler symbol.",
        ("generic urls filename", "generic get/post call", "framework presence elsewhere"),
    ),
    "service_domain": _contract(
        "service_domain",
        "service_domain",
        ("resolved service-call endpoint", "verified server action"),
        (
            "authentication",
            "authorization",
            "database_read",
            "database_write",
            "external_service_call",
            "http_network_request",
            "service_invocation",
        ),
        ("service_invocation",),
        ("workflow_engine",),
        ("function", "method", "server_action"),
        "Own an exact callable with a verified service relationship and domain/runtime corroboration.",
        ("generic helper call", "unresolved receiver", "route handler relabeled as service"),
    ),
    "authentication": _contract(
        "authentication",
        "authentication",
        ("verified authentication or authorization endpoint",),
        ("authentication", "authorization"),
        ("authentication", "authorization"),
        (),
        ("class", "dependency_alias", "function", "method"),
        "Own the exact auth guard, dependency, provider, or operation endpoint.",
        ("auth-shaped filename", "credential formatting", "auth consumer alone"),
    ),
    "data_persistence": _contract(
        "data_persistence",
        "data_access",
        ("verified persistence operation endpoint",),
        ("database_read", "database_write"),
        ("database_read", "database_write"),
        (),
        ("class", "function", "method"),
        "Own the exact persistence abstraction or non-handler callable that performs a verified operation.",
        ("data-shaped path", "generic get/save/execute", "handler relabeled as a data layer"),
    ),
    "configuration": _contract(
        "configuration",
        "configuration",
        ("verified configuration source or loader endpoint",),
        ("configuration_read", "environment_read"),
        ("configuration_read",),
        (),
        ("class", "config_object", "constant", "function"),
        "Own the resolved configuration object/source or a verified config loader.",
        ("config-shaped filename", "generic object access", "configuration consumer alone"),
    ),
    "external_integration": _contract(
        "external_integration",
        "external_integration",
        ("verified provider/client operation owned by an integration wrapper",),
        ("external_service_call", "http_network_request"),
        (),
        (),
        ("class", "function", "method"),
        "Own the exact wrapper callable that crosses a verified external boundary.",
        ("client filename", "client construction", "route handler relabeled as integration"),
    ),
    "worker_event": _contract(
        "worker_event",
        "worker_job",
        ("verified worker/event anchor", "resolved event handler endpoint"),
        ("event_handling", "event_publication"),
        ("event_handling",),
        ("event_runtime", "worker_runtime"),
        ("exported_handler", "function", "method"),
        "Own the exact registered/consumed handler or verified worker anchor.",
        ("task-shaped filename", "publisher relabeled as handler", "decorator as invocation"),
    ),
    "cli": _contract(
        "cli",
        "cli",
        ("verified CLI dispatcher anchor",),
        ("native_runtime_delegation", "service_invocation"),
        (),
        ("cli_dispatcher",),
        ("class", "function", "method"),
        "Own the exact CLI anchor endpoint and calls originating from it.",
        ("cli filename only", "management helper in a non-CLI product"),
    ),
    "library_framework_surface": _contract(
        "library_framework_surface",
        "public_library_api",
        ("verified public/framework anchor", "resolved public re-export"),
        ("handler_invocation", "module_import", "module_reexport", "python_re_exports", "python_exports", "service_invocation"),
        (),
        ("framework_application", "public_library_api"),
        ("class", "function", "method"),
        "Own the verified public export/anchor endpoint, not every symbol in its file.",
        ("generic __init__", "generic export", "application runtime forced into library role"),
    ),
    "ui_page": _contract(
        "ui_page",
        "ui_page",
        ("parsed React component symbol", "verified render target"),
        ("component_render",),
        ("component_render",),
        ("user_facing_web_runtime",),
        ("react_component",),
        "Own the exact parsed component or verified rendered component endpoint.",
        ("tsx extension alone", "folder alone"),
    ),
    "plugin_runtime": _contract(
        "plugin_runtime",
        "plugin_system",
        ("verified plugin registration endpoint",),
        ("plugin_registration",),
        ("plugin_registration",),
        (),
        ("class", "function", "method"),
        "Own the resolved plugin loader or registered plugin endpoint.",
        ("plugin-shaped filename", "generic loader call"),
    ),
}


COMPONENT_TYPE_TO_ROLE = {
    contract.component_type: role for role, contract in COMPONENT_ROLE_CONTRACTS.items()
}

SPECIALIZED_ROLE_PRIORITY = {
    "route_api": 0,
    "authentication": 1,
    "data_persistence": 2,
    "configuration": 3,
    "external_integration": 4,
    "worker_event": 5,
    "cli": 6,
    "library_framework_surface": 7,
    "plugin_runtime": 8,
    "ui_page": 9,
    "runtime": 10,
    "service_domain": 11,
}


def endpoint_key(file: str, symbol: str | None) -> str:
    return f"{file}#{symbol or ''}"


def _symbols_by_file(ir: EvidenceIR) -> dict[str, list[EvidenceSymbol]]:
    result: dict[str, list[EvidenceSymbol]] = defaultdict(list)
    for symbol in ir.symbols:
        result[symbol.file].append(symbol)
    return result


def _symbol_for_endpoint(
    symbols: dict[str, list[EvidenceSymbol]], file: str, symbol: str | None
) -> EvidenceSymbol | None:
    if not symbol:
        return None
    normalized = symbol.removeprefix("export ")
    exact = [
        item
        for item in symbols.get(file, ())
        if item.name.removeprefix("export ") == normalized
    ]
    return exact[0] if len(exact) == 1 else None


def _relationship_endpoint(
    relationship: EvidenceRelationship, side: EndpointSide
) -> tuple[str | None, str | None]:
    if side == "source":
        return relationship.source_file, relationship.source_symbol
    return relationship.target_file, relationship.target_symbol


def _add_candidate(
    candidates: dict[tuple[str, str, str | None], dict],
    *,
    role: str,
    file: str | None,
    symbol: str | None,
    evidence_id: str,
    reason: str,
    confidence: Literal["high", "medium"] = "high",
) -> None:
    if not file:
        return
    key = (role, file, symbol)
    candidate = candidates.setdefault(
        key,
        {
            "evidence_ids": set(),
            "reasons": set(),
            "confidence": confidence,
        },
    )
    candidate["evidence_ids"].add(evidence_id)
    candidate["reasons"].add(reason)
    if confidence == "medium":
        candidate["confidence"] = "medium"


def _anchor_role(anchor_type: str | None) -> str | None:
    if anchor_type == "cli_dispatcher":
        return "cli"
    if anchor_type in {"api_router_root", "graphql_root"}:
        return "route_api"
    if anchor_type in {"worker_runtime", "event_runtime"}:
        return "worker_event"
    if anchor_type == "public_library_api":
        return "library_framework_surface"
    if anchor_type in {
        "framework_application",
        "http_server",
        "primary_package_entry",
        "server_startup",
        "user_facing_web_runtime",
    }:
        return "runtime"
    if anchor_type == "workflow_engine":
        return "service_domain"
    return None


def _anchor_role_for_file(file: EvidenceFile) -> str | None:
    """Require explicit public-surface evidence before licensing library roles."""

    evidence = " ".join(file.anchor_evidence).lower()
    runtime_type = file.runtime_type.lower().replace("_", " ") if file.runtime_type else ""
    if file.anchor_type == "framework_application":
        framework_public_surface = (
            runtime_type in {"framework", "public library"}
            and any(
                marker in evidence
                for marker in (
                    "public asgi",
                    "public framework",
                    "public application callable",
                )
            )
        )
        return "library_framework_surface" if framework_public_surface else "runtime"
    role = _anchor_role(file.anchor_type)
    if role != "library_framework_surface":
        return role
    explicit_public_surface = any(
        marker in evidence
        for marker in (
            "manifest export",
            "package export",
            "package public export",
            "project export",
            "public client",
            "public package",
            "verified public export",
        )
    )
    return role if explicit_public_surface else None


def _module_anchor_is_licensed(
    file: EvidenceFile,
    role: str,
    relationships: Iterable[EvidenceRelationship],
) -> bool:
    outgoing = [
        item for item in relationships if item.source_file == file.path
    ]
    evidence = " ".join(file.anchor_evidence).lower()
    normalized = file.path.replace("\\", "/").lower()
    if role == "cli":
        manifest_bound = "manifest binding" in evidence and any(
            token in evidence for token in (":bin", "project-script", "console-script")
        )
        conventional_main = normalized.endswith("/__main__.py") and bool(outgoing)
        qualified_cli_import = any(
            (item.external_target or "").split(".", 1)[0].lower()
            in {"argparse", "cac", "click", "commander", "typer", "yargs"}
            for item in outgoing
            if item.relationship_type == "imports"
        )
        return manifest_bound or conventional_main or qualified_cli_import
    if role == "library_framework_surface":
        return any(
            item.relationship_type in {"imports", "re_exports"}
            and (item.target_file or item.external_target)
            for item in outgoing
        )
    if role == "route_api":
        return any(item.semantic_contract == "route_registration" for item in outgoing)
    if role in {"runtime", "service_domain", "worker_event"}:
        return bool(outgoing) and any(
            token in evidence
            for token in (
                "application construction",
                "manifest binding",
                "server construction",
                "server startup",
                "worker",
                "workflow",
            )
        )
    return False


def _endpoint_is_handler(symbol: EvidenceSymbol | None) -> bool:
    return bool(
        symbol
        and symbol.kind
        in {
            "exported_handler",
            "react_component",
            "route_handler",
            "server_action",
        }
    )


def _endpoint_has_outgoing_boundary(
    relationships: Iterable[EvidenceRelationship], file: str, symbol: str | None
) -> bool:
    return any(
        item.source_file == file
        and item.source_symbol == symbol
        and item.semantic_contract
        in {
            "authentication",
            "authorization",
            "database_read",
            "database_write",
            "external_service_call",
            "http_network_request",
            "native_runtime_delegation",
        }
        for item in relationships
    )


def _worker_event_context_is_licensed(
    relationship: EvidenceRelationship,
    target_file: EvidenceFile | None,
) -> bool:
    """Keep UI callbacks and generic listeners out of worker/event components."""

    if target_file and _anchor_role_for_file(target_file) == "worker_event":
        return True
    receiver = (relationship.receiver_identity or "").lower()
    qualified_runtime_tokens = {
        "broker",
        "celery",
        "consumer",
        "eventbus",
        "event_bus",
        "job",
        "kafka",
        "queue",
        "rabbit",
        "scheduler",
        "subscriber",
        "worker",
    }
    ui_tokens = {
        "document",
        "dom",
        "element",
        "eventtarget",
        "html",
        "react",
        "vue",
        "window",
    }
    if any(token in receiver for token in ui_tokens):
        return False
    if receiver and any(token in receiver for token in qualified_runtime_tokens):
        return True
    if relationship.evidence_type == "event_decorator":
        qualified = " ".join(
            value
            for value in (
                relationship.source_symbol,
                relationship.target_symbol,
                relationship.extraction_method,
            )
            if value
        ).lower()
        return any(token in qualified for token in qualified_runtime_tokens)
    return False


def classify_component_memberships(
    ir: EvidenceIR, *, repository_profile: str = "generic_repository"
) -> ComponentClassification:
    """Classify exact owned endpoints using positive component contracts only."""

    # Kept in the signature for compatibility with the Phase 3 builder.  Role
    # licensing is deliberately repository-profile agnostic: a profile may
    # affect presentation/grouping, never the semantic role of an endpoint.
    del repository_profile

    files: dict[str, EvidenceFile] = {
        item.path: item for item in ir.files if item.read_status == "read"
    }
    symbols = _symbols_by_file(ir)
    symbol_ids = {
        endpoint_key(item.file, item.name): item.symbol_id for item in ir.symbols
    }
    relationships = [
        item
        for item in ir.relationships
        if item.semantic_state == "semantically_verified"
    ]
    candidates: dict[tuple[str, str, str | None], dict] = {}
    rejected: list[dict] = []

    # Parsed structural symbols are positive evidence for only the narrow role
    # established by the parser. A generic function/class is never sufficient.
    for symbol in ir.symbols:
        if symbol.kind == "route_handler":
            _add_candidate(
                candidates,
                role="route_api",
                file=symbol.file,
                symbol=symbol.name,
                evidence_id=symbol.symbol_id,
                reason="parsed route-handler symbol",
            )
        elif symbol.kind == "react_component":
            _add_candidate(
                candidates,
                role="ui_page",
                file=symbol.file,
                symbol=symbol.name,
                evidence_id=symbol.symbol_id,
                reason="parsed React component symbol",
            )
        elif symbol.kind == "server_action":
            _add_candidate(
                candidates,
                role="service_domain",
                file=symbol.file,
                symbol=symbol.name,
                evidence_id=symbol.symbol_id,
                reason="parsed exported server action",
            )

    # Phase 7H/8A anchors are structural ownership facts. Prefer their exact
    # symbol where supplied by extraction; otherwise own module scope only.
    for file in files.values():
        if not file.primary_anchor:
            continue
        role = _anchor_role_for_file(file)
        if not role:
            rejected.append(
                {
                    "endpoint": endpoint_key(file.path, file.anchor_symbol),
                    "role": "library_framework_surface",
                    "evidence_id": file.file_id,
                    "reason": "public-surface anchor lacks an explicit package/manifest export contract",
                }
            )
            continue
        anchor_symbols = [
            symbol
            for symbol in symbols.get(file.path, ())
            if file.anchor_symbol
            and symbol.name.removeprefix("export ")
            == file.anchor_symbol.removeprefix("export ")
            and symbol.kind
            in COMPONENT_ROLE_CONTRACTS[role].allowed_symbol_kinds
        ]
        if anchor_symbols:
            for symbol in anchor_symbols:
                _add_candidate(
                    candidates,
                    role=role,
                    file=file.path,
                    symbol=symbol.name,
                    evidence_id=file.file_id,
                    reason=f"verified primary {file.anchor_type} anchor",
                )
        elif _module_anchor_is_licensed(file, role, relationships):
            _add_candidate(
                candidates,
                role=role,
                file=file.path,
                symbol=None,
                evidence_id=file.file_id,
                reason=f"verified primary {file.anchor_type} module anchor",
                confidence="medium",
            )
        else:
            rejected.append(
                {
                    "endpoint": endpoint_key(file.path, None),
                    "role": role,
                    "evidence_id": file.file_id,
                    "reason": "anchor metadata lacks an exact symbol or role-specific module contract",
                }
            )

    for relationship in relationships:
        contract = relationship.semantic_contract or ""
        source_symbol = _symbol_for_endpoint(
            symbols, relationship.source_file, relationship.source_symbol
        )
        target_symbol = (
            _symbol_for_endpoint(
                symbols,
                relationship.target_file,
                relationship.target_symbol,
            )
            if relationship.target_file
            else None
        )

        if contract in {"module_import", "module_reexport", "python_re_exports", "python_exports"}:
            source_file = files.get(relationship.source_file)
            typed_public = bool(
                contract in {"python_re_exports", "python_exports"}
                and relationship.extraction_method == "python_ast_typed"
                and relationship.relationship_type in {"re_exports", "exports"}
                and relationship.source_digest and relationship.provenance
                and target_symbol
            )
            source_is_public = typed_public or bool(
                source_file
                and _anchor_role_for_file(source_file)
                == "library_framework_surface"
                and contract == "module_reexport"
            )
            if source_is_public:
                _add_candidate(
                    candidates,
                    role="library_framework_surface",
                    file=relationship.source_file,
                    symbol=relationship.source_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="verified public module import/re-export surface",
                    confidence="medium",
                )
                if relationship.target_file and relationship.target_symbol:
                    _add_candidate(
                        candidates,
                        role="library_framework_surface",
                        file=relationship.target_file,
                        symbol=relationship.target_symbol,
                        evidence_id=relationship.evidence_id,
                        reason="resolved symbol exposed by verified public module surface",
                        confidence="medium",
                    )
            continue

        if contract == "route_registration":
            _add_candidate(
                candidates,
                role="route_api",
                file=relationship.source_file,
                symbol=relationship.source_symbol,
                evidence_id=relationship.evidence_id,
                reason="qualified route registrar endpoint",
            )
            _add_candidate(
                candidates,
                role="route_api",
                file=relationship.target_file,
                symbol=relationship.target_symbol,
                evidence_id=relationship.evidence_id,
                reason="resolved registered route handler",
            )
            continue

        if contract in {"authentication", "authorization"}:
            if relationship.target_file:
                _add_candidate(
                    candidates,
                    role="authentication",
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    evidence_id=relationship.evidence_id,
                    reason=f"verified {contract} endpoint",
                )
            continue

        if contract in {"database_read", "database_write"}:
            if relationship.target_file:
                _add_candidate(
                    candidates,
                    role="data_persistence",
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    evidence_id=relationship.evidence_id,
                    reason=f"resolved {contract.replace('_', ' ')} endpoint",
                )
            source_file = files.get(relationship.source_file)
            source_outgoing = [
                item
                for item in relationships
                if item.source_file == relationship.source_file
                and item.source_symbol == relationship.source_symbol
                and relationship_is_projectable(item)
            ]
            source_has_incoming = any(
                item.target_file == relationship.source_file
                and item.target_symbol == relationship.source_symbol
                for item in relationships
            )
            persistence_only_accessor = bool(
                source_has_incoming
                and source_outgoing
                and all(
                    item.semantic_contract in {"database_read", "database_write"}
                    for item in source_outgoing
                )
                and (
                    not source_file
                    or source_file.detected_role
                    not in {"authentication", "external_integration", "ui"}
                )
            )
            if (
                source_symbol
                and not _endpoint_is_handler(source_symbol)
                and (
                    (source_file and source_file.detected_role == "data")
                    or persistence_only_accessor
                )
            ):
                _add_candidate(
                    candidates,
                    role="data_persistence",
                    file=relationship.source_file,
                    symbol=relationship.source_symbol,
                    evidence_id=relationship.evidence_id,
                    reason=f"callable directly performs verified {contract.replace('_', ' ')}",
                )
            continue

        if contract in {"configuration_read", "environment_read"}:
            if relationship.target_file:
                _add_candidate(
                    candidates,
                    role="configuration",
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="resolved configuration source endpoint",
                )
            source_file = files.get(relationship.source_file)
            if source_symbol and source_file and source_file.detected_role == "configuration":
                _add_candidate(
                    candidates,
                    role="configuration",
                    file=relationship.source_file,
                    symbol=relationship.source_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="configuration loader reads verified configuration boundary",
                )
            continue

        if contract in {"external_service_call", "http_network_request"}:
            source_file = files.get(relationship.source_file)
            if (
                source_symbol
                and not _endpoint_is_handler(source_symbol)
                and source_file
                and source_file.detected_role == "external_integration"
            ):
                _add_candidate(
                    candidates,
                    role="external_integration",
                    file=relationship.source_file,
                    symbol=relationship.source_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="integration callable crosses verified external boundary",
                )
            continue

        if contract == "event_handling":
            target_file = files.get(relationship.target_file or "")
            if (
                relationship.target_file
                and _worker_event_context_is_licensed(relationship, target_file)
            ):
                _add_candidate(
                    candidates,
                    role="worker_event",
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="resolved registered event/job handler",
                )
            else:
                rejected.append(
                    {
                        "endpoint": endpoint_key(
                            relationship.target_file, relationship.target_symbol
                        ),
                        "role": "worker_event",
                        "evidence_id": relationship.evidence_id,
                        "reason": "event callback lacks a verified worker, queue, scheduler, or event-runtime context",
                    }
                )
            continue

        if contract == "plugin_registration":
            if relationship.target_file:
                _add_candidate(
                    candidates,
                    role="plugin_runtime",
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    evidence_id=relationship.evidence_id,
                    reason="resolved registered plugin endpoint",
                )
            _add_candidate(
                candidates,
                role="plugin_runtime",
                file=relationship.source_file,
                symbol=relationship.source_symbol,
                evidence_id=relationship.evidence_id,
                reason="verified plugin registrar endpoint",
            )
            continue

        if contract in {"module_registration", "workflow_registration"}:
            source_file = files.get(relationship.source_file)
            source_anchor_role = (
                _anchor_role_for_file(source_file) if source_file else None
            )
            if source_anchor_role in {"runtime", "worker_event", "service_domain"}:
                _add_candidate(
                    candidates,
                    role=source_anchor_role,
                    file=relationship.source_file,
                    symbol=relationship.source_symbol,
                    evidence_id=relationship.evidence_id,
                    reason=f"verified anchored {contract.replace('_', ' ')} owner",
                )
            else:
                rejected.append(
                    {
                        "endpoint": endpoint_key(
                            relationship.source_file, relationship.source_symbol
                        ),
                        "role": "runtime",
                        "evidence_id": relationship.evidence_id,
                        "reason": "registration owner lacks a verified runtime/domain anchor",
                    }
                )
            if relationship.target_file:
                target_file = files.get(relationship.target_file)
                target_anchor_role = (
                    _anchor_role_for_file(target_file) if target_file else None
                )
                target_role = "service_domain" if contract == "workflow_registration" else None
                if contract == "module_registration" and target_anchor_role in {
                    "runtime",
                    "worker_event",
                    "service_domain",
                }:
                    target_role = target_anchor_role
                if target_role:
                    _add_candidate(
                        candidates,
                        role=target_role,
                        file=relationship.target_file,
                        symbol=relationship.target_symbol,
                        evidence_id=relationship.evidence_id,
                        reason=f"resolved {contract.replace('_', ' ')} target",
                    )
                else:
                    rejected.append(
                        {
                            "endpoint": endpoint_key(
                                relationship.target_file,
                                relationship.target_symbol,
                            ),
                            "role": "runtime",
                            "evidence_id": relationship.evidence_id,
                            "reason": "registered module lacks a verified runtime/domain anchor",
                        }
                    )
            continue

        if contract in {"handler_invocation", "service_invocation"}:
            if not relationship.target_file or not target_symbol:
                continue
            target_file = files.get(relationship.target_file)
            target_anchor_role = (
                _anchor_role_for_file(target_file) if target_file else None
            )
            target_is_anchor = bool(
                target_file
                and target_file.primary_anchor
                and target_anchor_role
                and target_file.anchor_symbol
                and target_file.anchor_symbol.removeprefix("export ")
                == relationship.target_symbol.removeprefix("export ")
            )
            target_has_boundary = _endpoint_has_outgoing_boundary(
                relationships,
                relationship.target_file,
                relationship.target_symbol,
            )
            target_role = target_file.detected_role if target_file else ""
            if contract == "handler_invocation" and _endpoint_is_handler(target_symbol):
                role = "route_api"
            elif target_is_anchor and target_file:
                assert target_anchor_role is not None
                role = target_anchor_role
            elif (
                not _endpoint_is_handler(target_symbol)
                and (target_role == "services" or target_has_boundary)
            ):
                role = "service_domain"
            elif target_role == "core_runtime" and target_has_boundary:
                role = "runtime"
            else:
                rejected.append(
                    {
                        "endpoint": endpoint_key(
                            relationship.target_file, relationship.target_symbol
                        ),
                        "role": "service_domain",
                        "evidence_id": relationship.evidence_id,
                        "reason": "resolved local call lacks positive domain/runtime ownership evidence",
                    }
                )
                continue
            _add_candidate(
                candidates,
                role=role,
                file=relationship.target_file,
                symbol=relationship.target_symbol,
                evidence_id=relationship.evidence_id,
                reason=f"resolved {contract.replace('_', ' ')} target with role ownership evidence",
            )

    # Backward-compatible structural fallback for inputs that predate Phase 8A
    # anchor metadata. Only language-defined entry surfaces qualify; a selector
    # bucket or promising filename cannot make a helper an entry point.
    for file in files.values():
        if file.primary_anchor or file.detected_role != "entry_point":
            continue
        outgoing = [
            item
            for item in relationships
            if item.source_file == file.path
            and (
                relationship_is_projectable(item)
                or item.relationship_type in {"imports", "re_exports"}
            )
        ]
        if not outgoing:
            continue
        lower_path = file.path.replace("\\", "/").lower()
        if lower_path.endswith("/__main__.py"):
            role = "cli"
        else:
            rejected.append(
                {
                    "endpoint": endpoint_key(file.path, None),
                    "role": "runtime",
                    "evidence_id": outgoing[0].evidence_id,
                    "reason": "entry-point selection metadata lacks a structural runtime contract",
                }
            )
            continue
        source_symbols = {
            item.source_symbol
            for item in outgoing
            if item.source_symbol
            and _symbol_for_endpoint(symbols, file.path, item.source_symbol)
        }
        if source_symbols:
            for symbol in source_symbols:
                _add_candidate(
                    candidates,
                    role=role,
                    file=file.path,
                    symbol=symbol,
                    evidence_id=next(
                        item.evidence_id
                        for item in outgoing
                        if item.source_symbol == symbol
                    ),
                    reason="entry-point ownership corroborated by verified outgoing evidence",
                    confidence="medium",
                )
        else:
            _add_candidate(
                candidates,
                role=role,
                file=file.path,
                symbol=None,
                evidence_id=outgoing[0].evidence_id,
                reason="module entry ownership corroborated by verified outgoing evidence",
                confidence="medium",
            )

    # Expand role ownership only along verified internal calls from an already
    # licensed public/runtime endpoint. This is bounded and does not change the
    # relationship or principal-flow ranking algorithms.
    for _depth in range(2):
        owned_roles: dict[tuple[str, str | None], set[str]] = defaultdict(set)
        for candidate_role, candidate_file, candidate_symbol in candidates:
            owned_roles[(candidate_file, candidate_symbol)].add(candidate_role)
        added = False
        for relationship in relationships:
            if (
                relationship.semantic_contract
                not in {"handler_invocation", "service_invocation"}
                or not relationship.target_file
                or not relationship.target_symbol
                or not _symbol_for_endpoint(
                    symbols,
                    relationship.target_file,
                    relationship.target_symbol,
                )
            ):
                continue
            source_roles = owned_roles.get(
                (relationship.source_file, relationship.source_symbol), set()
            )
            if not source_roles.intersection(
                {
                    "cli",
                    "library_framework_surface",
                    "route_api",
                    "runtime",
                    "service_domain",
                    "worker_event",
                }
            ):
                continue
            target_file = files.get(relationship.target_file)
            if not target_file:
                continue
            target_owner = _symbol_for_endpoint(
                symbols,
                relationship.target_file,
                relationship.target_symbol,
            )
            class_name = (
                relationship.target_symbol.rsplit(".", 1)[0]
                if target_owner
                and target_owner.kind == "method"
                and "." in relationship.target_symbol
                else None
            )
            public_class = bool(
                class_name
                and (
                    "library_framework_surface",
                    relationship.target_file,
                    class_name,
                )
                in candidates
            )
            if public_class:
                role = "library_framework_surface"
            elif target_file.detected_role == "services":
                role = "service_domain"
            else:
                continue
            key = (role, relationship.target_file, relationship.target_symbol)
            if key in candidates:
                continue
            _add_candidate(
                candidates,
                role=role,
                file=relationship.target_file,
                symbol=relationship.target_symbol,
                evidence_id=relationship.evidence_id,
                reason="verified call reachable from a licensed public/runtime endpoint",
            )
            added = True
        if not added:
            break

    # One endpoint cannot be owned by unrelated architectural roles. Resolve
    # only when one candidate has strictly stronger positive semantics; ties are
    # retained as unresolved diagnostics and omitted.
    by_endpoint: dict[tuple[str, str | None], list[tuple[str, dict]]] = defaultdict(list)
    for (role, file, symbol), value in candidates.items():
        by_endpoint[(file, symbol)].append((role, value))

    memberships: list[ComponentMembership] = []
    unresolved: list[dict] = []
    for (file, symbol), values in sorted(
        by_endpoint.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        licensed_values: list[tuple[str, dict]] = []
        for role, value in values:
            contract = COMPONENT_ROLE_CONTRACTS[role]
            parsed_symbol = _symbol_for_endpoint(symbols, file, symbol)
            if symbol and parsed_symbol is None and role != "library_framework_surface":
                rejected.append(
                    {
                        "endpoint": endpoint_key(file, symbol),
                        "role": role,
                        "reason": "role endpoint is not an extracted symbol",
                    }
                )
                continue
            if (
                parsed_symbol
                and parsed_symbol.kind not in contract.allowed_symbol_kinds
            ):
                rejected.append(
                    {
                        "endpoint": endpoint_key(file, symbol),
                        "role": role,
                        "reason": f"symbol kind {parsed_symbol.kind} is not licensed by the component contract",
                    }
                )
                continue
            licensed_values.append((role, value))
        values = licensed_values
        if not values:
            continue
        if len(values) > 1:
            ordered = sorted(
                values,
                key=lambda item: (
                    SPECIALIZED_ROLE_PRIORITY[item[0]],
                    item[0],
                ),
            )
            first_role, first_value = ordered[0]
            first_reasons = " ".join(first_value["reasons"])
            structural_first = any(
                marker in first_reasons
                for marker in (
                    "parsed ",
                    "verified primary",
                    "resolved registered",
                    "verified authentication",
                    "verified authorization",
                    "directly performs verified",
                    "resolved database",
                )
            )
            if not structural_first:
                unresolved.append(
                    {
                        "endpoint": endpoint_key(file, symbol),
                        "candidate_roles": sorted(role for role, _ in values),
                        "reason": "multiple role contracts license the endpoint without a unique structural owner",
                    }
                )
                continue
            values = [(first_role, first_value)]
            unresolved.append(
                {
                    "endpoint": endpoint_key(file, symbol),
                    "candidate_roles": sorted(role for role, _ in ordered[1:]),
                    "resolved_role": first_role,
                    "reason": "specific structural contract outranked broader callable ownership",
                }
            )
        role, value = values[0]
        evidence_ids = set(value["evidence_ids"])
        symbol_id = symbol_ids.get(endpoint_key(file, symbol))
        if symbol_id:
            evidence_ids.add(symbol_id)
        memberships.append(
            ComponentMembership(
                role=role,
                component_type=COMPONENT_ROLE_CONTRACTS[role].component_type,
                file=file,
                symbol=symbol,
                evidence_ids=tuple(sorted(evidence_ids)),
                reasons=tuple(sorted(value["reasons"])),
                confidence=value["confidence"],
            )
        )

    return ComponentClassification(
        memberships=tuple(memberships),
        unresolved=tuple(unresolved),
        rejected=tuple(rejected),
    )


def component_owns_endpoint(
    *,
    owned_files: Iterable[str],
    owned_endpoints: Iterable[str],
    relationship: EvidenceRelationship,
    endpoint: EndpointSide,
) -> bool:
    file, symbol = _relationship_endpoint(relationship, endpoint)
    if not file or file not in set(owned_files):
        return False
    endpoints = set(owned_endpoints)
    if endpoints:
        return endpoint_key(file, symbol) in endpoints
    return False


def component_role_projection_is_licensed(
    source_type: str,
    target_type: str,
    relationship: EvidenceRelationship,
) -> bool:
    """Validate that exact endpoints retain valid meaning after projection."""

    if (
        relationship.semantic_state != "semantically_verified"
        or not relationship_is_projectable(relationship)
    ):
        return False

    source = {
        "cli_subsystem": "cli",
        "cli_entry": "cli",
        "entry_point": "public_library_api",
        "plugin_runtime_subsystem": "plugin_system",
        "route_handler": "route_controller",
        "runtime_deployable": "runtime_subsystem",
        "runtime_subsystem_step": "runtime_subsystem",
    }.get(source_type, source_type)
    target = {
        "cli_subsystem": "cli",
        "cli_entry": "cli",
        "entry_point": "public_library_api",
        "plugin_runtime_subsystem": "plugin_system",
        "route_handler": "route_controller",
        "runtime_deployable": "runtime_subsystem",
        "runtime_subsystem_step": "runtime_subsystem",
    }.get(target_type, target_type)
    kind = relationship.relationship_type
    boundary_targets = {
        "authentication",
        "configuration",
        "database_storage",
        "event_boundary",
        "external_service",
    }
    active = {
        "authentication",
        "cli",
        "configuration",
        "data_access",
        "external_integration",
        "plugin_system",
        "public_library_api",
        "route_controller",
        "runtime_subsystem",
        "server",
        "service_domain",
        "ui_page",
        "worker_job",
    }
    if source not in active:
        return False
    if kind == "route_registration":
        return source in {"route_controller", "runtime_subsystem", "server"} and target == "route_controller"
    if kind in {"auth_dependency", "auth_usage", "authorization"}:
        return target == "authentication"
    if kind in {"database_query", "database_read", "database_write"}:
        return target in {"data_access", "database_storage"}
    if kind == "config_read":
        return target == "configuration"
    if kind == "external_api_call":
        return target in {"external_integration", "external_service"}
    if kind == "event_publication":
        return target == "event_boundary"
    if kind == "event_consumption":
        return target in {"event_boundary", "worker_job"}
    if kind == "dependency_injection":
        return target in {
            "authentication",
            "configuration",
            "data_access",
            "service_domain",
        }
    if kind == "renders":
        return target == "ui_page"
    if kind == "delegates_to_native_runtime":
        return target == "external_service" and source in {
            "cli",
            "public_library_api",
            "runtime_subsystem",
            "server",
        }
    if kind == "invokes":
        if relationship.semantic_contract == "handler_invocation":
            return source in {
                "cli",
                "public_library_api",
                "route_controller",
                "runtime_subsystem",
                "server",
                "service_domain",
                "worker_job",
            } and target in {"route_controller", "worker_job"}
        if relationship.semantic_contract == "service_invocation":
            return source in {
                "authentication",
                "cli",
                "external_integration",
                "plugin_system",
                "public_library_api",
                "route_controller",
                "runtime_subsystem",
                "server",
                "service_domain",
                "ui_page",
                "worker_job",
            } and target in {
                "data_access",
                "plugin_system",
                "public_library_api",
                "runtime_subsystem",
                "service_domain",
            }
        return False
    # Registration relationships retain registration meaning in the semantic
    # model but have no safe visible graph edge type, so projection fails closed.
    if kind in {
        "event_registration",
        "loader_composition",
        "middleware_registration",
        "module_registration",
        "plugin_registration",
        "workflow_registration",
    }:
        return False
    return False


def validate_component_contracts(
    components: Iterable[object],
    ir: EvidenceIR,
    *,
    repository_profile: str = "generic_repository",
) -> list[str]:
    components = list(components)
    library_components = [c for c in components if getattr(c,'role_contract','')=='python_implementation_closure']
    from app.analyzers.library_lifecycle import validate_library_components
    library_errors = validate_library_components(library_components, ir) if library_components else []
    components = [c for c in components if c not in library_components]
    if not components:
        return library_errors
    classification = classify_component_memberships(
        ir, repository_profile=repository_profile
    )
    expected = {
        (item.component_type, item.endpoint): set(item.evidence_ids)
        for item in classification.memberships
    }
    errors: list[str] = list(library_errors)
    for component in components:
        component_id = str(getattr(component, "component_id"))
        component_type = str(getattr(component, "type"))
        role = str(getattr(component, "role_contract", ""))
        endpoints = tuple(getattr(component, "owned_endpoints", ()))
        role_evidence = set(getattr(component, "role_evidence_ids", ()))
        if role not in COMPONENT_ROLE_CONTRACTS:
            errors.append(f"{component_id}:missing_component_contract")
            continue
        if COMPONENT_ROLE_CONTRACTS[role].component_type != component_type:
            errors.append(f"{component_id}:component_contract_type_mismatch")
        if not endpoints:
            errors.append(f"{component_id}:missing_exact_ownership")
        for endpoint in endpoints:
            expected_evidence = expected.get((component_type, endpoint))
            if expected_evidence is None:
                errors.append(f"{component_id}:unlicensed_role_endpoint:{endpoint}")
            elif not role_evidence.intersection(expected_evidence):
                errors.append(f"{component_id}:missing_role_evidence:{endpoint}")
    return sorted(set(errors))
