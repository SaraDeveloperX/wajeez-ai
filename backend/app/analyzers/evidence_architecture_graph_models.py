"""Internal records for the Phase 4 evidence-backed architecture graph.

The model is intentionally independent from the public ``ArchitectureMap`` and
``GraphJson`` schemas so the old and new graph paths can be benchmarked safely.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal


Confidence = Literal["high", "medium"]


@dataclass(frozen=True)
class ArchitectureGraphNode:
    node_id: str
    type: str
    label: str
    responsibility: str
    owned_files: tuple[str, ...]
    owned_symbols: tuple[str, ...]
    runtime_unit_id: str | None
    group_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence
    rank_score: int
    owned_endpoints: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchitectureGraphEdge:
    edge_id: str
    source_node_id: str
    target_node_id: str
    relationship_type: str
    label: str
    evidence_ids: tuple[str, ...]
    principal_flow_ids: tuple[str, ...]
    direct: bool
    confidence: Confidence
    rank_score: int


@dataclass(frozen=True)
class ArchitectureGraphGroup:
    group_id: str
    type: str
    label: str
    runtime_unit_id: str | None
    node_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class ArchitectureGraphFlow:
    flow_id: str
    name: str
    node_ids: tuple[str, ...]
    edge_ids: tuple[str, ...]
    collapsed_evidence_ids: tuple[str, ...]
    represented_transition_count: int
    total_transition_count: int
    coverage: float
    confidence: Confidence


@dataclass(frozen=True)
class GraphPruningSummary:
    candidate_node_count: int
    candidate_edge_count: int
    visible_node_count: int
    visible_edge_count: int
    duplicate_nodes_collapsed: int
    duplicate_edges_collapsed: int
    low_value_nodes_pruned: int
    low_value_edges_pruned: int
    node_limit: int
    edge_limit: int


@dataclass
class EvidenceArchitectureGraph:
    profile: str
    nodes: list[ArchitectureGraphNode] = field(default_factory=list)
    edges: list[ArchitectureGraphEdge] = field(default_factory=list)
    groups: list[ArchitectureGraphGroup] = field(default_factory=list)
    principal_flows: list[ArchitectureGraphFlow] = field(default_factory=list)
    pruning: GraphPruningSummary | None = None
    missing_architecture_evidence: list[dict] = field(default_factory=list)
    disconnected_valid_component_ids: list[str] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "nodes": [asdict(item) for item in self.nodes],
            "edges": [asdict(item) for item in self.edges],
            "groups": [asdict(item) for item in self.groups],
            "principal_flows": [asdict(item) for item in self.principal_flows],
            "pruning": asdict(self.pruning) if self.pruning else None,
            "missing_architecture_evidence": list(
                self.missing_architecture_evidence
            ),
            "disconnected_valid_component_ids": list(
                self.disconnected_valid_component_ids
            ),
            "validation_errors": list(self.validation_errors),
        }
