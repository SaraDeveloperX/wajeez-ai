"""Build one internal, deterministic, code-grounded Evidence IR."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, replace
import json
import os
import re
import tomllib

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_ir_models import (
    EvidenceFile,
    EvidenceIR,
    EvidenceRelationship,
    EvidenceSymbol,
    LanguageCapability,
    make_relationship,
    stable_record_id,
)
from app.analyzers.control_flow_context import (
    annotate_relationship_control_flow,
    control_flow_context_summary,
)
from app.analyzers.evidence_semantics import (
    DEEP_ARCHITECTURE_LANGUAGES,
    validate_relationship_contract,
)
from app.analyzers.file_reader import detect_selection_role
from app.analyzers.javascript_evidence_extractor import (
    JS_EXTENSIONS,
    extract_javascript_evidence,
)
from app.analyzers.python_evidence_extractor import extract_python_evidence
from app.analyzers.python_packages import build_python_package_model
from app.analyzers.python_relationships import TYPED_KINDS
from app.analyzers.evidence_reconciliation import reconcile_python_index


MAX_IR_SYMBOLS = 1200
MAX_IR_RELATIONSHIPS = 2400
SUPPORTED_RELATIONSHIP_TYPES = {
    "auth_dependency",
    "auth_usage",
    "authorization",
    "config_read",
    "config_write",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "delegates_to_native_runtime",
    "event_consumption",
    "event_publication",
    "event_registration",
    "external_api_call",
    "imports",
    "invokes",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "re_exports",
    "renders",
    "route_registration",
    "workflow_registration",
}
SUPPORTED_RELATIONSHIP_TYPES.update(TYPED_KINDS)
LANGUAGE_BY_EXTENSION = {
    ".go": "go",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".mts": "typescript",
    ".py": "python",
    ".rs": "rust",
    ".ts": "typescript",
    ".tsx": "tsx",
}
CODE_LANGUAGES = {
    "go",
    "javascript",
    "jsx",
    "python",
    "rust",
    "tsx",
    "typescript",
}


def _package_names(value: str) -> set[str]:
    match = re.match(r"\s*([A-Za-z0-9_.@/-]+)", value or "")
    if not match:
        return set()
    package = match.group(1).split("[", 1)[0]
    return {package, package.replace("-", "_")}


def _declared_external_modules(raw_contents: list[dict]) -> set[str]:
    modules: set[str] = set()
    for item in raw_contents:
        path = normalize_repo_path(item.get("path"))
        basename = path.rsplit("/", 1)[-1].lower()
        content = str(item.get("content") or item.get("content_preview") or "")
        try:
            if basename == "package.json":
                value = json.loads(content)
                for section in (
                    "dependencies",
                    "devDependencies",
                    "optionalDependencies",
                    "peerDependencies",
                ):
                    dependencies = value.get(section, {})
                    if isinstance(dependencies, dict):
                        modules.update(str(name) for name in dependencies)
            elif basename == "pyproject.toml":
                value = tomllib.loads(content)
                project = value.get("project", {})
                for dependency in project.get("dependencies", []) or []:
                    modules.update(_package_names(str(dependency)))
                optional = project.get("optional-dependencies", {}) or {}
                for dependencies in optional.values():
                    for dependency in dependencies or []:
                        modules.update(_package_names(str(dependency)))
            elif basename.startswith("requirements") and basename.endswith(".txt"):
                for line in content.splitlines():
                    if line.strip() and not line.lstrip().startswith(("#", "-")):
                        modules.update(_package_names(line))
        except (json.JSONDecodeError, tomllib.TOMLDecodeError, TypeError, ValueError):
            continue
    return modules


def _native_module_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()
    normalized = re.sub(r"_+", "_", normalized)
    return re.sub(r"_(?:extension|native|pyo3)$", "", normalized)


def _native_python_runtime_modules(raw_contents: list[dict]) -> dict[str, set[str]]:
    """Map package roots to manifest-proven Python native module names."""
    modules: dict[str, set[str]] = {}
    for item in raw_contents:
        path = normalize_repo_path(item.get("path"))
        if path.rsplit("/", 1)[-1].lower() != "cargo.toml":
            continue
        content = str(item.get("content") or item.get("content_preview") or "")
        try:
            value = tomllib.loads(content)
        except (tomllib.TOMLDecodeError, TypeError, ValueError):
            continue
        crate_types = value.get("lib", {}).get("crate-type", []) or []
        library_name = str(value.get("lib", {}).get("name", "") or "")
        dependencies = value.get("dependencies", {}) or {}
        if (
            isinstance(crate_types, list)
            and "cdylib" in crate_types
            and library_name
            and isinstance(dependencies, dict)
            and any(str(name).lower() in {"pyo3", "pyo3-ffi"} for name in dependencies)
        ):
            root = path.rsplit("/", 1)[0] if "/" in path else ""
            modules.setdefault(root, set()).add(_native_module_name(library_name))
    return modules


def _language(path: str, hint: object = None) -> str:
    if hint:
        return str(hint).lower()
    return LANGUAGE_BY_EXTENSION.get(os.path.splitext(path)[1].lower(), "text")


def _file_records(
    raw_contents: list[dict],
    selection_details: list[dict] | None,
) -> list[EvidenceFile]:
    content_by_path = {
        normalize_repo_path(item.get("path")): item
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    }
    details = {
        normalize_repo_path(item.get("path")): item
        for item in (selection_details or [])
        if normalize_repo_path(item.get("path"))
    }
    ordered_paths = list(details)
    ordered_paths.extend(path for path in content_by_path if path not in details)
    records: list[EvidenceFile] = []
    for path in ordered_paths:
        detail = details.get(path, {})
        content_item = content_by_path.get(path)
        if content_item is not None:
            read_status = "read"
        elif detail.get("was_read") is False:
            read_status = "skipped"
        else:
            read_status = "not_read"
        role = str(detail.get("detected_role") or detect_selection_role(path))
        records.append(
            EvidenceFile(
                file_id=stable_record_id("F", path=path),
                path=path,
                language=_language(path, (content_item or {}).get("language_hint")),
                detected_role=role,
                selection_reason=str(detail.get("selection_reason") or "Read evidence file."),
                selection_pass=int(detail.get("selection_pass") or 0),
                dependency_expanded=bool(detail.get("dependency_expanded")),
                source_entry_point=(
                    str(detail["source_entry_point"])
                    if detail.get("source_entry_point")
                    else None
                ),
                read_status=read_status,
                anchor_id=(str(detail["anchor_id"]) if detail.get("anchor_id") else None),
                anchor_type=(str(detail["anchor_type"]) if detail.get("anchor_type") else None),
                primary_anchor=bool(detail.get("primary_anchor")),
                anchor_score=int(detail.get("anchor_score") or 0),
                anchor_distance=(int(detail["anchor_distance"]) if detail.get("anchor_distance") is not None else None),
                anchor_source_path=(str(detail["anchor_source_path"]) if detail.get("anchor_source_path") else None),
                anchor_symbol=(str(detail["anchor_symbol"]) if detail.get("anchor_symbol") else None),
                anchor_evidence=tuple(
                    str(item) for item in detail.get("anchor_evidence", ()) if item
                ),
                runtime_id=(str(detail["runtime_id"]) if detail.get("runtime_id") else None),
                runtime_type=(str(detail["runtime_type"]) if detail.get("runtime_type") else None),
                runtime_priority=str(detail.get("runtime_priority") or "repository"),
                runtime_score=int(detail.get("runtime_score") or 0),
                read_mode=str((content_item or {}).get("read_mode") or "full"),
                source_ranges=tuple(tuple(r) for r in (content_item or {}).get("source_ranges", [])),
            )
        )
    return records


def _language_capabilities(files: list[EvidenceFile]) -> list[LanguageCapability]:
    grouped: dict[str, list[EvidenceFile]] = {}
    for file in files:
        language = file.language.lower()
        if language not in CODE_LANGUAGES:
            continue
        grouped.setdefault(language, []).append(file)
    if not grouped:
        return []
    largest = max(len(values) for values in grouped.values())
    output: list[LanguageCapability] = []
    for language, values in sorted(
        grouped.items(), key=lambda item: (-len(item[1]), item[0])
    ):
        deep_supported = language in DEEP_ARCHITECTURE_LANGUAGES
        output.append(
            LanguageCapability(
                language=language,
                primary=len(values) == largest or len(values) / largest >= 0.25,
                file_count=len(values),
                file_selection_support=True,
                symbol_extraction_support=deep_supported,
                semantic_relationship_support=deep_supported,
                professional_architecture_support=deep_supported,
                evidence_file_ids=tuple(sorted(item.file_id for item in values)),
            )
        )
    return output


def _dedupe_symbols(symbols: list[EvidenceSymbol]) -> list[EvidenceSymbol]:
    unique: dict[tuple[str, str, str, int], EvidenceSymbol] = {}
    for symbol in symbols:
        key = (symbol.file, symbol.name, symbol.kind, symbol.start_line)
        unique.setdefault(key, symbol)
    return sorted(
        unique.values(),
        key=lambda item: (item.file, item.start_line, item.end_line, item.kind, item.name),
    )[:MAX_IR_SYMBOLS]


def _dedupe_relationships(
    relationships: list[EvidenceRelationship],
) -> list[EvidenceRelationship]:
    unique = {relationship.evidence_id: relationship for relationship in relationships}
    return sorted(
        unique.values(),
        key=lambda item: (
            item.source_file,
            item.source_line,
            item.relationship_type,
            item.target_file or "",
            item.target_symbol or "",
            item.external_target or "",
        ),
    )[:MAX_IR_RELATIONSHIPS]


def _qualify_internal_call_endpoint(
    relationship: EvidenceRelationship,
    symbol_endpoints: set[tuple[str, str]],
) -> EvidenceRelationship:
    call_relationship_types = {
        "auth_usage",
        "authorization",
        "dependency_injection",
        "event_consumption",
        "invokes",
    }
    if (
        relationship.relationship_type not in call_relationship_types
        or not relationship.target_file
    ):
        return relationship
    target = (
        relationship.target_file,
        (relationship.target_symbol or "").removeprefix("export "),
    )
    source_verified = (
        relationship.source_symbol is None
        or (
            relationship.source_file,
            relationship.source_symbol.removeprefix("export "),
        )
        in symbol_endpoints
    )
    target_verified = bool(
        relationship.target_file
        and relationship.target_symbol
        and target in symbol_endpoints
    )
    if source_verified and target_verified:
        return relationship
    return replace(
        relationship,
        evidence_type="unresolved_call",
        confidence="medium",
    )


def _apply_semantic_contracts(
    relationships: list[EvidenceRelationship],
    symbols: list[EvidenceSymbol],
) -> tuple[list[EvidenceRelationship], list[dict]]:
    """Keep only contract-verified relationships and retain all other states."""
    symbol_endpoints = {
        (symbol.file, symbol.name.removeprefix("export ")) for symbol in symbols
    }
    verified: list[EvidenceRelationship] = []
    diagnostics: list[dict] = []
    for relationship in relationships:
        relationship = _qualify_internal_call_endpoint(
            relationship,
            symbol_endpoints,
        )
        validation = validate_relationship_contract(relationship)
        if validation.state == "semantically_verified":
            verified.append(
                replace(
                    relationship,
                    semantic_state="semantically_verified",
                    semantic_contract=validation.contract,
                    semantic_reason=validation.reason,
                    confidence=(
                        relationship.confidence
                        if validation.high_confidence_allowed
                        else "medium"
                    ),
                )
            )
            continue
        diagnostic_id = stable_record_id(
            "D",
            evidence_id=relationship.evidence_id,
            state=validation.state,
            contract=validation.contract,
            reason=validation.reason,
        )
        diagnostics.append(
            {
                "diagnostic_id": diagnostic_id,
                "syntax_state": "syntactically_direct",
                "semantic_state": validation.state,
                "semantic_contract": validation.contract,
                "reason": validation.reason,
                "candidate": asdict(relationship),
            }
        )
        fallback_type = None
        fallback_evidence = None
        if (
            relationship.target_file
            and relationship.target_symbol
            and relationship.relationship_type
            in {"auth_usage", "database_query", "database_read", "database_write"}
        ):
            fallback_type = "invokes"
            fallback_evidence = "resolved_call"
        elif (
            relationship.relationship_type == "auth_dependency"
            and relationship.target_file
            and relationship.target_symbol
        ):
            fallback_type = "dependency_injection"
            fallback_evidence = relationship.evidence_type
        if fallback_type and fallback_evidence:
            fallback = make_relationship(
                source_file=relationship.source_file,
                source_symbol=relationship.source_symbol,
                source_line=relationship.source_line,
                target_file=relationship.target_file,
                target_symbol=relationship.target_symbol,
                external_target=relationship.external_target,
                relationship_type=fallback_type,
                evidence_type=fallback_evidence,
                extraction_method=relationship.extraction_method,
                evidence_text=relationship.evidence_text,
                confidence="high",
                receiver_identity=relationship.receiver_identity,
                receiver_kind=relationship.receiver_kind,
                target_kind=relationship.target_kind,
            )
            fallback = _qualify_internal_call_endpoint(
                fallback,
                symbol_endpoints,
            )
            fallback_validation = validate_relationship_contract(fallback)
            if fallback_validation.state == "semantically_verified":
                verified.append(
                    replace(
                        fallback,
                        semantic_state="semantically_verified",
                        semantic_contract=fallback_validation.contract,
                        semantic_reason=fallback_validation.reason,
                    )
                )
    return verified, sorted(
        diagnostics,
        key=lambda item: (
            item["candidate"]["source_file"],
            item["candidate"]["source_line"],
            item["diagnostic_id"],
        ),
    )


def _principal_flow_readiness(
    relationships: list[EvidenceRelationship],
) -> dict[str, dict]:
    by_type: dict[str, list[EvidenceRelationship]] = {}
    for relationship in relationships:
        by_type.setdefault(relationship.relationship_type, []).append(relationship)

    routes = by_type.get("route_registration", [])
    calls = [
        item
        for kind in (
            "auth_dependency",
            "auth_usage",
            "database_read",
            "database_query",
            "database_write",
            "delegates_to_native_runtime",
            "dependency_injection",
            "external_api_call",
            "invokes",
            "loader_composition",
            "middleware_registration",
            "module_registration",
            "plugin_registration",
            "workflow_registration",
        )
        for item in by_type.get(kind, [])
    ]

    def is_cli_file(path: str) -> bool:
        parts = path.lower().split("/")
        basename = parts[-1]
        return (
            basename in {"cli.js", "cli.jsx", "cli.py", "cli.ts", "cli.tsx"}
            or "cli" in parts[:-1]
            or basename in {"__main__.py", "bin.js", "bin.ts"}
        )

    cli_calls = [
        item
        for kind in ("invokes", "delegates_to_native_runtime")
        for item in by_type.get(kind, [])
        if is_cli_file(item.source_file)
    ]
    library_calls = [
        item
        for item in by_type.get("invokes", [])
        if item.target_file and item.target_file != item.source_file
    ]

    def readiness(evidence: list[EvidenceRelationship], ready: bool) -> dict:
        return {
            "ready": ready,
            "evidence_count": len(evidence),
            "evidence_ids": [item.evidence_id for item in evidence[:12]],
        }

    auth = by_type.get("auth_dependency", []) + by_type.get("auth_usage", [])
    persistence = (
        by_type.get("database_read", [])
        + by_type.get("database_query", [])
        + by_type.get("database_write", [])
    )
    external = by_type.get("external_api_call", [])
    return {
        "request_flow": readiness(routes + calls, bool(routes and calls)),
        "cli_execution_flow": readiness(cli_calls, bool(cli_calls)),
        "library_call_flow": readiness(library_calls, bool(library_calls)),
        "authentication_flow": readiness(auth, bool(auth)),
        "persistence_flow": readiness(persistence, bool(persistence)),
        "external_service_flow": readiness(external, bool(external)),
    }


def validate_evidence_ir(
    ir: EvidenceIR,
    *,
    raw_contents: list[dict],
    known_paths: set[str],
) -> list[str]:
    """Reject relationships that cannot be tied back to a concrete source line."""
    lines_by_path = {
        normalize_repo_path(item.get("path")): str(
            item.get("content") or item.get("content_preview") or ""
        ).splitlines()
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    }
    errors: list[str] = []
    seen_ids: set[str] = set()
    for relationship in ir.relationships:
        prefix = relationship.evidence_id
        if prefix in seen_ids:
            errors.append(f"{prefix}:duplicate_id")
        seen_ids.add(prefix)
        source_lines = lines_by_path.get(relationship.source_file)
        if any(p.startswith('code_index:') for p in relationship.provenance):
            proof = ir.reconciliation.get('source_provenance', {}).get(relationship.source_file, {})
            if proof.get('sha256') != relationship.source_digest or not 1 <= relationship.source_line <= proof.get('line_count', 0):
                errors.append(f"{prefix}:invalid_index_provenance")
            # Full-source index facts can complement partial acquisition; do not
            # validate their line text against a sparse acquisition placeholder.
            source_lines = None
            if relationship.target_file and relationship.target_file not in known_paths:
                errors.append(f"{prefix}:invalid_target_path")
            continue
        if source_lines is None:
            errors.append(f"{prefix}:unread_source")
            continue
        if not 1 <= relationship.source_line <= max(1, len(source_lines)):
            errors.append(f"{prefix}:invalid_source_line")
        if relationship.target_file and relationship.target_file not in known_paths:
            errors.append(f"{prefix}:invalid_target_path")
        if relationship.relationship_type not in SUPPORTED_RELATIONSHIP_TYPES:
            errors.append(f"{prefix}:unsupported_relationship_type")
        if relationship.semantic_state != "semantically_verified":
            errors.append(f"{prefix}:unverified_semantic_state")
        if not relationship.semantic_contract or not relationship.semantic_reason:
            errors.append(f"{prefix}:missing_semantic_contract")
        if not relationship.direct:
            errors.append(f"{prefix}:inferred_relationship")
        if not relationship.evidence_type or not relationship.extraction_method:
            errors.append(f"{prefix}:missing_extraction_evidence")
        if not (
            relationship.target_file
            or relationship.target_symbol
            or relationship.external_target
        ):
            errors.append(f"{prefix}:missing_target")
        if relationship.source_line <= len(source_lines):
            actual = source_lines[relationship.source_line - 1].strip()
            if relationship.evidence_text and relationship.evidence_text != actual[:240]:
                errors.append(f"{prefix}:source_text_mismatch")
    return sorted(set(errors))


def build_evidence_ir(
    raw_contents: list[dict],
    *,
    selection_details: list[dict] | None = None,
    known_paths: set[str] | None = None,
    code_index: dict | None = None,
    repository_map: dict | None = None,
) -> EvidenceIR:
    """Build a unified internal IR without LLM calls or architecture inference."""
    normalized_known = {
        normalize_repo_path(path)
        for path in (known_paths or set())
        if normalize_repo_path(path)
    }
    normalized_known.update(
        normalize_repo_path(item.get("path"))
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    )
    package_model = build_python_package_model(normalized_known, raw_contents)
    external_modules = _declared_external_modules(raw_contents)
    native_python_runtime_modules = _native_python_runtime_modules(raw_contents)
    files = _file_records(raw_contents, selection_details)
    symbols: list[EvidenceSymbol] = []
    relationships: list[EvidenceRelationship] = []
    for item in raw_contents:
        path = normalize_repo_path(item.get("path"))
        content = str(item.get("content") or item.get("content_preview") or "")
        if path and item.get("structural_only"):
            symbols.extend(EvidenceSymbol(**s) for s in item.get("structural_symbols", []))
        if not path or not content:
            continue
        extension = os.path.splitext(path)[1].lower()
        if extension == ".py":
            extraction = extract_python_evidence(
                path=path,
                content=content,
                known_paths=normalized_known,
                external_modules=external_modules,
                native_runtime_modules=native_python_runtime_modules,
                package_model=package_model,
            )
        elif extension in JS_EXTENSIONS:
            extraction = extract_javascript_evidence(
                path=path,
                content=content,
                known_paths=normalized_known,
                external_modules=external_modules,
            )
        else:
            continue
        symbols.extend(extraction.symbols)
        relationships.extend(extraction.relationships)

    index_symbols, typed_relationships, reconciliation = reconcile_python_index(raw_contents, normalized_known, code_index) if code_index is not None else ([], [], {})
    symbols.extend(index_symbols)
    relationships.extend(typed_relationships)
    if code_index is not None:
        # Keep the existing caps, but admit typed implementation facts before
        # imports and repeated unresolved/output observations. Alphabetic path
        # order must not exhaust the IR before its public executable is reached.
        priorities = {'re_exports':0,'exports':0,'inherits':0,'inheritance_boundary':0,'returns':0,'configures':0,'dispatches':1,
                      'constructs':1,'context_enters':1,'calls':2,'writes_state':3,'output':4,'callback_boundary':6}
        unique = {r.evidence_id:r for r in relationships}
        relationships = sorted(unique.values(),key=lambda r:(priorities.get(r.relationship_type,5),r.source_file,r.source_line,r.evidence_id))[:MAX_IR_RELATIONSHIPS]
    deduped_relationships = _dedupe_relationships(relationships)
    deduped_symbols = _dedupe_symbols(symbols)
    verified_relationships, relationship_diagnostics = _apply_semantic_contracts(
        deduped_relationships,
        deduped_symbols,
    )
    verified_relationships = annotate_relationship_control_flow(
        verified_relationships, raw_contents
    )
    ir = EvidenceIR(
        files=files,
        symbols=deduped_symbols,
        relationships=_dedupe_relationships(verified_relationships),
        language_capabilities=_language_capabilities(files),
        relationship_diagnostics=relationship_diagnostics,
        reconciliation=reconciliation,
    )
    if repository_map is None:
        from app.analyzers.repository_map import build_repository_map
        repository_map = build_repository_map('', normalized_known, orientation_items=raw_contents).to_dict()
    ir.package_units = list(repository_map.get('packages', []))
    ir.evidence_registry = {
        item.file_id: {"record_type": "file", **asdict(item)} for item in ir.files
    }
    ir.evidence_registry.update(
        {
            item.symbol_id: {"record_type": "symbol", **asdict(item)}
            for item in ir.symbols
        }
    )
    ir.evidence_registry.update(
        {
            item["diagnostic_id"]: {
                "record_type": "relationship_diagnostic",
                **item,
            }
            for item in ir.relationship_diagnostics
        }
    )
    ir.evidence_registry.update(
        {
            item.evidence_id: {"record_type": "relationship", **asdict(item)}
            for item in ir.relationships
        }
    )
    ir.principal_flow_readiness = _principal_flow_readiness(ir.relationships)
    ir.validation_errors = validate_evidence_ir(
        ir,
        raw_contents=raw_contents,
        known_paths=normalized_known,
    )
    return ir


def evidence_ir_summary(ir: EvidenceIR) -> dict:
    relationship_counts = Counter(
        relationship.relationship_type for relationship in ir.relationships
    )
    grounded = sum(
        bool(item.source_symbol and item.source_line) for item in ir.relationships
    )
    return {
        "file_count": len(ir.files),
        "read_file_count": sum(item.read_status == "read" for item in ir.files),
        "symbol_count": len(ir.symbols),
        "relationship_count": len(ir.relationships),
        "relationship_counts": dict(sorted(relationship_counts.items())),
        "language_capabilities": [
            asdict(item) for item in ir.language_capabilities
        ],
        "source_symbol_and_line_rate": (
            grounded / len(ir.relationships) if ir.relationships else 1.0
        ),
        "unsupported_relationship_count": len(ir.validation_errors),
        "relationship_diagnostic_count": len(ir.relationship_diagnostics),
        "relationship_diagnostic_states": dict(
            sorted(
                Counter(
                    item["semantic_state"]
                    for item in ir.relationship_diagnostics
                ).items()
            )
        ),
        "principal_flow_readiness": ir.principal_flow_readiness,
        "control_flow_contexts": control_flow_context_summary(ir.relationships),
    }
