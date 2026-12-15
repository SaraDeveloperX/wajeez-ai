"""Internal semantic-architecture records derived only from the Evidence IR.

These records deliberately stay outside the public analysis schema.  They are the
deterministic hand-off for later architecture, flow, and graph work.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.analyzers.evidence_ir_models import ControlFlowContext


Confidence = Literal["high", "medium"]


@dataclass(frozen=True)
class RuntimeUnit:
    unit_id: str
    name: str
    type: str
    responsibility: str
    entry_points: tuple[str, ...]
    owned_component_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence
    primary: bool = False
    package_root: str = "."


@dataclass(frozen=True)
class SemanticComponent:
    component_id: str
    name: str
    type: str
    responsibility: str
    runtime_unit_ids: tuple[str, ...]
    files: tuple[str, ...]
    symbols: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence
    role_contract: str = ""
    role_evidence_ids: tuple[str, ...] = ()
    owned_endpoints: tuple[str, ...] = ()


@dataclass(frozen=True)
class SemanticTransition:
    transition_id: str
    source_component_id: str
    target_component_id: str
    relationship_type: str
    evidence_ids: tuple[str, ...]
    direct_relationship_count: int
    confidence: Confidence


@dataclass(frozen=True)
class VerifiedInterface:
    interface_id: str
    name: str
    type: str
    trigger: str | None
    method: str | None
    path: str | None
    handler_file: str
    handler_symbol: str | None
    runtime_unit_id: str
    component_id: str
    downstream_relationship_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class FlowStep:
    step_id: str
    label: str
    file: str | None
    symbol: str | None
    component_id: str | None
    external: bool


@dataclass(frozen=True)
class FlowTransition:
    source_step_id: str
    target_step_id: str
    relationship_type: str
    evidence_ids: tuple[str, ...]
    direct: bool
    confidence: Confidence
    control_flow_context: ControlFlowContext = "normal_execution"
    control_flow_reason: str = ""
    mode: Literal["direct", "structural", "caller_mediated", "dynamic_boundary"] = "direct"
    conditional: bool = False
    condition: str | None = None


@dataclass(frozen=True)
class PrincipalFlow:
    flow_id: str
    name: str
    type: str
    steps: tuple[FlowStep, ...]
    transitions: tuple[FlowTransition, ...]
    completeness: float
    missing_evidence: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence
    execution_context: ControlFlowContext = "normal_execution"
    context_counts: tuple[tuple[ControlFlowContext, int], ...] = ()


@dataclass(frozen=True)
class CrossCuttingConcern:
    concern_id: str
    type: str
    mechanism: str
    owning_component_ids: tuple[str, ...]
    consumer_component_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class MissingArchitectureEvidence:
    subject: str
    reason: str
    related_paths: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass
class SemanticArchitecture:
    profile: str
    runtime_units: list[RuntimeUnit] = field(default_factory=list)
    components: list[SemanticComponent] = field(default_factory=list)
    semantic_transitions: list[SemanticTransition] = field(default_factory=list)
    interfaces: list[VerifiedInterface] = field(default_factory=list)
    principal_flows: list[PrincipalFlow] = field(default_factory=list)
    cross_cutting_concerns: list[CrossCuttingConcern] = field(default_factory=list)
    missing_architecture_evidence: list[MissingArchitectureEvidence] = field(
        default_factory=list
    )
    raw_relationship_count: int = 0
    architecturally_relevant_relationship_count: int = 0
    noisy_relationships_removed: int = 0
    component_diagnostics: list[dict] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "runtime_units": [asdict(item) for item in self.runtime_units],
            "components": [asdict(item) for item in self.components],
            "semantic_transitions": [
                asdict(item) for item in self.semantic_transitions
            ],
            "interfaces": [asdict(item) for item in self.interfaces],
            "principal_flows": [asdict(item) for item in self.principal_flows],
            "cross_cutting_concerns": [
                asdict(item) for item in self.cross_cutting_concerns
            ],
            "missing_architecture_evidence": [
                asdict(item) for item in self.missing_architecture_evidence
            ],
            "raw_relationship_count": self.raw_relationship_count,
            "architecturally_relevant_relationship_count": (
                self.architecturally_relevant_relationship_count
            ),
            "noisy_relationships_removed": self.noisy_relationships_removed,
            "component_diagnostics": list(self.component_diagnostics),
            "validation_errors": list(self.validation_errors),
        }
