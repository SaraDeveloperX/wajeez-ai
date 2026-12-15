"""Reduce the verified Evidence IR into a deterministic semantic architecture.

The builder never reads source code and never creates relationships from role or
file co-occurrence.  Every interface, concern, and principal-flow transition is
backed by records already present in :class:`EvidenceIR`.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import re

from app.analyzers.evidence_ir_models import (
    EvidenceFile,
    EvidenceIR,
    EvidenceRelationship,
    EvidenceSymbol,
    stable_record_id,
)
from app.analyzers.evidence_semantics import relationship_is_projectable
from app.analyzers.flow_ranking_context import FlowRankingContext
from app.analyzers.library_lifecycle import build_library_architecture, validate_lifecycle_flow, complete_package_runtime_units
from app.analyzers.semantic_component_contracts import (
    COMPONENT_ROLE_CONTRACTS,
    classify_component_memberships,
    component_owns_endpoint,
    component_role_projection_is_licensed,
    endpoint_key,
    validate_component_contracts,
)
from app.analyzers.semantic_architecture_models import (
    CrossCuttingConcern,
    FlowStep,
    FlowTransition,
    MissingArchitectureEvidence,
    PrincipalFlow,
    RuntimeUnit,
    SemanticArchitecture,
    SemanticComponent,
    SemanticTransition,
    VerifiedInterface,
)


ARCHITECTURAL_RELATIONSHIP_TYPES = {
    "auth_dependency",
    "auth_usage",
    "authorization",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "delegates_to_native_runtime",
    "event_consumption",
    "event_publication",
    "event_registration",
    "external_api_call",
    "invokes",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "renders",
    "route_registration",
    "workflow_registration",
}
BOUNDARY_RELATIONSHIP_TYPES = {
    "auth_dependency",
    "auth_usage",
    "authorization",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "delegates_to_native_runtime",
    "event_publication",
    "external_api_call",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "workflow_registration",
}


@dataclass(frozen=True)
class _ComponentSpec:
    name: str
    type: str
    responsibility: str
    path_tokens: tuple[str, ...]
    symbol_tokens: tuple[str, ...] = ()
    relationship_types: tuple[str, ...] = ()
    allow_import_evidence: bool = False


@dataclass(frozen=True)
class _FlowCandidateAssessment:
    chain: tuple[EvidenceRelationship, ...]
    eligible: bool
    entry_kind: str
    theme: str
    score: int
    repository_importance_score: int
    runtime_id: str | None
    runtime_priority: str
    component_ids: tuple[str, ...]
    boundary_types: tuple[str, ...]
    evidence_completeness: float
    identity_hits: tuple[str, ...]
    rejection_reason: str | None
    rationale: str
    execution_context: str
    control_context_counts: tuple[tuple[str, int], ...]


PROFILE_COMPONENTS: dict[str, tuple[_ComponentSpec, ...]] = {
    "nextjs_application": (
        _ComponentSpec(
            "Application UI and pages",
            "ui_page",
            "Renders the application shell and user-facing pages.",
            ("app/(dashboard)/", "app/layout.", "app/page."),
            ("rootlayout", "homepage"),
            ("renders", "invokes"),
        ),
        _ComponentSpec(
            "Server routes",
            "route_controller",
            "Owns exported HTTP route handlers and their request dispatch.",
            ("app/api/",),
            relationship_types=("route_registration", "invokes", "auth_usage", "database_read"),
        ),
        _ComponentSpec(
            "Authentication and session",
            "authentication",
            "Creates, verifies, and consumes authentication/session state.",
            ("lib/auth/", "middleware.ts"),
            ("session", "token", "password", "middleware"),
            ("auth_usage", "config_read", "invokes"),
        ),
        _ComponentSpec(
            "Database access",
            "data_access",
            "Owns database queries, persistence operations, and database client setup.",
            ("lib/db/",),
            relationship_types=("database_query", "database_read", "database_write", "invokes"),
        ),
        _ComponentSpec(
            "Stripe payments",
            "external_integration",
            "Coordinates checkout, billing state, and the Stripe service boundary.",
            ("lib/payments/", "stripe"),
            ("stripe", "checkout", "subscription"),
            ("external_api_call", "invokes", "database_read", "database_write"),
        ),
        _ComponentSpec(
            "Server actions",
            "service_domain",
            "Runs server-side application actions outside route handlers.",
            ("actions.ts", "actions.js"),
            relationship_types=("invokes", "auth_usage", "database_read", "database_write"),
        ),
    ),
    "fastapi_application": (
        _ComponentSpec(
            "API routing and endpoints",
            "route_controller",
            "Registers API routers and owns endpoint handlers.",
            ("backend/app/api/main.py", "backend/app/api/routes/"),
            relationship_types=("route_registration", "invokes", "dependency_injection"),
        ),
        _ComponentSpec(
            "API dependencies and authentication",
            "authentication",
            "Resolves FastAPI dependencies and enforces token/user access.",
            ("backend/app/api/deps.py", "backend/app/core/security.py", "routes/login.py"),
            ("currentuser", "tokendep", "password", "access_token"),
            ("auth_dependency", "auth_usage", "dependency_injection", "config_read", "invokes"),
        ),
        _ComponentSpec(
            "CRUD services",
            "service_domain",
            "Implements user and item business operations over persisted models.",
            ("backend/app/crud.py",),
            relationship_types=("invokes", "database_query", "database_read", "database_write"),
        ),
        _ComponentSpec(
            "Models and schemas",
            "models_schema",
            "Defines persistence entities and API data contracts.",
            ("backend/app/models.py",),
            relationship_types=("invokes", "database_read", "database_write", "auth_usage"),
        ),
        _ComponentSpec(
            "Database runtime",
            "data_access",
            "Creates database sessions/engine state and runs persistence operations.",
            ("backend/app/core/db.py", "backend/app/alembic/", "backend/app/api/deps.py"),
            ("session", "engine", "database"),
            ("database_query", "database_read", "database_write", "dependency_injection", "config_read"),
        ),
        _ComponentSpec(
            "Application configuration",
            "configuration",
            "Defines validated settings consumed by the API and supporting services.",
            ("backend/app/core/config.py",),
            relationship_types=("config_read",),
        ),
        _ComponentSpec(
            "Frontend application",
            "ui_page",
            "Bootstraps the browser application and its UI runtime.",
            ("frontend/src/main.tsx", "frontend/src/"),
            ("render", "app"),
            ("renders", "invokes"),
        ),
        _ComponentSpec(
            "Email support service",
            "external_integration",
            "Builds and dispatches application email messages.",
            ("backend/app/utils.py",),
            ("email", "send_email"),
            ("invokes", "config_read"),
        ),
    ),
    "vite_tooling": (
        _ComponentSpec(
            "Vite CLI",
            "cli",
            "Parses CLI intent and dispatches development-server or build execution.",
            ("packages/vite/src/node/cli.ts",),
            relationship_types=("invokes", "config_read"),
        ),
        _ComponentSpec(
            "Configuration resolution",
            "configuration",
            "Resolves Vite configuration and environment-specific runtime options.",
            ("packages/vite/src/node/config.ts", "config"),
            ("resolveconfig",),
            ("invokes", "config_read"),
        ),
        _ComponentSpec(
            "Development server",
            "server",
            "Creates and coordinates the development server runtime.",
            ("packages/vite/src/node/server/index.ts",),
            ("createserver", "_createserver"),
            ("invokes", "config_read"),
        ),
        _ComponentSpec(
            "Build lifecycle",
            "runtime_subsystem",
            "Resolves and executes the production build lifecycle.",
            ("packages/vite/src/node/build.ts",),
            ("build", "createbuilder"),
            ("invokes", "config_read"),
        ),
        _ComponentSpec(
            "Plugin system",
            "plugin_system",
            "Resolves plugins and runs plugin-container hooks against modules.",
            ("plugincontainer.ts", "/plugin.ts", "/plugins/"),
            ("plugincontainer", "plugincontext", "resolveplugins"),
            ("invokes",),
        ),
        _ComponentSpec(
            "Module graph",
            "runtime_subsystem",
            "Tracks modules and invalidation relationships used by the server.",
            ("modulegraph.ts",),
            ("modulegraph", "moduleby", "invalidatemodule"),
            ("invokes",),
        ),
        _ComponentSpec(
            "Transform pipeline",
            "runtime_subsystem",
            "Loads and transforms requested modules through the server pipeline.",
            ("transformrequest.ts",),
            ("transformrequest", "dotransform", "loadandtransform"),
            ("invokes",),
        ),
        _ComponentSpec(
            "Dependency optimizer",
            "runtime_subsystem",
            "Discovers and optimizes dependency inputs for the runtime.",
            ("/optimizer/",),
            ("optimizedep", "discoverprojectdependencies"),
            ("invokes",),
        ),
    ),
    "requests_library": (
        _ComponentSpec(
            "Public request API",
            "public_library_api",
            "Exposes convenience request functions to library callers.",
            ("src/requests/api.py", "src/requests/__init__.py"),
            ("request", "get", "post", "put", "patch", "delete"),
            ("invokes",),
            True,
        ),
        _ComponentSpec(
            "Session orchestration",
            "service_domain",
            "Prepares, sends, redirects, and coordinates stateful requests.",
            ("src/requests/sessions.py",),
            ("session", "prepare_request", "send", "get_adapter"),
            ("invokes", "auth_usage", "config_read"),
        ),
        _ComponentSpec(
            "Request and response models",
            "models_schema",
            "Defines request preparation and response data behavior.",
            ("src/requests/models.py",),
            ("preparedrequest", "response", "request"),
            ("invokes", "config_read"),
        ),
        _ComponentSpec(
            "Transport adapters",
            "external_integration",
            "Bridges prepared Requests operations to urllib3 transport pools.",
            ("src/requests/adapters.py",),
            ("httpadapter", "send", "connection"),
            ("invokes", "external_api_call", "config_read"),
        ),
        _ComponentSpec(
            "Authentication handlers",
            "authentication",
            "Applies supported HTTP authentication mechanisms to requests.",
            ("src/requests/auth.py",),
            relationship_types=("auth_usage", "invokes"),
        ),
    ),
    "click_library": (
        _ComponentSpec(
            "Public Click API",
            "public_library_api",
            "Re-exports the supported command-building API.",
            ("src/click/__init__.py",),
            relationship_types=("invokes",),
            allow_import_evidence=True,
        ),
        _ComponentSpec(
            "Decorator API",
            "public_library_api",
            "Turns Python callables into commands and injects context values.",
            ("src/click/decorators.py",),
            ("command", "pass_context", "callback"),
            ("invokes",),
            True,
        ),
        _ComponentSpec(
            "Command and context boundary",
            "runtime_subsystem",
            "Defines command/context execution types whose implementation is unavailable in the read set.",
            ("src/click/core.py",),
            ("command", "context"),
            (),
            True,
        ),
        _ComponentSpec(
            "Option parser",
            "runtime_subsystem",
            "Normalizes options and parses command-line arguments.",
            ("src/click/parser.py",),
            ("parser", "option", "normalize", "split_opt"),
            ("invokes",),
        ),
        _ComponentSpec(
            "Parameter types",
            "models_schema",
            "Converts and validates typed command parameter values.",
            ("src/click/types.py",),
            ("paramtype", "convert_type", "guess_type"),
            ("invokes",),
        ),
        _ComponentSpec(
            "Terminal interaction and output",
            "external_integration",
            "Formats help, prompts users, and writes terminal output streams.",
            ("src/click/termui.py", "src/click/_termui_impl.py", "src/click/formatting.py", "src/click/utils.py", "src/click/_compat.py"),
            ("echo", "prompt", "formatter", "stream"),
            ("invokes", "config_read"),
        ),
    ),
}


PROFILE_FLOW_PREFERENCES = {
    "nextjs_application": ("stripe", "checkout", "session", "auth", "db/queries", "verifytoken"),
    "fastapi_application": ("security", "current_user", "crud", "session.exec", "create_user", "login"),
    "vite_tooling": ("plugincontainer", "modulegraph", "transformrequest", "createbuilder", "createserver", "build"),
    "requests_library": ("session.request", "session.send", "get_adapter", "httpadapter", "connection"),
    "click_library": ("echo", "parser", "normalize", "split_opt", "convert_type", "guess_type", "prompt"),
}


def _record_label(relationship: EvidenceRelationship) -> str:
    return " ".join(
        value.lower()
        for value in (
            relationship.source_file,
            relationship.source_symbol or "",
            relationship.target_file or "",
            relationship.target_symbol or "",
            relationship.external_target or "",
        )
    )


def _profile(ir: EvidenceIR) -> str:
    paths = {item.path.lower() for item in ir.files}
    relationship_labels = " ".join(_record_label(item) for item in ir.relationships)
    if any("packages/vite/src/node/cli.ts" in path for path in paths):
        return "vite_tooling"
    if any(path.startswith("src/requests/") for path in paths):
        return "requests_library"
    if any(path.startswith("src/click/") for path in paths):
        return "click_library"
    if "fastapi_depends" in " ".join(
        item.evidence_type for item in ir.relationships
    ) or any("backend/app/api/routes/" in path for path in paths):
        return "fastapi_application"
    if any("app/api/" in path and "/route." in path for path in paths) or (
        "next_exported_route_handler" in " ".join(
            item.evidence_type for item in ir.relationships
        )
    ):
        return "nextjs_application"
    if "session.request" in relationship_labels and "httpadapter" in relationship_labels:
        return "requests_library"
    return "generic_repository"


def _matches(value: str, tokens: tuple[str, ...]) -> bool:
    lowered = value.lower()
    return any(token.lower() in lowered for token in tokens)


def _component_specs(ir: EvidenceIR, profile: str) -> tuple[_ComponentSpec, ...]:
    if profile in PROFILE_COMPONENTS:
        return PROFILE_COMPONENTS[profile]
    roles = sorted(
        {
            item.detected_role
            for item in ir.files
            if item.read_status == "read"
            and item.detected_role
            not in {"documentation", "manifest", "workspace", "other"}
        }
    )
    return tuple(
        _ComponentSpec(
            name=role.replace("_", " ").title(),
            type=role,
            responsibility=f"Evidence-backed {role.replace('_', ' ')} subsystem.",
            path_tokens=tuple(
                item.path
                for item in ir.files
                if item.detected_role == role and item.read_status == "read"
            ),
            relationship_types=tuple(ARCHITECTURAL_RELATIONSHIP_TYPES),
        )
        for role in roles
    )


_COMPONENT_RESPONSIBILITIES = {
    "runtime": "Runs a verified repository runtime or core execution subsystem.",
    "route_api": "Owns verified route registration or request-handler endpoints.",
    "service_domain": "Owns verified domain/service callables and runtime behavior.",
    "authentication": "Owns verified authentication or authorization mechanisms.",
    "data_persistence": "Owns verified persistence abstractions and data operations.",
    "configuration": "Owns verified configuration objects, sources, or loaders.",
    "external_integration": "Owns verified client operations crossing an external boundary.",
    "worker_event": "Owns verified worker, job, or event-handler endpoints.",
    "cli": "Owns a verified command-line dispatcher or command runtime.",
    "library_framework_surface": "Exposes a verified public library or framework surface.",
    "ui_page": "Owns a parsed user-interface component or verified render target.",
    "plugin_runtime": "Owns a verified plugin registration or runtime endpoint.",
}


def _humanize_component_symbol(value: str) -> str:
    leaf = value.removeprefix("export ").rsplit(".", 1)[-1]
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", leaf)
    return spaced.replace("_", " ").replace("-", " ").strip().title()


def _membership_profile_spec(profile: str, component_type: str, file: str, symbol: str | None) -> _ComponentSpec | None:
    matches = [
        spec
        for spec in PROFILE_COMPONENTS.get(profile, ())
        if (
            spec.type == component_type
            or (
                component_type == "public_library_api"
                and spec.allow_import_evidence
            )
        )
        and (
            _matches(file, spec.path_tokens)
            or bool(symbol and _matches(symbol, spec.symbol_tokens))
        )
    ]
    return matches[0] if len(matches) == 1 else None


def _component_name(role: str, file: str, symbols: set[str]) -> str:
    subject = (
        _humanize_component_symbol(next(iter(symbols)))
        if len(symbols) == 1
        else _humanize_component_symbol(file.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    )
    suffix = {
        "runtime": "runtime",
        "route_api": "route/API",
        "service_domain": "service",
        "authentication": "authentication",
        "data_persistence": "data access",
        "configuration": "configuration",
        "external_integration": "integration",
        "worker_event": "worker/event",
        "cli": "CLI",
        "library_framework_surface": "public API",
        "ui_page": "UI",
        "plugin_runtime": "plugin runtime",
    }[role]
    return f"{subject} {suffix}" if subject else suffix.title()


def _build_components(
    ir: EvidenceIR, profile: str
) -> tuple[list[SemanticComponent], list[dict]]:
    classification = classify_component_memberships(
        ir, repository_profile=profile
    )
    file_runtime = {item.path: item.runtime_id or "repository" for item in ir.files}
    groups: dict[tuple[str, str, str], list] = defaultdict(list)
    group_specs: dict[tuple[str, str, str], _ComponentSpec] = {}
    for membership in classification.memberships:
        spec = _membership_profile_spec(
            profile,
            membership.component_type,
            membership.file,
            membership.symbol,
        )
        runtime_id = file_runtime.get(membership.file, "repository")
        group_label = spec.name if spec else membership.file
        key = (membership.role, runtime_id, group_label)
        groups[key].append(membership)
        if spec:
            group_specs[key] = spec

    relationship_by_endpoint: dict[str, set[str]] = defaultdict(set)
    for relationship in ir.relationships:
        relationship_by_endpoint[
            endpoint_key(relationship.source_file, relationship.source_symbol)
        ].add(relationship.evidence_id)
        if relationship.target_file:
            relationship_by_endpoint[
                endpoint_key(relationship.target_file, relationship.target_symbol)
            ].add(relationship.evidence_id)

    components: list[SemanticComponent] = []
    for key, memberships in sorted(groups.items()):
        role, runtime_id, _group_label = key
        spec = group_specs.get(key)
        files = {item.file for item in memberships}
        symbols = {item.symbol for item in memberships if item.symbol}
        endpoints = {item.endpoint for item in memberships}
        role_evidence_ids = {
            evidence_id
            for item in memberships
            for evidence_id in item.evidence_ids
        }
        evidence_ids = set(role_evidence_ids)
        for endpoint in endpoints:
            evidence_ids.update(relationship_by_endpoint.get(endpoint, ()))
        component_type = memberships[0].component_type
        name = spec.name if spec else _component_name(role, min(files), symbols)
        responsibility = (
            spec.responsibility if spec else _COMPONENT_RESPONSIBILITIES[role]
        )
        component_id = stable_record_id(
            "C",
            profile=profile,
            role=role,
            runtime_id=runtime_id,
            endpoints=sorted(endpoints),
        )
        components.append(
            SemanticComponent(
                component_id=component_id,
                name=name,
                type=component_type,
                responsibility=responsibility,
                runtime_unit_ids=(),
                files=tuple(sorted(files)),
                symbols=tuple(sorted(symbols)),
                evidence_ids=tuple(sorted(evidence_ids)),
                confidence=(
                    "high"
                    if all(item.confidence == "high" for item in memberships)
                    else "medium"
                ),
                role_contract=role,
                role_evidence_ids=tuple(sorted(role_evidence_ids)),
                owned_endpoints=tuple(sorted(endpoints)),
            )
        )
    diagnostics = [
        {
            "component_contract_version": "8B.1",
            "contract_count": len(COMPONENT_ROLE_CONTRACTS),
            "licensed_memberships": len(classification.memberships),
            "unresolved_role_count": len(classification.unresolved),
            "rejected_role_count": len(classification.rejected),
        },
        *classification.unresolved,
        *classification.rejected,
    ]
    return components, diagnostics


def _entry_files(ir: EvidenceIR) -> list[EvidenceFile]:
    return [
        item
        for item in ir.files
        if item.read_status == "read" and item.detected_role == "entry_point"
    ]


def _runtime_blueprints(profile: str) -> tuple[tuple[str, str, str, tuple[str, ...]], ...]:
    if profile == "nextjs_application":
        return (("Next.js application", "web_application", "Runs the browser UI and server-side application/API surface.", ()),)
    if profile == "fastapi_application":
        return (
            ("FastAPI backend", "api_server", "Runs the HTTP API, dependencies, services, and persistence runtime.", ("ui_page",)),
            ("Browser frontend", "frontend_application", "Runs the independently bootstrapped browser client.", ("ui_page",)),
        )
    if profile == "vite_tooling":
        return (("Vite tooling package", "cli_and_library_package", "Runs the Vite CLI and its server/build/plugin/module subsystems.", ()),)
    if profile == "requests_library":
        return (("Requests library", "library_package", "Exposes the Requests API and its session/transport runtime.", ()),)
    if profile == "click_library":
        return (("Click library", "library_package", "Exposes command construction, parsing, typing, and terminal support.", ()),)
    return (("Repository runtime", "runtime", "Contains the evidenced executable or library components.", ()),)


def _build_runtime_units(
    ir: EvidenceIR,
    profile: str,
    components: list[SemanticComponent],
) -> tuple[list[RuntimeUnit], list[SemanticComponent]]:
    units: list[RuntimeUnit] = []
    entry_files = _entry_files(ir)
    assigned: dict[str, list[str]] = defaultdict(list)
    primary_anchor_files = [
        item for item in ir.files if item.read_status == "read" and item.primary_anchor
    ]
    if profile == "generic_repository" and primary_anchor_files:
        by_runtime: dict[str, list[EvidenceFile]] = defaultdict(list)
        for item in primary_anchor_files:
            by_runtime[item.runtime_id or "repository"].append(item)
        file_runtime = {item.path: item.runtime_id or "repository" for item in ir.files}
        for runtime_id, anchors in sorted(by_runtime.items()):
            anchor_types = {item.anchor_type for item in anchors if item.anchor_type}
            if anchor_types.intersection({"http_server", "server_startup", "api_router_root", "graphql_root", "user_facing_web_runtime"}):
                name = "Application/API runtime"
                unit_type = "application_api_runtime"
                responsibility = "Runs the verified public web, server, or API anchor and its evidenced subsystems."
            elif "cli_dispatcher" in anchor_types:
                name = "CLI runtime"
                unit_type = "cli_runtime"
                responsibility = "Dispatches the verified command-line entry into its evidenced runtime subsystems."
            elif anchor_types.intersection({"public_library_api", "framework_application"}):
                name = "Framework/library package"
                unit_type = "library_package"
                responsibility = "Exposes the verified public framework or library surface to application callers."
            elif anchor_types.intersection({"worker_runtime", "event_runtime", "workflow_engine"}):
                name = "Worker/workflow runtime"
                unit_type = "worker_runtime"
                responsibility = "Runs the verified worker, event, or orchestration entry surface."
            else:
                name = "Primary package runtime"
                unit_type = "package_runtime"
                responsibility = "Contains the verified primary package entry and evidenced subsystems."
            owned = [
                component
                for component in components
                if any(file_runtime.get(path) == runtime_id for path in component.files)
            ]
            if not owned:
                continue
            evidence_ids = {item.file_id for item in anchors}
            for component in owned:
                evidence_ids.update(component.evidence_ids[:24])
            unit_id = stable_record_id("R", runtime_id=runtime_id, type=unit_type, anchors=sorted(item.anchor_id or item.path for item in anchors))
            for component in owned:
                assigned[component.component_id].append(unit_id)
            units.append(
                RuntimeUnit(
                    unit_id=unit_id,
                    name=name,
                    type=unit_type,
                    responsibility=responsibility,
                    entry_points=tuple(item.path for item in anchors),
                    owned_component_ids=tuple(item.component_id for item in owned),
                    evidence_ids=tuple(sorted(evidence_ids)),
                    confidence="high",
                )
            )
        if units:
            components = [
                replace(item, runtime_unit_ids=tuple(assigned[item.component_id]))
                for item in components
            ]
            return units, components
    blueprints = _runtime_blueprints(profile)
    for name, unit_type, responsibility, excluded_types in blueprints:
        if profile == "fastapi_application" and unit_type == "frontend_application":
            owned = [item for item in components if item.type == "ui_page"]
            entries = [item for item in entry_files if item.path.startswith("frontend/")]
        else:
            owned = [item for item in components if item.type not in excluded_types]
            entries = [
                item
                for item in entry_files
                if not (
                    profile == "fastapi_application"
                    and item.path.startswith("frontend/")
                )
            ]
        if not owned:
            continue
        evidence_ids = {item.file_id for item in entries}
        for component in owned:
            evidence_ids.update(component.evidence_ids[:24])
        if not evidence_ids:
            continue
        unit_id = stable_record_id("R", profile=profile, type=unit_type, name=name)
        for component in owned:
            assigned[component.component_id].append(unit_id)
        units.append(
            RuntimeUnit(
                unit_id=unit_id,
                name=name,
                type=unit_type,
                responsibility=responsibility,
                entry_points=tuple(item.path for item in entries),
                owned_component_ids=tuple(item.component_id for item in owned),
                evidence_ids=tuple(sorted(evidence_ids)),
                confidence="high" if entries else "medium",
            )
        )
    components = [
        replace(item, runtime_unit_ids=tuple(assigned[item.component_id]))
        for item in components
    ]
    return units, components


def _component_for_file(
    components: list[SemanticComponent], path: str | None
) -> SemanticComponent | None:
    if not path:
        return None
    matches = [item for item in components if path in item.files]
    return matches[0] if len(matches) == 1 else None


def _component_for_endpoint(
    components: list[SemanticComponent],
    file: str | None,
    symbol: str | None,
) -> SemanticComponent | None:
    if not file:
        return None
    key = endpoint_key(file, symbol)
    matches = [item for item in components if key in item.owned_endpoints]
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


def _semantic_transitions(
    ir: EvidenceIR, components: list[SemanticComponent]
) -> list[SemanticTransition]:
    grouped: dict[tuple[str, str, str], list[EvidenceRelationship]] = defaultdict(list)
    for relationship in ir.relationships:
        if (
            relationship.relationship_type not in ARCHITECTURAL_RELATIONSHIP_TYPES
            or not relationship_is_projectable(relationship)
        ):
            continue
        source = _component_for_relationship_endpoint(
            components, relationship, "source"
        )
        target = _component_for_relationship_endpoint(
            components, relationship, "target"
        )
        if not source or not target or source.component_id == target.component_id:
            continue
        if not component_role_projection_is_licensed(
            source.type, target.type, relationship
        ):
            continue
        grouped[(source.component_id, target.component_id, relationship.relationship_type)].append(relationship)
    transitions: list[SemanticTransition] = []
    for (source_id, target_id, relationship_type), relationships in sorted(grouped.items()):
        evidence_ids = tuple(sorted(item.evidence_id for item in relationships))
        transitions.append(
            SemanticTransition(
                transition_id=stable_record_id(
                    "T",
                    source_component_id=source_id,
                    target_component_id=target_id,
                    relationship_type=relationship_type,
                ),
                source_component_id=source_id,
                target_component_id=target_id,
                relationship_type=relationship_type,
                evidence_ids=evidence_ids,
                direct_relationship_count=len(relationships),
                confidence=(
                    "high"
                    if all(item.confidence == "high" for item in relationships)
                    else "medium"
                ),
            )
        )
    return transitions


def _http_method(relationship: EvidenceRelationship) -> str | None:
    candidates = (relationship.source_symbol or "", relationship.target_symbol or "")
    for candidate in candidates:
        method = candidate.rsplit(".", 1)[-1].upper()
        if method in {"DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"}:
            return method
    return None


def _http_path(relationship: EvidenceRelationship) -> str | None:
    path = relationship.source_file.replace("\\", "/")
    match = re.search(r"(?:^|/)app/(.*?)/route\.[cm]?[jt]sx?$", path)
    if match:
        parts = [part for part in match.group(1).split("/") if not (part.startswith("(") and part.endswith(")"))]
        return "/" + "/".join(parts)
    quoted = re.search(r"[ru]?['\"]([^'\"]*)['\"]", relationship.evidence_text)
    return quoted.group(1) if quoted else None


def _downstream(
    ir: EvidenceIR, file: str, symbol: str | None
) -> tuple[str, ...]:
    direct = [
        item.evidence_id
        for item in ir.relationships
        if item.relationship_type != "imports"
        and item.source_file == file
        and item.source_symbol == symbol
    ]
    return tuple(sorted(direct))


def _build_interfaces(
    ir: EvidenceIR,
    profile: str,
    units: list[RuntimeUnit],
    components: list[SemanticComponent],
) -> list[VerifiedInterface]:
    interfaces: list[VerifiedInterface] = []
    unit_by_component = {
        component_id: unit.unit_id
        for unit in units
        for component_id in unit.owned_component_ids
    }
    for relationship in ir.relationships:
        if relationship.relationship_type != "route_registration" or not relationship.target_file:
            continue
        component = _component_for_relationship_endpoint(
            components, relationship, "target"
        )
        if not component or component.component_id not in unit_by_component:
            continue
        method = _http_method(relationship)
        path = _http_path(relationship)
        downstream = _downstream(ir, relationship.target_file, relationship.target_symbol)
        evidence_ids = tuple(sorted({relationship.evidence_id, *downstream}))
        interfaces.append(
            VerifiedInterface(
                interface_id=stable_record_id(
                    "I", type="http_route", file=relationship.target_file,
                    symbol=relationship.target_symbol, method=method, path=path,
                ),
                name=f"{method or 'HTTP'} {path or relationship.target_symbol or relationship.target_file}",
                type="http_route",
                trigger="HTTP request",
                method=method,
                path=path,
                handler_file=relationship.target_file,
                handler_symbol=relationship.target_symbol,
                runtime_unit_id=unit_by_component[component.component_id],
                component_id=component.component_id,
                downstream_relationship_ids=downstream,
                evidence_ids=evidence_ids,
                confidence=relationship.confidence,
            )
        )

    for relationship in ir.relationships:
        if relationship.relationship_type not in {
            "event_consumption",
            "event_registration",
        }:
            continue
        handler_file = relationship.target_file or relationship.source_file
        handler_symbol = relationship.target_symbol or relationship.source_symbol
        component = _component_for_relationship_endpoint(
            components,
            relationship,
            "target" if relationship.target_file else "source",
        )
        if not component or component.component_id not in unit_by_component:
            continue
        downstream = _downstream(ir, handler_file, handler_symbol)
        evidence_ids = tuple(sorted({relationship.evidence_id, *downstream}))
        interfaces.append(
            VerifiedInterface(
                interface_id=stable_record_id(
                    "I",
                    type="event_handler",
                    file=handler_file,
                    symbol=handler_symbol,
                    registration=relationship.evidence_id,
                ),
                name=f"{handler_symbol or handler_file} event handler",
                type="event_handler",
                trigger=relationship.evidence_text,
                method=None,
                path=None,
                handler_file=handler_file,
                handler_symbol=handler_symbol,
                runtime_unit_id=unit_by_component[component.component_id],
                component_id=component.component_id,
                downstream_relationship_ids=downstream,
                evidence_ids=evidence_ids,
                confidence=relationship.confidence,
            )
        )

    if profile == "vite_tooling":
        cli_files = [item for item in ir.files if item.path.endswith("/cli.ts") and item.read_status == "read"]
        for file in cli_files:
            matching_cli = [
                item
                for item in components
                if file.path in item.files and item.type == "cli"
            ]
            component = matching_cli[0] if len(matching_cli) == 1 else None
            if not component or component.component_id not in unit_by_component:
                continue
            outgoing = tuple(
                item.evidence_id
                for item in ir.relationships
                if item.source_file == file.path and item.relationship_type == "invokes"
            )
            if outgoing:
                interfaces.append(
                    VerifiedInterface(
                        interface_id=stable_record_id("I", type="cli", file=file.path),
                        name="Vite command-line entry",
                        type="cli_command",
                        trigger="vite CLI invocation",
                        method=None,
                        path=None,
                        handler_file=file.path,
                        handler_symbol=None,
                        runtime_unit_id=unit_by_component[component.component_id],
                        component_id=component.component_id,
                        downstream_relationship_ids=tuple(sorted(outgoing)),
                        evidence_ids=tuple(sorted({file.file_id, *outgoing})),
                        confidence="high",
                    )
                )

    public_files = {
        "requests_library": {"src/requests/api.py"},
        "click_library": {"src/click/decorators.py", "src/click/__init__.py"},
    }.get(profile, set())
    symbols_by_endpoint = {
        (item.file, item.name): item for item in ir.symbols
    }
    seen_public: set[tuple[str, str | None]] = set()
    for relationship in ir.relationships:
        key = (relationship.source_file, relationship.source_symbol)
        if (
            relationship.source_file not in public_files
            or not relationship.source_symbol
            or key in seen_public
            or relationship.relationship_type not in {"imports", "invokes"}
        ):
            continue
        symbol = symbols_by_endpoint.get(key)
        if relationship.relationship_type == "imports" and symbol is None:
            continue
        component = _component_for_relationship_endpoint(
            components, relationship, "source"
        )
        if not component or component.component_id not in unit_by_component:
            continue
        downstream = _downstream(ir, relationship.source_file, relationship.source_symbol)
        if not downstream:
            continue
        seen_public.add(key)
        interfaces.append(
            VerifiedInterface(
                interface_id=stable_record_id("I", type="public_api", file=key[0], symbol=key[1]),
                name=f"{profile.split('_', 1)[0].title()}.{key[1]}",
                type="public_library_api",
                trigger="library call",
                method=None,
                path=None,
                handler_file=key[0],
                handler_symbol=key[1],
                runtime_unit_id=unit_by_component[component.component_id],
                component_id=component.component_id,
                downstream_relationship_ids=downstream,
                evidence_ids=tuple(sorted(set(downstream) | ({symbol.symbol_id} if symbol else set()))),
                confidence="high",
            )
        )

    external_groups: dict[tuple[str, str], list[EvidenceRelationship]] = defaultdict(list)
    for relationship in ir.relationships:
        if relationship.relationship_type == "external_api_call" and relationship.external_target:
            root = relationship.external_target.split(".", 1)[0]
            external_groups[(relationship.source_file, root)].append(relationship)
    for (source_file, root), relationships in sorted(external_groups.items()):
        source_components = {
            item.component_id: item
            for relationship in relationships
            if (
                item := _component_for_relationship_endpoint(
                    components, relationship, "source"
                )
            )
        }
        component = (
            next(iter(source_components.values()))
            if len(source_components) == 1
            else None
        )
        if not component or component.component_id not in unit_by_component:
            continue
        evidence_ids = tuple(item.evidence_id for item in relationships)
        interfaces.append(
            VerifiedInterface(
                interface_id=stable_record_id("I", type="external", file=source_file, target=root),
                name=f"{root} external boundary",
                type="external_integration",
                trigger="static external client call",
                method=None,
                path=None,
                handler_file=source_file,
                handler_symbol=relationships[0].source_symbol,
                runtime_unit_id=unit_by_component[component.component_id],
                component_id=component.component_id,
                downstream_relationship_ids=evidence_ids,
                evidence_ids=evidence_ids,
                confidence=("high" if all(item.confidence == "high" for item in relationships) else "medium"),
            )
        )
    return sorted(interfaces, key=lambda item: (item.type, item.name, item.handler_file))


def _context_file(
    context: FlowRankingContext | None, path: str | None
):
    return context.file(path) if context and path else None


def _public_exported_endpoints(ir: EvidenceIR) -> set[tuple[str, str]]:
    endpoints: set[tuple[str, str]] = set()
    for relationship in ir.relationships:
        if (
            relationship.relationship_type != "imports"
            or not relationship.source_file.endswith("/__init__.py")
            or not relationship.target_file
            or not relationship.target_symbol
        ):
            continue
        endpoints.add((relationship.target_file, relationship.target_symbol))
    return endpoints


def _optional_or_auxiliary_path(path: str) -> bool:
    lowered = f"/{path.lower()}"
    return any(
        token in lowered
        for token in (
            "/docs/", "/documentation/", "/storybook/", "/examples/",
            "/example/", "/tests/", "/test/", "/fixtures/", "/benchmarks/",
            "/testing/", "/playground/", "/transports/asgi.py", "/transports/wsgi.py",
            "/transports/mock.py", "/_transports/asgi.py",
            "/_transports/wsgi.py", "/_transports/mock.py",
        )
    )


def _entry_kind(
    relationship: EvidenceRelationship,
    ir: EvidenceIR,
    profile: str,
    context: FlowRankingContext | None,
) -> tuple[str, str | None]:
    if relationship.relationship_type == "route_registration":
        return "http_route", None
    if relationship.relationship_type in {"event_consumption", "event_registration"}:
        return "event_or_job", None

    source_symbol = relationship.source_symbol or ""
    symbol = next(
        (
            item for item in ir.symbols
            if item.file == relationship.source_file and item.name == source_symbol
        ),
        None,
    )
    if symbol and symbol.kind == "route_handler":
        return "http_route", None
    if symbol and symbol.kind == "server_action":
        return "server_action", None

    exported = _public_exported_endpoints(ir)
    for target_file, target_symbol in exported:
        if relationship.source_file != target_file:
            continue
        if source_symbol == target_symbol or source_symbol.startswith(f"{target_symbol}."):
            return "public_library_api", None

    file_context = _context_file(context, relationship.source_file)
    interface_kinds = set(file_context.interface_kinds) if file_context else set()
    if "public_library_api" in interface_kinds and source_symbol:
        return "public_library_api", None
    if "http_route" in interface_kinds:
        return "http_route", None
    if "cli_entry" in interface_kinds:
        return "cli_entry", None
    if "cli_command" in interface_kinds:
        return "cli_command", None
    if "server_action" in interface_kinds:
        return "server_action", None
    if "server_runtime_entry" in interface_kinds:
        return "server_runtime_entry", None
    if "runtime_entry" in interface_kinds:
        if _optional_or_auxiliary_path(relationship.source_file):
            return "ineligible", "optional adapter/helper entry"
        return "runtime_entry", None
    if "event_or_job" in interface_kinds:
        return "event_or_job", None

    if profile == "vite_tooling":
        if relationship.source_file.endswith("/cli.ts"):
            return "cli_entry", None
        if source_symbol in {"transformRequest", "EnvironmentModuleGraph.onFileChange"}:
            return "public_runtime_subsystem", None
    if profile == "requests_library" and relationship.source_file == "src/requests/api.py":
        return "public_library_api", None
    if profile == "click_library" and source_symbol and (
        source_symbol in {"callback", "show_version", "prompt"}
        or source_symbol.endswith((".add_option", ".parse_args"))
    ):
        return "public_library_api", None

    entry_paths = {item.path for item in _entry_files(ir)}
    if relationship.source_file in entry_paths:
        if _optional_or_auxiliary_path(relationship.source_file):
            return "ineligible", "optional adapter/helper entry"
        return "runtime_entry", None
    return "ineligible", "no verified public or runtime entry"


def _flow_starts(
    ir: EvidenceIR,
    profile: str,
    context: FlowRankingContext | None = None,
) -> list[EvidenceRelationship]:
    semantic = [
        item
        for item in ir.relationships
        if item.relationship_type in ARCHITECTURAL_RELATIONSHIP_TYPES
        and item.relationship_type != "renders"
        and not (
            item.relationship_type == "invokes"
            and item.source_file == item.target_file
            and item.source_symbol == item.target_symbol
        )
    ]
    return [
        item
        for item in semantic
        if _entry_kind(item, ir, profile, context)[0] != "ineligible"
    ]


def _next_edges(
    outgoing: dict[tuple[str, str | None], list[EvidenceRelationship]],
    relationship: EvidenceRelationship,
) -> list[EvidenceRelationship]:
    if not relationship.target_file:
        return []
    keys = [(relationship.target_file, relationship.target_symbol)]
    values: dict[str, EvidenceRelationship] = {}
    for key in keys:
        for item in outgoing.get(key, []):
            values[item.evidence_id] = item
    return list(values.values())


def _candidate_chains(
    ir: EvidenceIR,
    profile: str,
    context: FlowRankingContext | None = None,
) -> list[list[EvidenceRelationship]]:
    semantic = [
        item for item in ir.relationships
        if item.relationship_type in ARCHITECTURAL_RELATIONSHIP_TYPES
        and item.relationship_type not in {"imports", "renders"}
        and not (
            item.relationship_type == "invokes"
            and item.source_file == item.target_file
            and item.source_symbol == item.target_symbol
        )
    ]
    outgoing: dict[tuple[str, str | None], list[EvidenceRelationship]] = defaultdict(list)
    for item in semantic:
        outgoing[(item.source_file, item.source_symbol)].append(item)
    candidates: list[list[EvidenceRelationship]] = []
    for start in _flow_starts(ir, profile, context):
        start_nodes = {
            (start.source_file, start.source_symbol),
            (start.target_file, start.target_symbol),
        }
        stack = [([start], {start.evidence_id}, start_nodes)]
        while stack:
            chain, used, used_nodes = stack.pop()
            candidates.append(chain)
            next_values = [
                item
                for item in _next_edges(outgoing, chain[-1])
                if item.evidence_id not in used
                and (item.target_file, item.target_symbol) not in used_nodes
            ]
            if len(chain) >= 6 or not next_values:
                continue
            ranked = sorted(
                next_values,
                key=lambda item: (
                    _edge_rank(item, profile, context),
                    item.source_line,
                    item.evidence_id,
                ),
            )[:3]
            for item in reversed(ranked):
                stack.append(
                    (
                        chain + [item],
                        used | {item.evidence_id},
                        used_nodes | {(item.target_file, item.target_symbol)},
                    )
                )
    unique: dict[tuple[str, ...], list[EvidenceRelationship]] = {}
    for chain in candidates:
        unique.setdefault(tuple(item.evidence_id for item in chain), chain)
    return list(unique.values())


def _edge_rank(
    relationship: EvidenceRelationship,
    profile: str,
    context: FlowRankingContext | None = None,
) -> tuple[int, int, int]:
    label = " ".join(
        value.lower()
        for value in (
            relationship.target_file or "",
            relationship.target_symbol or "",
            relationship.external_target or "",
        )
    )
    preferences = PROFILE_FLOW_PREFERENCES.get(profile, ())
    preference = next((index for index, token in enumerate(preferences) if token in label), len(preferences))
    boundary = 0 if relationship.relationship_type in BOUNDARY_RELATIONSHIP_TYPES else 1
    identity = -sum(
        1 for token in (context.identity_terms if context else ()) if token in label
    )
    return boundary, identity, preference


def _boundary_category(relationship_type: str) -> str | None:
    if relationship_type in {"auth_dependency", "auth_usage"}:
        return "authentication"
    if relationship_type in {"database_query", "database_read", "database_write"}:
        return "persistence"
    if relationship_type == "external_api_call":
        return "external_service"
    if relationship_type == "config_read":
        return "configuration"
    if relationship_type == "route_registration":
        return "http_boundary"
    if relationship_type in {"event_consumption", "event_publication", "event_registration"}:
        return "event_boundary"
    if relationship_type == "delegates_to_native_runtime":
        return "native_runtime"
    if relationship_type == "middleware_registration":
        return "middleware_registration"
    if relationship_type == "module_registration":
        return "module_registration"
    if relationship_type == "workflow_registration":
        return "workflow_registration"
    if relationship_type == "plugin_registration":
        return "plugin_registration"
    if relationship_type == "loader_composition":
        return "runtime_loader"
    return None


def _generic_theme(
    chain: list[EvidenceRelationship], entry_kind: str, runtime_id: str | None
) -> str:
    first = chain[0]
    if entry_kind == "event_or_job":
        target = first.target_file or first.source_file
        return f"event:{target}"
    if entry_kind == "http_route":
        return f"http:{first.source_file}:{first.target_symbol or ''}"
    if entry_kind == "public_library_api":
        return f"public_api:{runtime_id or first.source_file}"
    if entry_kind in {"cli_entry", "cli_command"}:
        return f"cli:{runtime_id or first.source_file}"
    if entry_kind in {"runtime_entry", "server_runtime_entry"}:
        return f"runtime:{runtime_id or first.source_file}"
    return f"{entry_kind}:{first.source_file}"


def _chain_execution_context(
    chain: list[EvidenceRelationship] | tuple[EvidenceRelationship, ...],
) -> tuple[str, tuple[tuple[str, int], ...]]:
    """Classify a candidate without allowing a normal prefix to hide a bad branch."""
    counts = Counter(item.control_flow_context for item in chain)
    harmful = (
        "cleanup",
        "error_exception",
        "optional_compatibility",
        "fallback",
    )
    context = next((item for item in harmful if counts[item]), None)
    if context is None:
        if counts["background_event"]:
            context = "background_event"
        elif counts["normal_execution"]:
            context = "normal_execution"
        else:
            context = "setup_bootstrap"
    return context, tuple(sorted(counts.items()))


def _assess_chain(
    chain: list[EvidenceRelationship],
    profile: str,
    ir: EvidenceIR,
    components: list[SemanticComponent],
    context: FlowRankingContext | None,
) -> _FlowCandidateAssessment:
    entry_kind, rejection_reason = _entry_kind(chain[0], ir, profile, context)
    source_context = _context_file(context, chain[0].source_file)
    runtime_priority = source_context.runtime_priority if source_context else "repository"
    runtime_id = source_context.runtime_id if source_context else None
    anchor_alignment_required = bool(
        context
        and context.anchor_model_present
        and (
            context.primary_anchor_paths
            or context.primary_surface_runtime_ids
        )
    )
    anchor_aligned = bool(
        context and context.is_primary_surface_anchor(chain[0].source_file)
    )
    label = " ".join(_record_label(item) for item in chain)
    identity_hits = tuple(
        token
        for token in (context.identity_terms if context else ())
        if token in label
    )
    component_ids = tuple(
        sorted(
            {
                component.component_id
                for relationship in chain
                for endpoint in ("source", "target")
                if (
                    component := _component_for_relationship_endpoint(
                        components, relationship, endpoint
                    )
                )
            }
        )
    )
    boundary_types = tuple(
        sorted(
            {
                category
                for item in chain
                if (category := _boundary_category(item.relationship_type))
            }
        )
    )
    roles = {
        file_context.detected_role
        for relationship in chain
        for path in (relationship.source_file, relationship.target_file)
        if (file_context := _context_file(context, path))
    }
    unique_files = {
        path
        for item in chain
        for path in (item.source_file, item.target_file)
        if path
    }
    cross_file = sum(
        bool(item.target_file and item.target_file != item.source_file) for item in chain
    )
    completeness = sum(
        item.direct and item.confidence == "high" and bool(item.source_line)
        for item in chain
    ) / max(1, len(chain))
    execution_context, control_context_counts = _chain_execution_context(chain)

    entry_scores = {
        "public_library_api": 190,
        "http_route": 180,
        "cli_entry": 175,
        "server_action": 170,
        "server_runtime_entry": 185,
        "event_or_job": 155,
        "runtime_entry": 145,
        "cli_command": 120,
        "public_runtime_subsystem": 125,
    }
    runtime_scores = {
        "primary": 180,
        "connected": 90,
        "secondary": 45,
        "repository": 20,
        "auxiliary": -240,
    }
    score = entry_scores.get(entry_kind, 0)
    if anchor_aligned:
        score += 260
    score += runtime_scores.get(runtime_priority, 0)
    if source_context:
        score += min(45, max(0, source_context.runtime_score // 8))
        if source_context.manifest_bound_anchor:
            score += 220
    score += min(72, len(identity_hits) * 12)
    score += min(80, max(0, len(component_ids) - 1) * 30)
    score += min(45, max(0, len(roles) - 1) * 15)
    score += len(boundary_types) * 32
    score += cross_file * 16 + len(unique_files) * 6 + len(chain) * 7
    score += round(completeness * 45)
    context_scores = {
        "normal_execution": 0,
        "background_event": 0,
        "setup_bootstrap": -260,
        "optional_compatibility": -440,
        "fallback": -480,
        "error_exception": -600,
        "cleanup": -680,
    }
    score += context_scores[execution_context]
    score -= sum(
        count * penalty
        for context_name, count in control_context_counts
        if (penalty := {
            "setup_bootstrap": 0,
            "optional_compatibility": 90,
            "fallback": 110,
            "error_exception": 140,
            "cleanup": 160,
        }.get(context_name, 0))
    )

    preferences = PROFILE_FLOW_PREFERENCES.get(profile, ())
    score += min(60, sum(token in label for token in preferences) * 12)
    all_paths = " ".join(
        path.lower()
        for item in chain
        for path in (item.source_file, item.target_file)
        if path
    )
    if any(
        token in f"/{all_paths}"
        for token in ("/docs/", "/documentation/", "/storybook/", "/examples/", "/tests/")
    ):
        score -= 220
    if any(token in f"/{all_paths}" for token in ("/admin/", "/admin.", "/loaders/admin")):
        score -= 180
    if "/commands/db/" in f"/{chain[0].source_file.lower()}":
        score -= 350
    identity_terms = set(context.identity_terms if context else ())
    auxiliary_chain = False
    auxiliary_themes = {
        "analytics": ("/analytics", "analytics", "telemetry"),
        "telemetry": ("/telemetry", "telemetry", "instrumentation"),
        "bootstrap": ("/bootstrap", "bootstrap", "initialization_helper"),
        "self_management": ("/commands/self/", "selfcommand", "self_command"),
    }
    auxiliary_label = f"{all_paths} {label}"
    for theme_name, theme_tokens in auxiliary_themes.items():
        if any(token in f"/{auxiliary_label}" for token in theme_tokens) and not identity_terms.intersection(
            {theme_name, *theme_tokens}
        ):
            score -= 420
            rejection_reason = rejection_reason or "anchor-reachable auxiliary helper is not repository-principal behavior"
            auxiliary_chain = True
            break
    source_path = f"/{chain[0].source_file.lower()}"
    if (
        any(token in source_path for token in ("/tools/", "/tooling/", "/scripts/"))
        and (not context or context.identity_kind.lower() not in {"cli", "tool", "cli/tool"})
    ):
        score -= 520
        rejection_reason = rejection_reason or "tooling surface is not repository-principal behavior"
        auxiliary_chain = True
    terminal = " ".join(
        value.lower()
        for value in (
            chain[-1].target_file or "",
            chain[-1].target_symbol or "",
            chain[-1].external_target or "",
        )
    )
    if any(
        token in terminal
        for token in (
            "transport", "adapter", "database", "query", "loadentrypoints",
            "/loaders/api", "/api/",
        )
    ):
        score += 45
    if any(token in terminal for token in ("exceptions.py", "utils.py", "request_context")):
        score -= 40
    if _optional_or_auxiliary_path(chain[0].source_file):
        score -= 220
    if (
        len(unique_files) == 1
        and not boundary_types
        and entry_kind != "public_runtime_subsystem"
    ):
        score -= 150
    if runtime_priority == "auxiliary":
        rejection_reason = rejection_reason or "auxiliary runtime"
    if anchor_alignment_required and not anchor_aligned:
        rejection_reason = rejection_reason or "not aligned to a verified primary anchor"
        score -= 600
    if entry_kind == "ineligible":
        score -= 500

    repository_importance = min(
        100,
        max(
            0,
            entry_scores.get(entry_kind, 0) // 6
            + max(0, runtime_scores.get(runtime_priority, 0)) // 6
            + min(20, len(identity_hits) * 5)
            + min(20, len(boundary_types) * 5),
        ),
    )
    theme = (
        _chain_theme(chain, profile)
        if profile in PROFILE_FLOW_PREFERENCES
        else _generic_theme(chain, entry_kind, runtime_id)
    )
    eligible = (
        entry_kind != "ineligible"
        and runtime_priority != "auxiliary"
        and not auxiliary_chain
        and (not anchor_alignment_required or anchor_aligned)
        and execution_context in {"normal_execution", "background_event"}
    )
    if execution_context not in {"normal_execution", "background_event"}:
        rejection_reason = rejection_reason or (
            f"{execution_context.replace('_', ' ')} is not repository-principal execution"
        )
    rationale = (
        f"{entry_kind.replace('_', ' ')} in {runtime_priority} runtime; "
        f"{'aligned to a verified primary anchor; ' if anchor_aligned else ''}"
        f"crosses {len(component_ids)} semantic components and "
        f"{len(boundary_types)} architectural boundaries; "
        f"{len(chain)} direct evidence-backed transitions; "
        f"classified as {execution_context.replace('_', ' ')}."
    )
    return _FlowCandidateAssessment(
        chain=tuple(chain),
        eligible=eligible,
        entry_kind=entry_kind,
        theme=theme,
        score=score,
        repository_importance_score=repository_importance,
        runtime_id=runtime_id,
        runtime_priority=runtime_priority,
        component_ids=component_ids,
        boundary_types=boundary_types,
        evidence_completeness=round(completeness, 3),
        identity_hits=identity_hits,
        rejection_reason=rejection_reason,
        rationale=rationale,
        execution_context=execution_context,
        control_context_counts=control_context_counts,
    )


def _chain_score(chain: list[EvidenceRelationship], profile: str) -> tuple[int, int, int, str]:
    label = " ".join(_record_label(item) for item in chain)
    preferences = PROFILE_FLOW_PREFERENCES.get(profile, ())
    preference_hits = sum(token in label for token in preferences)
    boundary_hits = sum(item.relationship_type in BOUNDARY_RELATIONSHIP_TYPES for item in chain)
    cross_file = sum(
        bool(item.target_file and item.target_file != item.source_file)
        for item in chain
    )
    score = preference_hits * 20 + boundary_hits * 10 + cross_file * 4 + len(chain)
    terminal = " ".join(
        value.lower()
        for value in (
            chain[-1].target_file or "",
            chain[-1].target_symbol or "",
            chain[-1].external_target or "",
        )
    )
    relationship_types = {item.relationship_type for item in chain}
    if profile == "nextjs_application":
        if "external_api_call" in relationship_types:
            score += 100
        if "stripe.webhooks" in terminal or "stripe.checkout" in terminal:
            score += 120
        if relationship_types & {"database_query", "database_read", "database_write"}:
            score += 45
        if relationship_types & {"auth_dependency", "auth_usage"}:
            score += 35
    elif profile == "fastapi_application":
        if relationship_types & {"database_query", "database_read", "database_write"}:
            score += 120
        if "crud.py" in label:
            score += 60
        if "routes/login.py" in label and relationship_types & {"auth_dependency", "auth_usage"}:
            score += 90
    elif profile == "vite_tooling":
        if "plugincontainer.ts" in label and "server/index.ts" in label:
            score += 100
        if "transformrequest.ts" in label and (
            "dotransform" in label or "loadandtransform" in label
        ):
            score += 100
        if "build.ts" in label and (
            "createbuilder" in label or "resolveconfigtobuild" in label
        ):
            score += 90
        if "resolveconfigtobuild" in terminal or "resolveconfig" in terminal:
            score += 120
        if "loadandtransform" in terminal:
            score += 140
    elif profile == "requests_library":
        if "session.send" in label:
            score += 100
        if "get_adapter" in terminal:
            score += 140
        if "httpadapter" in label and "external_api_call" in relationship_types:
            score += 100
    elif profile == "click_library":
        if "echo" in label or "_normalize_opt" in label or "convert_type" in label:
            score += 60
    return (score, boundary_hits, len(chain), chain[0].evidence_id)


def _chain_theme(chain: list[EvidenceRelationship], profile: str) -> str:
    label = " ".join(_record_label(item) for item in chain)
    relationship_types = {item.relationship_type for item in chain}
    if profile == "nextjs_application":
        if "stripe" in label or "external_api_call" in relationship_types:
            return "payments"
        if relationship_types & {"auth_dependency", "auth_usage"}:
            return "authentication"
        if relationship_types & {"database_query", "database_read", "database_write"}:
            return "persistence"
    if profile == "fastapi_application":
        if "routes/login.py" in label:
            return "authentication"
        if "routes/items.py" in label:
            return "items"
        if "routes/users.py" in label:
            return "users"
    if profile == "vite_tooling":
        if "transformrequest.ts" in label:
            return "transform"
        if "modulegraph" in label:
            return "module_graph"
        if "build.ts" in label:
            return "build"
        if "plugincontainer.ts" in label:
            return "plugin"
        if "server/index.ts" in label:
            return "server"
    if profile == "requests_library":
        if chain[0].source_file == "src/requests/api.py":
            return "public_api"
        if chain[0].source_symbol == "HTTPAdapter.send":
            return "transport"
        if chain[0].source_symbol == "Session.__init__":
            return "session_setup"
    themes = {
        "nextjs_application": (("stripe", "payments"), ("auth", "authentication"), ("database", "persistence")),
        "fastapi_application": (("login", "authentication"), ("crud", "persistence"), ("items", "items"), ("users", "users")),
        "vite_tooling": (("transformrequest", "transform"), ("modulegraph", "module_graph"), ("plugincontainer", "plugin"), ("build", "build"), ("createserver", "server")),
        "requests_library": (("api.py", "public_api"), ("httpadapter", "transport"), ("session.__init__", "session_setup")),
        "click_library": (("parser.py", "parser"), ("termui.py", "terminal"), ("decorators.py", "decorator")),
    }.get(profile, ())
    return next((theme for token, theme in themes if token in label), chain[0].source_file)


def _flow_type(
    profile: str,
    chain: list[EvidenceRelationship] | tuple[EvidenceRelationship, ...],
    entry_kind: str | None = None,
) -> str:
    if entry_kind == "http_route" or chain[0].relationship_type == "route_registration":
        return "http_request"
    if entry_kind in {"cli_entry", "cli_command"} or (
        profile == "vite_tooling" and chain[0].source_file.endswith("/cli.ts")
    ):
        return "cli_execution"
    if entry_kind == "event_or_job":
        return "event_or_job_execution"
    if entry_kind in {"runtime_entry", "server_runtime_entry"}:
        return "runtime_startup"
    return "library_or_runtime"


def _flow_name(profile: str, theme: str) -> str:
    names = {
        "payments": "Stripe webhook or checkout handling",
        "authentication": "Authenticated request handling",
        "persistence": "Persistence-backed request handling",
        "items": "Item API persistence flow",
        "users": "User API service flow",
        "plugin": "CLI to server plugin-container startup",
        "module_graph": "Module graph invalidation flow",
        "transform": "Module transform pipeline",
        "build": "CLI build dispatch",
        "server": "CLI development-server startup",
        "public_api": "Public request API to session dispatch",
        "transport": "HTTP adapter transport preparation",
        "session_setup": "Session transport setup",
        "decorator": "Decorator callback to terminal output",
        "parser": "Option parsing and normalization",
        "terminal": "Prompt value conversion",
    }
    return names.get(theme, f"Verified {profile.replace('_', ' ')} execution path")


def _ranked_flow_candidates(
    ir: EvidenceIR,
    profile: str,
    components: list[SemanticComponent],
    context: FlowRankingContext | None,
) -> list[_FlowCandidateAssessment]:
    assessments = [
        _assess_chain(chain, profile, ir, components, context)
        for chain in _candidate_chains(ir, profile, context)
    ]
    return sorted(
        assessments,
        key=lambda item: (
            item.eligible,
            item.score,
            item.repository_importance_score,
            len(item.boundary_types),
            len(item.chain),
            item.chain[0].evidence_id,
        ),
        reverse=True,
    )


def _overlap(left: set[str], right: set[str]) -> float:
    return len(left & right) / max(1, len(left | right))


def _choose_flow_candidates(
    ranked: list[_FlowCandidateAssessment],
) -> tuple[list[_FlowCandidateAssessment], list[tuple[_FlowCandidateAssessment, str]]]:
    chosen: list[_FlowCandidateAssessment] = []
    rejected: list[tuple[_FlowCandidateAssessment, str]] = []
    chosen_themes: set[tuple[str | None, str]] = set()

    # Phase 8G treats the primary product as a bounded surface set.  Give each
    # anchored primary runtime one opportunity before a second flow from an
    # already represented runtime can consume the three-flow budget.
    eligible_runtime_ids = tuple(
        dict.fromkeys(
            item.runtime_id
            for item in ranked
            if item.eligible
            and item.score >= 150
            and item.runtime_priority == "primary"
            and item.runtime_id
        )
    )
    ordered: list[_FlowCandidateAssessment] = []
    if len(eligible_runtime_ids) > 1:
        for runtime_id in eligible_runtime_ids:
            candidate = next(
                (item for item in ranked if item.runtime_id == runtime_id and item.eligible),
                None,
            )
            if candidate:
                ordered.append(candidate)
    ordered.extend(item for item in ranked if item not in ordered)

    for candidate in ordered:
        if len(chosen) == 3:
            rejected.append((candidate, "maximum principal-flow count reached"))
            continue
        if not candidate.eligible:
            rejected.append((candidate, candidate.rejection_reason or "not eligible"))
            continue
        if candidate.score < 150:
            rejected.append((candidate, "insufficient repository-level importance"))
            continue
        theme_key = (candidate.runtime_id, candidate.theme)
        if theme_key in chosen_themes:
            rejected.append((candidate, "duplicates a higher-ranked flow in the same subsystem"))
            continue
        candidate_evidence = {item.evidence_id for item in candidate.chain}
        candidate_files = {
            path
            for item in candidate.chain
            for path in (item.source_file, item.target_file)
            if path
        }
        duplicate_reason = None
        for prior in chosen:
            prior_evidence = {item.evidence_id for item in prior.chain}
            prior_files = {
                path
                for item in prior.chain
                for path in (item.source_file, item.target_file)
                if path
            }
            if _overlap(candidate_evidence, prior_evidence) >= 0.55:
                duplicate_reason = "substantially duplicates a higher-ranked evidence chain"
                break
            if (
                candidate.entry_kind == prior.entry_kind
                and candidate.runtime_id == prior.runtime_id
                and candidate.boundary_types == prior.boundary_types
                and _overlap(candidate_files, prior_files) >= 0.6
            ):
                duplicate_reason = "does not add a distinct runtime behavior or boundary"
                break
        if duplicate_reason:
            rejected.append((candidate, duplicate_reason))
            continue
        chosen.append(candidate)
        chosen_themes.add(theme_key)
    return chosen, rejected


def _professional_flow_name(
    profile: str, candidate: _FlowCandidateAssessment
) -> str:
    chain = candidate.chain
    profile_semantics = {
        "fastapi_application": any(
            item.evidence_type
            in {"fastapi_depends", "include_router_call", "route_decorator"}
            and (
                "fastapi" in (item.receiver_identity or "").lower()
                or item.evidence_type == "fastapi_depends"
            )
            for item in chain
        ),
        "nextjs_application": any(
            item.evidence_type
            in {"next_exported_route_handler", "next_reexported_route_handler"}
            for item in chain
        ),
        "vite_tooling": all(
            any(
                path and path.startswith("packages/vite/src/")
                for path in (item.source_file, item.target_file)
            )
            for item in chain
        ),
        "requests_library": all(
            item.source_file.startswith("src/requests/")
            and (
                not item.target_file
                or item.target_file.startswith("src/requests/")
            )
            for item in chain
        ),
        "click_library": all(
            item.source_file.startswith("src/click/")
            and (
                not item.target_file or item.target_file.startswith("src/click/")
            )
            for item in chain
        ),
    }.get(profile, False)
    if profile in PROFILE_FLOW_PREFERENCES and profile_semantics:
        return _flow_name(profile, candidate.theme)
    first = chain[0]
    if candidate.entry_kind == "event_or_job":
        handler = first.target_symbol or first.source_symbol or "event"
        return f"{handler.rsplit('.', 1)[-1]} job execution"
    if candidate.entry_kind == "http_route":
        handler = first.target_symbol or first.source_symbol or "HTTP request"
        return f"{handler.rsplit('.', 1)[-1]} request flow"
    if candidate.entry_kind == "public_library_api":
        symbol = first.source_symbol or "Public API"
        return f"{symbol.rsplit('.', 1)[-1]} public API flow"
    if candidate.entry_kind in {"cli_entry", "cli_command"}:
        if first.source_symbol:
            symbol = first.source_symbol.rsplit(".", 1)[-1]
        else:
            path = first.source_file.rsplit(".", 1)[0]
            symbol = " ".join(path.split("/commands/", 1)[-1].split("/")[-2:])
        return f"{symbol} CLI flow"
    if candidate.entry_kind in {"runtime_entry", "server_runtime_entry"}:
        return "Application runtime startup"
    return "Verified repository execution path"


def _node_step(
    *, file: str | None, symbol: str | None, external_target: str | None,
    components: list[SemanticComponent], flow_key: str,
    relationship: EvidenceRelationship,
    endpoint: str,
) -> FlowStep:
    external = bool(external_target)
    label = external_target or (f"{file}:{symbol}" if symbol else file) or "unknown"
    component = _component_for_relationship_endpoint(
        components, relationship, endpoint
    )
    return FlowStep(
        step_id=stable_record_id("N", flow=flow_key, label=label),
        label=label,
        file=file,
        symbol=symbol,
        component_id=component.component_id if component else None,
        external=external,
    )


def _build_flows(
    ir: EvidenceIR,
    profile: str,
    components: list[SemanticComponent],
    context: FlowRankingContext | None = None,
) -> list[PrincipalFlow]:
    ranked = _ranked_flow_candidates(ir, profile, components, context)
    chosen, _ = _choose_flow_candidates(ranked)
    flows: list[PrincipalFlow] = []
    for candidate in chosen:
        theme = candidate.theme
        chain = list(candidate.chain)
        flow_key = stable_record_id("P", profile=profile, theme=theme, evidence_ids=[item.evidence_id for item in chain])
        steps = [
            _node_step(
                file=chain[0].source_file,
                symbol=chain[0].source_symbol,
                external_target=None,
                components=components,
                flow_key=flow_key,
                relationship=chain[0],
                endpoint="source",
            )
        ]
        for relationship in chain:
            steps.append(
                _node_step(
                    file=relationship.target_file,
                    symbol=relationship.target_symbol,
                    external_target=relationship.external_target,
                    components=components,
                    flow_key=flow_key,
                    relationship=relationship,
                    endpoint="target",
                )
            )
        transitions = tuple(
            FlowTransition(
                source_step_id=steps[index].step_id,
                target_step_id=steps[index + 1].step_id,
                relationship_type=relationship.relationship_type,
                evidence_ids=(relationship.evidence_id,),
                direct=relationship.direct,
                confidence=relationship.confidence,
                control_flow_context=relationship.control_flow_context,
                control_flow_reason=relationship.control_flow_reason,
            )
            for index, relationship in enumerate(chain)
        )
        terminal_boundary = chain[-1].relationship_type in BOUNDARY_RELATIONSHIP_TYPES or bool(chain[-1].external_target)
        expected = 2 if terminal_boundary else 3
        missing: list[str] = []
        label = " ".join(_record_label(item) for item in chain)
        if profile == "requests_library" and "get_adapter" in label and "httpadapter.send" not in label:
            missing.append("The adapter instance returned by get_adapter cannot be statically resolved to HTTPAdapter.send.")
        if chain[-1].relationship_type == "delegates_to_native_runtime":
            missing.append(
                "The call into the compiled native runtime is verified; execution inside that runtime is not analyzed."
            )
        if (
            chain[-1].evidence_type == "next_reexported_route_handler"
            and chain[-1].target_file
            and not any(
                item.path == chain[-1].target_file and item.read_status == "read"
                for item in ir.files
            )
        ):
            missing.append(
                "The route-to-handler re-export is verified, but the target handler was not read, so downstream execution is not analyzed."
            )
        flows.append(
            PrincipalFlow(
                flow_id=flow_key,
                name=_professional_flow_name(profile, candidate),
                type=_flow_type(profile, chain, candidate.entry_kind),
                steps=tuple(steps),
                transitions=transitions,
                completeness=round(min(1.0, len(chain) / expected), 3),
                missing_evidence=tuple(missing),
                evidence_ids=tuple(item.evidence_id for item in chain),
                confidence=("high" if all(item.confidence == "high" for item in chain) else "medium"),
                execution_context=candidate.execution_context,
                context_counts=candidate.control_context_counts,
            )
        )
    return flows


def principal_flow_ranking_diagnostics(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    context: FlowRankingContext | None = None,
) -> dict:
    """Return internal, explainable Phase 7C ranking diagnostics."""
    ranked = _ranked_flow_candidates(
        ir, architecture.profile, architecture.components, context
    )
    chosen, rejected = _choose_flow_candidates(ranked)
    component_names = {
        item.component_id: item.name for item in architecture.components
    }

    def row(item: _FlowCandidateAssessment, reason: str | None = None) -> dict:
        return {
            "entry_interface": (
                f"{item.chain[0].source_file}:{item.chain[0].source_symbol or ''}"
            ),
            "entry_kind": item.entry_kind,
            "primary_runtime": item.runtime_id,
            "runtime_priority": item.runtime_priority,
            "component_ids_crossed": list(item.component_ids),
            "components_crossed": [
                component_names.get(component_id, component_id)
                for component_id in item.component_ids
            ],
            "architectural_boundaries_crossed": list(item.boundary_types),
            "transition_count": len(item.chain),
            "evidence_completeness": item.evidence_completeness,
            "repository_importance_score": item.repository_importance_score,
            "rank_score": item.score,
            "identity_hits": list(item.identity_hits),
            "evidence_ids": [relationship.evidence_id for relationship in item.chain],
            "execution_context": item.execution_context,
            "control_context_counts": dict(item.control_context_counts),
            "why_it_outranked_alternatives": item.rationale,
            "rejection_reason": reason,
        }

    return {
        "selected": [row(item) for item in chosen],
        "rejected_high_scoring_alternatives": [
            row(item, reason) for item, reason in rejected[:12]
        ],
    }


def _build_concerns(
    ir: EvidenceIR, components: list[SemanticComponent]
) -> list[CrossCuttingConcern]:
    definitions = {
        "authentication": (
            {"auth_dependency", "auth_usage", "authorization"},
            "Verified dependency, guard, session, token, or credential operations consumed across components.",
            {"authentication"},
        ),
        "persistence": (
            {"database_query", "database_read", "database_write"},
            "Verified database query/read/write operations connect consumers to persistence-owning components.",
            {"data_access", "models_schema"},
        ),
        "configuration": (
            {"config_read"},
            "Verified settings or environment reads provide runtime configuration to consuming components.",
            {"configuration"},
        ),
        "external_services": (
            {"external_api_call"},
            "Verified external client calls define an outbound service boundary.",
            {"external_integration"},
        ),
    }
    concerns: list[CrossCuttingConcern] = []
    for concern_type, (types, mechanism, owner_types) in definitions.items():
        relationships = [item for item in ir.relationships if item.relationship_type in types]
        if not relationships:
            continue
        owners = {item.component_id for item in components if item.type in owner_types and any(evidence.evidence_id in item.evidence_ids for evidence in relationships)}
        consumers = {
            component.component_id
            for relationship in relationships
            if (
                component := _component_for_relationship_endpoint(
                    components, relationship, "source"
                )
            )
        }
        evidence_ids = tuple(sorted(item.evidence_id for item in relationships))
        concerns.append(
            CrossCuttingConcern(
                concern_id=stable_record_id("X", type=concern_type, evidence_ids=evidence_ids),
                type=concern_type,
                mechanism=mechanism,
                owning_component_ids=tuple(sorted(owners)),
                consumer_component_ids=tuple(sorted(consumers)),
                evidence_ids=evidence_ids,
                confidence=("high" if all(item.confidence == "high" for item in relationships) else "medium"),
            )
        )
    return concerns


def _missing_evidence(ir: EvidenceIR, profile: str) -> list[MissingArchitectureEvidence]:
    missing: list[MissingArchitectureEvidence] = []
    files_by_id = {item.file_id: item for item in ir.files}
    display_names = {"go": "Go", "rust": "Rust"}
    for capability in ir.language_capabilities:
        if (
            not capability.primary
            or capability.professional_architecture_support
        ):
            continue
        evidence_files = [
            files_by_id[file_id]
            for file_id in capability.evidence_file_ids
            if file_id in files_by_id
        ]
        evidence_files.sort(
            key=lambda item: (
                item.detected_role != "entry_point",
                item.path.count("/"),
                item.path,
            )
        )
        label = display_names.get(capability.language, capability.language.title())
        missing.append(
            MissingArchitectureEvidence(
                subject=f"{label} deep architecture analysis",
                reason=(
                    "Detailed architecture could not be verified for this repository "
                    "with the currently supported language analysis; file selection "
                    "and basic repository evidence remain available."
                ),
                related_paths=tuple(item.path for item in evidence_files[:3]),
                evidence_ids=capability.evidence_file_ids[:12],
            )
        )
    native_boundaries = [
        item
        for item in ir.relationships
        if item.relationship_type == "delegates_to_native_runtime"
    ]
    if native_boundaries:
        targets = sorted(
            {
                item.external_target.removeprefix("native:")
                for item in native_boundaries
                if item.external_target
            }
        )
        target_label = ", ".join(targets[:3]) or "a compiled native module"
        missing.append(
            MissingArchitectureEvidence(
                subject="Native runtime internals",
                reason=(
                    f"The supported-language entry directly delegates to {target_label}; "
                    "the import and call boundary are verified, but execution inside the "
                    "compiled module is not analyzed."
                ),
                related_paths=tuple(
                    sorted({item.source_file for item in native_boundaries})[:3]
                ),
                evidence_ids=tuple(item.evidence_id for item in native_boundaries),
            )
        )
    unread = {item.path: item for item in ir.files if item.read_status != "read"}
    if profile == "click_library":
        core_path = "src/click/core.py"
        relationships = [item for item in ir.relationships if item.target_file == core_path]
        if core_path in unread or relationships:
            missing.append(
                MissingArchitectureEvidence(
                    subject="Command and context execution",
                    reason="core.py was not read under the repository file-size safety limit; imports prove the boundary, not its execution flow.",
                    related_paths=(core_path,),
                    evidence_ids=tuple(item.evidence_id for item in relationships),
                )
            )
    if profile == "requests_library":
        get_adapter = [item for item in ir.relationships if item.target_symbol and item.target_symbol.endswith("get_adapter")]
        adapter_send = [item for item in ir.relationships if item.source_symbol == "Session.send" and item.target_symbol and "HTTPAdapter.send" in item.target_symbol]
        if get_adapter and not adapter_send:
            missing.append(
                MissingArchitectureEvidence(
                    subject="Dynamic adapter dispatch",
                    reason="The selected adapter receiver is dynamic; the IR does not prove Session.send invokes HTTPAdapter.send.",
                    related_paths=("src/requests/sessions.py", "src/requests/adapters.py"),
                    evidence_ids=tuple(item.evidence_id for item in get_adapter),
                )
            )
    return missing


def validate_semantic_architecture(
    model: SemanticArchitecture, ir: EvidenceIR
) -> list[str]:
    errors: list[str] = []
    registry = ir.evidence_registry
    relationships = {item.evidence_id: item for item in ir.relationships}
    components_by_id = {item.component_id: item for item in model.components}
    component_ids = {item.component_id for item in model.components}
    unit_ids = {item.unit_id for item in model.runtime_units}

    def require(ids: tuple[str, ...], subject: str) -> None:
        for evidence_id in ids:
            if evidence_id not in registry:
                errors.append(f"{subject}:unknown_evidence:{evidence_id}")

    for component in model.components:
        require(component.evidence_ids, component.component_id)
        if not any(item.startswith(("E", "S")) for item in component.evidence_ids):
            errors.append(f"{component.component_id}:missing_semantic_evidence")
        if any(unit_id not in unit_ids for unit_id in component.runtime_unit_ids):
            errors.append(f"{component.component_id}:unknown_runtime_unit")
    errors.extend(
        validate_component_contracts(
            model.components, ir, repository_profile=model.profile
        )
    )
    for unit in model.runtime_units:
        require(unit.evidence_ids, unit.unit_id)
        if any(component_id not in component_ids for component_id in unit.owned_component_ids):
            errors.append(f"{unit.unit_id}:unknown_component")
    for interface in model.interfaces:
        require(interface.evidence_ids, interface.interface_id)
        require(interface.downstream_relationship_ids, interface.interface_id)
        if interface.component_id not in component_ids or interface.runtime_unit_id not in unit_ids:
            errors.append(f"{interface.interface_id}:unknown_owner")
    for concern in model.cross_cutting_concerns:
        require(concern.evidence_ids, concern.concern_id)
    for transition in model.semantic_transitions:
        require(transition.evidence_ids, transition.transition_id)
        if transition.source_component_id not in component_ids or transition.target_component_id not in component_ids:
            errors.append(f"{transition.transition_id}:unknown_component")
        for evidence_id in transition.evidence_ids:
            relationship = relationships.get(evidence_id)
            if relationship and relationship.relationship_type != transition.relationship_type:
                errors.append(f"{transition.transition_id}:relationship_type_mismatch:{evidence_id}")
            if relationship:
                source = components_by_id.get(transition.source_component_id)
                target = components_by_id.get(transition.target_component_id)
                if source and target and source.role_contract == target.role_contract == 'python_implementation_closure':
                    if (relationship.source_file+'::'+str(relationship.source_symbol) not in source.owned_endpoints
                        or str(relationship.target_file)+'::'+str(relationship.target_symbol) not in target.owned_endpoints):
                        errors.append(f"{transition.transition_id}:invalid_typed_ownership")
                    continue
                if (
                    not source
                    or not target
                    or not component_owns_endpoint(
                        owned_files=source.files,
                        owned_endpoints=source.owned_endpoints,
                        relationship=relationship,
                        endpoint="source",
                    )
                    or not component_owns_endpoint(
                        owned_files=target.files,
                        owned_endpoints=target.owned_endpoints,
                        relationship=relationship,
                        endpoint="target",
                    )
                    or not component_role_projection_is_licensed(
                        source.type, target.type, relationship
                    )
                ):
                    errors.append(
                        f"{transition.transition_id}:unlicensed_component_projection:{evidence_id}"
                    )
    for flow in model.principal_flows:
        require(flow.evidence_ids, flow.flow_id)
        if flow.type == 'library_lifecycle':
            errors.extend(validate_lifecycle_flow(flow, ir))
            continue
        steps = {item.step_id: item for item in flow.steps}
        for transition in flow.transitions:
            require(transition.evidence_ids, flow.flow_id)
            if not transition.direct:
                errors.append(f"{flow.flow_id}:inferred_transition")
            if transition.source_step_id not in steps or transition.target_step_id not in steps:
                errors.append(f"{flow.flow_id}:unknown_step")
                continue
            source = steps[transition.source_step_id]
            target = steps[transition.target_step_id]
            for evidence_id in transition.evidence_ids:
                relationship = relationships.get(evidence_id)
                if relationship is None:
                    continue
                if relationship.relationship_type != transition.relationship_type:
                    errors.append(f"{flow.flow_id}:type_mismatch:{evidence_id}")
                if (source.file, source.symbol) != (relationship.source_file, relationship.source_symbol):
                    errors.append(f"{flow.flow_id}:source_mismatch:{evidence_id}")
                expected_target = relationship.external_target or relationship.target_file
                actual_target = target.label if target.external else target.file
                if expected_target != actual_target or (not target.external and target.symbol != relationship.target_symbol):
                    errors.append(f"{flow.flow_id}:target_mismatch:{evidence_id}")
    return sorted(set(errors))


def _rank_semantic_model(model: SemanticArchitecture, ir: EvidenceIR) -> None:
    """Apply the documented semantic-importance order without changing edges."""
    entry_paths = {item.path for item in _entry_files(ir)}
    flow_participation: dict[str, int] = defaultdict(int)
    centrality: dict[str, int] = defaultdict(int)
    for flow in model.principal_flows:
        for component_id in {
            step.component_id for step in flow.steps if step.component_id
        }:
            flow_participation[component_id] += 1
    for transition in model.semantic_transitions:
        centrality[transition.source_component_id] += 1
        centrality[transition.target_component_id] += 1

    runtime_impact_types = {
        "cli",
        "public_library_api",
        "route_controller",
        "runtime_subsystem",
        "server",
        "service_domain",
        "ui_page",
    }
    boundary_types = {
        "authentication",
        "configuration",
        "data_access",
        "external_integration",
        "models_schema",
    }

    def component_score(component: SemanticComponent) -> tuple[int, str]:
        score = 0
        if any(path in entry_paths for path in component.files):
            score += 10_000
        score += flow_participation[component.component_id] * 1_000
        if component.type in runtime_impact_types:
            score += 100
        if component.type in boundary_types:
            score += 10
        score += centrality[component.component_id]
        return score, component.name

    scores = {
        component.component_id: component_score(component)[0]
        for component in model.components
    }
    model.components.sort(
        key=lambda component: (-scores[component.component_id], component.name)
    )
    model.semantic_transitions.sort(
        key=lambda transition: (
            -max(
                scores.get(transition.source_component_id, 0),
                scores.get(transition.target_component_id, 0),
            ),
            -transition.direct_relationship_count,
            transition.relationship_type,
            transition.transition_id,
        )
    )
    model.interfaces.sort(
        key=lambda interface: (
            -scores.get(interface.component_id, 0),
            interface.type,
            interface.name,
        )
    )


def build_semantic_architecture(
    ir: EvidenceIR,
    *,
    flow_ranking_context: FlowRankingContext | None = None,
) -> SemanticArchitecture:
    """Build an evidence-only semantic model without LLM calls or source parsing."""
    unsupported_primary = [
        capability.language
        for capability in ir.language_capabilities
        if capability.primary
        and not capability.professional_architecture_support
    ]
    if unsupported_primary:
        model = SemanticArchitecture(
            profile="generic_repository",
            runtime_units=[],
            components=[],
            semantic_transitions=[],
            interfaces=[],
            principal_flows=[],
            cross_cutting_concerns=[],
            missing_architecture_evidence=_missing_evidence(
                ir, "generic_repository"
            ),
            raw_relationship_count=len(ir.relationships),
            architecturally_relevant_relationship_count=0,
            noisy_relationships_removed=len(ir.relationships),
        )
        model.validation_errors = validate_semantic_architecture(model, ir)
        return model

    semantic_ir = replace(
        ir,
        relationships=[
            item
            for item in ir.relationships
            if item.semantic_state == "semantically_verified"
        ],
    )
    profile = _profile(semantic_ir)
    # The typed reducer checks verified primary package kind and API ownership.
    # Presentation profiles must not bypass that evidence gate.
    library_model = build_library_architecture(semantic_ir)
    if library_model is not None:
        _rank_semantic_model(library_model, semantic_ir)
        library_model.validation_errors = validate_semantic_architecture(library_model, semantic_ir)
        return library_model
    components, component_diagnostics = _build_components(semantic_ir, profile)
    units, components = _build_runtime_units(semantic_ir, profile, components)
    semantic_relationships = [
        item for item in semantic_ir.relationships
        if item.relationship_type in ARCHITECTURAL_RELATIONSHIP_TYPES
    ]
    model = SemanticArchitecture(
        profile=profile,
        runtime_units=units,
        components=components,
        semantic_transitions=_semantic_transitions(semantic_ir, components),
        interfaces=_build_interfaces(semantic_ir, profile, units, components),
        principal_flows=_build_flows(
            semantic_ir, profile, components, flow_ranking_context
        ),
        cross_cutting_concerns=_build_concerns(semantic_ir, components),
        missing_architecture_evidence=_missing_evidence(semantic_ir, profile),
        raw_relationship_count=len(semantic_ir.relationships),
        architecturally_relevant_relationship_count=len(semantic_relationships),
        component_diagnostics=component_diagnostics,
    )
    model.noisy_relationships_removed = max(
        0, len(semantic_ir.relationships) - len(model.semantic_transitions)
    )
    _rank_semantic_model(model, semantic_ir)
    complete_package_runtime_units(model, semantic_ir)
    model.validation_errors = validate_semantic_architecture(model, semantic_ir)
    return model


def semantic_architecture_summary(model: SemanticArchitecture) -> dict:
    transitions = [
        transition
        for flow in model.principal_flows
        for transition in flow.transitions
    ]
    referenced = {
        evidence_id
        for collection in (
            model.components,
            model.semantic_transitions,
            model.interfaces,
            model.principal_flows,
            model.cross_cutting_concerns,
        )
        for item in collection
        for evidence_id in item.evidence_ids
        if evidence_id.startswith("E")
    }
    return {
        "profile": model.profile,
        "runtime_unit_count": len(model.runtime_units),
        "component_count": len(model.components),
        "semantic_transition_count": len(model.semantic_transitions),
        "interface_count": len(model.interfaces),
        "principal_flow_count": len(model.principal_flows),
        "average_flow_completeness": (
            sum(item.completeness for item in model.principal_flows)
            / len(model.principal_flows)
            if model.principal_flows
            else 0.0
        ),
        "direct_flow_transition_count": sum(item.direct for item in transitions),
        "inferred_flow_transition_count": sum(not item.direct and item.mode == 'direct' for item in transitions),
        "structural_flow_transition_count": sum(item.mode == 'structural' for item in transitions),
        "caller_mediated_transition_count": sum(item.mode == 'caller_mediated' for item in transitions),
        "evidence_coverage_rate": (
            min(
                1.0,
                len(referenced) / model.architecturally_relevant_relationship_count,
            )
            if model.architecturally_relevant_relationship_count
            else 1.0
        ),
        "noisy_relationships_removed": model.noisy_relationships_removed,
        "unsupported_transition_count": len(model.validation_errors),
        "missing_architecture_count": len(model.missing_architecture_evidence),
    }
