"""Build every professional analysis section from one verified semantic model.

This Phase 5 builder does not parse source code, infer architecture, or call an
LLM.  It consumes the Phase 2 Evidence IR and the Phase 3/4 models only.  Public
response helpers at the bottom are lossy compatibility projections; the richer
internal model remains the source of truth for the concise public projection.
"""

from __future__ import annotations

from collections import defaultdict
import html
from pathlib import PurePosixPath
import re
from typing import Iterable

from app.analyzers.architecture_coverage import (
    SURFACE_LABELS,
    build_repository_architecture_coverage,
)
from app.analyzers.architecture_coverage_models import (
    RepositoryArchitectureCoverage,
)
from app.analyzers.evidence_architecture_graph_models import (
    EvidenceArchitectureGraph,
)
from app.analyzers.evidence_ir_models import EvidenceIR, stable_record_id
from app.analyzers.repository_anchors import RepositoryAnchorModel
from app.analyzers.semantic_architecture_models import (
    CrossCuttingConcern,
    PrincipalFlow,
    SemanticArchitecture,
    SemanticComponent,
    VerifiedInterface,
)
from app.analyzers.unified_analysis_models import (
    ProfessionalArchitectureSummary,
    ProfessionalCapability,
    ProfessionalConcern,
    ProfessionalImportantFile,
    ProfessionalLimitation,
    ProfessionalProjectBrief,
    ProfessionalQuestion,
    ProfessionalReadingStep,
    ProfessionalTechnology,
    SectionConfidence,
    UnifiedProfessionalAnalysis,
)


MAX_CAPABILITIES = 6
MAX_IMPORTANT_FILES = 10
MAX_START_HERE = 8
MAX_TECHNOLOGIES = 12
MAX_QUESTIONS = 4

_IDENTITY_VERBS = (
    " allows ",
    " enables ",
    " is ",
    " provides ",
    " reinventing ",
    " reinvents ",
)
_IDENTITY_NOUNS = (
    "alternative",
    "building blocks",
    "client",
    "commerce",
    "framework",
    "library",
    "platform",
    "proxy",
    "service",
    "survey",
    "ticket",
    "tool",
)
_README_NOISE = (
    "badge",
    "build status",
    "codecov",
    "contributing",
    "documentation",
    "github stars",
    "install",
    "license",
    "project status",
    "release cycle",
    "website",
)
_LOW_VALUE_IMPORTANT_PARTS = {
    "__fixtures__",
    "__snapshots__",
    "__tests__",
    "docs",
    "documentation",
    "examples",
    "playwright",
    "fixtures",
    "generated",
    "release",
    "releases",
    "storybook",
    "test",
    "tests",
    "testing",
    "tools",
}

_COMPONENT_PRIORITY = {
    "route_controller": 100,
    "service_domain": 95,
    "runtime_subsystem": 92,
    "plugin_system": 92,
    "authentication": 90,
    "data_access": 90,
    "models_schema": 82,
    "external_integration": 88,
    "configuration": 75,
    "ui_page": 65,
}
_ORIENTATION_NAMES = {
    "readme",
    "readme.md",
    "readme.rst",
    "readme.txt",
    "package.json",
    "pyproject.toml",
    "go.mod",
    "cargo.toml",
}
_CONFIG_ROLES = {
    "manifest",
    "workspace",
    "configuration",
    "framework_configuration",
    "runtime_configuration",
    "workspace_definition",
    "configuration_environment",
}
_GENERIC_EXTERNAL_TARGETS = {
    "assert",
    "asyncio",
    "collections",
    "contextlib",
    "dataclasses",
    "datetime",
    "functools",
    "hashlib",
    "inspect",
    "json",
    "logging",
    "os",
    "pathlib",
    "re",
    "sys",
    "time",
    "typing",
}


def _dedupe(values: Iterable[str | None], *, limit: int | None = None) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if not value or value in result:
            continue
        result.append(value)
        if limit is not None and len(result) >= limit:
            break
    return tuple(result)


def _joined(values: Iterable[str], *, maximum: int = 4) -> str:
    items = list(_dedupe(values, limit=maximum))
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return f"{', '.join(items[:-1])}, and {items[-1]}"


def _human(value: str) -> str:
    return " ".join(value.replace("_", " ").replace("/", " ").split())


def _readme_candidates(content: str) -> list[str]:
    text = re.sub(r"```.*?```", " ", content, flags=re.DOTALL)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r"<img\b[^>]*>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "\n", text)
    text = re.sub(r"!\[[^]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", text)
    text = html.unescape(text)
    candidates: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if not paragraph:
            return
        value = " ".join(paragraph)
        value = re.sub(r"\s+", " ", value).strip(" -*_#>|`")
        value = value.replace("**", "").replace("`", "")
        paragraph.clear()
        words = value.split()
        if 4 <= len(words) <= 80:
            candidates.append(value)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if (
            not line
            or line.startswith((".. ", ":target:", "|"))
            or re.fullmatch(r"[-=]{3,}", line)
        ):
            flush()
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        if line.startswith(("- ", "* ")):
            flush()
            continue
        paragraph.append(line)
    flush()
    return candidates


def _readme_description(repository: str, content: str) -> str:
    leaf = repository.split("/")[-1].replace("-", " ").lower()
    leaf_tokens = [item for item in leaf.split() if len(item) > 2]
    ranked: list[tuple[int, int, str]] = []
    for index, candidate in enumerate(_readme_candidates(content[:20_000])):
        lowered = f" {candidate.lower()} "
        score = 0
        score += 45 if any(value in lowered for value in _IDENTITY_VERBS) else 0
        score += 35 if any(value in lowered for value in _IDENTITY_NOUNS) else 0
        score += 20 if leaf and leaf in lowered else 0
        score += 15 if any(token in lowered for token in leaf_tokens) else 0
        score += 12 if any(value in lowered for value in ("open source", "python", "rust", "go ")) else 0
        score += max(0, 30 - (index * 4))
        score -= 35 if any(value in lowered for value in _README_NOISE) else 0
        score -= 100 if any(value in lowered for value in ("[!warning]", " branch ", " is in beta")) else 0
        score -= 55 if (
            candidate.lower().startswith(
                ("enterprise edition", "the enterprise edition", "the fastest way to get started")
            )
            or "api reference" in lowered
            or "developer interface" in lowered
        ) else 0
        score -= 80 if any(
            value in lowered
            for value in ("commercial support", "contact us", "github repository")
        ) else 0
        score -= 40 if "stable and ready" in lowered else 0
        score -= min(25, index // 3)
        ranked.append((score, -index, candidate))
    if not ranked:
        return ""
    best = max(ranked)
    return best[2].rstrip(".") + "." if best[0] >= 20 else ""


def _repository_orientation(
    repository: str,
    ir: EvidenceIR,
    read_files_content: list[dict] | None,
) -> dict:
    content_by_path = {
        str(item.get("path") or ""): str(item.get("content") or "")
        for item in (read_files_content or [])
        if item.get("path")
    }
    readable = [item for item in ir.files if item.read_status == "read"]
    readmes = sorted(
        (
            item for item in readable
            if PurePosixPath(item.path).name.lower().startswith("readme")
        ),
        key=lambda item: (item.path.count("/"), item.path.lower()),
    )
    readme = readmes[0] if readmes else None
    description = (
        _readme_description(repository, content_by_path.get(readme.path, ""))
        if readme else ""
    )
    manifests = [
        item for item in readable
        if item.detected_role in {"manifest", "workspace"}
        or PurePosixPath(item.path).name.lower() in _ORIENTATION_NAMES
    ]
    entries = [item for item in readable if item.detected_role == "entry_point"]
    primary_capabilities = [item for item in ir.language_capabilities if item.primary]
    unsupported = [
        item.language for item in primary_capabilities
        if not item.professional_architecture_support
    ]
    supported = [
        item.language for item in primary_capabilities
        if item.professional_architecture_support
    ]
    return {
        "readme": readme,
        "description": description,
        "manifests": manifests,
        "entries": entries,
        "supported_languages": supported,
        "unsupported_languages": unsupported,
        "content_by_path": content_by_path,
    }


def _step_label(step) -> str:
    if step.external:
        return step.label
    basename = PurePosixPath(step.file).name if step.file else step.label
    return f"{basename}:{step.symbol}" if step.symbol else basename


def _is_low_value_important_path(path: str) -> bool:
    lowered = path.lower()
    parts = {part.lower() for part in PurePosixPath(path).parts}
    basename = PurePosixPath(path).name.lower()
    tokens = set(re.findall(r"[a-z0-9]+", lowered))
    return (
        bool(parts.intersection(_LOW_VALUE_IMPORTANT_PARTS))
        or bool(tokens.intersection({"help", "patch", "patches", "upstream"}))
        or "/commands/db/migrate" in f"/{lowered}"
        or "/commands/db/generate" in f"/{lowered}"
        or "/commands/db/create" in f"/{lowered}"
        or "/artifacts/schemas/" in f"/{lowered}/"
        or ".test." in basename
        or ".spec." in basename
        or ".e2e." in basename
        or basename.startswith("test_")
        or basename == "security.md"
        or basename.startswith(("vitest.config.", "jest.config.", "playwright.config."))
        or basename in {"turbo.json", "lerna.json", "pnpm-workspace.yaml", "nx.json"}
    )


def _is_optional_entry(path: str) -> bool:
    basename = PurePosixPath(path).name.lower()
    lowered = f"/{path.lower()}/"
    return (
        basename in {"asgi.py", "wsgi.py"}
        and any(value in lowered for value in ("/transports/", "/_transports/"))
    )


def _is_ancillary_onboarding_file(
    path: str,
    *,
    project_kind: str,
    has_flow: bool,
    has_interface: bool,
    primary_anchor: bool,
) -> bool:
    """Reject generic ancillary files unless primary evidence makes them central."""
    lowered = f"/{path.lower().strip('/')}/"
    basename = PurePosixPath(path).name.lower()
    parts = [item.lower() for item in PurePosixPath(path).parts]
    library_kind = any(value in project_kind.lower() for value in ("library", "framework", "package"))
    declared_tool_product = any(
        value in project_kind.lower() for value in ("cli", "tool")
    )
    if any(
        item in {"testing", "tests", "test", "tools", "tooling", "scripts"}
        for item in parts[:-1]
    ) and not (declared_tool_product and primary_anchor):
        return True
    if has_flow or has_interface:
        return False
    if (
        basename in {"route.py", "route.ts", "route.tsx", "views.py"}
        and any(item in {"health", "status", "version", "versions"} for item in parts[:-1])
    ):
        return True
    if basename in {"version.py", "version.ts", "version.js", "health.py", "health.ts"}:
        return True
    if basename in {"utils.py", "utils.ts", "utils.js", "_utils.py", "helpers.py", "helpers.ts"}:
        return True
    if basename == "__init__.py" and not library_kind:
        return True
    if any(
        value in lowered
        for value in (
            "/commands/self/", "/commands/release/", "/maintenance/",
            "/internal/tools/", "/scripts/release/",
        )
    ):
        return True
    return False


def _is_result_anchor_candidate(path: str, *, project_kind: str) -> bool:
    return not _is_low_value_important_path(path) and not _is_ancillary_onboarding_file(
        path,
        project_kind=project_kind,
        has_flow=False,
        has_interface=False,
        primary_anchor=True,
    )


def _primary_manifest_paths(orientation: dict) -> list[str]:
    manifests = list(orientation.get("manifests", []))
    unsupported = set(orientation.get("unsupported_languages", []))
    if unsupported == {"go"}:
        preferred = [item.path for item in manifests if PurePosixPath(item.path).name == "go.mod"]
    elif unsupported == {"rust"}:
        preferred = [item.path for item in manifests if PurePosixPath(item.path).name == "Cargo.toml"]
    else:
        preferred = [item.path for item in manifests]
    return preferred or [item.path for item in manifests]


def _preferred_orientation_entries(orientation: dict) -> list[str]:
    entries = [item.path for item in orientation.get("entries", [])]
    return sorted(
        entries,
        key=lambda path: (
            PurePosixPath(path).name.lower()
            not in {"main.go", "main.rs", "__main__.py", "main.py", "main.ts", "main.js"},
            path.count("/"),
            _is_low_value_important_path(path),
            path.lower(),
        ),
    )


def _runtime_value(runtime: object, key: str, default: object = None) -> object:
    if isinstance(runtime, dict):
        return runtime.get(key, default)
    return getattr(runtime, key, default)


def _primary_surface_records(runtime_candidates: Iterable[object]) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for runtime in runtime_candidates:
        if not bool(_runtime_value(runtime, "primary", False)):
            continue
        runtime_id = str(_runtime_value(runtime, "runtime_id", "") or "")
        if not runtime_id:
            continue
        records.append(
            {
                "runtime_id": runtime_id,
                "root": str(_runtime_value(runtime, "root", ".") or "."),
                "runtime_type": str(
                    _runtime_value(
                        runtime,
                        "type",
                        _runtime_value(runtime, "runtime_type", "runtime"),
                    )
                    or "runtime"
                ),
                "score": int(_runtime_value(runtime, "score", 0) or 0),
            }
        )
    return sorted(records, key=lambda item: (-int(item["score"]), str(item["root"])))


def _flow_runtime_id(flow: PrincipalFlow, files_by_path: dict[str, object]) -> str | None:
    if not flow.steps or not flow.steps[0].file:
        return None
    record = files_by_path.get(flow.steps[0].file)
    return str(getattr(record, "runtime_id", "") or "") or None


def _component_maps(
    architecture: SemanticArchitecture,
) -> tuple[dict[str, SemanticComponent], dict[str, list[SemanticComponent]]]:
    by_id = {item.component_id: item for item in architecture.components}
    by_file: dict[str, list[SemanticComponent]] = defaultdict(list)
    for component in architecture.components:
        for path in component.files:
            by_file[path].append(component)
    return by_id, by_file


def _relationship_maps(ir: EvidenceIR) -> tuple[dict[str, object], dict[str, list[object]]]:
    by_id = {item.evidence_id: item for item in ir.relationships}
    by_file: dict[str, list[object]] = defaultdict(list)
    for relationship in ir.relationships:
        by_file[relationship.source_file].append(relationship)
        if relationship.target_file:
            by_file[relationship.target_file].append(relationship)
    return by_id, by_file


def _evidence_for_file(
    path: str,
    file_ids: dict[str, str],
    relationships_by_file: dict[str, list[object]],
    symbol_ids_by_file: dict[str, list[str]],
    *,
    preferred: Iterable[str] = (),
    limit: int = 24,
) -> tuple[str, ...]:
    preferred_set = set(preferred)
    relationship_ids = [
        item.evidence_id
        for item in relationships_by_file.get(path, [])
        if not preferred_set or item.evidence_id in preferred_set
    ]
    if preferred_set and not relationship_ids:
        relationship_ids = [
            item.evidence_id for item in relationships_by_file.get(path, [])
        ]
    return _dedupe(
        [file_ids.get(path), *symbol_ids_by_file.get(path, []), *relationship_ids],
        limit=limit,
    )


def _interfaces_for_flow(
    flow: PrincipalFlow,
    interfaces: list[VerifiedInterface],
) -> tuple[str, ...]:
    flow_files = {step.file for step in flow.steps if step.file}
    evidence = set(flow.evidence_ids)
    return _dedupe(
        interface.interface_id
        for interface in interfaces
        if interface.handler_file in flow_files
        or bool(evidence.intersection(interface.evidence_ids))
    )


def _ranked_flows(
    architecture: SemanticArchitecture,
) -> list[PrincipalFlow]:
    # Phase 7C has already applied repository-principal ranking.  Output
    # synthesis must preserve that order instead of independently promoting a
    # shorter auxiliary chain.
    return list(architecture.principal_flows)


def _build_capabilities(
    architecture: SemanticArchitecture,
    ir: EvidenceIR,
) -> list[ProfessionalCapability]:
    capabilities: list[ProfessionalCapability] = []
    covered_components: set[str] = set()
    verified_relationship_ids = {
        item.evidence_id
        for item in ir.relationships
        if item.semantic_state == "semantically_verified"
    }

    for flow in _ranked_flows(architecture):
        component_ids = _dedupe(
            step.component_id for step in flow.steps if step.component_id
        )
        covered_components.update(component_ids)
        interface_ids = _interfaces_for_flow(flow, architecture.interfaces)
        step_labels = _dedupe((step.label for step in flow.steps), limit=5)
        capabilities.append(
            ProfessionalCapability(
                capability_id=stable_record_id(
                    "CA", profile=architecture.profile, flow=flow.flow_id
                ),
                name=flow.name,
                description=(
                    f"Verified {_human(flow.type)} path: "
                    f"{' → '.join(step_labels)}."
                ),
                owning_component_ids=component_ids,
                entry_paths=_dedupe(
                    (step.file for step in flow.steps if step.file), limit=1
                ),
                interface_ids=interface_ids,
                principal_flow_id=flow.flow_id,
                evidence_ids=_dedupe(flow.evidence_ids, limit=30),
                confidence=flow.confidence,
            )
        )

    interface_component_ids = {item.component_id for item in architecture.interfaces}
    standalone = sorted(
        (
            component
            for component in architecture.components
            if component.component_id not in covered_components
            and (
                component.component_id in interface_component_ids
                or component.type
                in {
                    "service_domain",
                    "plugin_system",
                    "external_integration",
                    "ui_page",
                }
            )
        ),
        key=lambda item: (-_COMPONENT_PRIORITY.get(item.type, 0), item.name.lower()),
    )
    runtime_entry_points = {
        path for unit in architecture.runtime_units for path in unit.entry_points
    }
    for component in standalone:
        if len(capabilities) >= MAX_CAPABILITIES:
            break
        interfaces = [
            item
            for item in architecture.interfaces
            if item.component_id == component.component_id
        ]
        entry_paths = _dedupe(
            path for path in component.files if path in runtime_entry_points
        )
        if not interfaces and not entry_paths:
            continue
        interface_names = _joined((item.name for item in interfaces), maximum=3)
        if interface_names:
            description = (
                f"{component.responsibility} Verified interfaces: {interface_names}."
            )
        else:
            description = component.responsibility
        capabilities.append(
            ProfessionalCapability(
                capability_id=stable_record_id(
                    "CA", profile=architecture.profile, component=component.component_id
                ),
                name=component.name,
                description=description,
                owning_component_ids=(component.component_id,),
                entry_paths=entry_paths,
                interface_ids=tuple(item.interface_id for item in interfaces),
                principal_flow_id=None,
                evidence_ids=_dedupe(
                    [
                        *component.evidence_ids,
                        *(evidence for item in interfaces for evidence in item.evidence_ids),
                    ],
                    limit=30,
                ),
                confidence=(
                    component.confidence
                    if verified_relationship_ids.intersection(
                        {
                            *component.evidence_ids,
                            *(
                                evidence
                                for item in interfaces
                                for evidence in item.evidence_ids
                            ),
                        }
                    )
                    else "medium"
                ),
            )
        )
    return capabilities[:MAX_CAPABILITIES]


def _build_project_brief(
    repository: str,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    capabilities: list[ProfessionalCapability],
    orientation: dict,
    coverage: RepositoryArchitectureCoverage,
) -> ProfessionalProjectBrief:
    runtime_names = [item.name for item in architecture.runtime_units]
    description = str(orientation.get("description") or "").strip()
    readme = orientation.get("readme")
    unsupported = list(orientation.get("unsupported_languages") or [])
    supported = list(orientation.get("supported_languages") or [])
    if description:
        project_identity = description
    elif runtime_names:
        project_identity = (
            f"{repository} contains the verified {_joined(runtime_names)} runtime units."
        )
    else:
        project_identity = (
            f"{repository} has readable orientation evidence, but its product purpose "
            "could not be stated confidently from the selected README."
        )
    capability_names = [item.name for item in capabilities[:4]]
    ranked_flows = _ranked_flows(architecture)
    if capability_names:
        actual_behavior = f"Verified code behavior covers {_joined(capability_names)}."
    elif unsupported:
        actual_behavior = (
            f"README and manifest evidence establish basic orientation, but deep "
            f"{_joined(unsupported)} behavior is not statically analyzed."
        )
    else:
        actual_behavior = "The selected evidence does not establish a complete runtime capability."

    interface_types = {item.type for item in architecture.interfaces}
    consumers: list[str] = []
    if "http_route" in interface_types:
        consumers.append("HTTP clients")
    if any(item.type in {"cli_command", "command"} for item in architecture.interfaces):
        consumers.append("command-line callers")
    if any("library" in item.type or "public" in item.type for item in architecture.interfaces):
        consumers.append("library callers")
    if any(item.type == "ui_page" for item in architecture.components):
        consumers.append("browser users")
    users_and_triggers = (
        f"The verified interfaces are used by {_joined(consumers)}."
        if consumers
        else "The evidence identifies internal execution units but no verified external user interface."
    )
    runtime_model = "; ".join(
        f"{item.name}: {item.responsibility}" for item in architecture.runtime_units
    )
    if runtime_names == ["Repository runtime"]:
        primary_languages = _joined(
            (item.title() for item in [*supported, *unsupported]), maximum=2
        ) or "Repository"
        flow_types = {item.type for item in ranked_flows}
        interface_types = {item.type for item in architecture.interfaces}
        native_boundary = any(
            item.relationship_type == "delegates_to_native_runtime"
            for item in ir.relationships
        )
        if native_boundary:
            runtime_model = (
                f"{primary_languages} CLI facade with a directly evidenced compiled/native "
                "runtime boundary; internals beyond that boundary are not analyzed."
            )
        elif any("job" in value or "event" in value for value in flow_types):
            runtime_model = f"{primary_languages} application and background-job runtime."
        elif interface_types.intersection({"public_library_api", "public_api"}) or any(
            "public api" in flow.name.lower() for flow in ranked_flows
        ):
            runtime_model = f"{primary_languages} public library runtime."
        elif any("runtime" in value or "startup" in value for value in flow_types):
            runtime_model = f"{primary_languages} application/API startup runtime."
        elif interface_types.intersection({"cli_command", "command"}):
            runtime_model = f"{primary_languages} command-line runtime."
    if not runtime_model:
        entry_paths = [item.path for item in orientation.get("entries", [])]
        language_summary = _joined(
            (item.title() for item in [*supported, *unsupported])
        ) or "repository"
        runtime_model = (
            f"Limited {language_summary} orientation; verified entry files: "
            f"{_joined(entry_paths, maximum=3) or 'none in the selected evidence'}."
        )
    flow_descriptions = [
        f"{flow.name} follows {' → '.join(step.label for step in flow.steps[:5])}"
        for flow in ranked_flows[:2]
    ]
    execution_model = (
        "; ".join(flow_descriptions) + "."
        if flow_descriptions
        else "No complete principal execution flow is proven by the selected evidence."
    )
    if not flow_descriptions and unsupported and orientation.get("entries"):
        execution_model = (
            f"Execution entry is visible at {orientation['entries'][0].path}; downstream "
            f"{_joined(unsupported)} execution cannot be verified with current language support."
        )
    evidence_ids = _dedupe(
        [
            *(evidence for unit in architecture.runtime_units for evidence in unit.evidence_ids),
            *(evidence for item in capabilities for evidence in item.evidence_ids),
            *(
                item.file_id
                for item in ir.files
                if item.read_status == "read"
            ),
        ],
        limit=40,
    )
    entities = _dedupe(
        [
            *(item.unit_id for item in architecture.runtime_units),
            *(item.capability_id for item in capabilities),
        ]
    )
    constrained_flow = any(
        flow.steps
        and (
            flow.steps[-1].external
            or any(
                value in (flow.steps[-1].symbol or flow.steps[-1].label).lower()
                for value in ("transport", "adapter", "dispatch")
            )
        )
        for flow in ranked_flows
    )
    primary_anchor_paths = {item.path for item in ir.files if item.primary_anchor}
    anchor_reachable_paths = {
        item.path for item in ir.files if item.anchor_distance == 1
    }
    anchor_flow_covered = any(
        flow.steps
        and flow.steps[0].file in primary_anchor_paths.union(anchor_reachable_paths)
        for flow in ranked_flows
    )
    confidence = (
        "high"
        if (
            ranked_flows
            and primary_anchor_paths
            and anchor_flow_covered
            and evidence_ids
            and not unsupported
            and not constrained_flow
            and not architecture.missing_architecture_evidence
            and all(item.completeness >= 0.85 for item in ranked_flows)
            and coverage.architecture_confidence == "high"
        )
        else "medium"
        if architecture.runtime_units or architecture.components or (readme and unsupported)
        else "low"
    )
    return ProfessionalProjectBrief(
        project_identity=project_identity.strip(),
        actual_behavior=actual_behavior,
        users_and_triggers=users_and_triggers,
        runtime_model=runtime_model,
        execution_model=execution_model,
        semantic_entity_ids=entities,
        evidence_ids=evidence_ids,
        confidence=confidence,
    )


def _build_important_files(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
    orientation: dict,
    coverage: RepositoryArchitectureCoverage,
    anchor_model: RepositoryAnchorModel | None = None,
    runtime_candidates: Iterable[object] = (),
) -> list[ProfessionalImportantFile]:
    components_by_id, components_by_file = _component_maps(architecture)
    _relationships_by_id, relationships_by_file = _relationship_maps(ir)
    file_ids = {item.path: item.file_id for item in ir.files}
    files = {item.path: item for item in ir.files if item.read_status == "read"}
    symbol_ids_by_file: dict[str, list[str]] = defaultdict(list)
    symbols_by_file: dict[str, list[object]] = defaultdict(list)
    for symbol in ir.symbols:
        symbol_ids_by_file[symbol.file].append(symbol.symbol_id)
        symbols_by_file[symbol.file].append(symbol)

    flow_ids_by_file: dict[str, set[str]] = defaultdict(set)
    flow_evidence_by_file: dict[str, set[str]] = defaultdict(set)
    important_symbol_names: dict[str, list[str]] = defaultdict(list)
    for flow in architecture.principal_flows:
        for step in flow.steps:
            if step.file:
                flow_ids_by_file[step.file].add(flow.flow_id)
                if step.symbol:
                    important_symbol_names[step.file].append(step.symbol)
        for evidence_id in flow.evidence_ids:
            relationship = next(
                (item for item in ir.relationships if item.evidence_id == evidence_id),
                None,
            )
            if relationship:
                flow_evidence_by_file[relationship.source_file].add(evidence_id)
                if relationship.target_file:
                    flow_evidence_by_file[relationship.target_file].add(evidence_id)

    interface_ids_by_file: dict[str, set[str]] = defaultdict(set)
    interface_evidence_by_file: dict[str, set[str]] = defaultdict(set)
    interface_names_by_file: dict[str, list[str]] = defaultdict(list)
    for interface in architecture.interfaces:
        interface_ids_by_file[interface.handler_file].add(interface.interface_id)
        interface_evidence_by_file[interface.handler_file].update(interface.evidence_ids)
        interface_names_by_file[interface.handler_file].append(interface.name)
        if interface.handler_symbol:
            important_symbol_names[interface.handler_file].append(
                interface.handler_symbol
            )

    entry_points = {
        path for unit in architecture.runtime_units for path in unit.entry_points
    }
    concern_evidence = {
        evidence
        for concern in architecture.cross_cutting_concerns
        for evidence in concern.evidence_ids
    }
    graph_flow_files: set[str] = set()
    for node in graph.nodes:
        if node.principal_flow_ids:
            graph_flow_files.update(node.owned_files)

    readme_path = (
        orientation["readme"].path if orientation.get("readme") else None
    )
    manifest_paths = {item.path for item in orientation.get("manifests", [])}
    unsupported_languages = set(orientation.get("unsupported_languages", []))
    has_verified_flows = bool(architecture.principal_flows)
    primary_surfaces = _primary_surface_records(runtime_candidates)
    primary_runtime_ids = {
        str(item["runtime_id"]) for item in primary_surfaces
    }
    anchored_primary_runtime_ids = {
        str(item.runtime_id)
        for item in (anchor_model.anchors if anchor_model else ())
        if item.primary and item.runtime_id in primary_runtime_ids
    }

    ranked: list[tuple[int, str]] = []
    for path, evidence_file in files.items():
        components = components_by_file.get(path, [])
        score = 0
        if evidence_file.primary_anchor:
            score += 220
        elif evidence_file.anchor_distance == 1:
            score += 115
        score += min(45, max(0, evidence_file.anchor_score // 8))
        if evidence_file.runtime_id in primary_runtime_ids:
            score += 55
        score += 130 * len(flow_ids_by_file[path])
        score += 110 if path in entry_points else 0
        score += 95 if interface_ids_by_file[path] else 0
        score += 55 if path in graph_flow_files else 0
        if components:
            score += 45
            score += max(_COMPONENT_PRIORITY.get(item.type, 20) for item in components)
        relation_ids = {
            item.evidence_id for item in relationships_by_file.get(path, [])
        }
        if (
            anchor_model
            and evidence_file.runtime_id in primary_runtime_ids
            and evidence_file.runtime_id not in anchored_primary_runtime_ids
            and path != readme_path
            and path not in manifest_paths
        ):
            # An unanchored primary surface is a limitation, not permission to
            # promote a locally valid helper into repository onboarding.
            continue
        if relation_ids.intersection(concern_evidence):
            score += 55
        if evidence_file.dependency_expanded:
            score += 25
        basename = PurePosixPath(path).name.lower()
        if path == readme_path:
            score += 160
        elif path in manifest_paths:
            basename = PurePosixPath(path).name.lower()
            score += (
                130
                if path.count("/") == 0 and basename in _ORIENTATION_NAMES
                else 60
            )
        if evidence_file.selection_pass == 3:
            score += 60
        if "primary runtime" in evidence_file.selection_reason.lower():
            score += 50
        score += {
            "routes_controllers_handlers": 70,
            "services_business_logic": 70,
            "authentication": 70,
            "models_schemas_data_database": 70,
            "external_service_client_integrations": 70,
            "core_runtime_package_internals": 45,
            "configuration_environment": 35,
        }.get(evidence_file.detected_role, 0)
        if _is_low_value_important_path(path):
            score -= 250
        if _is_optional_entry(path) and not flow_ids_by_file[path]:
            score -= 180
        if PurePosixPath(path).name.lower() == "mock.py" and "transports" in path.lower():
            score -= 220
        if (
            has_verified_flows
            and evidence_file.language in unsupported_languages
            and not flow_ids_by_file[path]
        ):
            score -= 180
        if (
            any(part in {"admin", "storybook"} for part in PurePosixPath(path).parts)
            and not flow_ids_by_file[path]
        ):
            score -= 140
        if (
            any(item.primary_anchor for item in files.values())
            and not evidence_file.primary_anchor
            and evidence_file.anchor_distance != 1
            and path != readme_path
            and path not in manifest_paths
            and not relation_ids.intersection(concern_evidence)
        ):
            score -= 120
        if (
            any(item.primary_anchor for item in files.values())
            and evidence_file.detected_role == "entry_point"
            and not evidence_file.primary_anchor
            and evidence_file.anchor_distance != 1
        ):
            score -= 170
        has_semantic_ownership = bool(
            evidence_file.primary_anchor
            or components
            or flow_ids_by_file[path]
            or interface_ids_by_file[path]
            or path in entry_points
            or path == readme_path
            or path in manifest_paths
            or evidence_file.selection_pass == 3
            or "primary runtime" in evidence_file.selection_reason.lower()
        )
        if _is_ancillary_onboarding_file(
            path,
            project_kind=coverage.project_kind,
            has_flow=bool(flow_ids_by_file[path]),
            has_interface=bool(interface_ids_by_file[path]),
            primary_anchor=evidence_file.primary_anchor,
        ):
            continue
        if (
            evidence_file.runtime_priority == "auxiliary"
            and not evidence_file.primary_anchor
            and not flow_ids_by_file[path]
            and not interface_ids_by_file[path]
        ):
            continue
        if score >= 90 and has_semantic_ownership:
            ranked.append((score, path))

    ranked.sort(key=lambda item: (-item[0], item[1].lower()))
    output: list[ProfessionalImportantFile] = []
    for score, path in ranked:
        components = sorted(
            components_by_file.get(path, []),
            key=lambda item: (-_COMPONENT_PRIORITY.get(item.type, 0), item.name),
        )
        component_ids = tuple(item.component_id for item in components)
        flow_ids = tuple(sorted(flow_ids_by_file[path]))
        interface_ids = tuple(sorted(interface_ids_by_file[path]))
        reasons: list[str] = []
        if path == readme_path:
            reasons.append("It establishes the product purpose and repository orientation")
        elif path in manifest_paths:
            reasons.append("It defines a primary runtime or workspace boundary")
        if path in entry_points:
            reasons.append("It is a verified runtime entry point")
        if files[path].primary_anchor:
            reasons.append(
                f"it is a verified primary {str(files[path].anchor_type or 'runtime anchor').replace('_', ' ')}"
            )
            if files[path].runtime_id in primary_runtime_ids:
                surface = next(
                    item
                    for item in primary_surfaces
                    if item["runtime_id"] == files[path].runtime_id
                )
                reasons.append(
                    f"it represents the {surface['root']} {str(surface['runtime_type']).replace('_', ' ')} product surface"
                )
        elif files[path].anchor_distance == 1 and files[path].anchor_source_path:
            reasons.append(
                f"it is the immediate implementation reached from {files[path].anchor_source_path}"
            )
        if files[path].selection_pass == 3:
            reasons.append("evidence closure admitted it to continue a primary-runtime path")
        if interface_names_by_file[path]:
            reasons.append(
                f"it owns {_joined(interface_names_by_file[path], maximum=2)}"
            )
        if flow_ids:
            flow_names = [
                item.name
                for item in architecture.principal_flows
                if item.flow_id in flow_ids
            ]
            reasons.append(
                f"it participates in {_joined(flow_names, maximum=2)}"
            )
        if components:
            reasons.append(
                f"it implements {_joined((item.name for item in components), maximum=2)}"
            )
        if not reasons:
            role_name = _human(files[path].detected_role)
            reasons.append(
                f"Smart selection retained it as {role_name} evidence for the primary runtime"
            )

        preferred_evidence = {
            *flow_evidence_by_file[path],
            *interface_evidence_by_file[path],
            *(
                evidence
                for component in components
                for evidence in component.evidence_ids
            ),
        }
        evidence_ids = _evidence_for_file(
            path,
            file_ids,
            relationships_by_file,
            symbol_ids_by_file,
            preferred=preferred_evidence,
        )
        symbol_candidates = [
            *important_symbol_names[path],
            *(
                symbol.name
                for symbol in symbols_by_file.get(path, [])
                if symbol.kind
                in {
                    "function",
                    "class",
                    "method",
                    "route_handler",
                    "react_component",
                }
            ),
        ]
        role = components[0].type if components else files[path].detected_role
        output.append(
            ProfessionalImportantFile(
                path=path,
                role=role,
                why_it_matters=f"{path}: " + "; ".join(reasons) + ".",
                important_symbols=_dedupe(symbol_candidates, limit=5),
                component_ids=component_ids,
                principal_flow_ids=flow_ids,
                interface_ids=interface_ids,
                evidence_ids=evidence_ids,
                read_status=files[path].read_status,
                score=score,
                confidence=(
                    "high"
                    if (flow_ids or interface_ids) and files[path].language not in unsupported_languages
                    else "medium"
                ),
            )
        )

    # A fail-closed language analysis must still onboard a developer.  These
    # files are orientation records only; they do not imply components or
    # execution edges in an unsupported runtime.
    if unsupported_languages and not architecture.principal_flows:
        output = []
        verified_orientation_entries = {
            item.path for item in orientation.get("entries", [])
        } | {
            item.path for item in ir.files if item.primary_anchor
        }
        fallback_paths = _dedupe(
            [
                readme_path,
                *_primary_manifest_paths(orientation)[:1],
                *(
                    item.path
                    for item in ir.files
                    if item.primary_anchor and item.read_status == "read"
                ),
                *_preferred_orientation_entries(orientation)[:1],
                *(
                    item.path
                    for item in ir.files
                    if item.read_status == "read"
                    and item.language in unsupported_languages
                    and item.path in verified_orientation_entries
                    and not _is_low_value_important_path(item.path)
                ),
            ],
            limit=5,
        )
        for rank, path in enumerate(fallback_paths):
            if not path or path not in files:
                continue
            if any(item.path == path for item in output):
                continue
            record = files[path]
            evidence_ids = _evidence_for_file(
                path,
                file_ids,
                relationships_by_file,
                symbol_ids_by_file,
            )
            if path == readme_path:
                reason = "It establishes the product purpose before the unsupported runtime boundary."
            elif path in manifest_paths:
                reason = "It defines the runtime and dependency boundary without implying internal architecture."
            elif path in {item.path for item in orientation.get("entries", [])}:
                reason = "It is a verified entry file; downstream execution is not statically analyzed."
            else:
                reason = "It provides nearby runtime orientation; no semantic relationship is inferred from it."
            output.append(
                ProfessionalImportantFile(
                    path=path,
                    role=record.detected_role,
                    why_it_matters=f"{path}: {reason}",
                    important_symbols=_dedupe(
                        (symbol.name for symbol in symbols_by_file.get(path, [])),
                        limit=3,
                    ),
                    component_ids=(),
                    principal_flow_ids=(),
                    interface_ids=(),
                    evidence_ids=evidence_ids,
                    read_status=record.read_status,
                    score=160 - (rank * 10),
                    confidence="medium",
                )
            )

    # One supporting file is enough to introduce a semantic subsystem.  Files
    # that share the same component ownership but participate in no public
    # interface or principal flow are duplicate onboarding evidence.
    deduped_output: list[ProfessionalImportantFile] = []
    seen_supporting_components: set[tuple[str, ...]] = set()
    seen_supporting_basenames: set[tuple[str, str]] = set()
    for item in output:
        signature = tuple(sorted(item.component_ids))
        basename_signature = (PurePosixPath(item.path).name.lower(), item.role)
        if (
            signature
            and not item.principal_flow_ids
            and not item.interface_ids
            and not files[item.path].primary_anchor
            and signature in seen_supporting_components
        ):
            continue
        if (
            not signature
            and not item.principal_flow_ids
            and not item.interface_ids
            and basename_signature in seen_supporting_basenames
        ):
            continue
        deduped_output.append(item)
        if signature and not item.principal_flow_ids and not item.interface_ids:
            seen_supporting_components.add(signature)
        elif not item.principal_flow_ids and not item.interface_ids:
            seen_supporting_basenames.add(basename_signature)
    output = deduped_output

    # A runtime can expose several structurally valid entry surfaces, but an
    # onboarding list should not equate every local dispatcher with the
    # repository's primary entry. Prefer the manifest-bound/shallow anchor;
    # retain another only when a selected principal flow proves it represents
    # a distinct product behavior.
    preferred_anchor_by_runtime: dict[str, str] = {}
    anchor_candidates: dict[str, list[ProfessionalImportantFile]] = defaultdict(list)
    for item in output:
        record = files[item.path]
        if record.primary_anchor and record.runtime_id in primary_runtime_ids:
            anchor_candidates[str(record.runtime_id)].append(item)
    for runtime_id, candidates in anchor_candidates.items():
        candidates.sort(
            key=lambda item: (
                -int(any(str(value).startswith("manifest binding:") for value in files[item.path].anchor_evidence)),
                -int(PurePosixPath(item.path).name.lower() in {"__main__.py", "main.py", "main.ts", "main.js", "index.ts", "index.js"}),
                item.path.count("/"),
                -item.score,
                item.path.lower(),
            )
        )
        preferred_anchor_by_runtime[runtime_id] = candidates[0].path
    output = [
        item
        for item in output
        if (
            not files[item.path].primary_anchor
            or not files[item.path].runtime_id
            or files[item.path].runtime_id not in primary_runtime_ids
            or preferred_anchor_by_runtime.get(str(files[item.path].runtime_id)) == item.path
            or bool(item.principal_flow_ids)
        )
    ]

    if len(output) <= MAX_IMPORTANT_FILES:
        return output

    selected: list[ProfessionalImportantFile] = []

    def add(item: ProfessionalImportantFile | None) -> None:
        if item and all(existing.path != item.path for existing in selected):
            selected.append(item)

    add(next((item for item in output if item.path == readme_path), None))
    add(next((item for item in output if item.path in manifest_paths), None))
    # Reserve one evidence-backed onboarding file for every anchored primary
    # product surface before any single surface may consume the remaining
    # budget through multiple local flow steps.
    for surface in primary_surfaces:
        runtime_id = str(surface["runtime_id"])
        candidates = [
            item
            for item in output
            if files[item.path].runtime_id == runtime_id
            and files[item.path].primary_anchor
        ]
        candidates.sort(key=lambda item: (-item.score, item.path.lower()))
        add(candidates[0] if candidates else None)
    for item in output:
        if item.principal_flow_ids:
            add(item)
        if len(selected) >= 7:
            break
    for unit in architecture.runtime_units:
        add(
            next(
                (
                    item
                    for path in unit.entry_points
                    for item in output
                    if item.path == path
                ),
                None,
            )
        )

    # Guarantee semantic layer diversity before filling by raw score.  This
    # prevents a large route/UI family from hiding auth, model, config, data,
    # integration, or runtime files that developers need for onboarding.
    for component_type in (
        "authentication",
        "data_access",
        "configuration",
        "external_integration",
        "service_domain",
        "runtime_subsystem",
        "plugin_system",
        "models_schema",
    ):
        candidates = [
            item
            for item in output
            if any(
                components_by_id[component_id].type == component_type
                for component_id in item.component_ids
            )
        ]
        candidates.sort(
            key=lambda item: (
                item.role != component_type,
                len(item.component_ids),
                -item.score,
                item.path.lower(),
            )
        )
        add(candidates[0] if candidates else None)
        if len(selected) >= MAX_IMPORTANT_FILES:
            break

    for item in output:
        if len(selected) >= MAX_IMPORTANT_FILES:
            break
        add(item)
    selected.sort(key=lambda item: (-item.score, item.path.lower()))
    return selected


def _orientation_path(ir: EvidenceIR) -> str | None:
    readable = [item.path for item in ir.files if item.read_status == "read"]
    for path in readable:
        if PurePosixPath(path).name.lower().startswith("readme"):
            return path
    for path in readable:
        if PurePosixPath(path).name.lower() in _ORIENTATION_NAMES:
            return path
    return None


def _flow_path_sequences(
    architecture: SemanticArchitecture,
) -> list[tuple[PrincipalFlow, list[str]]]:
    result: list[tuple[PrincipalFlow, list[str]]] = []
    for flow in _ranked_flows(architecture):
        result.append(
            (
                flow,
                list(_dedupe(step.file for step in flow.steps if step.file)),
            )
        )
    return result


def _build_start_here(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    important_files: list[ProfessionalImportantFile],
    orientation: dict,
    coverage: RepositoryArchitectureCoverage,
    anchor_model: RepositoryAnchorModel | None = None,
    runtime_candidates: Iterable[object] = (),
) -> list[ProfessionalReadingStep]:
    components_by_id, components_by_file = _component_maps(architecture)
    _relationships_by_id, relationships_by_file = _relationship_maps(ir)
    file_ids = {item.path: item.file_id for item in ir.files}
    readable = {item.path for item in ir.files if item.read_status == "read"}
    symbol_ids_by_file: dict[str, list[str]] = defaultdict(list)
    symbols_by_file: dict[str, list[str]] = defaultdict(list)
    for symbol in ir.symbols:
        symbol_ids_by_file[symbol.file].append(symbol.symbol_id)
        symbols_by_file[symbol.file].append(symbol.name)
    entry_points = {
        path for unit in architecture.runtime_units for path in unit.entry_points
    }

    unsupported = list(orientation.get("unsupported_languages") or [])
    if unsupported and not architecture.principal_flows:
        candidates = _dedupe(
            [
                orientation["readme"].path if orientation.get("readme") else None,
                *_primary_manifest_paths(orientation)[:1],
                *(
                    item.path
                    for item in ir.files
                    if item.primary_anchor and item.read_status == "read"
                ),
                *_preferred_orientation_entries(orientation)[:1],
            ],
            limit=6,
        )
        limited: list[ProfessionalReadingStep] = []
        for index, path in enumerate(candidates):
            if not path or path not in readable:
                continue
            next_path = candidates[index + 1] if index + 1 < len(candidates) else None
            if path == (orientation["readme"].path if orientation.get("readme") else None):
                category = "overview"
                why = "Start here to understand the product purpose before the language-analysis boundary."
                understand = "Understand what the project is, who uses it, and the runtime named by its maintainers."
            elif path in {item.path for item in orientation.get("manifests", [])}:
                category = "runtime_manifest"
                why = "Read this next to identify the runtime, packages, and dependency boundary."
                understand = "Understand the declared runtime shape without treating dependencies as proven execution."
            elif path in {item.path for item in orientation.get("entries", [])}:
                category = "entry_point"
                why = "Read this verified entry file to see where execution begins."
                understand = (
                    f"Understand the visible startup surface; execution beyond it is not verified because deep "
                    f"{_joined(unsupported)} extraction is unavailable."
                )
            else:
                category = "runtime_orientation"
                why = "Read this nearby runtime file for limited source orientation."
                understand = "Understand its local responsibility only; no architectural connection is inferred."
            evidence_ids = _evidence_for_file(
                path,
                file_ids,
                relationships_by_file,
                symbol_ids_by_file,
                limit=12,
            )
            limited.append(
                ProfessionalReadingStep(
                    order=len(limited) + 1,
                    path=path,
                    why_now=why,
                    what_to_understand=understand,
                    connects_to_next=(next_path,) if next_path in readable else (),
                    category=category,
                    component_ids=(),
                    principal_flow_ids=(),
                    transition_evidence_ids=(),
                    evidence_ids=evidence_ids,
                    confidence="medium",
                )
            )
        return limited

    chosen: list[tuple[str, str, str | None]] = []

    def add(path: str | None, category: str, flow_id: str | None = None) -> None:
        if path and path in readable and all(item[0] != path for item in chosen):
            chosen.append((path, category, flow_id))

    add(
        orientation["readme"].path
        if orientation.get("readme")
        else _orientation_path(ir),
        "overview",
    )
    primary_surfaces = _primary_surface_records(runtime_candidates)
    anchored_surface_ids = [
        str(surface["runtime_id"])
        for surface in primary_surfaces
        if any(
            item.primary_anchor
            and item.read_status == "read"
            and item.runtime_id == surface["runtime_id"]
            and _is_result_anchor_candidate(
                item.path, project_kind=coverage.project_kind
            )
            for item in ir.files
        )
    ]
    surface_by_runtime = {
        str(item["runtime_id"]): item for item in primary_surfaces
    }
    flow_by_runtime: dict[str, list[PrincipalFlow]] = defaultdict(list)
    readable_files = {
        item.path: item for item in ir.files if item.read_status == "read"
    }
    for flow in _ranked_flows(architecture):
        runtime_id = _flow_runtime_id(flow, readable_files)
        if runtime_id:
            flow_by_runtime[runtime_id].append(flow)

    if len(anchored_surface_ids) > 1:
        per_surface_limit = max(
            2,
            (MAX_START_HERE - len(chosen)) // len(anchored_surface_ids),
        )
        for runtime_id in anchored_surface_ids:
            anchors = sorted(
                (
                    item
                    for item in readable_files.values()
                    if item.runtime_id == runtime_id and item.primary_anchor
                    and _is_result_anchor_candidate(
                        item.path, project_kind=coverage.project_kind
                    )
                ),
                key=lambda item: (-item.anchor_score, item.path.lower()),
            )
            if not anchors:
                continue
            flow = flow_by_runtime.get(runtime_id, [None])[0]
            flow_paths = (
                list(_dedupe(step.file for step in flow.steps if step.file))
                if flow
                else []
            )
            add(
                anchors[0].path,
                "entry_point",
                flow.flow_id if flow and anchors[0].path in flow_paths else None,
            )
            for path in flow_paths:
                if len(
                    [
                        item
                        for item in chosen
                        if readable_files.get(item[0])
                        and readable_files[item[0]].runtime_id == runtime_id
                    ]
                ) >= per_surface_limit:
                    break
                add(path, "core_flow", flow.flow_id)
            if len(chosen) >= MAX_START_HERE:
                break
    primary_flow_paths = (
        _flow_path_sequences(architecture)[0][1]
        if architecture.principal_flows
        else []
    )
    primary_flow = _ranked_flows(architecture)[0] if architecture.principal_flows else None
    preferred_anchor_path = None
    if primary_flow_paths:
        first_record = readable_files.get(primary_flow_paths[0])
        if first_record:
            preferred_anchor_path = (
                first_record.path if first_record.primary_anchor
                else first_record.anchor_source_path
            )
    if not preferred_anchor_path:
        primary_anchors = sorted(
            (
                item
                for item in readable_files.values()
                if item.primary_anchor
                and _is_result_anchor_candidate(
                    item.path, project_kind=coverage.project_kind
                )
            ),
            key=lambda item: (
                -int(
                    any(
                        str(value).startswith("manifest binding:")
                        for value in item.anchor_evidence
                    )
                ),
                -int(
                    PurePosixPath(item.path).name.lower()
                    in {
                        "__main__.py", "main.py", "main.ts", "main.js",
                        "index.ts", "index.js",
                    }
                ),
                item.path.count("/"),
                -item.anchor_score,
                item.path.lower(),
            ),
        )
        preferred_anchor_path = primary_anchors[0].path if primary_anchors else None
    add(
        preferred_anchor_path,
        "entry_point",
        primary_flow.flow_id
        if primary_flow and preferred_anchor_path in primary_flow_paths
        else None,
    )
    if primary_flow_paths and primary_flow:
        # Phase 7C only emits flows from externally meaningful interfaces.
        # Preserve that verified first step even when the older runtime-unit
        # entry list also contains optional adapters.
        add(primary_flow_paths[0], "core_flow", primary_flow.flow_id)
    if len(chosen) < 2 and anchor_model is None:
        for unit in architecture.runtime_units:
            for path in unit.entry_points:
                if (
                    not _is_optional_entry(path)
                    and _is_result_anchor_candidate(
                        path, project_kind=coverage.project_kind
                    )
                ):
                    add(path, "entry_point")
                    break
            if len(chosen) >= 2:
                break
    if len(chosen) < 2:
        add(
            next(
                (
                    item.path
                    for item in orientation.get("manifests", [])
                    if item.path.count("/") == 0
                ),
                None,
            ),
            "runtime_manifest",
        )
    if len(chosen) < 2:
        add(
            next(
                (
                    item.path
                    for item in important_files
                    if PurePosixPath(item.path).name.lower()
                    in {"package.json", "pyproject.toml", "setup.cfg", "setup.py"}
                ),
                None,
            ),
            "runtime_manifest",
        )

    flow_by_id = {item.flow_id: item for item in architecture.principal_flows}
    for flow, paths in _flow_path_sequences(architecture)[:1]:
        for path in paths:
            add(path, "core_flow", flow.flow_id)
            if len(chosen) >= MAX_START_HERE - 1:
                break
        if len(chosen) >= MAX_START_HERE - 1:
            break

    primary_path_set = set(primary_flow_paths)
    verified_neighbor_paths: set[str] = set()
    for relationship in ir.relationships:
        if relationship.semantic_state != "semantically_verified":
            continue
        if relationship.source_file in primary_path_set and relationship.target_file:
            verified_neighbor_paths.add(relationship.target_file)
        if relationship.target_file in primary_path_set:
            verified_neighbor_paths.add(relationship.source_file)

    for component_type in (
        "authentication",
        "data_access",
        "models_schema",
        "configuration",
        "external_integration",
    ):
        if len(chosen) >= MAX_START_HERE:
            break
        coverage_surface = {
            "authentication": "authentication",
            "data_access": "data",
            "models_schema": "data",
            "configuration": "configuration",
            "external_integration": "external_service",
        }[component_type]
        if coverage_surface not in coverage.verified_surfaces:
            continue
        candidates = [
            item
            for item in important_files
            if item.path not in {path for path, _category, _flow in chosen}
            and (
                bool(item.principal_flow_ids)
                or item.path in verified_neighbor_paths
            )
            and any(
                components_by_id[value].type == component_type
                for value in item.component_ids
            )
        ]
        candidates.sort(
            key=lambda item: (
                item.role != component_type,
                len(item.component_ids),
                -item.score,
                item.path.lower(),
            )
        )
        if candidates:
            item = candidates[0]
            add(
                item.path,
                "boundary",
                item.principal_flow_ids[0]
                if item.principal_flow_ids
                else None,
            )

    transition_evidence: dict[tuple[str, str], set[str]] = defaultdict(set)
    for flow in architecture.principal_flows:
        steps = {step.step_id: step for step in flow.steps}
        for transition in flow.transitions:
            source = steps[transition.source_step_id].file
            target = steps[transition.target_step_id].file
            if source and target and source != target:
                transition_evidence[(source, target)].update(transition.evidence_ids)

    output: list[ProfessionalReadingStep] = []
    for index, (path, category, flow_id) in enumerate(chosen[:MAX_START_HERE]):
        next_path = chosen[index + 1][0] if index + 1 < len(chosen) else None
        components = components_by_file.get(path, [])
        component_ids = tuple(item.component_id for item in components)
        flow = flow_by_id.get(flow_id) if flow_id else None
        if category == "overview":
            why_now = (
                f"Start with {path} to establish the repository's declared purpose and runtime setup before tracing verified code paths."
            )
        elif category == "entry_point":
            runtime_id = getattr(readable_files.get(path), "runtime_id", None)
            surface = surface_by_runtime.get(str(runtime_id))
            owning_runtime = next(
                (
                    unit.name
                    for unit in architecture.runtime_units
                    if path in unit.entry_points
                ),
                "the verified runtime",
            )
            why_now = (
                f"Read {path} next because it begins {flow.name}."
                if flow
                else (
                    f"Read {path} next because it is the verified anchor for the "
                    f"{surface['root']} {str(surface['runtime_type']).replace('_', ' ')} product surface."
                    if surface
                    else f"Read {path} next because it is a verified entry point for {owning_runtime}."
                )
            )
        elif category == "runtime_manifest":
            why_now = (
                f"Read {path} next to understand the declared primary package/runtime surface; "
                "no unrelated local helper is substituted for a missing verified execution path."
            )
        elif flow:
            step_names = _joined(
                (step.label for step in flow.steps if step.file == path),
                maximum=3,
            )
            why_now = (
                f"Read {path} now because {step_names or 'its symbols'} form a proven step in {flow.name}."
            )
        else:
            boundary_names = _joined(
                (item.name for item in components), maximum=2
            )
            why_now = (
                f"Read {path} after the main flow because it owns the verified "
                f"{boundary_names or 'system'} boundary."
            )

        component_names = _joined((item.name for item in components), maximum=2)
        symbol_names = _joined(symbols_by_file.get(path, []), maximum=3)
        details: list[str] = []
        if component_names:
            details.append(f"how it implements {component_names}")
        if symbol_names:
            details.append(f"the roles of {symbol_names}")
        if flow:
            details.append(f"its transition within {flow.name}")
        what_to_understand = (
            f"Understand {_joined(details, maximum=3)}."
            if details
            else "Understand the orientation evidence this file provides for the verified runtime."
        )
        if (
            index == len(chosen[:MAX_START_HERE]) - 1
            and coverage.missing_surfaces
            and category != "overview"
        ):
            first_gap = SURFACE_LABELS.get(
                coverage.missing_surfaces[0], coverage.missing_surfaces[0]
            )
            what_to_understand += (
                f" The verified reading path stops here; {first_gap} remains outside the selected evidence."
            )
        transition_ids = (
            tuple(sorted(transition_evidence.get((path, next_path), set())))
            if next_path
            else ()
        )
        preferred = set(transition_ids)
        if flow:
            preferred.update(flow.evidence_ids)
        evidence_ids = _evidence_for_file(
            path,
            file_ids,
            relationships_by_file,
            symbol_ids_by_file,
            preferred=preferred,
            limit=20,
        )
        output.append(
            ProfessionalReadingStep(
                order=index + 1,
                path=path,
                why_now=why_now,
                what_to_understand=what_to_understand,
                connects_to_next=(next_path,) if next_path else (),
                category=category,
                component_ids=component_ids,
                principal_flow_ids=(flow_id,) if flow_id else (),
                transition_evidence_ids=transition_ids,
                evidence_ids=evidence_ids,
                confidence=(
                    "high"
                    if category in {"entry_point", "core_flow"} and evidence_ids
                    else "medium"
                ),
            )
        )
    return output


def _build_architecture_summary(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
    coverage: RepositoryArchitectureCoverage,
) -> ProfessionalArchitectureSummary:
    runtime_text = "; ".join(
        f"{item.name} ({_human(item.type)}) {item.responsibility.rstrip('.')}"
        for item in architecture.runtime_units
    )
    component_text = _joined(
        (f"{item.name} [{_human(item.type)}]" for item in architecture.components),
        maximum=8,
    )
    flow_text = "; ".join(
        f"{flow.name}: {' → '.join(step.label for step in flow.steps[:6])}"
        for flow in architecture.principal_flows[:3]
    )
    concern_text = _joined(
        (_human(item.type) for item in architecture.cross_cutting_concerns),
        maximum=4,
    )
    if architecture.runtime_units or architecture.components:
        summary = (
            f"Runtime boundaries: {runtime_text}. Major components: {component_text}. "
            f"Verified principal flows: {flow_text or 'none complete in the selected evidence'}."
        )
    else:
        summary = (
            "Available repository evidence is limited and sparse; no semantic runtime units, components, or principal flows were proven."
        )
    if concern_text:
        summary += f" Cross-cutting evidence covers {concern_text}."
    verified_labels = [
        SURFACE_LABELS.get(item, _human(item))
        for item in coverage.verified_surfaces
    ]
    missing_labels = [
        SURFACE_LABELS.get(item, _human(item))
        for item in coverage.missing_surfaces
    ]
    if verified_labels:
        summary += (
            f" Verified repository coverage reaches {_joined(verified_labels, maximum=6)}."
        )
    if missing_labels:
        summary += (
            f" This is partial architecture coverage: {_joined(missing_labels, maximum=5)} "
            "remain unverified and are not inferred."
        )
    evidence_ids = _dedupe(
        [
            *(evidence for unit in architecture.runtime_units for evidence in unit.evidence_ids),
            *(evidence for flow in architecture.principal_flows for evidence in flow.evidence_ids),
            *(evidence for concern in architecture.cross_cutting_concerns for evidence in concern.evidence_ids),
            *(evidence for edge in graph.edges for evidence in edge.evidence_ids),
            *(item.file_id for item in ir.files if item.read_status == "read"),
        ],
        limit=80,
    )
    return ProfessionalArchitectureSummary(
        summary=summary,
        runtime_unit_ids=tuple(item.unit_id for item in architecture.runtime_units),
        component_ids=tuple(item.component_id for item in architecture.components),
        interface_ids=tuple(item.interface_id for item in architecture.interfaces),
        principal_flow_ids=tuple(item.flow_id for item in architecture.principal_flows),
        concern_ids=tuple(item.concern_id for item in architecture.cross_cutting_concerns),
        graph_node_ids=tuple(item.node_id for item in graph.nodes),
        graph_edge_ids=tuple(item.edge_id for item in graph.edges),
        evidence_ids=evidence_ids,
        confidence=coverage.architecture_confidence,
    )


def _technology_aliases(name: str) -> tuple[str, ...]:
    aliases = {
        "Next.js": ("next", "next/"),
        "React": ("react", "react-dom"),
        "FastAPI": ("fastapi",),
        "SQLModel": ("sqlmodel",),
        "SQLAlchemy": ("sqlalchemy",),
        "Drizzle": ("drizzle", "drizzle-orm"),
        "Vite": ("vite",),
        "Vitest": ("vitest",),
        "Pytest": ("pytest",),
        "TypeScript": ("typescript",),
        "Python": ("python",),
        "Docker": ("docker",),
        "Docker Compose": ("docker compose", "docker-compose"),
        "esbuild": ("esbuild",),
        "Rollup": ("rollup",),
        "Pydantic": ("pydantic",),
    }
    return aliases.get(name, (name.lower(),))


def _build_tech_stack(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    legacy_tech_stack: dict | None,
    read_files_content: list[dict] | None,
) -> list[ProfessionalTechnology]:
    legacy_tech_stack = legacy_tech_stack or {}
    evidence_rows = legacy_tech_stack.get("evidence") or []
    files = {item.path: item for item in ir.files if item.read_status == "read"}
    file_ids = {item.path: item.file_id for item in ir.files}
    content_by_path = {
        str(item.get("path") or ""): str(
            item.get("content") or item.get("content_preview") or ""
        )
        for item in (read_files_content or [])
    }
    components_by_id, components_by_file = _component_maps(architecture)
    output: list[ProfessionalTechnology] = []
    seen: set[str] = set()

    for row in evidence_rows:
        name = str(row.get("name") or "").strip()
        state = str(row.get("evidence_state") or "")
        if not name or name.lower() in seen or state in {"dependency_only", "unconfirmed"}:
            continue
        aliases = tuple(value.lower() for value in _technology_aliases(name))
        configured: list[str] = []
        used: list[str] = []
        for path in row.get("evidence_files") or []:
            evidence_file = files.get(path)
            if not evidence_file:
                continue
            if (
                evidence_file.detected_role in {"primary_docs", "documentation"}
                or evidence_file.language.lower()
                in {"markdown", "md", "rst"}
                or PurePosixPath(path).name.lower().startswith("readme")
            ):
                continue
            if (
                evidence_file.detected_role in _CONFIG_ROLES
                or PurePosixPath(path).name.lower()
                in {"package.json", "pyproject.toml", "requirements.txt"}
                or "config" in PurePosixPath(path).name.lower()
            ):
                configured.append(path)
            else:
                used.append(path)

        for path, content in content_by_path.items():
            evidence_file = files.get(path)
            if not evidence_file:
                continue
            basename = PurePosixPath(path).name.lower()
            if not (
                evidence_file.detected_role in _CONFIG_ROLES
                or basename
                in {
                    "package.json",
                    "pyproject.toml",
                    "requirements.txt",
                    "dockerfile",
                }
                or "config" in basename
            ):
                continue
            if any(alias in content.lower() for alias in aliases):
                configured.append(path)

        relationship_ids: list[str] = []
        for relationship in ir.relationships:
            haystack = " ".join(
                str(value or "")
                for value in (
                    relationship.external_target,
                    relationship.target_symbol,
                    relationship.evidence_text,
                )
            ).lower()
            if any(alias in haystack for alias in aliases):
                relationship_ids.append(relationship.evidence_id)
                source_record = files.get(relationship.source_file)
                if source_record and (
                    source_record.detected_role in _CONFIG_ROLES
                    or "config" in PurePosixPath(relationship.source_file).name.lower()
                ):
                    configured.append(relationship.source_file)
                else:
                    used.append(relationship.source_file)

        language = name.lower()
        if language in {"python", "typescript", "javascript"}:
            for path, evidence_file in files.items():
                if language == evidence_file.language.lower() or (
                    language == "typescript"
                    and evidence_file.language.lower() in {"typescript", "tsx"}
                ):
                    used.append(path)

        used = [path for path in _dedupe(used, limit=8) if path in files]
        configured = [path for path in _dedupe(configured, limit=4) if path in files]
        category = str(row.get("category") or "developer_tools")
        if (
            category in {"developer_tools", "testing", "build_tools", "tools"}
            and not relationship_ids
            and not (
                architecture.profile == "vite_tooling" and name == "Vite"
            )
        ):
            used = list(configured)
        if (
            category in {"developer_tools", "testing", "build_tools", "tools"}
            and not configured
            and not relationship_ids
        ):
            continue
        if not used and category not in {
            "build_tools",
            "testing",
            "infrastructure",
            "tools",
        }:
            continue
        if not used and configured:
            used = list(configured)
        if not used:
            continue

        components = _dedupe(
            component.component_id
            for path in used
            for component in components_by_file.get(path, [])
        )
        component_names = _joined(
            (components_by_id[item].name for item in components), maximum=3
        )
        if component_names:
            role = f"Implements or supports {component_names} in this repository."
        elif configured:
            role = (
                f"Configures {_joined(item.name for item in architecture.runtime_units)} "
                f"through {_joined(configured, maximum=2)}."
            )
        else:
            role = f"Used by verified source files including {_joined(used, maximum=2)}."
        evidence_ids = _dedupe(
            [
                *(file_ids.get(path) for path in [*configured, *used]),
                *relationship_ids,
            ],
            limit=30,
        )
        output.append(
            ProfessionalTechnology(
                technology_id=stable_record_id(
                    "TE", profile=architecture.profile, technology=name.lower()
                ),
                technology=name,
                category=category,
                repository_role=role,
                configured_in=tuple(configured),
                used_in=tuple(used),
                component_ids=components,
                implementation_evidence_ids=evidence_ids,
                confidence="high" if relationship_ids else "medium",
            )
        )
        seen.add(name.lower())
        if len(output) >= MAX_TECHNOLOGIES:
            break
    return output


def _related_interfaces_and_flows(
    evidence_ids: set[str],
    architecture: SemanticArchitecture,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    interfaces = _dedupe(
        item.interface_id
        for item in architecture.interfaces
        if evidence_ids.intersection(item.evidence_ids)
    )
    flows = _dedupe(
        item.flow_id
        for item in architecture.principal_flows
        if evidence_ids.intersection(item.evidence_ids)
    )
    return interfaces, flows


def _target_name(relationship: object) -> str:
    return str(
        relationship.external_target
        or relationship.target_symbol
        or relationship.target_file
        or ""
    )


def _build_concern(
    concern: CrossCuttingConcern,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
) -> ProfessionalConcern:
    by_id = {item.evidence_id: item for item in ir.relationships}
    relationships = [by_id[item] for item in concern.evidence_ids if item in by_id]
    evidence_ids = set(concern.evidence_ids)
    interface_ids, flow_ids = _related_interfaces_and_flows(
        evidence_ids, architecture
    )
    component_names = {
        item.component_id: item.name for item in architecture.components
    }
    owners = _joined(
        (component_names.get(item, item) for item in concern.owning_component_ids),
        maximum=3,
    )
    presentation_consumers = [
        item
        for item in concern.consumer_component_ids
        if item not in concern.owning_component_ids
    ] or list(concern.consumer_component_ids)
    consumers = _joined(
        (component_names.get(item, item) for item in presentation_consumers),
        maximum=3,
    )
    details: dict[str, tuple[str, ...] | int | str] = {}
    public_type = "data" if concern.type == "persistence" else concern.type

    if concern.type == "authentication":
        mechanisms = _dedupe(
            _target_name(item)
            for item in relationships
            if item.relationship_type
            in {"auth_dependency", "auth_usage", "dependency_injection"}
        )
        details["guards_dependencies"] = mechanisms[:10]
        details["session_token_flows"] = tuple(
            item.name
            for item in architecture.principal_flows
            if item.flow_id in flow_ids or "auth" in item.name.lower()
        )
        mechanism = (
            f"{owners or 'Verified auth components'} use {_joined(mechanisms, maximum=4)}; "
            f"consumers include {consumers or 'the evidenced request path'}."
        )
    elif concern.type == "persistence":
        reads = [item for item in relationships if item.relationship_type in {"database_read", "database_query"}]
        writes = [item for item in relationships if item.relationship_type == "database_write"]
        data_components = [
            item
            for item in architecture.components
            if item.component_id in concern.owning_component_ids
            and item.type in {"data_access", "models_schema"}
        ]
        details["models_schema_files"] = _dedupe(
            path
            for item in data_components
            if item.type == "models_schema"
            for path in item.files
        )
        details["access_layer_files"] = _dedupe(
            path
            for item in data_components
            if item.type == "data_access"
            for path in item.files
        )
        details["read_operations"] = len(reads)
        details["write_operations"] = len(writes)
        mechanism = (
            f"{owners or 'The data layer'} performs {len(reads)} verified reads/queries "
            f"and {len(writes)} writes for {consumers or 'verified consumers'}."
        )
    elif concern.type == "configuration":
        values = _dedupe(
            (
                value
                for item in relationships
                if (value := _target_name(item))
                and value.lower()
                not in {"environment:environment", "environment:env"}
            ),
            limit=12,
        )
        loaders = _dedupe(
            item.source_symbol for item in relationships if item.source_symbol
        )
        details["config_loaders"] = loaders[:10]
        details["environment_or_settings"] = values
        mechanism = (
            f"{consumers or owners or 'Verified runtime components'} read "
            f"{_joined(values, maximum=5) or 'explicit configuration values'} at runtime."
        )
    else:
        targets = _dedupe(
            _target_name(item)
            for item in relationships
            if _target_name(item).split(".", 1)[0].lower()
            not in _GENERIC_EXTERNAL_TARGETS
        )
        call_sites = _dedupe(
            f"{item.source_file}:{item.source_line}" for item in relationships
        )
        details["external_targets"] = targets[:10]
        details["call_sites"] = call_sites[:12]
        mechanism = (
            f"{owners or consumers or 'Verified integration components'} cross a verified external integration boundary through direct calls to "
            f"{_joined(targets, maximum=4) or 'named external boundaries'}."
        )
    return ProfessionalConcern(
        concern_id=concern.concern_id,
        type=public_type,
        mechanism=mechanism,
        owning_component_ids=concern.owning_component_ids,
        consumer_component_ids=concern.consumer_component_ids,
        interface_ids=interface_ids,
        principal_flow_ids=flow_ids,
        details=details,
        evidence_ids=_dedupe(concern.evidence_ids, limit=40),
        confidence=concern.confidence,
    )


def _build_questions(
    architecture: SemanticArchitecture,
    capabilities: list[ProfessionalCapability],
    concerns: list[ProfessionalConcern],
    limitations: list[ProfessionalLimitation],
    coverage: RepositoryArchitectureCoverage,
) -> list[ProfessionalQuestion]:
    questions: list[ProfessionalQuestion] = []
    flow_by_id = {item.flow_id: item for item in architecture.principal_flows}
    component_names = {
        item.component_id: item.name for item in architecture.components
    }
    gap_templates = {
        "anchor_implementation": "What implementation runs immediately after the verified {anchor} anchor?",
        "downstream_component": "How does execution continue from {anchor} into the primary semantic components?",
        "core_layer": "Which core domain or runtime layer receives work after {anchor}?",
        "data": "Where does persistence enter the verified {anchor} execution path?",
        "authentication": "Where is authentication or authorization enforced along the verified {anchor} path?",
        "configuration": "How is runtime configuration consumed after {anchor} starts execution?",
        "external_service": "Which external-service boundary is reached from the verified {anchor} path?",
    }
    for track in coverage.runtime_tracks:
        if len(questions) >= 1:
            break
        anchor = track.anchor_paths[0] if track.anchor_paths else track.runtime_id
        for surface in track.surfaces:
            if (
                len(questions) >= 1
                or not surface.applicable
                or surface.verified
                or surface.key not in gap_templates
            ):
                continue
            basis_evidence = _dedupe(
                [
                    *surface.evidence_ids,
                    *(
                        evidence
                        for item in track.surfaces
                        if item.key in {"identity", "runtime", "anchor"}
                        for evidence in item.evidence_ids
                    ),
                ]
            )
            if not basis_evidence:
                continue
            questions.append(
                ProfessionalQuestion(
                    question_id=stable_record_id(
                        "Q", runtime=track.runtime_id, coverage_gap=surface.key
                    ),
                    question=gap_templates[surface.key].format(anchor=anchor),
                    basis_type="architecture_coverage_gap",
                    semantic_entity_ids=(),
                    evidence_ids=basis_evidence,
                    confidence="medium",
                )
            )
    for capability in capabilities:
        if len(questions) >= 2:
            break
        flow = flow_by_id.get(capability.principal_flow_id or "")
        if not flow or len(flow.steps) < 2:
            continue
        first = flow.steps[0].label
        last = flow.steps[-1].label
        question = (
            f"How does {flow.name} move from {first} to {last}, and which verified component owns each transition?"
        )
        questions.append(
            ProfessionalQuestion(
                question_id=stable_record_id("Q", flow=flow.flow_id),
                question=question,
                basis_type="principal_flow",
                semantic_entity_ids=(flow.flow_id, *capability.owning_component_ids),
                evidence_ids=capability.evidence_ids,
                confidence=capability.confidence,
            )
        )

    for concern in concerns:
        if len(questions) >= 3:
            break
        owners = _joined(
            (
                component_names.get(item, item)
                for item in concern.owning_component_ids
            ),
            maximum=2,
        )
        presentation_consumers = [
            item
            for item in concern.consumer_component_ids
            if item not in concern.owning_component_ids
        ] or list(concern.consumer_component_ids)
        consumers = _joined(
            (
                component_names.get(item, item)
                for item in presentation_consumers
            ),
            maximum=2,
        )
        question = (
            f"How does {owners or concern.type} provide the verified {concern.type} "
            f"mechanism to {consumers or 'its evidenced consumers'}?"
        )
        questions.append(
            ProfessionalQuestion(
                question_id=stable_record_id("Q", concern=concern.concern_id),
                question=question,
                basis_type="cross_cutting_concern",
                semantic_entity_ids=(
                    concern.concern_id,
                    *concern.owning_component_ids,
                    *concern.consumer_component_ids,
                ),
                evidence_ids=concern.evidence_ids,
                confidence=concern.confidence,
            )
        )

    for limitation in limitations:
        if len(questions) >= MAX_QUESTIONS:
            break
        if not limitation.evidence_ids:
            continue
        questions.append(
            ProfessionalQuestion(
                question_id=stable_record_id("Q", limitation=limitation.subject),
                question=(
                    f"Why can Wajeez not confirm {limitation.subject.lower()}, and which unavailable evidence would complete that path?"
                ),
                basis_type="evidence_limitation",
                semantic_entity_ids=(),
                evidence_ids=limitation.evidence_ids,
                confidence="medium",
            )
        )

    if len(questions) < MAX_QUESTIONS:
        preferred_interface_ids = {
            interface_id
            for item in capabilities
            for interface_id in item.interface_ids
        }
        interface = next(
            (
                item
                for item in architecture.interfaces
                if item.interface_id in preferred_interface_ids
                and item.type
                in {
                    "http_route",
                    "cli_command",
                    "command",
                    "public_library_api",
                    "public_api",
                }
            ),
            next(
                (
                    item
                    for item in architecture.interfaces
                    if item.interface_id in preferred_interface_ids
                ),
                next(iter(architecture.interfaces), None),
            ),
        )
        if interface:
            questions.append(
                ProfessionalQuestion(
                    question_id=stable_record_id("Q", interface=interface.interface_id),
                    question=(
                        f"What happens after {interface.name} enters {interface.handler_file}"
                        f"{':' + interface.handler_symbol if interface.handler_symbol else ''}?"
                    ),
                    basis_type="verified_interface",
                    semantic_entity_ids=(interface.interface_id, interface.component_id),
                    evidence_ids=_dedupe(interface.evidence_ids, limit=20),
                    confidence=interface.confidence,
                )
            )
    return questions[:MAX_QUESTIONS]


def _limitations(
    architecture: SemanticArchitecture,
    ir: EvidenceIR,
    coverage: RepositoryArchitectureCoverage,
    anchor_model: RepositoryAnchorModel | None = None,
    runtime_candidates: Iterable[object] = (),
) -> list[ProfessionalLimitation]:
    output = [
        ProfessionalLimitation(
            subject=item.subject,
            reason=item.reason,
            related_paths=item.related_paths,
            affected_sections=(
                "project_brief",
                "capabilities",
                "start_here",
                "architecture_summary",
            ),
            evidence_ids=item.evidence_ids,
        )
        for item in architecture.missing_architecture_evidence
    ]
    existing = " ".join(
        f"{item.subject} {item.reason}" for item in output
    ).lower()
    primary_unsupported = [
        item for item in ir.language_capabilities
        if item.primary and not item.professional_architecture_support
    ]
    if primary_unsupported and "deep" not in existing:
        languages = _joined(item.language for item in primary_unsupported)
        output.append(
            ProfessionalLimitation(
                subject=f"Limited {languages} architecture analysis",
                reason=(
                    f"File selection and orientation are supported, but deep {languages} symbol, "
                    "relationship, and professional architecture extraction are unavailable."
                ),
                related_paths=_dedupe(
                    item.path
                    for item in ir.files
                    if item.language in {value.language for value in primary_unsupported}
                ),
                affected_sections=("capabilities", "architecture_summary", "start_here"),
                evidence_ids=_dedupe(
                    evidence
                    for item in primary_unsupported
                    for evidence in item.evidence_file_ids
                ),
            )
        )
    if architecture.principal_flows:
        completeness = sum(
            item.completeness for item in architecture.principal_flows
        ) / len(architecture.principal_flows)
        if completeness < 0.85:
            output.append(
                ProfessionalLimitation(
                    subject="Incomplete principal-flow coverage",
                    reason=(
                        f"Verified principal flows average {completeness:.0%} completeness; "
                        "the analysis stops rather than bridging missing transitions."
                    ),
                    related_paths=_dedupe(
                        step.file
                        for flow in architecture.principal_flows
                        for step in flow.steps
                        if step.file
                    ),
                    affected_sections=("project_brief", "start_here", "architecture_summary"),
                    evidence_ids=_dedupe(
                        evidence
                        for flow in architecture.principal_flows
                        for evidence in flow.evidence_ids
                    ),
                )
            )
        terminal_external = [
            flow for flow in architecture.principal_flows
            if flow.steps and flow.steps[-1].external
        ]
        if terminal_external and "native" not in existing and "compiled" not in existing:
            output.append(
                ProfessionalLimitation(
                    subject="External runtime boundary",
                    reason=(
                        "Verified execution reaches an external or package boundary; behavior inside "
                        "that boundary was not analyzed or inferred."
                    ),
                    related_paths=_dedupe(
                        step.file
                        for flow in terminal_external
                        for step in flow.steps
                        if step.file
                    ),
                    affected_sections=("project_brief", "capabilities", "architecture_summary"),
                    evidence_ids=_dedupe(
                        evidence
                        for flow in terminal_external
                        for evidence in flow.evidence_ids
                    ),
                )
            )
        terminal_dispatch = [
            flow for flow in architecture.principal_flows
            if flow.steps
            and not flow.steps[-1].external
            and any(
                value in (flow.steps[-1].symbol or flow.steps[-1].label).lower()
                for value in ("transport", "adapter", "dispatch")
            )
        ]
        if terminal_dispatch:
            output.append(
                ProfessionalLimitation(
                    subject="Dynamic dispatch boundary",
                    reason=(
                        "The verified flow reaches transport or adapter selection, but the "
                        "dynamic receiver target beyond that step was not statically proven."
                    ),
                    related_paths=_dedupe(
                        step.file
                        for flow in terminal_dispatch
                        for step in flow.steps
                        if step.file
                    ),
                    affected_sections=("project_brief", "start_here", "architecture_summary"),
                    evidence_ids=_dedupe(
                        evidence
                        for flow in terminal_dispatch
                        for evidence in flow.evidence_ids
                    ),
                )
            )
    for track in coverage.runtime_tracks:
        missing = [
            item for item in track.surfaces
            if item.applicable and not item.verified
        ]
        result_anchor_paths = [
            path
            for path in track.anchor_paths
            if _is_result_anchor_candidate(
                path, project_kind=coverage.project_kind
            )
        ]
        if track.anchor_paths and not result_anchor_paths:
            output.append(
                ProfessionalLimitation(
                    subject=f"No product-level onboarding anchor for {track.runtime_id}",
                    reason=(
                        "Structural evidence was found only in an ancillary testing, tools, "
                        "documentation, or maintenance area. It is not promoted into Important "
                        "Files, Start Here, or a repository-principal flow."
                    ),
                    related_paths=track.anchor_paths,
                    affected_sections=(
                        "important_files", "start_here", "architecture_summary",
                        "architecture_graph",
                    ),
                    evidence_ids=_dedupe(
                        evidence for item in track.surfaces for evidence in item.evidence_ids
                    ),
                )
            )
        if not track.anchor_paths:
            output.append(
                ProfessionalLimitation(
                    subject=f"Unanchored primary product surface {track.runtime_id}",
                    reason=(
                        "This surface is part of the primary product set, but no public or "
                        "execution anchor satisfied the structural contracts. No principal "
                        "flow is fabricated for it."
                    ),
                    related_paths=_dedupe(
                        path for item in missing for path in item.related_paths
                    ),
                    affected_sections=(
                        "important_files", "start_here", "architecture_summary",
                        "architecture_graph",
                    ),
                    evidence_ids=_dedupe(
                        evidence for item in track.surfaces for evidence in item.evidence_ids
                    ),
                )
            )
            continue
        if not missing or not track.supported_deep_analysis:
            continue
        labels = [item.label for item in missing]
        anchor_name = track.anchor_paths[0] if track.anchor_paths else track.runtime_id
        output.append(
            ProfessionalLimitation(
                subject=f"Partial primary architecture coverage for {track.runtime_id}",
                reason=(
                    f"The verified primary path at {anchor_name} covers "
                    f"{track.verified_surface_count} of {track.applicable_surface_count} applicable surfaces; "
                    f"{_joined(labels, maximum=5)} remain unverified. The analysis stops instead of "
                    "substituting a complete minor subsystem."
                ),
                related_paths=_dedupe(
                    [
                        *track.anchor_paths,
                        *(path for item in missing for path in item.related_paths),
                    ]
                ),
                affected_sections=(
                    "project_brief", "capabilities", "start_here",
                    "architecture_summary", "architecture_graph",
                ),
                evidence_ids=_dedupe(
                    evidence for item in track.surfaces
                    for evidence in item.evidence_ids
                ),
            )
        )
    primary_anchor_runtime_ids = {
        str(item.runtime_id)
        for item in (anchor_model.anchors if anchor_model else ())
        if item.primary and item.runtime_id
    }
    existing_subjects = {item.subject for item in output}
    for surface in _primary_surface_records(runtime_candidates):
        runtime_id = str(surface["runtime_id"])
        subject = f"Unanchored primary product surface {runtime_id}"
        if runtime_id in primary_anchor_runtime_ids or subject in existing_subjects:
            continue
        output.append(
            ProfessionalLimitation(
                subject=subject,
                reason=(
                    "This surface is part of the primary product set, but no public or "
                    "execution anchor satisfied the structural contracts. No principal "
                    "flow is fabricated for it."
                ),
                related_paths=(),
                affected_sections=(
                    "important_files", "start_here", "architecture_summary",
                    "architecture_graph",
                ),
                evidence_ids=(),
            )
        )
    unread = [item.path for item in ir.files if item.read_status != "read"]
    if unread:
        output.append(
            ProfessionalLimitation(
                subject="Unread selected files",
                reason="Some selected evidence could not be read under repository safety limits.",
                related_paths=tuple(unread),
                affected_sections=("all",),
                evidence_ids=_dedupe(
                    item.file_id for item in ir.files if item.path in unread
                ),
            )
        )
    return output


def _confidence(
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    records: Iterable[object],
    limitations: list[ProfessionalLimitation],
    section_key: str,
    coverage: RepositoryArchitectureCoverage,
) -> SectionConfidence:
    registry = ir.evidence_registry
    evidence_ids = _dedupe(
        evidence
        for record in records
        for evidence in getattr(
            record,
            "implementation_evidence_ids",
            getattr(record, "evidence_ids", ()),
        )
    )
    evidence_coverage = (
        sum(item in registry for item in evidence_ids) / len(evidence_ids)
        if evidence_ids
        else 0.0
    )
    flow_completeness = (
        sum(item.completeness for item in architecture.principal_flows)
        / len(architecture.principal_flows)
        if architecture.principal_flows
        else 0.0
    )
    read_coverage = (
        sum(item.read_status == "read" for item in ir.files) / len(ir.files)
        if ir.files
        else 0.0
    )
    direct_rate = (
        sum(item.direct for item in ir.relationships) / len(ir.relationships)
        if ir.relationships
        else 0.0
    )
    primary_languages = [item for item in ir.language_capabilities if item.primary]
    unsupported_primary = [
        item for item in primary_languages if not item.professional_architecture_support
    ]
    strong_runtime = bool(architecture.runtime_units)
    strong_flows = bool(architecture.principal_flows) and flow_completeness >= 0.85
    strong_grounding = (
        bool(evidence_ids)
        and evidence_coverage == 1.0
        and direct_rate == 1.0
        and read_coverage >= 0.9
    )
    level = (
        "high"
        if (
            strong_grounding
            and strong_runtime
            and strong_flows
            and not unsupported_primary
            and not limitations
        )
        else "medium"
    )
    if not evidence_ids:
        level = "low"
    elif unsupported_primary and section_key in {
        "capabilities",
        "architecture_summary",
        "cross_cutting_concerns",
    }:
        level = "low"
    elif architecture.principal_flows and flow_completeness < 0.5 and section_key in {
        "capabilities",
        "start_here",
        "architecture_summary",
    }:
        level = "low"
    rank = {"low": 0, "medium": 1, "high": 2}
    by_rank = {0: "low", 1: "medium", 2: "high"}
    architecture_sections = {
        "capabilities", "important_files", "start_here",
        "architecture_summary", "cross_cutting_concerns", "suggested_questions",
    }
    if section_key in architecture_sections:
        level = by_rank[min(rank[level], rank[coverage.architecture_confidence])]
    return SectionConfidence(
        level=level,
        evidence_coverage=round(evidence_coverage, 4),
        flow_completeness=round(flow_completeness, 4),
        read_coverage=round(read_coverage, 4),
        direct_relationship_rate=round(direct_rate, 4),
        evidence_confidence=coverage.evidence_confidence,
        component_confidence=coverage.component_confidence,
        repository_architecture_confidence=coverage.architecture_confidence,
        repository_coverage=coverage.coverage,
        evidence_ids=evidence_ids[:60],
        limitations=tuple(item.subject for item in limitations),
    )


def validate_unified_professional_analysis(
    analysis: UnifiedProfessionalAnalysis,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
) -> list[str]:
    errors: list[str] = []
    registry = ir.evidence_registry
    files = {item.path: item for item in ir.files}
    component_ids = {item.component_id for item in architecture.components}
    interface_ids = {item.interface_id for item in architecture.interfaces}
    flow_ids = {item.flow_id for item in architecture.principal_flows}
    entity_ids = {
        *component_ids,
        *interface_ids,
        *flow_ids,
        *(item.unit_id for item in architecture.runtime_units),
        *(item.concern_id for item in architecture.cross_cutting_concerns),
        *(item.capability_id for item in analysis.capabilities),
    }

    if ir.validation_errors:
        errors.extend(f"Phase 2: {item}" for item in ir.validation_errors)
    if architecture.validation_errors:
        errors.extend(f"Phase 3: {item}" for item in architecture.validation_errors)
    if graph.validation_errors:
        errors.extend(f"Phase 4: {item}" for item in graph.validation_errors)

    def validate_evidence(label: str, evidence_ids: Iterable[str]) -> None:
        values = tuple(evidence_ids)
        if not values:
            errors.append(f"{label} has no evidence IDs")
        for evidence_id in values:
            if evidence_id not in registry:
                errors.append(f"{label} references unknown evidence {evidence_id}")
            record = registry.get(evidence_id, {})
            if record.get("record_type") == "relationship" and not record.get("direct"):
                errors.append(f"{label} references inferred evidence {evidence_id}")

    validate_evidence("project brief", analysis.project_brief.evidence_ids)
    for capability in analysis.capabilities:
        validate_evidence(f"capability {capability.name}", capability.evidence_ids)
        if not set(capability.owning_component_ids).issubset(component_ids):
            errors.append(f"capability {capability.name} has unknown component")
        if not set(capability.interface_ids).issubset(interface_ids):
            errors.append(f"capability {capability.name} has unknown interface")
        for path in capability.entry_paths:
            if path not in files or files[path].read_status != "read":
                errors.append(
                    f"capability {capability.name} has unread entry {path}"
                )
        if capability.principal_flow_id and capability.principal_flow_id not in flow_ids:
            errors.append(f"capability {capability.name} has unknown flow")

    for item in analysis.important_files:
        record = files.get(item.path)
        if record is None:
            errors.append(f"important file is not selected: {item.path}")
        elif record.read_status != "read" or item.read_status != "read":
            errors.append(f"important file is unread: {item.path}")
        validate_evidence(f"important file {item.path}", item.evidence_ids)
        if not set(item.component_ids).issubset(component_ids):
            errors.append(f"important file {item.path} has unknown component")
        if not set(item.principal_flow_ids).issubset(flow_ids):
            errors.append(f"important file {item.path} has unknown flow")

    plan_paths = {item.path for item in analysis.start_here}
    if len(plan_paths) != len(analysis.start_here):
        errors.append("Start Here contains duplicate paths")
    for item in analysis.start_here:
        record = files.get(item.path)
        if record is None or record.read_status != "read":
            errors.append(f"Start Here path is not readable: {item.path}")
        if not set(item.connects_to_next).issubset(plan_paths):
            errors.append(f"Start Here path has unknown next step: {item.path}")
        validate_evidence(f"Start Here {item.path}", item.evidence_ids)
        for evidence_id in item.transition_evidence_ids:
            record_value = registry.get(evidence_id, {})
            if record_value.get("record_type") != "relationship":
                errors.append(
                    f"Start Here transition is not relationship evidence: {evidence_id}"
                )

    if analysis.architecture_summary:
        validate_evidence(
            "architecture summary", analysis.architecture_summary.evidence_ids
        )
        if not set(analysis.architecture_summary.component_ids).issubset(component_ids):
            errors.append("architecture summary has unknown component")
        if not set(analysis.architecture_summary.graph_node_ids).issubset(
            {item.node_id for item in graph.nodes}
        ):
            errors.append("architecture summary has unknown graph node")

    for technology in analysis.tech_stack:
        validate_evidence(
            f"technology {technology.technology}",
            technology.implementation_evidence_ids,
        )
        for path in (*technology.configured_in, *technology.used_in):
            if path not in files or files[path].read_status != "read":
                errors.append(
                    f"technology {technology.technology} references unread path {path}"
                )

    for concern in analysis.concerns:
        validate_evidence(f"concern {concern.type}", concern.evidence_ids)
        if not set(concern.owning_component_ids).issubset(component_ids):
            errors.append(f"concern {concern.type} has unknown owner")
        if not set(concern.consumer_component_ids).issubset(component_ids):
            errors.append(f"concern {concern.type} has unknown consumer")

    for question in analysis.suggested_questions:
        validate_evidence(f"question {question.question_id}", question.evidence_ids)
        if not set(question.semantic_entity_ids).issubset(entity_ids):
            errors.append(f"question {question.question_id} has unknown semantic entity")

    coverage = analysis.architecture_coverage
    if coverage:
        if not {item.flow_id for item in coverage.flow_coverage}.issubset(flow_ids):
            errors.append("architecture coverage references an unknown principal flow")
        for track in coverage.runtime_tracks:
            for surface in track.surfaces:
                for evidence_id in surface.evidence_ids:
                    if evidence_id not in registry:
                        errors.append(
                            f"coverage surface {surface.key} references unknown evidence {evidence_id}"
                        )
        if coverage.architecture_confidence == "high" and (
            coverage.coverage < 0.8 or coverage.graph_coverage < 0.7
        ):
            errors.append("high repository architecture confidence lacks required coverage")

    return list(dict.fromkeys(errors))


def build_unified_professional_analysis(
    *,
    repository: str,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
    legacy_tech_stack: dict | None = None,
    read_files_content: list[dict] | None = None,
    anchor_model: RepositoryAnchorModel | None = None,
    runtime_candidates: Iterable[object] = (),
) -> UnifiedProfessionalAnalysis:
    """Create all Phase 5 outputs from the protected Phase 2–4 models."""
    orientation = _repository_orientation(repository, ir, read_files_content)
    if anchor_model and anchor_model.identity.purpose:
        orientation["description"] = anchor_model.identity.purpose
    if anchor_model and anchor_model.identity.canonical_document_path:
        canonical = next(
            (
                item
                for item in ir.files
                if item.path == anchor_model.identity.canonical_document_path
                and item.read_status == "read"
            ),
            None,
        )
        if canonical:
            orientation["readme"] = canonical
    coverage = build_repository_architecture_coverage(
        ir=ir,
        architecture=architecture,
        graph=graph,
        anchor_model=anchor_model,
        runtime_candidates=runtime_candidates,
    )
    capabilities = _build_capabilities(architecture, ir)
    project_brief = _build_project_brief(
        repository, ir, architecture, capabilities, orientation, coverage
    )
    important_files = _build_important_files(
        ir,
        architecture,
        graph,
        orientation,
        coverage,
        anchor_model,
        runtime_candidates,
    )
    start_here = _build_start_here(
        ir,
        architecture,
        important_files,
        orientation,
        coverage,
        anchor_model,
        runtime_candidates,
    )
    architecture_summary = _build_architecture_summary(
        ir, architecture, graph, coverage
    )
    tech_stack = _build_tech_stack(
        ir, architecture, legacy_tech_stack, read_files_content
    )
    concerns = [
        _build_concern(item, ir, architecture)
        for item in architecture.cross_cutting_concerns
        if item.evidence_ids
    ]
    limitations = _limitations(
        architecture,
        ir,
        coverage,
        anchor_model,
        runtime_candidates,
    )
    questions = _build_questions(
        architecture, capabilities, concerns, limitations, coverage
    )
    sections: dict[str, list[object]] = {
        "project_brief": [project_brief],
        "capabilities": list(capabilities),
        "important_files": list(important_files),
        "start_here": list(start_here),
        "architecture_summary": [architecture_summary],
        "tech_stack": list(tech_stack),
        "cross_cutting_concerns": list(concerns),
        "suggested_questions": list(questions),
    }
    section_confidence = {
        key: _confidence(ir, architecture, records, limitations, key, coverage)
        for key, records in sections.items()
    }
    analysis = UnifiedProfessionalAnalysis(
        profile=architecture.profile,
        repository=repository,
        project_brief=project_brief,
        capabilities=capabilities,
        important_files=important_files,
        start_here=start_here,
        architecture_summary=architecture_summary,
        tech_stack=tech_stack,
        concerns=concerns,
        suggested_questions=questions,
        architecture_coverage=coverage,
        section_confidence=section_confidence,
        limitations=limitations,
    )
    analysis.validation_errors = validate_unified_professional_analysis(
        analysis, ir, architecture, graph
    )
    return analysis


def _evidence_paths(
    evidence_ids: Iterable[str], ir: EvidenceIR, *, limit: int = 4
) -> list[str]:
    paths: list[str] = []
    for evidence_id in evidence_ids:
        record = ir.evidence_registry.get(evidence_id, {})
        candidates = (
            record.get("path"),
            record.get("file"),
            record.get("source_file"),
            record.get("target_file"),
        )
        for path in candidates:
            if path and path not in paths:
                paths.append(path)
                if len(paths) >= limit:
                    return paths
    return paths


def project_project_brief(
    analysis: UnifiedProfessionalAnalysis,
    ir: EvidenceIR,
) -> dict:
    brief = analysis.project_brief
    what_it_does = f"{brief.project_identity} {brief.actual_behavior}".strip()
    what_matters = (
        analysis.architecture_summary.summary
        if analysis.architecture_summary
        else brief.runtime_model
    )
    return {
        "what_it_does": what_it_does,
        "why_it_exists": brief.actual_behavior,
        "who_it_is_for": brief.users_and_triggers,
        "problem_it_solves": brief.actual_behavior,
        "how_it_works": brief.execution_model,
        "what_matters_most": what_matters,
        "most_important_thing": what_matters,
        "confidence": brief.confidence,
        "evidence_files": _evidence_paths(brief.evidence_ids, ir),
    }


def project_important_file_details(
    analysis: UnifiedProfessionalAnalysis,
) -> list[dict]:
    return [
        {
            "path": item.path,
            "reason": item.why_it_matters,
            "signals": [
                f"role:{item.role}",
                *(f"component:{value}" for value in item.component_ids),
                *(f"flow:{value}" for value in item.principal_flow_ids),
                *(f"symbol:{value}" for value in item.important_symbols),
                *(f"evidence:{value}" for value in item.evidence_ids[:4]),
            ],
            "was_read": item.read_status == "read",
            "grounding": "strong" if item.confidence == "high" else "partial",
            "score": item.score,
        }
        for item in analysis.important_files
    ]


def project_start_here(analysis: UnifiedProfessionalAnalysis) -> list[dict]:
    category_map = {
        "overview": "overview",
        "entry_point": "entry_point",
        "core_flow": "core_flow",
        "boundary": "supporting",
    }
    return [
        {
            "order": item.order,
            "path": item.path,
            "reason": item.why_now,
            "what_to_notice": item.what_to_understand,
            "category": category_map.get(item.category, "supporting"),
            "connects_to": list(item.connects_to_next),
            "evidence_strength": (
                "strong" if item.confidence == "high" else "partial"
            ),
        }
        for item in analysis.start_here
    ]


def project_reading_path(analysis: UnifiedProfessionalAnalysis) -> list[dict]:
    return [
        {
            "title": f"{item.order}. {item.path}",
            "description": item.what_to_understand,
            "files": [item.path],
            "reason": item.why_now,
        }
        for item in analysis.start_here
    ]


def project_ai_analysis(analysis: UnifiedProfessionalAnalysis) -> dict:
    brief = analysis.project_brief
    if not analysis.architecture_summary or not analysis.architecture_summary.runtime_unit_ids:
        return {
            "overview": (
                f"{brief.project_identity} The available files do not establish a concrete feature set."
            ),
            "architecture_summary": (
                "Available repository evidence is limited and sparse; no semantic runtime units, components, or principal flows were proven."
            ),
            "main_features": [
                "The available evidence shows no concrete feature set."
            ],
            "suggestions": [item.question for item in analysis.suggested_questions],
            "health_notes": [
                "Low-signal analysis: Wajeez omitted unsupported architecture and capability claims."
            ],
        }
    return {
        "overview": f"{brief.project_identity} {brief.actual_behavior}",
        "architecture_summary": (
            analysis.architecture_summary.summary
            if analysis.architecture_summary
            else brief.runtime_model
        ),
        "main_features": [
            f"{item.name}: {item.description}" for item in analysis.capabilities
        ],
        "suggestions": [item.question for item in analysis.suggested_questions],
        "health_notes": [
            f"{item.subject}: {item.reason}" for item in analysis.limitations
        ],
    }


def project_tech_stack(
    analysis: UnifiedProfessionalAnalysis,
) -> dict[str, list]:
    output: dict[str, list] = {
        "frontend": [],
        "backend": [],
        "database": [],
        "ai": [],
        "languages": [],
        "tools": [],
        "infrastructure": [],
        "testing": [],
        "build_tools": [],
        "developer_tools": [],
        "evidence": [],
    }
    known_categories = set(output) - {"evidence"}
    category_alias = {
        "tool": "tools",
        "developer_tool": "developer_tools",
        "build_tool": "build_tools",
        "language": "languages",
    }
    for item in analysis.tech_stack:
        category = category_alias.get(item.category, item.category)
        if category not in known_categories:
            category = "developer_tools"
        if item.technology not in output[category]:
            output[category].append(item.technology)
        output["evidence"].append(
            {
                "name": item.technology,
                "category": category,
                "evidence_state": "confirmed_implementation",
                "evidence_files": list(
                    _dedupe([*item.used_in, *item.configured_in], limit=4)
                ),
            }
        )
    return output


def _public_evidence_references(
    evidence_ids: Iterable[str],
    ir: EvidenceIR,
    *,
    limit: int = 4,
) -> list[dict]:
    """Project opaque evidence IDs into concise source locations for clients."""
    references: list[dict] = []
    seen: set[tuple] = set()
    for evidence_id in evidence_ids:
        record = ir.evidence_registry.get(evidence_id)
        if not record:
            continue
        record_type = record.get("record_type")
        if record_type == "relationship":
            path = str(record.get("source_file") or "")
            symbol = record.get("source_symbol")
            line = int(record.get("source_line") or 0) or None
            relationship = str(record.get("relationship_type") or "") or None
            target_file = str(record.get("target_file") or "")
            target_symbol = str(record.get("target_symbol") or "")
            external_target = str(record.get("external_target") or "")
            target = external_target or target_file
            if target_file and target_symbol:
                target = f"{target_file}:{target_symbol}"
            direct = bool(record.get("direct", False))
        elif record_type == "symbol":
            path = str(record.get("file") or "")
            symbol = record.get("name")
            line = int(record.get("start_line") or 0) or None
            relationship = None
            target = None
            direct = True
        elif record_type == "file":
            path = str(record.get("path") or "")
            symbol = None
            line = None
            relationship = None
            target = None
            direct = True
        else:
            continue
        if not path:
            continue
        key = (path, symbol, line, relationship, target, direct)
        if key in seen:
            continue
        seen.add(key)
        references.append(
            {
                "path": path,
                "symbol": symbol,
                "line": line,
                "relationship": relationship,
                "target": target,
                "direct": direct,
                "confidence": record.get("confidence", "high"),
            }
        )
        if len(references) >= limit:
            break
    return references


def project_public_professional_analysis(
    analysis: UnifiedProfessionalAnalysis,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
) -> dict:
    """Return the concise Phase 6 client contract without raw Evidence IR IDs."""
    component_names = {
        item.component_id: item.name for item in architecture.components
    }
    interface_names = {
        item.interface_id: item.name for item in architecture.interfaces
    }
    flow_names = {item.flow_id: item.name for item in architecture.principal_flows}
    coverage = analysis.architecture_coverage
    flow_coverage_by_id = {
        item.flow_id: item for item in (coverage.flow_coverage if coverage else ())
    }

    def names(values: Iterable[str], mapping: dict[str, str]) -> list[str]:
        return [mapping[value] for value in _dedupe(values) if value in mapping]

    def evidence(values: Iterable[str], *, limit: int = 4) -> list[dict]:
        return _public_evidence_references(values, ir, limit=limit)

    public_flows = [
        {
            "id": flow.flow_id,
            "name": flow.name,
            "type": flow.type,
            "steps": [
                {
                    "id": step.step_id,
                    "label": step.label,
                    "file": step.file,
                    "symbol": step.symbol,
                    "component_id": step.component_id,
                    "external": step.external,
                }
                for step in flow.steps
            ],
            "transitions": [
                {
                    "source": transition.source_step_id,
                    "target": transition.target_step_id,
                    "relationship": transition.relationship_type,
                    "direct": transition.direct,
                    "confidence": transition.confidence,
                    "evidence": evidence(transition.evidence_ids),
                }
                for transition in flow.transitions
            ],
            "completeness": flow.completeness,
            "transition_correctness": (
                flow_coverage_by_id[flow.flow_id].transition_correctness
                if flow.flow_id in flow_coverage_by_id else 0.0
            ),
            "repository_importance": (
                flow_coverage_by_id[flow.flow_id].repository_importance
                if flow.flow_id in flow_coverage_by_id else 0.0
            ),
            "repository_coverage": (
                flow_coverage_by_id[flow.flow_id].repository_coverage
                if flow.flow_id in flow_coverage_by_id else 0.0
            ),
            "confidence": flow.confidence,
            "limitations": list(flow.missing_evidence),
        }
        for flow in architecture.principal_flows[:3]
    ]

    architecture_summary = analysis.architecture_summary
    public_architecture_summary = {
        "summary": architecture_summary.summary if architecture_summary else "",
        "runtime_units": [
            {
                "id": unit.unit_id,
                "name": unit.name,
                "type": unit.type,
                "responsibility": unit.responsibility,
                "entry_points": list(unit.entry_points),
                "component_ids": list(unit.owned_component_ids),
                "confidence": unit.confidence,
                "evidence": evidence(unit.evidence_ids),
            }
            for unit in architecture.runtime_units
        ],
        "components": [
            {
                "id": component.component_id,
                "name": component.name,
                "type": component.type,
                "responsibility": component.responsibility,
                "runtime_unit_ids": list(component.runtime_unit_ids),
                "files": list(component.files),
                "symbols": list(component.symbols),
                "confidence": component.confidence,
                "evidence": evidence(component.evidence_ids),
            }
            for component in architecture.components
        ],
        "interfaces": [
            {
                "id": interface.interface_id,
                "name": interface.name,
                "type": interface.type,
                "trigger": interface.trigger,
                "method": interface.method,
                "path": interface.path,
                "handler_file": interface.handler_file,
                "handler_symbol": interface.handler_symbol,
                "runtime_unit_id": interface.runtime_unit_id,
                "component_id": interface.component_id,
                "confidence": interface.confidence,
                "evidence": evidence(interface.evidence_ids),
            }
            for interface in architecture.interfaces
        ],
        "principal_flows": public_flows,
        "concern_ids": (
            list(architecture_summary.concern_ids)
            if architecture_summary
            else []
        ),
        "confidence": (
            architecture_summary.confidence if architecture_summary else "low"
        ),
        "repository_coverage": coverage.coverage if coverage else 0.0,
        "expected_surfaces": list(coverage.applicable_surfaces) if coverage else [],
        "verified_surfaces": list(coverage.verified_surfaces) if coverage else [],
        "missing_surfaces": list(coverage.missing_surfaces) if coverage else [],
        "evidence": (
            evidence(architecture_summary.evidence_ids)
            if architecture_summary
            else []
        ),
    }

    graph_limitations = [
        {
            "subject": str(item.get("subject") or "Architecture evidence"),
            "reason": str(item.get("reason") or "Evidence is unavailable."),
            "related_paths": list(item.get("related_paths") or []),
            "affected_sections": ["architecture_graph"],
        }
        for item in graph.missing_architecture_evidence
    ]
    public_graph = {
        "nodes": [
            {
                "id": node.node_id,
                "type": node.type,
                "label": node.label,
                "responsibility": node.responsibility,
                "owned_files": list(node.owned_files),
                "owned_symbols": list(node.owned_symbols),
                "runtime_unit_id": node.runtime_unit_id,
                "group_ids": list(node.group_ids),
                "principal_flow_ids": list(node.principal_flow_ids),
                "confidence": node.confidence,
                "evidence": evidence(node.evidence_ids),
            }
            for node in graph.nodes
        ],
        "edges": [
            {
                "id": edge.edge_id,
                "source": edge.source_node_id,
                "target": edge.target_node_id,
                "relationship": edge.relationship_type,
                "label": edge.label,
                "principal_flow_ids": list(edge.principal_flow_ids),
                "direct": edge.direct,
                "confidence": edge.confidence,
                "evidence": evidence(edge.evidence_ids),
            }
            for edge in graph.edges
        ],
        "groups": [
            {
                "id": group.group_id,
                "type": group.type,
                "label": group.label,
                "runtime_unit_id": group.runtime_unit_id,
                "node_ids": list(group.node_ids),
                "confidence": group.confidence,
            }
            for group in graph.groups
        ],
        "principal_flows": [
            {
                "id": flow.flow_id,
                "name": flow.name,
                "node_ids": list(flow.node_ids),
                "edge_ids": list(flow.edge_ids),
                "coverage": flow.coverage,
                "confidence": flow.confidence,
            }
            for flow in graph.principal_flows[:3]
        ],
        "disconnected_valid_component_ids": list(
            graph.disconnected_valid_component_ids
        ),
        "limitations": graph_limitations,
        "repository_coverage": coverage.graph_coverage if coverage else 0.0,
        "repository_confidence": (
            coverage.architecture_confidence if coverage else "low"
        ),
        "expected_surfaces": list(coverage.applicable_surfaces) if coverage else [],
        "verified_surfaces": list(coverage.verified_surfaces) if coverage else [],
        "missing_surfaces": list(coverage.missing_surfaces) if coverage else [],
    }

    public_limitations = [
        {
            "subject": item.subject,
            "reason": item.reason,
            "related_paths": list(item.related_paths),
            "affected_sections": list(item.affected_sections),
        }
        for item in analysis.limitations
    ]
    section_confidence = {
        key: {
            "level": value.level,
            "limitations": list(value.limitations),
            "evidence_confidence": value.evidence_confidence,
            "component_confidence": value.component_confidence,
            "repository_architecture_confidence": value.repository_architecture_confidence,
            "repository_coverage": value.repository_coverage,
        }
        for key, value in analysis.section_confidence.items()
    }
    confidence_rank = {"low": 0, "medium": 1, "high": 2}
    protected_levels = [
        section_confidence[key]["level"]
        for key in ("project_brief", "architecture_summary", "important_files")
        if key in section_confidence
    ]
    overall_confidence = min(
        protected_levels or [analysis.project_brief.confidence],
        key=lambda value: confidence_rank[value],
    )

    public_coverage = {
        "identity": coverage.identity if coverage else "",
        "project_kind": coverage.project_kind if coverage else "unknown",
        "coverage": coverage.coverage if coverage else 0.0,
        "graph_coverage": coverage.graph_coverage if coverage else 0.0,
        "evidence_confidence": coverage.evidence_confidence if coverage else "low",
        "component_confidence": coverage.component_confidence if coverage else "low",
        "repository_architecture_confidence": (
            coverage.architecture_confidence if coverage else "low"
        ),
        "expected_surfaces": list(coverage.applicable_surfaces) if coverage else [],
        "verified_surfaces": list(coverage.verified_surfaces) if coverage else [],
        "missing_surfaces": list(coverage.missing_surfaces) if coverage else [],
        "runtime_tracks": [
            {
                "runtime_id": track.runtime_id,
                "runtime_type": track.runtime_type,
                "supported_deep_analysis": track.supported_deep_analysis,
                "anchor_paths": list(track.anchor_paths),
                "coverage": track.coverage,
                "evidence_confidence": track.evidence_confidence,
                "component_confidence": track.component_confidence,
                "architecture_confidence": track.architecture_confidence,
                "surfaces": [
                    {
                        "key": surface.key,
                        "label": surface.label,
                        "applicable": surface.applicable,
                        "verified": surface.verified,
                        "status": surface.status,
                        "expectation_basis": surface.expectation_basis,
                        "verification_basis": surface.verification_basis,
                        "related_paths": list(surface.related_paths),
                    }
                    for surface in track.surfaces
                ],
            }
            for track in (coverage.runtime_tracks if coverage else ())
        ],
    }

    return {
        "profile": analysis.profile,
        "repository": analysis.repository,
        "project_brief": {
            "identity": analysis.project_brief.project_identity,
            "behavior": analysis.project_brief.actual_behavior,
            "users_and_triggers": analysis.project_brief.users_and_triggers,
            "runtime_model": analysis.project_brief.runtime_model,
            "execution_model": analysis.project_brief.execution_model,
            "confidence": analysis.project_brief.confidence,
            "evidence": evidence(analysis.project_brief.evidence_ids),
        },
        "capabilities": [
            {
                "id": item.capability_id,
                "name": item.name,
                "description": item.description,
                "components": names(item.owning_component_ids, component_names),
                "entry_points": list(item.entry_paths),
                "interfaces": names(item.interface_ids, interface_names),
                "principal_flow": flow_names.get(item.principal_flow_id or ""),
                "confidence": item.confidence,
                "evidence": evidence(item.evidence_ids),
            }
            for item in analysis.capabilities
        ],
        "important_files": [
            {
                "path": item.path,
                "role": item.role,
                "why_it_matters": item.why_it_matters,
                "important_symbols": list(item.important_symbols),
                "components": names(item.component_ids, component_names),
                "principal_flows": names(item.principal_flow_ids, flow_names),
                "read_status": item.read_status,
                "confidence": item.confidence,
                "evidence": evidence(item.evidence_ids),
            }
            for item in analysis.important_files
        ],
        "reading_plan": [
            {
                "order": item.order,
                "path": item.path,
                "why_now": item.why_now,
                "what_to_understand": item.what_to_understand,
                "connects_to_next": list(item.connects_to_next),
                "category": item.category,
                "principal_flows": names(item.principal_flow_ids, flow_names),
                "confidence": item.confidence,
                "evidence": evidence(item.evidence_ids),
            }
            for item in analysis.start_here
        ],
        "architecture_summary": public_architecture_summary,
        "architecture_graph": public_graph,
        "architecture_coverage": public_coverage,
        "technology_roles": [
            {
                "id": item.technology_id,
                "technology": item.technology,
                "category": item.category,
                "repository_role": item.repository_role,
                "configured_in": list(item.configured_in),
                "used_in": list(item.used_in),
                "components": names(item.component_ids, component_names),
                "confidence": item.confidence,
                "evidence": evidence(item.implementation_evidence_ids),
            }
            for item in analysis.tech_stack
        ],
        "concerns": [
            {
                "id": item.concern_id,
                "type": item.type,
                "mechanism": item.mechanism,
                "owning_components": names(
                    item.owning_component_ids, component_names
                ),
                "consumers": names(item.consumer_component_ids, component_names),
                "interfaces": names(item.interface_ids, interface_names),
                "principal_flows": names(item.principal_flow_ids, flow_names),
                "details": item.details,
                "confidence": item.confidence,
                "evidence": evidence(item.evidence_ids),
            }
            for item in analysis.concerns
        ],
        "confidence": overall_confidence,
        "section_confidence": section_confidence,
        "limitations": public_limitations,
        "suggested_questions": [
            {
                "id": item.question_id,
                "question": item.question,
                "basis": item.basis_type,
                "confidence": item.confidence,
            }
            for item in analysis.suggested_questions
        ],
    }


def unified_analysis_summary(analysis: UnifiedProfessionalAnalysis) -> dict:
    all_records: list[object] = [
        analysis.project_brief,
        *analysis.capabilities,
        *analysis.important_files,
        *analysis.start_here,
        *analysis.tech_stack,
        *analysis.concerns,
        *analysis.suggested_questions,
    ]
    if analysis.architecture_summary:
        all_records.append(analysis.architecture_summary)
    evidence_ids = _dedupe(
        evidence
        for item in all_records
        for evidence in getattr(
            item,
            "implementation_evidence_ids",
            getattr(item, "evidence_ids", ()),
        )
    )
    return {
        "capability_count": len(analysis.capabilities),
        "important_file_count": len(analysis.important_files),
        "start_here_count": len(analysis.start_here),
        "technology_count": len(analysis.tech_stack),
        "concern_count": len(analysis.concerns),
        "suggested_question_count": len(analysis.suggested_questions),
        "evidence_id_count": len(evidence_ids),
        "unsupported_claim_count": len(analysis.validation_errors),
        "limitation_count": len(analysis.limitations),
        "repository_architecture_coverage": (
            analysis.architecture_coverage.coverage
            if analysis.architecture_coverage else 0.0
        ),
        "graph_repository_coverage": (
            analysis.architecture_coverage.graph_coverage
            if analysis.architecture_coverage else 0.0
        ),
        "repository_architecture_confidence": (
            analysis.architecture_coverage.architecture_confidence
            if analysis.architecture_coverage else "low"
        ),
        "section_confidence": {
            key: value.level for key, value in analysis.section_confidence.items()
        },
    }
