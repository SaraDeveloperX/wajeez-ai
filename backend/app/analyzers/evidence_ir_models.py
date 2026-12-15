"""Internal, deterministic repository-evidence records.

These dataclasses deliberately do not participate in the public analysis schema.
They are the stable hand-off between static extraction and later architecture work.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Literal


Confidence = Literal["high", "medium"]
ControlFlowContext = Literal[
    "normal_execution",
    "setup_bootstrap",
    "error_exception",
    "cleanup",
    "optional_compatibility",
    "fallback",
    "background_event",
]
SemanticState = Literal[
    "syntactically_direct",
    "semantically_verified",
    "unresolved",
    "rejected",
]


def stable_record_id(prefix: str, **values: object) -> str:
    """Return a deterministic content-addressed identifier."""
    canonical = json.dumps(values, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return f"{prefix}{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:12]}"


@dataclass(frozen=True)
class EvidenceFile:
    file_id: str
    path: str
    language: str
    detected_role: str
    selection_reason: str
    selection_pass: int
    dependency_expanded: bool
    source_entry_point: str | None
    read_status: Literal["read", "not_read", "skipped"]
    anchor_id: str | None = None
    anchor_type: str | None = None
    primary_anchor: bool = False
    anchor_score: int = 0
    anchor_distance: int | None = None
    anchor_source_path: str | None = None
    anchor_symbol: str | None = None
    anchor_evidence: tuple[str, ...] = ()
    runtime_id: str | None = None
    runtime_type: str | None = None
    runtime_priority: str = "repository"
    runtime_score: int = 0
    read_mode: str = "full"
    source_ranges: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class EvidenceSymbol:
    symbol_id: str
    name: str
    kind: str
    file: str
    start_line: int
    end_line: int
    extraction_method: str


@dataclass(frozen=True)
class EvidenceRelationship:
    evidence_id: str
    source_file: str
    source_symbol: str | None
    source_line: int
    target_file: str | None
    target_symbol: str | None
    external_target: str | None
    relationship_type: str
    evidence_type: str
    extraction_method: str
    direct: bool
    confidence: Confidence
    evidence_text: str
    semantic_state: SemanticState = "syntactically_direct"
    semantic_contract: str | None = None
    semantic_reason: str | None = None
    receiver_identity: str | None = None
    receiver_kind: Literal["module", "class", "instance", "unknown"] | None = None
    target_kind: Literal[
        "module",
        "class",
        "instance",
        "constructor",
        "method",
        "function",
        "symbol",
        "external_boundary",
        "unknown",
    ] | None = None
    control_flow_context: ControlFlowContext = "normal_execution"
    control_flow_reason: str = "No exceptional or auxiliary control region was proven."
    control_flow_confidence: Confidence = "medium"
    provenance: tuple[str, ...] = ()
    source_digest: str = ""
    conditional: bool = False
    condition: str | None = None


@dataclass(frozen=True)
class LanguageCapability:
    language: str
    primary: bool
    file_count: int
    file_selection_support: bool
    symbol_extraction_support: bool
    semantic_relationship_support: bool
    professional_architecture_support: bool
    evidence_file_ids: tuple[str, ...]


@dataclass
class EvidenceIR:
    files: list[EvidenceFile] = field(default_factory=list)
    symbols: list[EvidenceSymbol] = field(default_factory=list)
    relationships: list[EvidenceRelationship] = field(default_factory=list)
    language_capabilities: list[LanguageCapability] = field(default_factory=list)
    evidence_registry: dict[str, dict] = field(default_factory=dict)
    principal_flow_readiness: dict[str, dict] = field(default_factory=dict)
    relationship_diagnostics: list[dict] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)
    package_units: list[dict] = field(default_factory=list)
    reconciliation: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "files": [asdict(item) for item in self.files],
            "symbols": [asdict(item) for item in self.symbols],
            "relationships": [asdict(item) for item in self.relationships],
            "language_capabilities": [
                asdict(item) for item in self.language_capabilities
            ],
            "evidence_registry": self.evidence_registry,
            "principal_flow_readiness": self.principal_flow_readiness,
            "relationship_diagnostics": list(self.relationship_diagnostics),
            "validation_errors": list(self.validation_errors),
            "package_units": self.package_units,
            "reconciliation": self.reconciliation,
        }


def make_symbol(
    *,
    name: str,
    kind: str,
    file: str,
    start_line: int,
    end_line: int,
    extraction_method: str,
) -> EvidenceSymbol:
    symbol_id = stable_record_id(
        "S",
        file=file,
        name=name,
        kind=kind,
        start_line=start_line,
        end_line=end_line,
        extraction_method=extraction_method,
    )
    return EvidenceSymbol(
        symbol_id=symbol_id,
        name=name,
        kind=kind,
        file=file,
        start_line=max(1, start_line),
        end_line=max(start_line, end_line),
        extraction_method=extraction_method,
    )


def make_relationship(
    *,
    source_file: str,
    source_symbol: str | None,
    source_line: int,
    target_file: str | None = None,
    target_symbol: str | None = None,
    external_target: str | None = None,
    relationship_type: str,
    evidence_type: str,
    extraction_method: str,
    evidence_text: str,
    confidence: Confidence = "high",
    semantic_state: SemanticState = "syntactically_direct",
    semantic_contract: str | None = None,
    semantic_reason: str | None = None,
    receiver_identity: str | None = None,
    receiver_kind: Literal["module", "class", "instance", "unknown"] | None = None,
    target_kind: Literal[
        "module",
        "class",
        "instance",
        "constructor",
        "method",
        "function",
        "symbol",
        "external_boundary",
        "unknown",
    ] | None = None,
) -> EvidenceRelationship:
    evidence_id = stable_record_id(
        "E",
        source_file=source_file,
        source_symbol=source_symbol,
        source_line=source_line,
        target_file=target_file,
        target_symbol=target_symbol,
        external_target=external_target,
        relationship_type=relationship_type,
        evidence_type=evidence_type,
        extraction_method=extraction_method,
    )
    return EvidenceRelationship(
        evidence_id=evidence_id,
        source_file=source_file,
        source_symbol=source_symbol,
        source_line=max(1, source_line),
        target_file=target_file,
        target_symbol=target_symbol,
        external_target=external_target,
        relationship_type=relationship_type,
        evidence_type=evidence_type,
        extraction_method=extraction_method,
        direct=True,
        confidence=confidence,
        evidence_text=evidence_text.strip()[:240],
        semantic_state=semantic_state,
        semantic_contract=semantic_contract,
        semantic_reason=semantic_reason,
        receiver_identity=receiver_identity,
        receiver_kind=receiver_kind,
        target_kind=target_kind,
    )
