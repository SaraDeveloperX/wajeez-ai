export interface RepoMetadata {
  name: string | null;
  full_name: string | null;
  description: string | null;
  language: string | null;
  private?: boolean;
  stars: number;
  forks: number;
  open_issues_count: number;
  default_branch: string | null;
  html_url: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface FileTreeSummary {
  total_files: number;
  analyzed_files: number;
  ignored_files_count: number;
  folders: string[];
  important_files: string[];
}

export interface FileContentItem {
  path: string;
  size: number;
  language_hint: string;
  content_preview: string;
}

export type EvidenceStrength = "strong" | "partial" | "insufficient";

export interface TechnologyEvidence {
  name: string;
  category: string;
  evidence_state:
    | "confirmed_implementation"
    | "confirmed_manifest_config"
    | "dependency_only"
    | "unconfirmed";
  evidence_files: string[];
}

export interface TechStack {
  frontend: string[];
  backend: string[];
  database: string[];
  ai: string[];
  languages: string[];
  tools: string[];
  infrastructure?: string[];
  testing?: string[];
  build_tools?: string[];
  developer_tools?: string[];
  evidence?: TechnologyEvidence[];
}

export interface FolderInfo {
  name: string;
  purpose: string;
  file_count: number;
}

export interface ProjectStructure {
  project_type: string;
  main_folders: FolderInfo[];
  entry_points: string[];
}

export interface ImportRelationship {
  source: string;
  target: string;
  type: string;
  raw_import: string;
}

export interface GraphNode {
  id: string;
  label: string;
  type: string;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
}

export interface GraphJson {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface AIAnalysis {
  overview: string;
  architecture_summary: string;
  main_features: string[];
  suggestions: string[];
  health_notes: string[];
}

export interface ReadingStep {
  title: string;
  description: string;
  files: string[];
  reason: string;
}

export interface IngestionSummary {
  analysis_mode: "standard" | "large_repo";
  total_files: number;
  tree_count: number;
  selected_files_count: number;
  read_files_count: number;
  skipped_files_count: number;
  skipped_oversized_files_count: number;
  skipped_binary_non_utf8_files_count: number;
  failed_raw_fetch_count: number;
  github_tree_truncated: boolean;
  ai_analysis_skipped: boolean;
  rag_indexing_status: string;
  stage_timings_ms?: Record<string, number>;
}

export type AnalysisSelectionMode =
  | "automatic"
  | "surface_selection_required";

export interface VerifiedSurfaceAnchor {
  path: string;
  anchor_type: string;
  evidence: string;
  symbol?: string | null;
}

export interface ProductSurfaceChoice {
  surface_id: string;
  label: string;
  product_role: string;
  root: string;
  verified_anchors: VerifiedSurfaceAnchor[];
  reason: string;
  confidence: ProjectBriefConfidence;
}

export interface SurfaceSelection {
  analysis_mode: AnalysisSelectionMode;
  candidate_surfaces: ProductSurfaceChoice[];
  selected_surface_id?: string | null;
  reason: string;
  confidence: ProjectBriefConfidence;
}

export type ProjectBriefConfidence = "high" | "medium" | "low";

export interface ProjectBrief {
  what_it_does: string;
  why_it_exists?: string;
  who_it_is_for: string;
  problem_it_solves: string;
  how_it_works: string;
  what_matters_most?: string;
  most_important_thing: string;
  confidence: ProjectBriefConfidence;
  evidence_files: string[];
}

export type StartHereCategory =
  | "overview"
  | "setup"
  | "entry_point"
  | "core_flow"
  | "supporting";

export interface StartHereItem {
  order: number;
  path: string;
  reason: string;
  what_to_notice: string;
  category: StartHereCategory;
  connects_to?: string[];
  evidence_strength?: EvidenceStrength;
}

export interface ImportantFileEvidence {
  path: string;
  reason: string;
  signals: string[];
  was_read: boolean;
  grounding: EvidenceStrength;
  score: number;
}

export type ArchitectureMapNodeType =
  | "ui"
  | "api"
  | "service"
  | "database"
  | "external_api"
  | "llm"
  | "auth"
  | "storage"
  | "tooling"
  | "unknown";

export interface ArchitectureMapNode {
  id: string;
  label: string;
  type: ArchitectureMapNodeType;
  description: string;
  files: string[];
}

export interface ArchitectureMapEdge {
  source: string;
  target: string;
  relationship: string;
  evidence_files: string[];
}

export interface ArchitectureMap {
  summary: string;
  nodes: ArchitectureMapNode[];
  edges: ArchitectureMapEdge[];
}

export interface ProfessionalEvidenceReference {
  path: string;
  symbol?: string | null;
  line?: number | null;
  relationship?: string | null;
  target?: string | null;
  direct: boolean;
  confidence: ProjectBriefConfidence;
}

export interface ProfessionalProjectBrief {
  identity: string;
  behavior: string;
  declared_purpose?: string;
  users_and_triggers: string;
  runtime_model: string;
  execution_model: string;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalCapability {
  id: string;
  name: string;
  description: string;
  components: string[];
  entry_points: string[];
  interfaces: string[];
  principal_flow?: string | null;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalImportantFile {
  path: string;
  role: string;
  why_it_matters: string;
  important_symbols: string[];
  components: string[];
  principal_flows: string[];
  read_status: string;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalReadingPlanItem {
  order: number;
  path: string;
  why_now: string;
  what_to_understand: string;
  connects_to_next: string[];
  category: string;
  principal_flows: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalRuntimeUnit {
  id: string;
  name: string;
  type: string;
  responsibility: string;
  entry_points: string[];
  component_ids: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalComponent {
  id: string;
  name: string;
  type: string;
  responsibility: string;
  runtime_unit_ids: string[];
  files: string[];
  symbols: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalInterface {
  id: string;
  name: string;
  type: string;
  trigger?: string | null;
  method?: string | null;
  path?: string | null;
  handler_file: string;
  handler_symbol?: string | null;
  runtime_unit_id: string;
  component_id: string;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalFlowStep {
  id: string;
  label: string;
  file?: string | null;
  symbol?: string | null;
  component_id?: string | null;
  external: boolean;
  evidence?: ProfessionalEvidenceReference[];
}

export interface ProfessionalFlowTransition {
  source: string;
  target: string;
  relationship: string;
  direct: boolean;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalPrincipalFlow {
  id: string;
  name: string;
  type: string;
  steps: ProfessionalFlowStep[];
  transitions: ProfessionalFlowTransition[];
  completeness: number;
  confidence: ProjectBriefConfidence;
  limitations: string[];
}

export interface ProfessionalConcern {
  id: string;
  type: string;
  mechanism: string;
  owning_components: string[];
  consumers: string[];
  interfaces: string[];
  principal_flows: string[];
  details: Record<string, string | number | string[]>;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalArchitectureSummary {
  summary: string;
  runtime_units: ProfessionalRuntimeUnit[];
  components: ProfessionalComponent[];
  interfaces: ProfessionalInterface[];
  principal_flows: ProfessionalPrincipalFlow[];
  concern_ids: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalArchitectureGraphNode {
  id: string;
  type: string;
  label: string;
  responsibility: string;
  owned_files: string[];
  owned_symbols: string[];
  runtime_unit_id?: string | null;
  group_ids: string[];
  principal_flow_ids: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalArchitectureGraphEdge {
  source_file?: string | null;
  source_symbol?: string | null;
  target_file?: string | null;
  target_symbol?: string | null;
  id: string;
  source: string;
  target: string;
  relationship: string;
  label: string;
  principal_flow_ids: string[];
  direct: boolean;
  conditional?: boolean;
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalArchitectureGraphGroup {
  id: string;
  type: string;
  label: string;
  runtime_unit_id?: string | null;
  node_ids: string[];
  confidence: ProjectBriefConfidence;
}

export interface ProfessionalArchitectureGraphFlow {
  id: string;
  name: string;
  node_ids: string[];
  edge_ids: string[];
  coverage: number;
  confidence: ProjectBriefConfidence;
}

export interface ProfessionalLimitation {
  subject: string;
  reason: string;
  related_paths: string[];
  affected_sections: string[];
}

export interface ProfessionalArchitectureGraph {
  nodes: ProfessionalArchitectureGraphNode[];
  edges: ProfessionalArchitectureGraphEdge[];
  groups: ProfessionalArchitectureGraphGroup[];
  principal_flows: ProfessionalArchitectureGraphFlow[];
  disconnected_valid_component_ids: string[];
  limitations: ProfessionalLimitation[];
}

export interface ProfessionalTechnology {
  usage_status?: "implementation_confirmed" | "declared_runtime_dependency" | "development_tooling" | "optional_configured";
  id: string;
  technology: string;
  category: string;
  repository_role: string;
  configured_in: string[];
  used_in: string[];
  components: string[];
  confidence: ProjectBriefConfidence;
  evidence: ProfessionalEvidenceReference[];
}

export interface ProfessionalSuggestedQuestion {
  id: string;
  question: string;
  basis: string;
  confidence: ProjectBriefConfidence;
  evidence?: ProfessionalEvidenceReference[];
}

export interface ProfessionalSectionConfidence {
  level: ProjectBriefConfidence;
  limitations: string[];
}

export interface ProfessionalAnalysis {
  profile: string;
  repository: string;
  project_brief: ProfessionalProjectBrief;
  capabilities: ProfessionalCapability[];
  important_files: ProfessionalImportantFile[];
  reading_plan: ProfessionalReadingPlanItem[];
  architecture_summary: ProfessionalArchitectureSummary;
  architecture_graph: ProfessionalArchitectureGraph;
  technology_roles: ProfessionalTechnology[];
  concerns: ProfessionalConcern[];
  confidence: ProjectBriefConfidence;
  section_confidence: Record<string, ProfessionalSectionConfidence>;
  limitations: ProfessionalLimitation[];
  suggested_questions: ProfessionalSuggestedQuestion[];
}

export type AskWajeezGrounding = "rag" | "analysis_context" | "limited";

export interface AskWajeezMeta {
  repo_full_name: string;
  grounding: AskWajeezGrounding;
  indexed_chunks: number;
  suggested_questions: string[];
}

export interface FocusedAppendix {
  tech_stack: TechStack | null;
  important_files: string[];
  important_file_evidence?: ImportantFileEvidence[];
  technical_details: ProjectStructure | null;
  raw_imports: ImportRelationship[];
  graph_internals: GraphJson | null;
  health_notes: string[];
  ingestion_summary: IngestionSummary | null;
  warnings: string[];
  readable_file_previews: FileContentItem[];
}

export interface DashboardRepo {
  id: string;
  owner: string;
  repo: string;
  description: string | null;
  language: string | null;
  stars: number;
  forks: number;
  metadata: Record<string, unknown>;
  updated_at: string;
}

export interface RagIndexing {
  enabled: boolean;
  indexed_chunks: number;
  status: string;
  reason?: string | null;
}

export interface AnalyzeResult {
  analysis_context_id?: string | null;
  repository_code_index?: {
    descriptor: boolean;
    repository: string;
    ref: string;
  } | null;
  owner: string;
  repo: string;
  status: string;
  analysis_mode?:
    | AnalysisSelectionMode
    | "standard"
    | "large_repo";
  repository_size_mode?: "standard" | "large_repo";
  surface_selection?: SurfaceSelection | null;
  tree_count?: number;
  selected_files_count?: number;
  read_files_count?: number;
  skipped_files_count?: number;
  coverage_notes?: string[];
  metadata: RepoMetadata | null;
  file_tree: FileTreeSummary | null;
  important_files_content: FileContentItem[] | null;
  important_file_details?: ImportantFileEvidence[];
  tech_stack: TechStack | null;
  structure: ProjectStructure | null;
  import_relationships: ImportRelationship[] | null;
  graph_json: GraphJson | null;
  ai_analysis: AIAnalysis | null;
  reading_path?: ReadingStep[];
  rag_indexing?: RagIndexing | null;
  ingestion_summary?: IngestionSummary | null;
  warnings?: string[];
  project_brief?: ProjectBrief | null;
  start_here?: StartHereItem[];
  architecture_map?: ArchitectureMap | null;
  ask_wajeez?: AskWajeezMeta | null;
  appendix?: FocusedAppendix | null;
  professional_analysis?: ProfessionalAnalysis | null;
  symbols?: Array<{
    name: string;
    kind: string;
    path: string;
    line: number;
  }>;
}

export interface ChatSource {
  file_path: string;
  chunk_index: number;
  score: number;
  symbol?: string;
  line_start?: number;
  line_end?: number;
  source_type?: string;
}

export interface ChatClarificationCandidate {
  file_path: string;
  symbol: string;
  qualified_symbol: string;
  kind: string;
  line_start: number;
  line_end: number;
}

export interface ChatMessage {
  id?: string;
  role: "user" | "assistant";
  content: string;
  sources?: ChatSource[];
  mode?: "rag" | "fallback" | "not_configured" | "error" | "clarification_required";
  confidence?: "high" | "medium" | "low";
  confidence_basis?: "retrieval" | "analysis_context" | "none";
  grounding?: EvidenceStrength;
  warnings?: string[];
  clarification_required?: boolean;
  clarification_candidates?: ChatClarificationCandidate[];
}

export type SaveStatus = "idle" | "saving" | "saved" | "failed" | "guest";
