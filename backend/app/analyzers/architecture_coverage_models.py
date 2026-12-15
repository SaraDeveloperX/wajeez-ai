"""Repository-level architecture coverage records.

These records deliberately separate *correctness of known evidence* from
*coverage of the repository's primary architecture*.  A verified local edge
may therefore retain high evidence confidence while the repository coverage is
low.  The model consumes anchor and semantic evidence; it never creates an
architecture relationship.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal


Confidence = Literal["high", "medium", "low"]
CoverageStatus = Literal["verified", "missing", "not_applicable"]


@dataclass(frozen=True)
class ArchitectureSurfaceCoverage:
    key: str
    label: str
    applicable: bool
    verified: bool
    status: CoverageStatus
    expectation_basis: str
    verification_basis: str
    related_paths: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class RuntimeArchitectureCoverage:
    runtime_id: str
    runtime_type: str
    primary: bool
    supported_deep_analysis: bool
    anchor_paths: tuple[str, ...]
    surfaces: tuple[ArchitectureSurfaceCoverage, ...]
    applicable_surface_count: int
    verified_surface_count: int
    coverage: float
    evidence_confidence: Confidence
    component_confidence: Confidence
    architecture_confidence: Confidence


@dataclass(frozen=True)
class PrincipalFlowCoverage:
    flow_id: str
    transition_correctness: float
    local_completeness: float
    repository_importance: float
    repository_coverage: float
    primary_runtime_id: str | None
    anchor_aligned: bool
    covered_surfaces: tuple[str, ...]
    missing_surfaces: tuple[str, ...]


@dataclass(frozen=True)
class RepositoryArchitectureCoverage:
    identity: str
    project_kind: str
    runtime_tracks: tuple[RuntimeArchitectureCoverage, ...]
    flow_coverage: tuple[PrincipalFlowCoverage, ...]
    applicable_surfaces: tuple[str, ...]
    verified_surfaces: tuple[str, ...]
    missing_surfaces: tuple[str, ...]
    coverage: float
    graph_coverage: float
    evidence_confidence: Confidence
    component_confidence: Confidence
    architecture_confidence: Confidence
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)
