"""Semantic contracts shared by extraction and professional architecture.

Static syntax is necessary but is not architectural meaning. This module is
the single deterministic boundary that turns a syntactically direct candidate
into a semantically verified relationship. Rejected and unresolved candidates
remain available to Evidence IR diagnostics, but cannot enter professional
components, flows, concerns, capabilities, or the graph.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from collections.abc import Iterable
from typing import Literal

from app.analyzers.evidence_ir_models import EvidenceRelationship


DEEP_ARCHITECTURE_LANGUAGES = {
    "javascript",
    "jsx",
    "python",
    "tsx",
    "typescript",
}

SemanticDecision = Literal["semantically_verified", "unresolved", "rejected"]


@dataclass(frozen=True)
class SemanticContract:
    """Human-auditable architectural meaning contract."""

    name: str
    relationship_types: tuple[str, ...]
    required_syntactic_forms: tuple[str, ...]
    required_resolution: str
    allowed_source_contexts: tuple[str, ...]
    allowed_target_contexts: tuple[str, ...]
    direction: str
    disqualifying_conditions: tuple[str, ...]


@dataclass(frozen=True)
class SemanticValidation:
    state: SemanticDecision
    contract: str
    reason: str
    high_confidence_allowed: bool = False


def _contract(
    name: str,
    relationship_types: tuple[str, ...],
    syntax: tuple[str, ...],
    resolution: str,
    source: tuple[str, ...],
    target: tuple[str, ...],
    direction: str,
    disqualifiers: tuple[str, ...],
) -> SemanticContract:
    return SemanticContract(
        name=name,
        relationship_types=relationship_types,
        required_syntactic_forms=syntax,
        required_resolution=resolution,
        allowed_source_contexts=source,
        allowed_target_contexts=target,
        direction=direction,
        disqualifying_conditions=disqualifiers,
    )


SEMANTIC_CONTRACTS: dict[str, SemanticContract] = {
    "authentication": _contract(
        "authentication",
        ("auth_dependency", "auth_usage"),
        ("auth dependency", "auth operation call"),
        "Resolved auth function, guard, middleware, dependency, or provider operation.",
        ("handler", "service", "runtime", "auth subsystem"),
        ("credential verification", "session establishment", "auth provider"),
        "consumer -> authentication mechanism",
        (
            "constructor only",
            "locale or formatting helper",
            "credential redaction",
            "tokenization",
            "generic security name",
        ),
    ),
    "authorization": _contract(
        "authorization",
        ("authorization", "auth_usage"),
        ("permission or policy guard call",),
        "Resolved permission, role, policy, or authorization guard operation.",
        ("handler", "service", "runtime"),
        ("authorization guard", "policy engine"),
        "consumer -> authorization guard",
        ("generic security helper", "schema or documentation formatting"),
    ),
    "database_read": _contract(
        "database_read",
        ("database_read", "database_query"),
        ("ORM/query/session method call", "typed persistence function call"),
        "Resolved DB/ORM/query receiver or strongly typed persistence API.",
        ("handler", "service", "data access"),
        ("database client", "ORM session/model", "query API"),
        "consumer -> persistence target",
        ("generic get/load/execute", "repository name alone", "data name alone"),
    ),
    "database_write": _contract(
        "database_write",
        ("database_write",),
        ("ORM/query/session mutation call", "typed persistence function call"),
        "Resolved DB/ORM/query receiver or strongly typed persistence API.",
        ("handler", "service", "data access"),
        ("database client", "ORM session/model", "mutation API"),
        "consumer -> persistence target",
        ("generic save/update/execute", "undo/redo command", "repository name alone"),
    ),
    "configuration_read": _contract(
        "configuration_read",
        ("config_read",),
        ("resolved config object attribute", "config loader/parser call"),
        "Resolved configuration module/object or declared configuration loader.",
        ("runtime", "handler", "service", "tooling"),
        ("configuration object", "settings module"),
        "consumer -> configuration source",
        ("route registration", "locale lookup", "generic object property"),
    ),
    "environment_read": _contract(
        "environment_read",
        ("config_read",),
        ("os.getenv", "os.environ", "process.env", "import.meta.env"),
        "Explicit environment API and named key.",
        ("runtime", "handler", "service", "tooling"),
        ("named environment key",),
        "consumer -> environment key",
        ("manifest mention only", "generic env-shaped identifier"),
    ),
    "environment_write": _contract(
        "environment_write",
        ("config_write",),
        ("assignment to os.environ", "assignment to process.env"),
        "Explicit environment API, named key, and assignment syntax.",
        ("runtime", "handler", "service", "tooling"),
        ("named environment key",),
        "writer -> environment key",
        ("property read", "manifest mention only", "generic env-shaped identifier"),
    ),
    "http_network_request": _contract(
        "http_network_request",
        ("external_api_call",),
        ("fetch", "HTTP client request/send/open method"),
        "Resolved HTTP client module or instance and an actual transmission operation.",
        ("handler", "service", "client", "transport"),
        ("HTTP endpoint", "resolved HTTP client operation"),
        "caller -> remote HTTP target",
        ("client/session constructor", "adapter mount", "credential constructor"),
    ),
    "route_registration": _contract(
        "route_registration",
        ("route_registration",),
        ("framework route decorator", "router method", "include_router", "Next route export"),
        "Resolved router/application registrar and resolved handler endpoint.",
        ("router", "application", "route module"),
        ("handler symbol",),
        "registrar -> handler",
        ("generic get/post method", "unresolved handler", "file co-occurrence"),
    ),
    "handler_invocation": _contract(
        "handler_invocation",
        ("invokes",),
        ("direct internal call",),
        "Resolved internal handler symbol.",
        ("route", "runtime", "dispatcher"),
        ("handler symbol",),
        "caller -> callee",
        ("ownership projection", "registration syntax", "unresolved receiver"),
    ),
    "service_invocation": _contract(
        "service_invocation",
        ("invokes",),
        ("direct internal call",),
        "Resolved internal function or method endpoint.",
        ("handler", "service", "runtime", "library API"),
        ("service", "domain function", "runtime subsystem"),
        "caller -> callee",
        ("file co-occurrence", "unresolved dynamic dispatch"),
    ),
    "external_service_call": _contract(
        "external_service_call",
        ("external_api_call",),
        ("resolved provider client operation",),
        "Resolved provider/client package and operation crossing its service boundary.",
        ("handler", "service", "integration"),
        ("external provider operation",),
        "caller -> external provider",
        ("provider constructor", "configuration-only method", "credential object"),
    ),
    "event_publication": _contract(
        "event_publication",
        ("event_publication",),
        ("recognized event bus publish/emit/send call",),
        "Resolved event bus/publisher receiver and publication operation.",
        ("handler", "service", "job"),
        ("event/topic",),
        "publisher -> event/topic",
        ("decorator", "handler registration", "generic send"),
    ),
    "event_handling": _contract(
        "event_handling",
        ("event_registration", "event_consumption"),
        ("event/job handler registration", "direct handler consumption"),
        "Resolved event registrar/consumer and handler symbol.",
        ("event runtime", "queue", "scheduler"),
        ("handler symbol",),
        "registrar/consumer -> handler",
        ("task decorator treated as publication", "unresolved callback"),
    ),
    "module_registration": _contract(
        "module_registration",
        ("module_registration", "loader_composition", "middleware_registration"),
        ("recognized framework module loader registration",),
        "Resolved framework loader API and registered target.",
        ("runtime loader",),
        ("module",),
        "loader -> module",
        ("generic load call", "unresolved target"),
    ),
    "workflow_registration": _contract(
        "workflow_registration",
        ("workflow_registration",),
        ("recognized workflow loader registration",),
        "Resolved framework workflow loader API and target.",
        ("runtime loader",),
        ("workflow",),
        "loader -> workflow",
        ("generic load call", "unresolved target"),
    ),
    "plugin_registration": _contract(
        "plugin_registration",
        ("plugin_registration",),
        ("recognized plugin loader registration",),
        "Resolved framework plugin loader API and target.",
        ("runtime loader",),
        ("plugin",),
        "loader -> plugin",
        ("generic load call", "unresolved target"),
    ),
    "native_runtime_delegation": _contract(
        "native_runtime_delegation",
        ("delegates_to_native_runtime",),
        ("call to manifest-proven compiled extension import",),
        "Resolved imported native module proven by a local build manifest.",
        ("supported-language runtime", "CLI"),
        ("compiled/native boundary",),
        "caller -> native runtime boundary",
        ("unresolved private module", "inferred native internals"),
    ),
}


PROJECTABLE_EVIDENCE_TYPES = {
    "auth_dependency": {
        "dependency_alias_definition",
        "dependency_annotation_alias",
        "fastapi_depends",
    },
    "auth_usage": {"auth_call"},
    "authorization": {"authorization_guard_call"},
    "config_read": {"environment_read", "imported_config_attribute"},
    "database_query": {"database_query_expression"},
    "database_read": {"database_call", "database_method_call"},
    "database_write": {"database_call", "database_method_call"},
    "delegates_to_native_runtime": {"compiled_extension_call"},
    "dependency_injection": {
        "dependency_alias_definition",
        "dependency_annotation_alias",
        "fastapi_depends",
    },
    # Registration is verified but not promoted to publish/invoke. It remains
    # interface evidence instead of a visible architecture edge.
    "event_consumption": {"event_handler_invocation"},
    "event_publication": {"event_publish_call"},
    "event_registration": set(),
    "external_api_call": {"fetch_call", "imported_external_call"},
    "invokes": {"resolved_call"},
    "loader_composition": {"loader_load_call"},
    "middleware_registration": {"define_middlewares_entry", "middleware_use_call"},
    "module_registration": {"loader_load_call"},
    "plugin_registration": {"loader_load_call"},
    "renders": {"jsx_element"},
    "route_registration": {
        "include_router_call",
        "next_exported_route_handler",
        "next_reexported_route_handler",
        "route_decorator",
        "router_method_call",
    },
    "workflow_registration": {"loader_load_call"},
}

RELATIONSHIP_CONTRACTS = {
    "auth_dependency": {"authentication", "authorization"},
    "auth_usage": {"authentication", "authorization"},
    "authorization": {"authorization"},
    "config_read": {"configuration_read", "environment_read"},
    "database_query": {"database_read"},
    "database_read": {"database_read"},
    "database_write": {"database_write"},
    "delegates_to_native_runtime": {"native_runtime_delegation"},
    "dependency_injection": {"dependency_injection"},
    "event_consumption": {"event_handling"},
    "event_publication": {"event_publication"},
    "event_registration": {"event_handling"},
    "external_api_call": {"external_service_call", "http_network_request"},
    "imports": {"module_import"},
    "invokes": {"handler_invocation", "service_invocation"},
    "loader_composition": {"module_registration"},
    "middleware_registration": {"module_registration"},
    "module_registration": {"module_registration"},
    "plugin_registration": {"plugin_registration"},
    "re_exports": {"module_reexport"},
    "renders": {"component_render"},
    "route_registration": {"route_registration"},
    "workflow_registration": {"workflow_registration"},
}


DB_PACKAGE_ROOTS = {
    "@prisma/client",
    "django.db",
    "drizzle-orm",
    "knex",
    "mongoose",
    "psycopg",
    "psycopg2",
    "sequelize",
    "sqlalchemy",
    "sqlmodel",
}
DB_RECEIVERS = {
    "connection",
    "cursor",
    "database",
    "db",
    "engine",
    "model",
    "prisma",
    "query",
    "session",
}
AMBIGUOUS_DB_METHODS = {"execute", "get", "load", "save"}
DB_READ_METHODS = {
    "all", "exec", "execute", "fetch", "fetchall", "fetchone", "findfirst",
    "findmany", "findunique", "first", "get", "load", "query", "read",
    "scalar", "scalars", "select",
}
DB_WRITE_METHODS = {
    "add", "commit", "create", "delete", "flush", "insert", "merge",
    "remove", "save", "update", "upsert",
}
STRONG_DATA_PATH = re.compile(
    r"(?:^|/)(?:data[-_]?access|database|db|dal|prisma|queries)(?:/|\.|$)",
    re.IGNORECASE,
)
CONFIG_BINDINGS = {"config", "configuration", "environment", "env", "settings"}

HTTP_CLIENT_ROOTS = {"aiohttp", "axios", "httpx", "requests", "undici", "urllib3"}
HTTP_REQUEST_METHODS = {
    "delete", "fetch", "get", "head", "open", "options", "patch", "post",
    "put", "request", "send", "stream", "urlopen",
}
EXTERNAL_SERVICE_ROOTS = {
    "@aws-sdk", "@google-cloud", "boto3", "google", "openai", "stripe",
}
EXTERNAL_OPERATION_METHODS = {
    "cancel", "capture", "complete", "create", "delete", "download",
    "execute", "invoke", "list", "publish", "refund", "retrieve", "send",
    "submit", "update", "upload",
}

AUTH_DISQUALIFY_ACTIONS = {
    "format", "locale", "redact", "render", "schema", "serialize", "strip",
    "tokenize",
}
AUTH_AUTHENTICATION_OPERATIONS = {
    "authenticate", "checkpassword", "createaccesstoken", "createsession",
    "currentuser", "decodejwt", "decodetoken", "getcurrentuser", "getserversession",
    "getsession", "login", "logout", "requireauth", "requireauthentication",
    "requiresession", "signin", "signout", "verifycredential",
    "verifypassword", "verifysession", "verifytoken",
}
AUTH_AUTHORIZATION_OPERATIONS = {
    "authorize", "checkpermission", "enforcepolicy", "haspermission",
    "requirepermission", "requirerole",
}
AUTH_PROVIDER_MARKERS = {
    "@auth/",
    "/auth/",
    "/authentication/",
    "/identity/",
    "/oauth/",
    "auth0",
    "clerk",
    "django.contrib.auth",
    "fastapi.security",
    "firebase.auth",
    "next-auth",
    "supabase.auth",
}
ROUTE_REGISTRAR_MARKERS = {
    "@hapi/hapi",
    "@koa/router",
    "django.urls",
    "express",
    "fastapi",
    "fastify",
    "flask",
    "koa-router",
    "starlette",
}
EVENT_PUBLISHER_MARKERS = {
    "@nestjs/event-emitter",
    "amqplib",
    "bullmq",
    "celery",
    "kafka",
    "kombu",
    "nats",
    "pika",
}
EVENT_PUBLICATION_OPERATIONS = {"emit", "publish", "sendevent", "sendtask"}


def _identifier_tokens(value: str) -> tuple[str, ...]:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value or "")
    return tuple(
        token.lower()
        for token in re.split(r"[^A-Za-z0-9]+", separated)
        if token
    )


def _compact_identifier(value: str | None) -> str:
    return "".join(_identifier_tokens(value or ""))


def _operation_name(*values: str | None) -> str:
    for value in values:
        if value:
            return _compact_identifier(value.rsplit(".", 1)[-1])
    return ""


def is_auth_candidate(*values: str | None) -> bool:
    """Broad extraction candidate only; never licenses architecture."""
    tokens = {
        token for value in values if value for token in _identifier_tokens(value)
    }
    return bool(tokens.intersection({
        "auth", "authenticate", "authorization", "credential", "currentuser",
        "jwt", "login", "oauth", "password", "permission", "security",
        "session", "signin", "token",
    }))


def auth_contract_kind(
    *values: str | None,
    target_kind: str | None = None,
) -> Literal["authentication", "authorization"] | None:
    """Return a positive auth contract; surrounding path names are insufficient."""
    if target_kind == "constructor":
        return None
    operation = _operation_name(*values)
    if any(item in operation for item in AUTH_DISQUALIFY_ACTIONS):
        return None
    if operation in AUTH_AUTHORIZATION_OPERATIONS or any(
        operation.endswith(item) for item in AUTH_AUTHORIZATION_OPERATIONS
    ):
        return "authorization"
    if operation in AUTH_AUTHENTICATION_OPERATIONS or any(
        operation.endswith(item) for item in AUTH_AUTHENTICATION_OPERATIONS
    ):
        return "authentication"
    tokens = set(_identifier_tokens(values[0] or "")) if values else set()
    if tokens.intersection({"check", "decode", "require", "validate", "verify"}) and tokens.intersection(
        {"credential", "jwt", "oauth", "password", "session", "token"}
    ):
        return "authentication"
    return None


def is_auth_semantic(*values: str | None, target_kind: str | None = None) -> bool:
    return auth_contract_kind(*values, target_kind=target_kind) is not None


def _auth_endpoint_is_qualified(
    relationship: EvidenceRelationship,
    contract_kind: str,
) -> bool:
    endpoint = " ".join(
        value.lower().replace("\\", "/")
        for value in (
            relationship.target_file or "",
            relationship.external_target or "",
        )
        if value
    )
    if any(marker in endpoint for marker in AUTH_PROVIDER_MARKERS):
        return True
    if relationship.relationship_type == "auth_dependency" and relationship.evidence_type in {
        "dependency_alias_definition",
        "dependency_annotation_alias",
        "fastapi_depends",
    }:
        return True
    if contract_kind == "authorization" and relationship.evidence_type == "authorization_guard_call":
        return True
    return False


def _route_registrar_is_qualified(relationship: EvidenceRelationship) -> bool:
    registrar = (relationship.receiver_identity or "").lower().replace("\\", "/")
    return bool(
        registrar
        and relationship.receiver_kind in {"class", "instance", "module"}
        and any(marker in registrar for marker in ROUTE_REGISTRAR_MARKERS)
    )


def _event_publisher_is_qualified(relationship: EvidenceRelationship) -> bool:
    receiver = (relationship.receiver_identity or "").lower()
    operation = _operation_name(
        relationship.target_symbol,
        relationship.external_target,
    )
    return bool(
        receiver
        and operation in EVENT_PUBLICATION_OPERATIONS
        and any(marker in receiver for marker in EVENT_PUBLISHER_MARKERS)
    )


def _external_database_root(value: str | None) -> str:
    lowered = (value or "").lower().removeprefix("native:")
    return next((
        package for package in DB_PACKAGE_ROOTS
        if lowered == package or lowered.startswith(f"{package}.")
    ), "")


def is_recognized_database_call(
    *, receiver: str, method: str, target_file: str | None,
    external_target: str | None,
) -> bool:
    """Require resolved persistence identity, not a path or verb by itself."""
    receiver_tokens = {
        token.lower()
        for token in (receiver or "").replace("?.", ".").split(".")
        if token
    }
    operation = _compact_identifier(method.rsplit(".", 1)[-1])
    base = next((
        prefix
        for prefix in sorted(DB_READ_METHODS | DB_WRITE_METHODS, key=len, reverse=True)
        if operation == prefix or operation.startswith(prefix)
    ), "")
    if not base:
        return False
    external_db = bool(_external_database_root(external_target))
    strong_target = bool(
        target_file and STRONG_DATA_PATH.search(target_file.replace("\\", "/"))
    )
    typed_receiver = bool(receiver_tokens.intersection(DB_RECEIVERS))
    if external_db:
        return True
    if operation == base and base in AMBIGUOUS_DB_METHODS:
        return typed_receiver and strong_target
    if typed_receiver and strong_target:
        return True
    # A resolved function such as db/queries.get_user is a typed persistence
    # endpoint; a bare get/execute/save is still rejected.
    return bool(strong_target and operation != base)


def is_recognized_config_binding(
    *, local_name: str, imported_module: str, target_file: str | None,
    external_target: str | None,
) -> bool:
    if local_name.lower() not in CONFIG_BINDINGS:
        return False
    external = (external_target or imported_module or "").lower()
    if external.startswith(("django.conf", "pydantic_settings")):
        return True
    basename = os.path.basename((target_file or "").replace("\\", "/")).lower()
    return basename in {"config.py", "configuration.py", "environment.py", "settings.py"}


def _external_root(value: str | None) -> str:
    return (value or "").lower().split(".", 1)[0]


def is_recognized_network_call(
    *, external_target: str | None, target_symbol: str | None,
    target_kind: str | None, evidence_type: str,
) -> tuple[bool, str]:
    if evidence_type == "fetch_call" and (external_target or "").startswith("fetch"):
        return True, "http_network_request"
    if not external_target or target_kind in {"constructor", "class"}:
        return False, ""
    root = _external_root(external_target)
    operation = _operation_name(target_symbol, external_target)
    if root in HTTP_CLIENT_ROOTS:
        return operation in HTTP_REQUEST_METHODS, "http_network_request"
    if root == "urllib" and operation == "urlopen":
        return True, "http_network_request"
    if root in EXTERNAL_SERVICE_ROOTS:
        return operation in EXTERNAL_OPERATION_METHODS, "external_service_call"
    return False, ""


def _resolved_endpoint(relationship: EvidenceRelationship) -> bool:
    return bool(
        (relationship.target_file and relationship.target_symbol)
        or relationship.external_target
    )


def _verified(contract: str, reason: str) -> SemanticValidation:
    return SemanticValidation("semantically_verified", contract, reason, True)


def _unresolved(contract: str, reason: str) -> SemanticValidation:
    return SemanticValidation("unresolved", contract, reason, False)


def _rejected(contract: str, reason: str) -> SemanticValidation:
    return SemanticValidation("rejected", contract, reason, False)


def validate_relationship_contract(relationship: EvidenceRelationship) -> SemanticValidation:
    """Validate direction and meaning for one syntactically direct candidate."""
    if not relationship.direct:
        return _rejected("syntax", "Only direct syntax may enter semantic contracts.")
    kind = relationship.relationship_type
    evidence = relationship.evidence_type

    if relationship.extraction_method == "python_ast_typed" and evidence == "python_verified_" + kind:
        from app.analyzers.python_relationships import TYPED_KINDS
        if kind in TYPED_KINDS | {"re_exports"} and relationship.provenance and relationship.source_digest:
            if relationship.target_file and relationship.target_symbol or kind in {"output", "callback_boundary", "inheritance_boundary"} and relationship.external_target:
                return _verified("python_" + kind, "Qualified Python syntax; structural facts do not assert temporal execution.")
        return _unresolved("python_typed", "Missing exact endpoint or source provenance.")

    if evidence == "unresolved_call":
        return _unresolved(
            "qualified_internal_call",
            "The internal call target does not match an extracted symbol in the resolved target file.",
        )

    if kind == "imports":
        if evidence in {"import_statement", "from_import_statement", "dynamic_import_expression"} and (
            relationship.target_file or relationship.external_target
        ):
            return _verified("module_import", "Direct import resolves to a module or symbol.")
        return _unresolved("module_import", "Import target is not resolved.")
    if kind == "re_exports":
        if evidence in {"named_reexport", "bound_named_reexport", "wildcard_reexport"} and _resolved_endpoint(relationship):
            return _verified("module_reexport", "Static re-export resolves to its target.")
        return _unresolved("module_reexport", "Re-export target is ambiguous or unresolved.")
    if kind == "renders":
        if evidence == "jsx_element" and relationship.target_file and relationship.target_symbol:
            return _verified("component_render", "JSX element resolves to an imported component.")
        return _unresolved("component_render", "Rendered component endpoint is unresolved.")

    if kind in {"auth_dependency", "auth_usage", "authorization"}:
        contract_kind = auth_contract_kind(
            relationship.target_symbol,
            relationship.external_target,
            relationship.evidence_text,
            target_kind=relationship.target_kind,
        )
        if not contract_kind:
            return _rejected("authentication", "No concrete authentication or authorization operation is proven.")
        if not _resolved_endpoint(relationship):
            return _unresolved(contract_kind, "Authentication endpoint is not resolved.")
        if kind == "auth_dependency" and evidence not in PROJECTABLE_EVIDENCE_TYPES["auth_dependency"]:
            return _rejected(contract_kind, "Dependency syntax is not a recognized auth dependency form.")
        if kind in {"auth_usage", "authorization"} and evidence not in {"auth_call", "authorization_guard_call"}:
            return _rejected(contract_kind, "Call syntax is not a recognized auth operation.")
        if not _auth_endpoint_is_qualified(relationship, contract_kind):
            return _rejected(
                contract_kind,
                "An auth-shaped name without a qualified auth endpoint or dependency context is insufficient.",
            )
        return _verified(contract_kind, "Resolved endpoint performs a positive auth contract operation.")

    if kind in {"database_query", "database_read", "database_write"}:
        operation = relationship.target_symbol or relationship.external_target or ""
        if not is_recognized_database_call(
            receiver=operation,
            method=operation,
            target_file=relationship.target_file,
            external_target=relationship.external_target,
        ):
            return _rejected(kind, "No resolved DB/ORM/query receiver licenses this operation.")
        contract = "database_write" if kind == "database_write" else "database_read"
        return _verified(contract, "Resolved persistence receiver and operation satisfy the data contract.")

    if kind == "config_read":
        if evidence == "environment_read":
            if (relationship.external_target or "").startswith("environment:"):
                return _verified("environment_read", "Explicit environment API reads a named key.")
            return _rejected("environment_read", "Environment evidence lacks an explicit named target.")
        if evidence == "imported_config_attribute":
            external = (relationship.external_target or "").lower()
            basename = os.path.basename((relationship.target_file or "").replace("\\", "/")).lower()
            if external.startswith(("django.conf", "pydantic_settings")) or basename in {
                "config.py", "configuration.py", "environment.py", "settings.py"
            }:
                return _verified("configuration_read", "Resolved settings/configuration object attribute read.")
            return _rejected("configuration_read", "Object access is not tied to a resolved configuration source.")
        return _rejected("configuration_read", "Syntax is not a recognized configuration read.")

    if kind == "config_write":
        if (
            evidence == "environment_write"
            and (relationship.external_target or "").startswith("environment:")
        ):
            return _verified(
                "environment_write",
                "Explicit assignment writes a named environment key.",
            )
        return _rejected(
            "environment_write",
            "Syntax is not a recognized named environment assignment.",
        )

    if kind == "external_api_call":
        recognized, contract = is_recognized_network_call(
            external_target=relationship.external_target,
            target_symbol=relationship.target_symbol,
            target_kind=relationship.target_kind,
            evidence_type=evidence,
        )
        if recognized:
            return _verified(contract, "Resolved client operation crosses a verified external boundary.")
        if relationship.target_kind in {"constructor", "class"}:
            return _rejected("http_network_request", "Constructing a client, session, or credential does not send a request.")
        return _rejected("http_network_request", "Resolved call is not a recognized request/transmission operation.")

    if kind == "route_registration":
        if evidence in {"next_exported_route_handler", "next_reexported_route_handler"}:
            if relationship.target_file and relationship.target_symbol:
                return _verified("route_registration", "Next route export resolves to its handler.")
            return _unresolved("route_registration", "Next route handler is unresolved.")
        if evidence == "include_router_call":
            if (
                "include_router" in (relationship.source_symbol or "")
                and relationship.target_file
                and _route_registrar_is_qualified(relationship)
            ):
                return _verified("route_registration", "Resolved application/router registers a resolved router.")
            return _unresolved("route_registration", "Router registrar or target is not qualified.")
        if evidence in {"route_decorator", "router_method_call"}:
            if (
                relationship.target_file
                and relationship.target_symbol
                and _route_registrar_is_qualified(relationship)
            ):
                return _verified("route_registration", "Qualified route registrar points to a resolved handler.")
            return _rejected("route_registration", "Generic method call does not prove route registration.")
        return _rejected("route_registration", "Syntax is not a recognized route registration form.")

    if kind == "dependency_injection":
        if evidence in PROJECTABLE_EVIDENCE_TYPES["dependency_injection"] and _resolved_endpoint(relationship):
            return _verified("dependency_injection", "Dependency syntax resolves to its provider.")
        return _unresolved("dependency_injection", "Dependency provider is unresolved.")

    if kind == "invokes":
        if evidence != "resolved_call" or not relationship.target_file or not relationship.target_symbol:
            return _unresolved("service_invocation", "Internal call endpoint is not fully resolved.")
        if relationship.target_kind in {"constructor", "class"}:
            return _rejected(
                "service_invocation",
                "Constructing an internal class does not prove handler or service invocation.",
            )
        label = f"{relationship.target_file} {relationship.target_symbol}".lower()
        contract = "handler_invocation" if any(
            token in label for token in ("/handlers/", "/routes/", "controller", "handler")
        ) else "service_invocation"
        return _verified(contract, "Direct call resolves to an internal symbol with source-to-target direction.")

    if kind == "delegates_to_native_runtime":
        if evidence == "compiled_extension_call" and (relationship.external_target or "").startswith("native:"):
            return _verified("native_runtime_delegation", "Manifest-proven native import is directly called.")
        return _unresolved("native_runtime_delegation", "Compiled runtime target is not manifest-proven.")

    registration_contracts = {
        "loader_composition": "module_registration",
        "middleware_registration": "module_registration",
        "module_registration": "module_registration",
        "plugin_registration": "plugin_registration",
        "workflow_registration": "workflow_registration",
    }
    if kind in registration_contracts:
        allowed = PROJECTABLE_EVIDENCE_TYPES.get(kind, set())
        if evidence in allowed and _resolved_endpoint(relationship):
            return _verified(registration_contracts[kind], "Recognized framework registration API resolves its target.")
        return _unresolved(registration_contracts[kind], "Registration API or target is unresolved.")

    if kind == "event_registration":
        if evidence in {"event_decorator", "event_registration_call", "event_handler_call"} and relationship.target_file and relationship.target_symbol:
            return _verified("event_handling", "Registration syntax resolves to the event/job handler.")
        return _unresolved("event_handling", "Event handler registration target is unresolved.")
    if kind == "event_consumption":
        if evidence == "event_handler_invocation" and _resolved_endpoint(relationship):
            return _verified("event_handling", "Consumer directly invokes the resolved handler.")
        return _rejected("event_handling", "Registration syntax does not prove event consumption.")
    if kind == "event_publication":
        if evidence == "event_publish_call" and _event_publisher_is_qualified(relationship):
            return _verified(
                "event_publication",
                "Resolved event publisher directly performs a recognized publication operation.",
            )
        return _rejected(
            "event_publication",
            "Generic emit/send/publish syntax without a resolved event publisher is insufficient.",
        )

    return _rejected("unknown", f"No semantic contract exists for relationship type {kind!r}.")


def relationship_is_projectable(relationship: EvidenceRelationship) -> bool:
    if not relationship.direct or relationship.semantic_state != "semantically_verified":
        return False
    allowed = PROJECTABLE_EVIDENCE_TYPES.get(relationship.relationship_type)
    contracts = RELATIONSHIP_CONTRACTS.get(relationship.relationship_type, set())
    return bool(
        allowed is not None
        and relationship.evidence_type in allowed
        and relationship.semantic_contract in contracts
    )


def symbol_matches(owned_symbols: Iterable[str], symbol: str | None) -> bool:
    if not symbol:
        return True
    normalized = symbol.removeprefix("export ")
    values = {item.removeprefix("export ") for item in owned_symbols if item}
    return normalized in values


def endpoint_is_licensed(
    *, owned_files: Iterable[str], owned_symbols: Iterable[str],
    relationship: EvidenceRelationship, endpoint: str,
) -> bool:
    files = set(owned_files)
    if endpoint == "source":
        return relationship.source_file in files and symbol_matches(
            owned_symbols, relationship.source_symbol
        )
    if not relationship.target_file or relationship.target_file not in files:
        return False
    return symbol_matches(owned_symbols, relationship.target_symbol)
