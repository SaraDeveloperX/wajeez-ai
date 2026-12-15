"""Internal records for the Phase 5 unified professional analysis.

The records remain richer than the public response schema. Phase 6 exposes a
concise deterministic projection while opaque registry IDs and extraction noise
stay internal.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.analyzers.architecture_coverage_models import RepositoryArchitectureCoverage


Confidence = Literal["high", "medium", "low"]


@dataclass(frozen=True)
class SectionConfidence:
    level: Confidence
    evidence_coverage: float
    flow_completeness: float
    read_coverage: float
    direct_relationship_rate: float
    evidence_confidence: Confidence
    component_confidence: Confidence
    repository_architecture_confidence: Confidence
    repository_coverage: float
    evidence_ids: tuple[str, ...]
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class ProfessionalProjectBrief:
    project_identity: str
    actual_behavior: str
    users_and_triggers: str
    runtime_model: str
    execution_model: str
    semantic_entity_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalCapability:
    capability_id: str
    name: str
    description: str
    owning_component_ids: tuple[str, ...]
    entry_paths: tuple[str, ...]
    interface_ids: tuple[str, ...]
    principal_flow_id: str | None
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalImportantFile:
    path: str
    role: str
    why_it_matters: str
    important_symbols: tuple[str, ...]
    component_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    interface_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    read_status: str
    score: int
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalReadingStep:
    order: int
    path: str
    why_now: str
    what_to_understand: str
    connects_to_next: tuple[str, ...]
    category: str
    component_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    transition_evidence_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalArchitectureSummary:
    summary: str
    runtime_unit_ids: tuple[str, ...]
    component_ids: tuple[str, ...]
    interface_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    concern_ids: tuple[str, ...]
    graph_node_ids: tuple[str, ...]
    graph_edge_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalTechnology:
    technology_id: str
    technology: str
    category: str
    repository_role: str
    configured_in: tuple[str, ...]
    used_in: tuple[str, ...]
    component_ids: tuple[str, ...]
    implementation_evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalConcern:
    concern_id: str
    type: str
    mechanism: str
    owning_component_ids: tuple[str, ...]
    consumer_component_ids: tuple[str, ...]
    interface_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    details: dict[str, tuple[str, ...] | int | str]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalQuestion:
    question_id: str
    question: str
    basis_type: str
    semantic_entity_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ProfessionalLimitation:
    subject: str
    reason: str
    related_paths: tuple[str, ...]
    affected_sections: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass
class UnifiedProfessionalAnalysis:
    profile: str
    repository: str
    project_brief: ProfessionalProjectBrief
    capabilities: list[ProfessionalCapability] = field(default_factory=list)
    important_files: list[ProfessionalImportantFile] = field(default_factory=list)
    start_here: list[ProfessionalReadingStep] = field(default_factory=list)
    architecture_summary: ProfessionalArchitectureSummary | None = None
    tech_stack: list[ProfessionalTechnology] = field(default_factory=list)
    concerns: list[ProfessionalConcern] = field(default_factory=list)
    suggested_questions: list[ProfessionalQuestion] = field(default_factory=list)
    architecture_coverage: RepositoryArchitectureCoverage | None = None
    section_confidence: dict[str, SectionConfidence] = field(default_factory=dict)
    limitations: list[ProfessionalLimitation] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "repository": self.repository,
            "project_brief": asdict(self.project_brief),
            "capabilities": [asdict(item) for item in self.capabilities],
            "important_files": [asdict(item) for item in self.important_files],
            "start_here": [asdict(item) for item in self.start_here],
            "architecture_summary": (
                asdict(self.architecture_summary)
                if self.architecture_summary
                else None
            ),
            "tech_stack": [asdict(item) for item in self.tech_stack],
            "concerns": [asdict(item) for item in self.concerns],
            "suggested_questions": [
                asdict(item) for item in self.suggested_questions
            ],
            "architecture_coverage": (
                self.architecture_coverage.to_dict()
                if self.architecture_coverage
                else None
            ),
            "section_confidence": {
                key: asdict(value)
                for key, value in self.section_confidence.items()
            },
            "limitations": [asdict(item) for item in self.limitations],
            "validation_errors": list(self.validation_errors),
        }
