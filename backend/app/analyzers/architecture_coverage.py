"""Coverage-aware assessment of verified repository architecture.

The assessor is intentionally downstream of Phase 7G semantic contracts and
Phase 7H anchors.  It classifies how much of the primary architecture was
reached, but never promotes an unresolved relationship or invents a component.
Documentation may establish expected importance only.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any, Iterable

from app.analyzers.architecture_coverage_models import (
    ArchitectureSurfaceCoverage,
    PrincipalFlowCoverage,
    RepositoryArchitectureCoverage,
    RuntimeArchitectureCoverage,
)
from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_architecture_graph_models import EvidenceArchitectureGraph
from app.analyzers.evidence_ir_models import EvidenceIR
from app.analyzers.repository_anchors import RepositoryAnchorModel
from app.analyzers.semantic_architecture_models import PrincipalFlow, SemanticArchitecture


SURFACE_LABELS = {
    "identity": "repository identity",
    "runtime": "primary runtime/package",
    "anchor": "primary public/runtime anchor",
    "anchor_implementation": "anchor implementation",
    "downstream_component": "downstream semantic component",
    "core_layer": "core domain/service/runtime layer",
    "data": "data/persistence boundary",
    "authentication": "authentication/authorization boundary",
    "configuration": "configuration/environment boundary",
    "external_service": "external-service boundary",
    "secondary_runtime": "secondary product-critical runtime",
}

_CORE_COMPONENT_TYPES = {
    "service_domain", "runtime_subsystem", "plugin_system", "data_access",
    "public_library_api", "server", "cli", "core_runtime",
}
_BOUNDARY_COMPONENT_TYPES = {
    "data": {"data_access", "models_schema", "database", "storage"},
    "authentication": {"authentication", "authorization"},
    "configuration": {"configuration"},
    "external_service": {"external_integration", "external_service"},
}
_BOUNDARY_RELATIONSHIP_TYPES = {
    "data": {"database_query", "database_read", "database_write"},
    "authentication": {"auth_dependency", "auth_usage", "authorization"},
    "configuration": {"config_read", "environment_read"},
    "external_service": {
        "external_api_call", "http_request", "delegates_to_native_runtime",
    },
}
_ROLE_EXPECTATIONS = {
    "data": {"models_schemas_data_database"},
    "authentication": {"authentication"},
    "configuration": {"configuration_environment"},
    "external_service": {"external_service_client_integrations"},
}
_DATA_IDENTITY_TERMS = {
    "commerce", "database", "data platform", "scheduling", "survey",
    "ticket", "workflow", "orchestration", "cms",
}
_AUTH_IDENTITY_TERMS = {
    "account", "authentication", "commerce", "login", "scheduling",
    "survey", "ticket",
}
_EXTERNAL_IDENTITY_TERMS = {
    "billing", "commerce", "integration", "payment", "payments",
}
_APPLICATION_KINDS = {
    "application", "backend", "cli", "platform", "server", "service",
    "web application", "web platform",
}


def _value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _dedupe(values: Iterable[str | None]) -> tuple[str, ...]:
    output: list[str] = []
    for value in values:
        if value and value not in output:
            output.append(value)
    return tuple(output)


def _runtime_owns_path(path: str | None, runtime_id: str, root: str) -> bool:
    normalized = normalize_repo_path(path)
    if not normalized:
        return False
    if root in {"", "."}:
        return True
    root = normalize_repo_path(root)
    return normalized == root or normalized.startswith(f"{root}/")


def _confidence_for_ratio(value: float, *, high: float = 0.8, medium: float = 0.5) -> str:
    if value >= high:
        return "high"
    if value >= medium:
        return "medium"
    return "low"


def _surface(
    key: str,
    *,
    applicable: bool,
    verified: bool,
    expectation_basis: str,
    verification_basis: str = "",
    related_paths: Iterable[str | None] = (),
    evidence_ids: Iterable[str | None] = (),
) -> ArchitectureSurfaceCoverage:
    verified = bool(applicable and verified)
    return ArchitectureSurfaceCoverage(
        key=key,
        label=SURFACE_LABELS[key],
        applicable=applicable,
        verified=verified,
        status="verified" if verified else "missing" if applicable else "not_applicable",
        expectation_basis=expectation_basis,
        verification_basis=verification_basis,
        related_paths=_dedupe(related_paths),
        evidence_ids=_dedupe(evidence_ids),
    )


def _expectations(
    identity_text: str,
    project_kind: str,
    runtime_type: str,
    runtime_files: list,
    verified_component_types: set[str],
    verified_relationship_types: set[str],
) -> dict[str, tuple[bool, str]]:
    text = identity_text.lower()
    roles = {item.detected_role for item in runtime_files}
    output: dict[str, tuple[bool, str]] = {}
    for key in ("data", "authentication", "configuration", "external_service"):
        component_signal = bool(verified_component_types.intersection(_BOUNDARY_COMPONENT_TYPES[key]))
        relationship_signal = bool(verified_relationship_types.intersection(_BOUNDARY_RELATIONSHIP_TYPES[key]))
        role_signal = bool(roles.intersection(_ROLE_EXPECTATIONS[key]))
        identity_signal = False
        if key == "data":
            identity_signal = any(term in text for term in _DATA_IDENTITY_TERMS)
        elif key == "authentication":
            identity_signal = any(term in text for term in _AUTH_IDENTITY_TERMS)
        elif key == "external_service":
            identity_signal = any(term in text for term in _EXTERNAL_IDENTITY_TERMS)
        elif key == "configuration":
            identity_signal = (
                project_kind.lower() in _APPLICATION_KINDS
                or any(term in runtime_type.lower() for term in ("application", "cli", "server", "worker"))
            )
        applicable = component_signal or relationship_signal or role_signal or identity_signal
        bases: list[str] = []
        if component_signal or relationship_signal:
            bases.append("verified semantic evidence")
        if role_signal:
            bases.append("selected primary-runtime role evidence")
        if identity_signal:
            bases.append("repository identity indicates this architectural surface is important")
        output[key] = (applicable, "; ".join(bases) if bases else "not indicated by repository evidence")
    return output


def _flow_surface_keys(
    flow: PrincipalFlow,
    architecture: SemanticArchitecture,
    ir: EvidenceIR,
    anchor_paths: set[str],
    implementation_paths: set[str],
) -> set[str]:
    component_by_id = {item.component_id: item for item in architecture.components}
    relationships = {item.evidence_id: item for item in ir.relationships}
    step_paths = {normalize_repo_path(step.file) for step in flow.steps if step.file}
    component_types = {
        component_by_id[step.component_id].type
        for step in flow.steps
        if step.component_id in component_by_id
    }
    relationship_types = {
        relationships[evidence_id].relationship_type
        for transition in flow.transitions
        for evidence_id in transition.evidence_ids
        if evidence_id in relationships
    }
    keys = {"identity", "runtime"}
    if step_paths.intersection(anchor_paths):
        keys.add("anchor")
    if step_paths.intersection(implementation_paths):
        keys.add("anchor_implementation")
    if len(component_types) >= 2 or len(step_paths - anchor_paths) >= 1:
        keys.add("downstream_component")
    if component_types.intersection(_CORE_COMPONENT_TYPES):
        keys.add("core_layer")
    for key in _BOUNDARY_COMPONENT_TYPES:
        if component_types.intersection(_BOUNDARY_COMPONENT_TYPES[key]) or relationship_types.intersection(_BOUNDARY_RELATIONSHIP_TYPES[key]):
            keys.add(key)
    return keys


def build_repository_architecture_coverage(
    *,
    ir: EvidenceIR,
    architecture: SemanticArchitecture,
    graph: EvidenceArchitectureGraph,
    anchor_model: RepositoryAnchorModel | None = None,
    runtime_candidates: Iterable[Any] = (),
) -> RepositoryArchitectureCoverage:
    """Assess primary-architecture coverage without creating architecture."""
    runtimes = [item for item in runtime_candidates if bool(_value(item, "primary", False))]
    if not runtimes:
        runtime_ids = _dedupe(
            item.runtime_id for item in ir.files if item.primary_anchor and item.runtime_id
        ) or ("repository",)
        runtimes = [
            {"runtime_id": value, "root": ".", "type": "repository", "primary": True}
            for value in runtime_ids
        ]

    identity = anchor_model.identity if anchor_model else None
    identity_name = identity.project_name if identity else ""
    identity_purpose = identity.purpose if identity else ""
    project_kind = identity.project_kind if identity else "unknown"
    identity_known = bool(identity and identity.confidence != "low" and identity.source_paths)
    identity_evidence = {
        item.file_id
        for item in ir.files
        if identity and item.path in identity.source_paths
    }
    relationship_by_id = {item.evidence_id: item for item in ir.relationships}
    file_by_path = {item.path: item for item in ir.files}
    component_by_id = {item.component_id: item for item in architecture.components}
    primary_count = len(runtimes)
    tracks: list[RuntimeArchitectureCoverage] = []
    flow_records: dict[str, PrincipalFlowCoverage] = {}

    for runtime in runtimes:
        runtime_id = str(_value(runtime, "runtime_id", "repository"))
        runtime_root = str(_value(runtime, "root", ".") or ".")
        runtime_type = str(_value(runtime, "type", _value(runtime, "runtime_type", "repository")) or "repository")
        unowned_primary_anchor_paths = {
            item.path for item in (anchor_model.anchors if anchor_model else ())
            if item.primary and not item.runtime_id and primary_count == 1
        }
        runtime_files = [
            item for item in ir.files
            if item.runtime_id == runtime_id
            or _runtime_owns_path(item.path, runtime_id, runtime_root)
            or item.path in unowned_primary_anchor_paths
        ]
        runtime_languages = {item.language for item in runtime_files}
        supported_languages = {
            item.language for item in ir.language_capabilities
            if item.professional_architecture_support
        }
        runtime_file_ids = {item.file_id for item in runtime_files}
        non_auxiliary_file_ids = {
            item.file_id for item in runtime_files
            if item.runtime_priority != "auxiliary"
        }
        supported_primary = {
            item.language for item in ir.language_capabilities
            if item.primary
            and item.professional_architecture_support
            and set(item.evidence_file_ids).intersection(non_auxiliary_file_ids)
        }
        unsupported_primary = {
            item.language for item in ir.language_capabilities
            if item.primary
            and not item.professional_architecture_support
            and set(item.evidence_file_ids).intersection(runtime_file_ids)
        }
        # Primary-language capability wins over auxiliary tooling.  A Go/Rust
        # product with selected TypeScript build files must remain fail-closed.
        supported_deep = bool(supported_primary) if unsupported_primary else bool(
            runtime_languages.intersection(supported_languages)
        )
        anchors = [
            item for item in (anchor_model.anchors if anchor_model else ())
            if item.primary and (
                item.runtime_id == runtime_id
                or _runtime_owns_path(item.path, runtime_id, runtime_root)
                or (not item.runtime_id and primary_count == 1)
            )
        ]
        if not anchors:
            anchor_paths = {item.path for item in runtime_files if item.primary_anchor}
            implementation_paths = {
                item.path for item in runtime_files if item.anchor_distance == 1
            }
            anchor_evidence = {item.file_id for item in runtime_files if item.primary_anchor}
        else:
            anchor_paths = {item.path for item in anchors}
            implementation_paths = {path for item in anchors for path in item.implementation_targets}
            anchor_evidence = {
                file_by_path[path].file_id for path in anchor_paths if path in file_by_path
            }
        read_paths = {item.path for item in runtime_files if item.read_status == "read"}
        implementation_read = bool(implementation_paths.intersection(read_paths))
        aligned_paths = anchor_paths | implementation_paths | {
            item.path for item in runtime_files
            if item.anchor_source_path in anchor_paths and item.anchor_distance is not None
        }
        runtime_components = [
            item for item in architecture.components
            if set(item.files).intersection(read_paths)
        ]
        aligned_components = [
            item for item in runtime_components
            if set(item.files).intersection(aligned_paths)
            or any(
                flow.steps and normalize_repo_path(flow.steps[0].file) in aligned_paths
                and any(step.component_id == item.component_id for step in flow.steps)
                for flow in architecture.principal_flows
            )
        ]
        component_types = {item.type for item in aligned_components}
        component_evidence = {evidence for item in aligned_components for evidence in item.evidence_ids}
        runtime_relationships = [
            item for item in ir.relationships
            if item.semantic_state == "semantically_verified"
            and (
                item.source_file in read_paths
                or bool(item.target_file and item.target_file in read_paths)
            )
        ]
        aligned_evidence_ids = {
            evidence
            for flow in architecture.principal_flows
            if flow.steps and normalize_repo_path(flow.steps[0].file) in aligned_paths
            for evidence in flow.evidence_ids
        }
        aligned_relationships = [
            item for item in runtime_relationships
            if item.evidence_id in aligned_evidence_ids
            or item.source_file in aligned_paths
            or bool(item.target_file and item.target_file in aligned_paths)
        ]
        relationship_types = {item.relationship_type for item in aligned_relationships}
        expectations = _expectations(
            f"{identity_name} {identity_purpose}", project_kind, runtime_type,
            runtime_files, component_types, relationship_types,
        )
        primary_manifest_files = [
            item for item in runtime_files
            if item.detected_role in {"manifest", "workspace"}
            or PurePosixPath(item.path).name.lower() in {"package.json", "pyproject.toml", "cargo.toml", "go.mod"}
        ]
        downstream_components = [
            item for item in aligned_components
            if not set(item.files).issubset(anchor_paths)
        ]
        core_components = [
            item for item in downstream_components if item.type in _CORE_COMPONENT_TYPES
        ]
        surfaces: list[ArchitectureSurfaceCoverage] = [
            _surface(
                "identity", applicable=True, verified=identity_known,
                expectation_basis="repository identity is required for every analysis",
                verification_basis="canonical repository identity sources were resolved" if identity_known else "no canonical identity source was verified",
                related_paths=(identity.source_paths if identity else ()), evidence_ids=identity_evidence,
            ),
            _surface(
                "runtime", applicable=True, verified=bool(primary_manifest_files or runtime_files),
                expectation_basis="a primary runtime/package is required for architecture coverage",
                verification_basis="primary runtime metadata and selected files agree" if (primary_manifest_files or runtime_files) else "no primary runtime evidence was selected",
                related_paths=(item.path for item in primary_manifest_files),
                evidence_ids=(item.file_id for item in primary_manifest_files),
            ),
            _surface(
                "anchor", applicable=True, verified=bool(anchor_paths),
                expectation_basis="Phase 7H requires a structural public/runtime anchor",
                verification_basis="structurally verified primary anchor" if anchor_paths else "no primary public/runtime anchor was verified",
                related_paths=anchor_paths, evidence_ids=anchor_evidence,
            ),
            _surface(
                "anchor_implementation", applicable=supported_deep, verified=implementation_read,
                expectation_basis="supported primary anchors should be traced to their immediate implementation",
                verification_basis="an immediate internal implementation target was read" if implementation_read else "the immediate implementation was not reached",
                related_paths=implementation_paths,
                evidence_ids=(file_by_path[path].file_id for path in implementation_paths if path in file_by_path),
            ),
            _surface(
                "downstream_component", applicable=supported_deep, verified=bool(downstream_components),
                expectation_basis="professional architecture requires downstream semantic reach",
                verification_basis="anchor-aligned semantic component evidence was reached" if downstream_components else "no anchor-aligned downstream semantic component was reached",
                related_paths=(path for item in downstream_components for path in item.files),
                evidence_ids=(evidence for item in downstream_components for evidence in item.evidence_ids),
            ),
            _surface(
                "core_layer", applicable=supported_deep, verified=bool(core_components),
                expectation_basis="the primary core/domain/runtime layer is required for repository-level understanding",
                verification_basis="anchor-aligned core component evidence was reached" if core_components else "the verified path did not reach a core service/domain/runtime component",
                related_paths=(path for item in core_components for path in item.files),
                evidence_ids=(evidence for item in core_components for evidence in item.evidence_ids),
            ),
        ]
        for key in ("data", "authentication", "configuration", "external_service"):
            applicable, expectation_basis = expectations[key]
            expectation_files = [
                item for item in runtime_files
                if item.detected_role in _ROLE_EXPECTATIONS[key]
            ]
            boundary_components = [
                item for item in aligned_components
                if item.type in _BOUNDARY_COMPONENT_TYPES[key]
            ]
            boundary_relationships = [
                item for item in aligned_relationships
                if item.relationship_type in _BOUNDARY_RELATIONSHIP_TYPES[key]
            ]
            verified = bool(boundary_components or boundary_relationships)
            surfaces.append(
                _surface(
                    key, applicable=applicable, verified=verified,
                    expectation_basis=expectation_basis,
                    verification_basis=(
                        "semantically verified anchor-aligned boundary evidence was reached"
                        if verified else "this applicable boundary was not reached from the primary anchor"
                    ),
                    related_paths=(
                        [path for item in boundary_components for path in item.files]
                        + [item.path for item in expectation_files]
                        + list(anchor_paths)
                    ),
                    evidence_ids=(
                        [evidence for item in boundary_components for evidence in item.evidence_ids]
                        + [item.evidence_id for item in boundary_relationships]
                        + [item.file_id for item in expectation_files]
                        + list(identity_evidence)
                        + list(anchor_evidence)
                    ),
                )
            )
        surfaces.append(
            _surface(
                "secondary_runtime", applicable=primary_count > 1,
                verified=primary_count > 1,
                expectation_basis="multiple product-critical primary runtimes were identified" if primary_count > 1 else "no secondary product-critical runtime was indicated",
                verification_basis="each primary runtime has its own coverage track" if primary_count > 1 else "",
            )
        )
        applicable = [item for item in surfaces if item.applicable]
        verified = [item for item in applicable if item.verified]
        coverage = len(verified) / max(1, len(applicable))
        relationship_evidence = [
            item for item in aligned_relationships if item.evidence_id in aligned_evidence_ids
        ]
        evidence_confidence = (
            "high" if relationship_evidence and all(
                item.direct and item.confidence == "high" and item.semantic_state == "semantically_verified"
                for item in relationship_evidence
            ) else "medium" if anchor_paths or component_evidence else "low"
        )
        component_ratio = (
            sum(bool(set(item.evidence_ids).intersection(ir.evidence_registry)) for item in aligned_components)
            / max(1, len(aligned_components))
        )
        component_confidence = (
            _confidence_for_ratio(component_ratio) if aligned_components else "low"
        )
        base_verified = all(
            next(item for item in surfaces if item.key == key).verified
            for key in ("identity", "runtime", "anchor")
        )
        meaningful_reach = bool(downstream_components and core_components)
        applicable_boundaries = [
            item for item in surfaces
            if item.key in {"data", "authentication", "configuration", "external_service"}
            and item.applicable
        ]
        applicable_boundaries_covered = all(
            item.verified for item in applicable_boundaries
        )
        architecture_confidence = (
            "low" if not supported_deep
            else "high" if (
                coverage >= 0.8
                and base_verified
                and meaningful_reach
                and applicable_boundaries_covered
            )
            else "medium" if coverage >= 0.55 and base_verified and bool(downstream_components)
            else "low"
        )
        track = RuntimeArchitectureCoverage(
            runtime_id=runtime_id,
            runtime_type=runtime_type,
            primary=True,
            supported_deep_analysis=supported_deep,
            anchor_paths=tuple(sorted(anchor_paths)),
            surfaces=tuple(surfaces),
            applicable_surface_count=len(applicable),
            verified_surface_count=len(verified),
            coverage=round(coverage, 4),
            evidence_confidence=evidence_confidence,
            component_confidence=component_confidence,
            architecture_confidence=architecture_confidence,
        )
        tracks.append(track)

        applicable_keys = {item.key for item in applicable}
        for flow in architecture.principal_flows:
            if flow.flow_id in flow_records:
                continue
            start_path = normalize_repo_path(flow.steps[0].file) if flow.steps else ""
            anchor_aligned = start_path in aligned_paths
            if not anchor_aligned:
                continue
            covered_keys = _flow_surface_keys(
                flow, architecture, ir, anchor_paths, implementation_paths
            ).intersection(applicable_keys)
            transition_evidence = [
                relationship_by_id[evidence]
                for transition in flow.transitions
                for evidence in transition.evidence_ids
                if evidence in relationship_by_id
            ]
            transition_correctness = (
                sum(
                    item.direct and item.semantic_state == "semantically_verified"
                    for item in transition_evidence
                ) / len(transition_evidence)
                if transition_evidence else (1.0 if not flow.transitions else 0.0)
            )
            boundary_count = len(covered_keys.intersection({"data", "authentication", "configuration", "external_service"}))
            repository_importance = min(
                1.0,
                0.45 + (0.2 if anchor_aligned else 0.0)
                + min(0.2, max(0, len(flow.steps) - 1) * 0.05)
                + min(0.15, boundary_count * 0.05),
            )
            flow_records[flow.flow_id] = PrincipalFlowCoverage(
                flow_id=flow.flow_id,
                transition_correctness=round(transition_correctness, 4),
                local_completeness=round(flow.completeness, 4),
                repository_importance=round(repository_importance, 4),
                repository_coverage=round(len(covered_keys) / max(1, len(applicable_keys)), 4),
                primary_runtime_id=runtime_id,
                anchor_aligned=anchor_aligned,
                covered_surfaces=tuple(sorted(covered_keys)),
                missing_surfaces=tuple(sorted(applicable_keys - covered_keys)),
            )

    # Preserve a diagnostic for any flow that Phase 7H correctly left out of a
    # primary runtime track; it receives zero repository importance rather than
    # being silently treated as repository-principal.
    for flow in architecture.principal_flows:
        if flow.flow_id not in flow_records:
            flow_records[flow.flow_id] = PrincipalFlowCoverage(
                flow_id=flow.flow_id,
                transition_correctness=1.0 if not flow.transitions else 0.0,
                local_completeness=round(flow.completeness, 4),
                repository_importance=0.0,
                repository_coverage=0.0,
                primary_runtime_id=None,
                anchor_aligned=False,
                covered_surfaces=(),
                missing_surfaces=(),
            )

    applicable_keys = set().union(*(
        {item.key for item in track.surfaces if item.applicable} for track in tracks
    )) if tracks else set()
    verified_keys = set().union(*(
        {item.key for item in track.surfaces if item.verified} for track in tracks
    )) if tracks else set()
    total_applicable = sum(item.applicable_surface_count for item in tracks)
    total_verified = sum(item.verified_surface_count for item in tracks)
    coverage = total_verified / max(1, total_applicable)

    graph_component_ids = {
        value for node in graph.nodes for value in node.principal_flow_ids
    }
    graph_files = {path for node in graph.nodes for path in node.owned_files}
    graph_types = {node.type for node in graph.nodes}
    graph_relationships = {edge.relationship_type for edge in graph.edges}
    graph_surface_keys: set[str] = set()
    if graph.nodes:
        graph_surface_keys.add("runtime")
    anchor_paths_all = {path for track in tracks for path in track.anchor_paths}
    if graph_files.intersection(anchor_paths_all):
        graph_surface_keys.add("anchor")
    if graph_files - anchor_paths_all:
        graph_surface_keys.add("downstream_component")
    if graph_types.intersection(_CORE_COMPONENT_TYPES):
        graph_surface_keys.add("core_layer")
    for key in _BOUNDARY_COMPONENT_TYPES:
        if graph_types.intersection(_BOUNDARY_COMPONENT_TYPES[key]) or graph_relationships.intersection(_BOUNDARY_RELATIONSHIP_TYPES[key]):
            graph_surface_keys.add(key)
    graph_expected = applicable_keys.intersection({
        "runtime", "anchor", "downstream_component", "core_layer", "data",
        "authentication", "configuration", "external_service", "secondary_runtime",
    })
    graph_coverage = len(
        graph_surface_keys.intersection(graph_expected).intersection(verified_keys)
    ) / max(1, len(graph_expected))

    evidence_rank = {"low": 0, "medium": 1, "high": 2}
    confidence_from_rank = {0: "low", 1: "medium", 2: "high"}
    evidence_confidence = confidence_from_rank[min(
        (evidence_rank[item.evidence_confidence] for item in tracks), default=0
    )]
    component_confidence = confidence_from_rank[min(
        (evidence_rank[item.component_confidence] for item in tracks), default=0
    )]
    architecture_confidence = confidence_from_rank[min(
        (evidence_rank[item.architecture_confidence] for item in tracks), default=0
    )]
    if architecture_confidence == "high" and graph_coverage < 0.7:
        architecture_confidence = "medium"
    diagnostics = [
        f"Verified {total_verified} of {total_applicable} applicable primary-runtime architecture surfaces.",
        f"Graph represents {graph_coverage:.0%} of graph-applicable primary surfaces.",
    ]
    unsupported_tracks = [item.runtime_id for item in tracks if not item.supported_deep_analysis]
    if unsupported_tracks:
        diagnostics.append(
            "Deep semantic architecture is unavailable for primary runtime(s): "
            + ", ".join(unsupported_tracks)
            + "."
        )
    return RepositoryArchitectureCoverage(
        identity=identity_name,
        project_kind=project_kind,
        runtime_tracks=tuple(tracks),
        flow_coverage=tuple(
            flow_records[item.flow_id] for item in architecture.principal_flows
            if item.flow_id in flow_records
        ),
        applicable_surfaces=tuple(sorted(applicable_keys)),
        verified_surfaces=tuple(sorted(verified_keys)),
        missing_surfaces=tuple(sorted(applicable_keys - verified_keys)),
        coverage=round(coverage, 4),
        graph_coverage=round(graph_coverage, 4),
        evidence_confidence=evidence_confidence,
        component_confidence=component_confidence,
        architecture_confidence=architecture_confidence,
        diagnostics=tuple(diagnostics),
    )
