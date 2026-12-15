import type { AnalyzeResult, ChatMessage } from "../types/wajeez";

export const MAX_CHAT_FALLBACK_CONTEXT_BYTES = 56_000;
const MAX_HISTORY_MESSAGES = 6;
const MAX_HISTORY_MESSAGE_CHARS = 2_000;

export interface ChatRepositoryIdentifier {
  owner: string;
  name: string;
  full_name: string;
}

export interface ChatApiResponse {
  answer?: unknown;
  sources?: unknown;
  mode?: unknown;
  confidence?: unknown;
  confidence_basis?: unknown;
  warnings?: unknown;
  clarification_required?: unknown;
  clarification_candidates?: unknown;
}

export interface ChatRequestPayload {
  question: string;
  repository: ChatRepositoryIdentifier;
  repository_id?: string;
  analysis_context_id?: string;
  analysis_context: Record<string, unknown>;
  recent_messages: Array<{ role: "user" | "assistant"; content: string }>;
}

interface CompactProfile {
  overviewChars: number;
  importantFiles: number;
  readingItems: number;
  readingChars: number;
  architectureNodes: number;
  architectureEdges: number;
  architectureChars: number;
  previewItems: number;
  previewChars: number;
  professionalItems: number;
  professionalEvidence: number;
  professionalChars: number;
}

const DEFAULT_PROFILE: CompactProfile = {
  overviewChars: 900,
  importantFiles: 24,
  readingItems: 6,
  readingChars: 500,
  architectureNodes: 8,
  architectureEdges: 10,
  architectureChars: 500,
  previewItems: 6,
  previewChars: 1_000,
  professionalItems: 10,
  professionalEvidence: 3,
  professionalChars: 500,
};

const TIGHT_PROFILE: CompactProfile = {
  overviewChars: 600,
  importantFiles: 20,
  readingItems: 5,
  readingChars: 300,
  architectureNodes: 6,
  architectureEdges: 8,
  architectureChars: 300,
  previewItems: 4,
  previewChars: 600,
  professionalItems: 7,
  professionalEvidence: 2,
  professionalChars: 320,
};

const MINIMAL_PROFILE: CompactProfile = {
  overviewChars: 300,
  importantFiles: 12,
  readingItems: 3,
  readingChars: 180,
  architectureNodes: 0,
  architectureEdges: 0,
  architectureChars: 240,
  previewItems: 2,
  previewChars: 300,
  professionalItems: 4,
  professionalEvidence: 1,
  professionalChars: 180,
};

const cleanText = (value: unknown, maxChars: number) => {
  if (typeof value !== "string") return "";
  const normalized = value.trim();
  return normalized.length > maxChars
    ? `${normalized.slice(0, maxChars)}... [truncated]`
    : normalized;
};

const compactRecord = (value: Record<string, string>) =>
  Object.fromEntries(Object.entries(value).filter(([, item]) => Boolean(item)));

const uniquePaths = (values: unknown[], limit: number) => {
  const seen = new Set<string>();
  const paths: string[] = [];

  for (const value of values) {
    const path = cleanText(value, 240);
    if (!path || seen.has(path)) continue;
    seen.add(path);
    paths.push(path);
    if (paths.length >= limit) break;
  }

  return paths;
};

const byteLength = (value: unknown) =>
  new TextEncoder().encode(JSON.stringify(value)).byteLength;

const compactEvidence = (
  values: Array<{
    path?: string;
    symbol?: string | null;
    line?: number | null;
    relationship?: string | null;
    target?: string | null;
    direct?: boolean;
    confidence?: string;
  }> | undefined,
  limit: number,
) =>
  (values ?? []).slice(0, limit).map((item) => ({
    path: cleanText(item.path, 240),
    symbol: cleanText(item.symbol, 120),
    line: typeof item.line === "number" ? item.line : undefined,
    relationship: cleanText(item.relationship, 80),
    target: cleanText(item.target, 240),
    direct: item.direct === true,
    confidence: cleanText(item.confidence, 12),
  }));

export const buildChatRepositoryIdentifier = (
  result: AnalyzeResult,
): ChatRepositoryIdentifier => {
  const owner = cleanText(result.owner, 39);
  const name = cleanText(result.repo, 100);
  const metadataFullName = cleanText(result.metadata?.full_name, 141);

  return {
    owner,
    name,
    full_name: metadataFullName || (owner && name ? `${owner}/${name}` : ""),
  };
};

const buildCompactContextForProfile = (
  result: AnalyzeResult,
  profile: CompactProfile,
) => {
  const repository = buildChatRepositoryIdentifier(result);
  const projectOverview = compactRecord({
    summary: cleanText(
      result.project_brief?.what_it_does || result.ai_analysis?.overview,
      profile.overviewChars,
    ),
    why_it_exists: cleanText(
      result.project_brief?.why_it_exists,
      profile.overviewChars,
    ),
    how_it_works: cleanText(
      result.project_brief?.how_it_works ||
        result.ai_analysis?.architecture_summary,
      profile.overviewChars,
    ),
    what_matters_most: cleanText(
      result.project_brief?.what_matters_most ||
        result.project_brief?.most_important_thing,
      profile.overviewChars,
    ),
  });

  const importantFiles = uniquePaths(
    [
      ...(result.project_brief?.evidence_files ?? []),
      ...(result.start_here ?? []).map((item) => item.path),
      ...(result.file_tree?.important_files ?? []),
      ...(result.appendix?.important_files ?? []),
      ...(result.important_files_content ?? []).map((item) => item.path),
    ],
    profile.importantFiles,
  );

  const readingPath =
    result.start_here && result.start_here.length > 0
      ? result.start_here.slice(0, profile.readingItems).map((item) => ({
          path: cleanText(item.path, 240),
          reason: cleanText(item.reason, profile.readingChars),
          what_to_notice: cleanText(
            item.what_to_notice,
            profile.readingChars,
          ),
          category: cleanText(item.category, 40),
        }))
      : (result.reading_path ?? [])
          .slice(0, profile.readingItems)
          .map((item) => ({
            title: cleanText(item.title, 160),
            description: cleanText(item.description, profile.readingChars),
            reason: cleanText(item.reason, profile.readingChars),
            files: uniquePaths(item.files ?? [], 4),
          }));

  const architecture = result.architecture_map;
  const architectureSummary = architecture
    ? {
        summary: cleanText(architecture.summary, profile.architectureChars),
        nodes: architecture.nodes
          .slice(0, profile.architectureNodes)
          .map((node) => ({
            id: cleanText(node.id, 100),
            label: cleanText(node.label, 160),
            type: cleanText(node.type, 40),
            description: cleanText(
              node.description,
              profile.architectureChars,
            ),
            files: uniquePaths(node.files ?? [], 3),
          })),
        edges: architecture.edges
          .slice(0, profile.architectureEdges)
          .map((edge) => ({
            source: cleanText(edge.source, 100),
            target: cleanText(edge.target, 100),
            relationship: cleanText(
              edge.relationship,
              profile.architectureChars,
            ),
            evidence_files: uniquePaths(edge.evidence_files ?? [], 2),
          })),
      }
    : {
        summary: cleanText(
          result.ai_analysis?.architecture_summary,
          profile.architectureChars,
        ),
        nodes: [],
        edges: [],
      };

  const selectedSourcePreviews = (result.important_files_content ?? [])
    .slice(0, profile.previewItems)
    .map((item) => ({
      path: cleanText(item.path, 240),
      language_hint: cleanText(item.language_hint, 60),
      preview: cleanText(item.content_preview, profile.previewChars),
    }))
    .filter((item) => Boolean(item.path));

  const professional = result.professional_analysis;
  const professionalPaths = new Set(
    professional
      ? [
          ...professional.project_brief.evidence.map((item) => item.path),
          ...professional.capabilities.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.important_files.map((item) => item.path),
          ...professional.important_files.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.reading_plan.map((item) => item.path),
          ...professional.reading_plan.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.architecture_summary.runtime_units.flatMap(
            (item) => item.entry_points,
          ),
          ...professional.architecture_summary.runtime_units.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.architecture_summary.components.flatMap(
            (item) => item.files,
          ),
          ...professional.architecture_summary.components.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.architecture_summary.interfaces.map(
            (item) => item.handler_file,
          ),
          ...professional.architecture_summary.interfaces.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
          ...professional.architecture_summary.principal_flows.flatMap((flow) =>
            flow.transitions.flatMap((transition) =>
              transition.evidence.map((evidence) => evidence.path),
            ),
          ),
          ...professional.architecture_graph.nodes.flatMap((node) => [
            ...node.owned_files,
            ...node.evidence.map((evidence) => evidence.path),
          ]),
          ...professional.architecture_graph.edges.flatMap((edge) =>
            edge.evidence.map((evidence) => evidence.path),
          ),
          ...professional.technology_roles.flatMap((item) => [
            ...item.configured_in,
            ...item.used_in,
            ...item.evidence.map((evidence) => evidence.path),
          ]),
          ...professional.concerns.flatMap((item) =>
            item.evidence.map((evidence) => evidence.path),
          ),
        ]
      : [],
  );
  const professionalEvidence = professional
    ? {
        project_brief: {
          identity: cleanText(
            professional.project_brief.identity,
            profile.professionalChars,
          ),
          behavior: cleanText(
            professional.project_brief.behavior,
            profile.professionalChars,
          ),
          users_and_triggers: cleanText(
            professional.project_brief.users_and_triggers,
            profile.professionalChars,
          ),
          runtime_model: cleanText(
            professional.project_brief.runtime_model,
            profile.professionalChars,
          ),
          execution_model: cleanText(
            professional.project_brief.execution_model,
            profile.professionalChars,
          ),
          confidence: professional.project_brief.confidence,
          evidence: compactEvidence(
            professional.project_brief.evidence,
            profile.professionalEvidence,
          ),
        },
        capabilities: professional.capabilities
          .slice(0, profile.professionalItems)
          .map((item) => ({
            id: cleanText(item.id, 100),
            name: cleanText(item.name, 160),
            description: cleanText(
              item.description,
              profile.professionalChars,
            ),
            components: item.components.slice(0, 4),
            entry_points: uniquePaths(item.entry_points, 3),
            principal_flow: cleanText(item.principal_flow, 100),
            confidence: item.confidence,
            evidence: compactEvidence(
              item.evidence,
              profile.professionalEvidence,
            ),
          })),
        verified_symbols: (result.symbols ?? [])
          .filter((item) => professionalPaths.has(item.path))
          .slice(0, profile.professionalItems * 3)
          .map((item) => ({
            name: cleanText(item.name, 120),
            kind: cleanText(item.kind, 60),
            path: cleanText(item.path, 240),
            line: item.line,
          })),
        important_files: professional.important_files
          .slice(0, profile.professionalItems)
          .map((item) => ({
            path: cleanText(item.path, 240),
            role: cleanText(item.role, 80),
            why_it_matters: cleanText(
              item.why_it_matters,
              profile.professionalChars,
            ),
            important_symbols: item.important_symbols.slice(0, 3),
            components: item.components.slice(0, 3),
            principal_flows: item.principal_flows.slice(0, 3),
            confidence: item.confidence,
            evidence: compactEvidence(
              item.evidence,
              profile.professionalEvidence,
            ),
          })),
        reading_plan: professional.reading_plan
          .slice(0, profile.professionalItems)
          .map((item) => ({
            order: item.order,
            path: cleanText(item.path, 240),
            why_now: cleanText(item.why_now, profile.professionalChars),
            what_to_understand: cleanText(
              item.what_to_understand,
              profile.professionalChars,
            ),
            connects_to_next: uniquePaths(item.connects_to_next, 3),
            principal_flows: item.principal_flows.slice(0, 3),
            confidence: item.confidence,
            evidence: compactEvidence(
              item.evidence,
              profile.professionalEvidence,
            ),
          })),
        architecture_summary: {
          summary: cleanText(
            professional.architecture_summary.summary,
            profile.professionalChars,
          ),
          runtime_units: professional.architecture_summary.runtime_units
            .slice(0, profile.professionalItems)
            .map((item) => ({
              id: cleanText(item.id, 100),
              name: cleanText(item.name, 140),
              type: cleanText(item.type, 60),
              responsibility: cleanText(
                item.responsibility,
                profile.professionalChars,
              ),
              entry_points: uniquePaths(item.entry_points, 3),
              confidence: item.confidence,
              evidence: compactEvidence(
                item.evidence,
                profile.professionalEvidence,
              ),
            })),
          components: professional.architecture_summary.components
            .slice(0, profile.professionalItems)
            .map((item) => ({
              id: cleanText(item.id, 100),
              name: cleanText(item.name, 140),
              type: cleanText(item.type, 60),
              responsibility: cleanText(
                item.responsibility,
                profile.professionalChars,
              ),
              files: uniquePaths(item.files, 4),
              symbols: item.symbols.slice(0, 4),
              confidence: item.confidence,
              evidence: compactEvidence(
                item.evidence,
                profile.professionalEvidence,
              ),
            })),
          interfaces: professional.architecture_summary.interfaces
            .slice(0, profile.professionalItems)
            .map((item) => ({
              id: cleanText(item.id, 100),
              name: cleanText(item.name, 140),
              type: cleanText(item.type, 60),
              trigger: cleanText(item.trigger, 160),
              method: cleanText(item.method, 16),
              path: cleanText(item.path, 240),
              handler_file: cleanText(item.handler_file, 240),
              handler_symbol: cleanText(item.handler_symbol, 120),
              confidence: item.confidence,
              evidence: compactEvidence(
                item.evidence,
                profile.professionalEvidence,
              ),
            })),
          principal_flows: professional.architecture_summary.principal_flows
            .slice(0, 3)
            .map((flow) => ({
              id: cleanText(flow.id, 100),
              name: cleanText(flow.name, 180),
              type: cleanText(flow.type, 60),
              completeness: flow.completeness,
              confidence: flow.confidence,
              steps: flow.steps.slice(0, 8).map((step) => ({
                id: cleanText(step.id, 100),
                label: cleanText(step.label, 140),
                file: cleanText(step.file, 240),
                symbol: cleanText(step.symbol, 120),
                component_id: cleanText(step.component_id, 100),
                external: step.external,
              })),
              transitions: flow.transitions.slice(0, 7).map((transition) => ({
                source: cleanText(transition.source, 100),
                target: cleanText(transition.target, 100),
                relationship: cleanText(transition.relationship, 80),
                direct: transition.direct,
                confidence: transition.confidence,
                evidence: compactEvidence(
                  transition.evidence,
                  profile.professionalEvidence,
                ),
              })),
              limitations: flow.limitations
                .slice(0, 3)
                .map((item) => cleanText(item, profile.professionalChars)),
            })),
          confidence: professional.architecture_summary.confidence,
          evidence: compactEvidence(
            professional.architecture_summary.evidence,
            profile.professionalEvidence,
          ),
        },
        architecture_graph: {
          nodes: professional.architecture_graph.nodes
            .slice(0, profile.professionalItems)
            .map((node) => ({
              id: cleanText(node.id, 100),
              type: cleanText(node.type, 60),
              label: cleanText(node.label, 140),
              responsibility: cleanText(
                node.responsibility,
                profile.professionalChars,
              ),
              owned_files: uniquePaths(node.owned_files, 4),
              owned_symbols: node.owned_symbols.slice(0, 4),
              runtime_unit_id: cleanText(node.runtime_unit_id, 100),
              principal_flow_ids: node.principal_flow_ids.slice(0, 3),
              confidence: node.confidence,
              evidence: compactEvidence(
                node.evidence,
                profile.professionalEvidence,
              ),
            })),
          edges: professional.architecture_graph.edges
            .slice(0, profile.professionalItems * 2)
            .map((edge) => ({
              id: cleanText(edge.id, 100),
              source: cleanText(edge.source, 100),
              target: cleanText(edge.target, 100),
              relationship: cleanText(edge.relationship, 80),
              label: cleanText(edge.label, 100),
              principal_flow_ids: edge.principal_flow_ids.slice(0, 3),
              direct: edge.direct,
              confidence: edge.confidence,
              evidence: compactEvidence(
                edge.evidence,
                profile.professionalEvidence,
              ),
            })),
        },
        technology_roles: professional.technology_roles
          .slice(0, profile.professionalItems)
          .map((item) => ({
            technology: cleanText(item.technology, 120),
            repository_role: cleanText(
              item.repository_role,
              profile.professionalChars,
            ),
            configured_in: uniquePaths(item.configured_in, 3),
            used_in: uniquePaths(item.used_in, 3),
            confidence: item.confidence,
            evidence: compactEvidence(
              item.evidence,
              profile.professionalEvidence,
            ),
          })),
        concerns: professional.concerns
          .slice(0, profile.professionalItems)
          .map((item) => ({
            id: cleanText(item.id, 100),
            type: cleanText(item.type, 60),
            mechanism: cleanText(item.mechanism, profile.professionalChars),
            owning_components: item.owning_components.slice(0, 4),
            consumers: item.consumers.slice(0, 4),
            confidence: item.confidence,
            evidence: compactEvidence(
              item.evidence,
              profile.professionalEvidence,
            ),
          })),
        confidence: professional.confidence,
        section_confidence: professional.section_confidence,
        limitations: professional.limitations.slice(0, 8).map((item) => ({
          subject: cleanText(item.subject, 120),
          reason: cleanText(item.reason, profile.professionalChars),
          related_paths: uniquePaths(item.related_paths, 4),
          affected_sections: item.affected_sections.slice(0, 5),
        })),
        suggested_questions: professional.suggested_questions
          .slice(0, 8)
          .map((item) => ({
            question: cleanText(item.question, profile.professionalChars),
            basis: cleanText(item.basis, profile.professionalChars),
            confidence: item.confidence,
          })),
      }
    : undefined;

  const selection = result.surface_selection;
  const surfaceSelection = selection
    ? {
        analysis_mode: selection.analysis_mode,
        selected_surface_id: selection.selected_surface_id,
        reason: cleanText(selection.reason, profile.professionalChars),
        confidence: selection.confidence,
        candidate_surfaces: selection.candidate_surfaces
          .filter(
            (item) =>
              !selection.selected_surface_id ||
              item.surface_id === selection.selected_surface_id,
          )
          .slice(0, 4)
          .map((item) => ({
            surface_id: cleanText(item.surface_id, 100),
            label: cleanText(item.label, 160),
            product_role: cleanText(item.product_role, 100),
            root: cleanText(item.root, 240),
            reason: cleanText(item.reason, profile.professionalChars),
            confidence: item.confidence,
            verified_anchors: item.verified_anchors.slice(0, 3).map((anchor) => ({
              path: cleanText(anchor.path, 240),
              anchor_type: cleanText(anchor.anchor_type, 80),
              evidence: cleanText(anchor.evidence, profile.professionalChars),
              symbol: cleanText(anchor.symbol, 120),
            })),
          })),
      }
    : undefined;

  return {
    repository,
    repository_code_index: compactIndexHandle(result),
    surface_selection: surfaceSelection,
    professional_evidence: professionalEvidence,
    project_overview: projectOverview,
    important_files: importantFiles,
    reading_path: readingPath,
    architecture_summary: architectureSummary,
    selected_source_previews: selectedSourcePreviews,
  };
};

const compactIndexHandle = (result: AnalyzeResult) => {
  const index = result.repository_code_index;
  if (!index?.descriptor || !/^[a-f0-9]{40}$/i.test(index.ref)) return undefined;
  const repository = buildChatRepositoryIdentifier(result).full_name;
  if (index.repository.toLowerCase() !== repository.toLowerCase()) return undefined;
  return { descriptor: true, repository, ref: index.ref };
};

const compactAnalysisContextId = (result: AnalyzeResult) => {
  if (result.analysis_context_id == null) return undefined;
  if (typeof result.analysis_context_id !== "string") {
    throw new Error("Invalid analysis context ID");
  }
  const id = result.analysis_context_id.trim();
  if (!id || id.length > 256 || /[\u0000-\u001f]/.test(id)) {
    throw new Error("Invalid analysis context ID");
  }
  return id;
};

const buildIdentityChatContext = (result: AnalyzeResult) => {
  const index = compactIndexHandle(result);
  return {
    repository: buildChatRepositoryIdentifier(result),
    ...(index ? { repository_code_index: index } : {}),
    ...(result.surface_selection
      ? { surface_selection: {
          analysis_mode: result.surface_selection.analysis_mode,
          selected_surface_id: result.surface_selection.selected_surface_id,
        } }
      : {}),
  };
};

export const buildCompactChatContext = (result: AnalyzeResult) => {
  for (const profile of [DEFAULT_PROFILE, TIGHT_PROFILE, MINIMAL_PROFILE]) {
    const compact = buildCompactContextForProfile(result, profile);
    if (byteLength(compact) <= MAX_CHAT_FALLBACK_CONTEXT_BYTES) {
      return compact;
    }
  }

  const repository = buildChatRepositoryIdentifier(result);
  return {
    repository,
    repository_code_index: compactIndexHandle(result),
    surface_selection: result.surface_selection
      ? {
          analysis_mode: result.surface_selection.analysis_mode,
          selected_surface_id: result.surface_selection.selected_surface_id,
          confidence: result.surface_selection.confidence,
        }
      : undefined,
    professional_evidence: result.professional_analysis
      ? {
          project_brief: {
            identity: cleanText(
              result.professional_analysis.project_brief.identity,
              160,
            ),
            confidence: result.professional_analysis.project_brief.confidence,
            evidence: compactEvidence(
              result.professional_analysis.project_brief.evidence,
              1,
            ),
          },
          confidence: result.professional_analysis.confidence,
          limitations: result.professional_analysis.limitations
            .slice(0, 2)
            .map((item) => ({
              subject: cleanText(item.subject, 80),
              reason: cleanText(item.reason, 120),
              related_paths: uniquePaths(item.related_paths, 1),
            })),
        }
      : undefined,
    project_overview: compactRecord({
      summary: cleanText(
        result.project_brief?.what_it_does || result.ai_analysis?.overview,
        160,
      ),
    }),
    important_files: uniquePaths(
      result.file_tree?.important_files ?? [],
      8,
    ),
    reading_path: [],
    architecture_summary: {
      summary: cleanText(result.architecture_map?.summary, 160),
      nodes: [],
      edges: [],
    },
    selected_source_previews: [],
  };
};

export const buildBoundedChatHistory = (messages: ChatMessage[]) =>
  messages
    .slice(-MAX_HISTORY_MESSAGES)
    .map(({ role, content }) => ({
      role,
      content: cleanText(content, MAX_HISTORY_MESSAGE_CHARS),
    }))
    .filter(({ content }) => Boolean(content));

export const buildChatRequestPayload = ({
  question,
  result,
  repositoryId,
  messages,
}: {
  question: string;
  result: AnalyzeResult;
  repositoryId?: string | null;
  messages: ChatMessage[];
}): ChatRequestPayload => {
  const analysisContextId = compactAnalysisContextId(result);
  const payload: ChatRequestPayload = {
    question,
    repository: buildChatRepositoryIdentifier(result),
    analysis_context: analysisContextId
      ? buildIdentityChatContext(result)
      : buildCompactChatContext(result),
    recent_messages: buildBoundedChatHistory(messages),
  };

  if (analysisContextId) payload.analysis_context_id = analysisContextId;

  if (repositoryId) {
    payload.repository_id = repositoryId;
  }

  return payload;
};
