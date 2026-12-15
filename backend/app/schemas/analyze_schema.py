from typing import Literal, Optional

from pydantic import BaseModel, Field


class AnalyzeRequest(BaseModel):
    github_url: str = Field(..., max_length=500)
    surface_id: Optional[str] = Field(default=None, min_length=1, max_length=240)


class VerifiedSurfaceAnchor(BaseModel):
    path: str
    anchor_type: str
    evidence: str
    symbol: Optional[str] = None


class ProductSurfaceChoice(BaseModel):
    surface_id: str
    label: str
    product_role: str
    root: str
    verified_anchors: list[VerifiedSurfaceAnchor] = Field(default_factory=list)
    reason: str
    confidence: Literal["high", "medium", "low"] = "medium"


class SurfaceSelection(BaseModel):
    analysis_mode: Literal["automatic", "surface_selection_required"] = "automatic"
    candidate_surfaces: list[ProductSurfaceChoice] = Field(default_factory=list)
    selected_surface_id: Optional[str] = None
    reason: str = ""
    confidence: Literal["high", "medium", "low"] = "medium"


class RepoMetadata(BaseModel):
    name: Optional[str] = None
    full_name: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    private: bool = False
    stars: int = 0
    forks: int = 0
    open_issues_count: int = 0
    default_branch: Optional[str] = None
    html_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class FileTreeSummary(BaseModel):
    total_files: int = 0
    analyzed_files: int = 0
    ignored_files_count: int = 0
    folders: list[str] = []
    important_files: list[str] = []


class FileContentItem(BaseModel):
    path: str
    size: int
    language_hint: str = "text"
    content_preview: str = ""


class TechnologyEvidence(BaseModel):
    name: str
    category: str = "developer_tools"
    evidence_state: Literal[
        "confirmed_implementation", "confirmed_manifest_config", "dependency_only", "unconfirmed"
    ] = "unconfirmed"
    evidence_files: list[str] = Field(default_factory=list)


class TechStack(BaseModel):
    frontend: list[str] = []
    backend: list[str] = []
    database: list[str] = []
    ai: list[str] = []
    languages: list[str] = []
    tools: list[str] = []
    infrastructure: list[str] = []
    testing: list[str] = []
    build_tools: list[str] = []
    developer_tools: list[str] = []
    evidence: list[TechnologyEvidence] = Field(default_factory=list)


class FolderInfo(BaseModel):
    name: str
    purpose: str = "Project folder"
    file_count: int = 0


class ProjectStructure(BaseModel):
    project_type: str = "Unknown / General repository"
    main_folders: list[FolderInfo] = []
    entry_points: list[str] = []


class ImportRelationship(BaseModel):
    source: str
    target: str
    type: str = "imports"
    raw_import: str = ""


class GraphNode(BaseModel):
    id: str
    label: str
    type: str = "file"


class GraphEdge(BaseModel):
    source: str
    target: str
    type: str = "imports"


class GraphJson(BaseModel):
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []


class AIAnalysis(BaseModel):
    overview: str = ""
    architecture_summary: str = ""
    main_features: list[str] = []
    suggestions: list[str] = []
    health_notes: list[str] = []


class ReadingStep(BaseModel):
    title: str = ""
    description: str = ""
    files: list[str] = []
    reason: str = ""


class RagIndexing(BaseModel):
    enabled: bool = False
    indexed_chunks: int = 0
    status: str = "unavailable"  # "completed" | "failed" | "unavailable" | "skipped_no_chunks"
    reason: Optional[str] = None


class IngestionSummary(BaseModel):
    analysis_mode: Literal["standard", "large_repo"] = "standard"
    total_files: int = 0
    tree_count: int = 0
    selected_files_count: int = 0
    read_files_count: int = 0
    skipped_files_count: int = 0
    skipped_oversized_files_count: int = 0
    skipped_binary_non_utf8_files_count: int = 0
    failed_raw_fetch_count: int = 0
    github_tree_truncated: bool = False
    ai_analysis_skipped: bool = False
    rag_indexing_status: str = "unavailable"
    stage_timings_ms: dict[str, int] = Field(default_factory=dict)


ConfidenceLevel = Literal["high", "medium", "low"]
StartHereCategory = Literal[
    "overview",
    "setup",
    "entry_point",
    "core_flow",
    "supporting",
]
ArchitectureNodeType = Literal[
    "ui",
    "api",
    "service",
    "database",
    "external_api",
    "llm",
    "auth",
    "storage",
    "tooling",
    "unknown",
]
AskGrounding = Literal["rag", "analysis_context", "limited"]


EvidenceStrength = Literal["strong", "partial", "insufficient"]


class SymbolRecord(BaseModel):
    name: str
    kind: str = "symbol"
    path: str
    line: int = 0


class ExecutionFlowNode(BaseModel):
    path: str
    role: str = "implementation"
    was_read: bool = True


class ExecutionFlowEdge(BaseModel):
    source: str
    target: str
    relationship: str = "imports"
    evidence_type: str = "resolved_internal_import"
    evidence_strength: EvidenceStrength = "strong"


class ExecutionFlowChain(BaseModel):
    files: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    evidence_strength: EvidenceStrength = "strong"


class ExecutionFlow(BaseModel):
    nodes: list[ExecutionFlowNode] = Field(default_factory=list)
    edges: list[ExecutionFlowEdge] = Field(default_factory=list)
    chains: list[ExecutionFlowChain] = Field(default_factory=list)


class ImportantFileEvidence(BaseModel):
    path: str
    reason: str = ""
    signals: list[str] = Field(default_factory=list)
    was_read: bool = False
    grounding: EvidenceStrength = "insufficient"
    score: int = 0


class ProjectBrief(BaseModel):
    what_it_does: str = ""
    why_it_exists: str = ""
    who_it_is_for: str = ""
    problem_it_solves: str = ""
    how_it_works: str = ""
    what_matters_most: str = ""
    most_important_thing: str = ""
    confidence: ConfidenceLevel = "low"
    evidence_files: list[str] = Field(default_factory=list)


class StartHereItem(BaseModel):
    order: int = 0
    path: str = ""
    reason: str = ""
    what_to_notice: str = ""
    category: StartHereCategory = "supporting"
    connects_to: list[str] = Field(default_factory=list)
    evidence_strength: EvidenceStrength = "insufficient"


class ArchitectureMapNode(BaseModel):
    id: str = ""
    label: str = ""
    type: ArchitectureNodeType = "unknown"
    description: str = ""
    files: list[str] = Field(default_factory=list)


class ArchitectureMapEdge(BaseModel):
    source: str = ""
    target: str = ""
    relationship: str = ""
    evidence_files: list[str] = Field(default_factory=list)


class ArchitectureMap(BaseModel):
    summary: str = ""
    nodes: list[ArchitectureMapNode] = Field(default_factory=list)
    edges: list[ArchitectureMapEdge] = Field(default_factory=list)


class AskWajeez(BaseModel):
    repo_full_name: str = ""
    grounding: AskGrounding = "limited"
    indexed_chunks: int = 0
    suggested_questions: list[str] = Field(default_factory=list)


class AnalysisAppendix(BaseModel):
    tech_stack: Optional[TechStack] = None
    important_files: list[str] = Field(default_factory=list)
    important_file_evidence: list[ImportantFileEvidence] = Field(default_factory=list)
    technical_details: Optional[ProjectStructure] = None
    raw_imports: list[ImportRelationship] = Field(default_factory=list)
    graph_internals: Optional[GraphJson] = None
    health_notes: list[str] = Field(default_factory=list)
    ingestion_summary: Optional[IngestionSummary] = None
    warnings: list[str] = Field(default_factory=list)
    readable_file_previews: list[FileContentItem] = Field(default_factory=list)


class ProfessionalEvidenceReference(BaseModel):
    evidence_id: str = ""
    source_digest: str = ""
    provenance: list[str] = Field(default_factory=list)
    conditional: bool = False
    condition: Optional[str] = None
    semantic_state: str = ""
    transition_mode: str = ""
    control_flow_context: str = ""
    control_flow_reason: str = ""
    """Concise, product-facing pointer to verified repository evidence."""

    path: str = ""
    symbol: Optional[str] = None
    line: Optional[int] = None
    relationship: Optional[str] = None
    target: Optional[str] = None
    direct: bool = True
    confidence: ConfidenceLevel = "low"


class ProfessionalProjectBrief(BaseModel):
    identity: str = ""
    behavior: str = ""
    declared_purpose: str = ""
    users_and_triggers: str = ""
    runtime_model: str = ""
    execution_model: str = ""
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalCapability(BaseModel):
    id: str = ""
    name: str = ""
    description: str = ""
    components: list[str] = Field(default_factory=list)
    entry_points: list[str] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)
    principal_flow: Optional[str] = None
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalImportantFile(BaseModel):
    path: str = ""
    role: str = ""
    why_it_matters: str = ""
    important_symbols: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    principal_flows: list[str] = Field(default_factory=list)
    read_status: str = ""
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalReadingPlanItem(BaseModel):
    order: int = 0
    path: str = ""
    why_now: str = ""
    what_to_understand: str = ""
    connects_to_next: list[str] = Field(default_factory=list)
    category: str = "supporting"
    principal_flows: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalRuntimeUnit(BaseModel):
    id: str = ""
    name: str = ""
    type: str = ""
    responsibility: str = ""
    entry_points: list[str] = Field(default_factory=list)
    component_ids: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalComponent(BaseModel):
    id: str = ""
    name: str = ""
    type: str = ""
    responsibility: str = ""
    runtime_unit_ids: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalInterface(BaseModel):
    id: str = ""
    name: str = ""
    type: str = ""
    trigger: Optional[str] = None
    method: Optional[str] = None
    path: Optional[str] = None
    handler_file: str = ""
    handler_symbol: Optional[str] = None
    runtime_unit_id: str = ""
    component_id: str = ""
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalFlowStep(BaseModel):
    id: str = ""
    label: str = ""
    file: Optional[str] = None
    symbol: Optional[str] = None
    component_id: Optional[str] = None
    external: bool = False
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalFlowTransition(BaseModel):
    conditional: bool = False
    condition: Optional[str] = None
    mode: str = ""
    source: str = ""
    target: str = ""
    relationship: str = ""
    direct: bool = True
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalPrincipalFlow(BaseModel):
    id: str = ""
    name: str = ""
    type: str = ""
    steps: list[ProfessionalFlowStep] = Field(default_factory=list)
    transitions: list[ProfessionalFlowTransition] = Field(default_factory=list)
    completeness: float = 0.0
    transition_correctness: float = 0.0
    repository_importance: float = 0.0
    repository_coverage: float = 0.0
    confidence: ConfidenceLevel = "low"
    limitations: list[str] = Field(default_factory=list)


class ProfessionalConcern(BaseModel):
    id: str = ""
    type: str = ""
    mechanism: str = ""
    owning_components: list[str] = Field(default_factory=list)
    consumers: list[str] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)
    principal_flows: list[str] = Field(default_factory=list)
    details: dict = Field(default_factory=dict)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalArchitectureSummary(BaseModel):
    summary: str = ""
    runtime_units: list[ProfessionalRuntimeUnit] = Field(default_factory=list)
    components: list[ProfessionalComponent] = Field(default_factory=list)
    interfaces: list[ProfessionalInterface] = Field(default_factory=list)
    principal_flows: list[ProfessionalPrincipalFlow] = Field(default_factory=list)
    concern_ids: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    repository_coverage: float = 0.0
    expected_surfaces: list[str] = Field(default_factory=list)
    verified_surfaces: list[str] = Field(default_factory=list)
    missing_surfaces: list[str] = Field(default_factory=list)
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalArchitectureGraphNode(BaseModel):
    id: str = ""
    type: str = ""
    label: str = ""
    responsibility: str = ""
    owned_files: list[str] = Field(default_factory=list)
    owned_symbols: list[str] = Field(default_factory=list)
    runtime_unit_id: Optional[str] = None
    group_ids: list[str] = Field(default_factory=list)
    principal_flow_ids: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalArchitectureGraphEdge(BaseModel):
    source_file: Optional[str] = None
    source_symbol: Optional[str] = None
    target_file: Optional[str] = None
    target_symbol: Optional[str] = None
    condition: Optional[str] = None
    mode: str = ""
    id: str = ""
    source: str = ""
    target: str = ""
    relationship: str = ""
    label: str = ""
    principal_flow_ids: list[str] = Field(default_factory=list)
    direct: bool = True
    conditional: bool = False
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalArchitectureGraphGroup(BaseModel):
    id: str = ""
    type: str = ""
    label: str = ""
    runtime_unit_id: Optional[str] = None
    node_ids: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"


class ProfessionalArchitectureGraphFlow(BaseModel):
    id: str = ""
    name: str = ""
    node_ids: list[str] = Field(default_factory=list)
    edge_ids: list[str] = Field(default_factory=list)
    coverage: float = 0.0
    confidence: ConfidenceLevel = "low"


class ProfessionalLimitation(BaseModel):
    subject: str = ""
    reason: str = ""
    related_paths: list[str] = Field(default_factory=list)
    affected_sections: list[str] = Field(default_factory=list)


class ProfessionalArchitectureGraph(BaseModel):
    nodes: list[ProfessionalArchitectureGraphNode] = Field(default_factory=list)
    edges: list[ProfessionalArchitectureGraphEdge] = Field(default_factory=list)
    groups: list[ProfessionalArchitectureGraphGroup] = Field(default_factory=list)
    principal_flows: list[ProfessionalArchitectureGraphFlow] = Field(default_factory=list)
    disconnected_valid_component_ids: list[str] = Field(default_factory=list)
    limitations: list[ProfessionalLimitation] = Field(default_factory=list)
    repository_coverage: float = 0.0
    repository_confidence: ConfidenceLevel = "low"
    expected_surfaces: list[str] = Field(default_factory=list)
    verified_surfaces: list[str] = Field(default_factory=list)
    missing_surfaces: list[str] = Field(default_factory=list)


class ProfessionalTechnology(BaseModel):
    usage_status: str = ""
    id: str = ""
    technology: str = ""
    category: str = ""
    repository_role: str = ""
    configured_in: list[str] = Field(default_factory=list)
    used_in: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalSuggestedQuestion(BaseModel):
    id: str = ""
    question: str = ""
    basis: str = ""
    confidence: ConfidenceLevel = "low"
    evidence: list[ProfessionalEvidenceReference] = Field(default_factory=list)


class ProfessionalSectionConfidence(BaseModel):
    level: ConfidenceLevel = "low"
    limitations: list[str] = Field(default_factory=list)
    evidence_confidence: ConfidenceLevel = "low"
    component_confidence: ConfidenceLevel = "low"
    repository_architecture_confidence: ConfidenceLevel = "low"
    repository_coverage: float = 0.0


class ProfessionalCoverageSurface(BaseModel):
    key: str = ""
    label: str = ""
    applicable: bool = False
    verified: bool = False
    status: str = "not_applicable"
    expectation_basis: str = ""
    verification_basis: str = ""
    related_paths: list[str] = Field(default_factory=list)


class ProfessionalRuntimeCoverage(BaseModel):
    runtime_id: str = ""
    runtime_type: str = ""
    supported_deep_analysis: bool = False
    anchor_paths: list[str] = Field(default_factory=list)
    coverage: float = 0.0
    evidence_confidence: ConfidenceLevel = "low"
    component_confidence: ConfidenceLevel = "low"
    architecture_confidence: ConfidenceLevel = "low"
    surfaces: list[ProfessionalCoverageSurface] = Field(default_factory=list)


class ProfessionalArchitectureCoverage(BaseModel):
    identity: str = ""
    project_kind: str = "unknown"
    coverage: float = 0.0
    graph_coverage: float = 0.0
    evidence_confidence: ConfidenceLevel = "low"
    component_confidence: ConfidenceLevel = "low"
    repository_architecture_confidence: ConfidenceLevel = "low"
    expected_surfaces: list[str] = Field(default_factory=list)
    verified_surfaces: list[str] = Field(default_factory=list)
    missing_surfaces: list[str] = Field(default_factory=list)
    runtime_tracks: list[ProfessionalRuntimeCoverage] = Field(default_factory=list)


class ProfessionalAnalysis(BaseModel):
    profile: str = ""
    repository: str = ""
    project_brief: ProfessionalProjectBrief = Field(
        default_factory=ProfessionalProjectBrief
    )
    capabilities: list[ProfessionalCapability] = Field(default_factory=list)
    important_files: list[ProfessionalImportantFile] = Field(default_factory=list)
    reading_plan: list[ProfessionalReadingPlanItem] = Field(default_factory=list)
    architecture_summary: ProfessionalArchitectureSummary = Field(
        default_factory=ProfessionalArchitectureSummary
    )
    architecture_graph: ProfessionalArchitectureGraph = Field(
        default_factory=ProfessionalArchitectureGraph
    )
    architecture_coverage: ProfessionalArchitectureCoverage = Field(
        default_factory=ProfessionalArchitectureCoverage
    )
    technology_roles: list[ProfessionalTechnology] = Field(default_factory=list)
    concerns: list[ProfessionalConcern] = Field(default_factory=list)
    confidence: ConfidenceLevel = "low"
    section_confidence: dict[str, ProfessionalSectionConfidence] = Field(
        default_factory=dict
    )
    limitations: list[ProfessionalLimitation] = Field(default_factory=list)
    suggested_questions: list[ProfessionalSuggestedQuestion] = Field(
        default_factory=list
    )


class AnalyzeResponse(BaseModel):
    owner: str
    repo: str
    status: str = "valid"
    analysis_mode: Literal["automatic", "surface_selection_required"] = "automatic"
    repository_size_mode: Literal["standard", "large_repo"] = "standard"
    surface_selection: SurfaceSelection = Field(default_factory=SurfaceSelection)
    tree_count: int = 0
    selected_files_count: int = 0
    read_files_count: int = 0
    skipped_files_count: int = 0
    coverage_notes: list[str] = Field(default_factory=list)
    metadata: Optional[RepoMetadata] = None
    file_tree: Optional[FileTreeSummary] = None
    important_files_content: Optional[list[FileContentItem]] = None
    important_file_details: list[ImportantFileEvidence] = Field(default_factory=list)
    symbols: list[SymbolRecord] = Field(default_factory=list)
    execution_flow: ExecutionFlow = Field(default_factory=ExecutionFlow)
    tech_stack: Optional[TechStack] = None
    structure: Optional[ProjectStructure] = None
    import_relationships: Optional[list[ImportRelationship]] = None
    graph_json: Optional[GraphJson] = None
    ai_analysis: Optional[AIAnalysis] = None
    reading_path: list[ReadingStep] = []
    rag_indexing: Optional[RagIndexing] = None
    ingestion_summary: Optional[IngestionSummary] = None
    warnings: list[str] = []
    project_brief: ProjectBrief = Field(default_factory=ProjectBrief)
    start_here: list[StartHereItem] = Field(default_factory=list)
    architecture_map: ArchitectureMap = Field(default_factory=ArchitectureMap)
    ask_wajeez: AskWajeez = Field(default_factory=AskWajeez)
    appendix: AnalysisAppendix = Field(default_factory=AnalysisAppendix)
    professional_analysis: Optional[ProfessionalAnalysis] = None
    repository_code_index: Optional[dict] = None
    analysis_context_id: Optional[str] = None


class AnalyzeError(BaseModel):
    detail: str
    status: str = "invalid"


class ChatHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2000)


class ChatRepositoryIdentifier(BaseModel):
    owner: str = Field(..., min_length=1, max_length=39)
    name: str = Field(..., min_length=1, max_length=100)
    full_name: str = Field(default="", max_length=141)


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    repository: Optional[ChatRepositoryIdentifier] = None
    repository_id: Optional[str] = Field(default=None, max_length=64)
    analysis_context_id: Optional[str] = Field(default=None, max_length=128)
    analysis_context: Optional[dict] = None
    recent_messages: list[ChatHistoryMessage] = Field(
        default_factory=list,
        max_length=20,
    )


class ChatSource(BaseModel):
    file_path: str = ""
    chunk_index: int = 0
    score: float = 0.0
    symbol: str = ""
    line_start: int = 0
    line_end: int = 0
    source_type: str = "implementation"


class ChatClarificationCandidate(BaseModel):
    file_path: str = ""
    symbol: str = ""
    qualified_symbol: str = ""
    kind: str = "symbol"
    line_start: int = 0
    line_end: int = 0


class ChatResponse(BaseModel):
    answer: str
    sources: list[ChatSource] = Field(default_factory=list)
    mode: str = "fallback"  # "rag" | "fallback" | "not_configured" | "error"
    # Backward-compatible field: this is grounding strength, not model certainty.
    confidence: ConfidenceLevel = "low"
    confidence_basis: Literal["retrieval", "analysis_context", "none"] = "none"
    grounding: EvidenceStrength = "insufficient"
    warnings: list[str] = Field(default_factory=list)
    clarification_required: bool = False
    clarification_candidates: list[ChatClarificationCandidate] = Field(default_factory=list)
