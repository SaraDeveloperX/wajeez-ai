"use client";

import { useCallback, useState, useEffect, useRef } from "react";
import { getGitHubOAuthAvailability, supabase } from "@/lib/supabase";
import { APP_COPY } from "@/lib/copy";
import {
  ASK_PERSISTENCE_UNAVAILABLE_MESSAGE,
  getApiErrorMessage,
  getNetworkErrorMessage,
  normalizeGitHubRepositoryUrl,
  parseApiJson,
} from "@/lib/analysisRequest";
import {
  buildChatRequestPayload,
  type ChatApiResponse,
} from "@/lib/chatRequest";
import {
  AUTH_CALLBACK_ERROR_PARAM,
  clearAuthCallbackPending,
  getOAuthCallbackUrl,
  isAuthCallbackPending,
  markAuthCallbackPending,
} from "@/lib/oauthCallback";
import AuthBar from "@/components/shared/AuthBar";
import { useViewTransition } from "@/components/shared/useViewTransition";
import LandingPage from "@/components/landing/LandingPage";
import { Dashboard, ResultsPage, SurfaceSelectionStep } from "@/components/results";
import type { User } from "@supabase/supabase-js";
import type {
  AnalyzeResult,
  ArchitectureMap,
  ArchitectureMapNode,
  AskWajeezGrounding,
  ChatMessage,
  ChatSource,
  DashboardRepo,
  FocusedAppendix,
  StartHereCategory,
  StartHereItem,
  RepoMetadata,
  SaveStatus,
} from "@/types/wajeez";

const getApiBase = (missingMessage = "NEXT_PUBLIC_API_URL is not configured.") => {
  if (process.env.NEXT_PUBLIC_USE_API_PROXY === "true") return "";
  const value = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (!value) {
    throw new Error(missingMessage);
  }
  return value.replace(/\/$/, "");
};

type AppView = "create" | "saved" | "surface" | "brief";

type PostLoginIntent = {
  repoUrl?: string;
  createdAt: number;
};

const POST_LOGIN_INTENT_KEY = "wajeez:post-login-intent";
const POST_LOGIN_INTENT_TTL = 10 * 60 * 1000;

const createAbortError = () => {
  const error = new Error("The operation was aborted.");
  error.name = "AbortError";
  return error;
};

const withAbortSignal = async <T,>(
  operation: Promise<T>,
  signal: AbortSignal,
): Promise<T> => {
  if (signal.aborted) throw createAbortError();

  return new Promise<T>((resolve, reject) => {
    const handleAbort = () => reject(createAbortError());
    signal.addEventListener("abort", handleAbort, { once: true });
    operation.then(resolve, reject).finally(() => {
      signal.removeEventListener("abort", handleAbort);
    });
  });
};

let chatMessageSequence = 0;

const createChatMessageId = (role: ChatMessage["role"]) => {
  chatMessageSequence += 1;
  return `${role}-${Date.now().toString(36)}-${chatMessageSequence}`;
};

const AUTH_REDIRECT_PARAMS = [
  "access_token",
  "refresh_token",
  "provider_token",
  "provider_refresh_token",
  "expires_at",
  "expires_in",
  "token_type",
  "type",
  "code",
  "state",
  "sb",
  AUTH_CALLBACK_ERROR_PARAM,
  "error",
  "error_code",
  "error_description",
];

const cleanAuthRedirectUrl = () => {
  if (typeof window === "undefined") return;

  const currentUrl = new URL(window.location.href);
  let shouldReplace = false;

  if (window.location.hash) {
    const hashParams = new URLSearchParams(window.location.hash.slice(1));
    const hasAuthHash = AUTH_REDIRECT_PARAMS.some((param) =>
      hashParams.has(param),
    );

    if (hasAuthHash) {
      currentUrl.hash = "";
      shouldReplace = true;
    }
  }

  AUTH_REDIRECT_PARAMS.forEach((param) => {
    if (currentUrl.searchParams.has(param)) {
      currentUrl.searchParams.delete(param);
      shouldReplace = true;
    }
  });

  if (!shouldReplace) return;

  const cleanUrl = `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`;
  window.history.replaceState(window.history.state, document.title, cleanUrl);
};

const readPostLoginIntent = (): PostLoginIntent | null => {
  if (typeof window === "undefined") return null;

  const raw = window.sessionStorage.getItem(POST_LOGIN_INTENT_KEY);
  if (!raw) return null;

  window.sessionStorage.removeItem(POST_LOGIN_INTENT_KEY);

  try {
    const parsed = JSON.parse(raw) as Partial<PostLoginIntent>;
    const createdAt =
      typeof parsed.createdAt === "number" ? parsed.createdAt : 0;

    if (Date.now() - createdAt > POST_LOGIN_INTENT_TTL) {
      return null;
    }

    return {
      createdAt,
      repoUrl:
        typeof parsed.repoUrl === "string" && parsed.repoUrl.trim()
          ? parsed.repoUrl.trim()
          : undefined,
    };
  } catch {
    return null;
  }
};

const writePostLoginIntent = (repoUrl: string) => {
  if (typeof window === "undefined") return;

  const intent: PostLoginIntent = {
    createdAt: Date.now(),
    repoUrl: repoUrl.trim() || undefined,
  };

  window.sessionStorage.setItem(POST_LOGIN_INTENT_KEY, JSON.stringify(intent));
};

const asAnalyzeSnapshot = (value: unknown): Partial<AnalyzeResult> | null => {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return value as Partial<AnalyzeResult>;
};

const FOCUSED_QUESTIONS = [
  "Where should I start reading this repository?",
  "How does the main flow work?",
  "Which files matter most?",
  "How is the architecture organized?",
] as const;

const cleanText = (value: unknown) =>
  typeof value === "string" ? value.trim() : "";

const safeArray = <T,>(value: T[] | null | undefined): T[] =>
  Array.isArray(value) ? value : [];

const uniqueStrings = (values: Array<string | null | undefined>) =>
  Array.from(
    new Set(
      values
        .map((value) => cleanText(value))
        .filter((value) => value.length > 0),
    ),
  );

const basename = (path: string) =>
  path.split("/").pop()?.toLowerCase() ?? path.toLowerCase();

const pathParts = (path: string) =>
  path
    .toLowerCase()
    .split("/")
    .filter((part) => part.length > 0);

const hasPathPart = (path: string, parts: string[]) => {
  const normalized = pathParts(path);
  return parts.some((part) => normalized.includes(part));
};

const isConfigPath = (path: string) => {
  const name = basename(path);

  return (
    name === "angular.json" ||
    name === "build.gradle" ||
    name === "cargo.toml" ||
    name === "dockerfile" ||
    name === "go.mod" ||
    name === "package.json" ||
    name === "pipfile" ||
    name === "pom.xml" ||
    name === "pyproject.toml" ||
    name === "requirements.txt" ||
    name === "tsconfig.json" ||
    name.startsWith("docker-compose.") ||
    name.startsWith("next.config.") ||
    name.startsWith("postcss.config.") ||
    name.startsWith("tailwind.config.") ||
    name.startsWith("vite.config.") ||
    name.startsWith("webpack.config.")
  );
};

const collectEvidenceFiles = (result: AnalyzeResult) =>
  uniqueStrings([
    ...safeArray(result.important_files_content).map((file) => file.path),
    ...safeArray(result.reading_path).flatMap((step) =>
      safeArray(step.files),
    ),
    ...safeArray(result.structure?.entry_points),
    ...safeArray(result.file_tree?.important_files),
  ]).slice(0, 6);

const startHereCategoryFor = (
  path: string,
  entryPoints: string[],
): StartHereCategory => {
  const lower = path.toLowerCase();

  if (basename(path).startsWith("readme") || lower.startsWith("docs/")) {
    return "overview";
  }

  if (isConfigPath(path)) return "setup";
  if (entryPoints.includes(path)) return "entry_point";

  if (
    hasPathPart(path, [
      "api",
      "app",
      "controllers",
      "pages",
      "routes",
      "services",
      "analyzers",
      "components",
    ])
  ) {
    return "core_flow";
  }

  return "supporting";
};

const startHereNotice = (category: StartHereCategory) => {
  if (category === "overview") {
    return "Notice the stated purpose, setup notes, usage examples, and constraints.";
  }
  if (category === "setup") {
    return "Notice dependencies, scripts, runtime assumptions, and framework markers.";
  }
  if (category === "entry_point") {
    return "Notice what starts here, what gets imported, and where control moves next.";
  }
  if (category === "core_flow") {
    return "Notice request flow, service boundaries, data movement, and important calls.";
  }
  return "Notice supporting contracts, shared helpers, tests, or operational assumptions.";
};

const deriveStartHere = (result: AnalyzeResult): StartHereItem[] => {
  if (Array.isArray(result.start_here) && result.start_here.length > 0) {
    return result.start_here.map((item, index) => ({
      order: typeof item.order === "number" ? item.order : index + 1,
      path: cleanText(item.path),
      reason: cleanText(item.reason),
      what_to_notice: cleanText(item.what_to_notice),
      category: item.category,
    }));
  }

  const entryPoints = uniqueStrings(safeArray(result.structure?.entry_points));
  const candidates: Array<{ path: string; reason?: string }> = [];

  safeArray(result.reading_path).forEach((step) => {
    safeArray(step.files).forEach((path) => {
      candidates.push({ path, reason: step.reason });
    });
  });

  entryPoints.forEach((path) => candidates.push({ path }));
  safeArray(result.important_files_content).forEach((file) =>
    candidates.push({ path: file.path }),
  );
  safeArray(result.file_tree?.important_files).forEach((path) =>
    candidates.push({ path }),
  );

  const seen = new Set<string>();
  const items: StartHereItem[] = [];

  for (const candidate of candidates) {
    const path = cleanText(candidate.path);
    if (!path || seen.has(path)) continue;

    seen.add(path);
    const category = startHereCategoryFor(path, entryPoints);

    items.push({
      order: items.length + 1,
      path,
      reason:
        cleanText(candidate.reason) ||
        "Open this file to build context before moving deeper into the repository.",
      what_to_notice: startHereNotice(category),
      category,
    });

    if (items.length >= 6) break;
  }

  return items;
};


const cleanEvidenceFiles = (files?: string[]): string[] => {
  return safeArray(files).filter(f => {
    const trimmed = f.trim();
    if (!trimmed) return false;
    // Reject long code-like strings or raw imports
    if (trimmed.startsWith("import ") || trimmed.startsWith("from ")) return false;
    // Simple heuristic for spaces (file paths shouldn't contain multiple spaces like source code)
    if (trimmed.split(" ").length > 2) return false;
    // Reject if it looks like raw snippet or missing extension logic
    if (trimmed.includes(";") || trimmed.includes("{") || trimmed.includes("}")) return false;
    return true;
  });
};

const deriveArchitectureMap = (result: AnalyzeResult): ArchitectureMap => {
  // 1. Preserve backend architecture_map whenever it exists, but clean its evidence.
  if (result.architecture_map && result.architecture_map.nodes && result.architecture_map.nodes.length > 0) {
    return {
      ...result.architecture_map,
      nodes: result.architecture_map.nodes.map(node => ({
        ...node,
        files: cleanEvidenceFiles(node.files)
      })),
      edges: result.architecture_map.edges.map(edge => ({
        ...edge,
        evidence_files: cleanEvidenceFiles(edge.evidence_files)
      }))
    };
  }

  // 2. Only use the generic Repository fallback when architecture_map is truly missing or empty.
  // 3. Remove unsafe frontend guessing completely (no UI/API/LLM/Auth).
  const nodes: ArchitectureMapNode[] = [
    {
      id: "unknown",
      label: "Repository",
      type: "unknown",
      description: "Architecture details are limited for this saved analysis. The structure could not be fully inferred.",
      files: cleanEvidenceFiles(collectEvidenceFiles(result)).slice(0, 5),
    }
  ];

  // 4. Do not show fallback wording like "Derived fallback architecture areas".
  return {
    summary: "Repository structure overview is limited.",
    nodes,
    edges: [],
  };
};

const deriveAskWajeez = (
  result: AnalyzeResult,
  startHere: StartHereItem[],
) => {
  if (result.ask_wajeez) return result.ask_wajeez;

  let grounding: AskWajeezGrounding = "limited";
  if (
    result.rag_indexing?.status === "completed" &&
    (result.rag_indexing.indexed_chunks ?? 0) > 0
  ) {
    grounding = "rag";
  } else if (
    result.ai_analysis ||
    result.project_brief ||
    startHere.length > 0 ||
    result.architecture_map
  ) {
    grounding = "analysis_context";
  }

  const firstStartFile = startHere[0]?.path;

  return {
    repo_full_name:
      cleanText(result.metadata?.full_name) ||
      `${cleanText(result.owner)}/${cleanText(result.repo)}`,
    grounding,
    indexed_chunks: result.rag_indexing?.indexed_chunks ?? 0,
    suggested_questions: [
      ...FOCUSED_QUESTIONS,
      ...(firstStartFile ? [`What should I notice in ${firstStartFile}?`] : []),
    ],
  };
};

const deriveAppendix = (result: AnalyzeResult): FocusedAppendix => {
  if (result.appendix) return result.appendix;

  return {
    tech_stack: result.tech_stack,
    important_files: uniqueStrings([
      ...safeArray(result.file_tree?.important_files),
      ...safeArray(result.important_files_content).map((file) => file.path),
    ]),
    technical_details: result.structure,
    raw_imports: safeArray(result.import_relationships),
    graph_internals: result.graph_json,
    health_notes: safeArray(result.ai_analysis?.health_notes),
    ingestion_summary: result.ingestion_summary ?? null,
    warnings: safeArray(result.warnings),
    readable_file_previews: safeArray(result.important_files_content),
  };
};

const normalizeAnalyzeResult = (result: AnalyzeResult): AnalyzeResult => {
  const startHere = deriveStartHere(result);
  const architectureMap = deriveArchitectureMap(result);
  const normalizedBase: AnalyzeResult = {
    ...result,
    reading_path: safeArray(result.reading_path),
    warnings: safeArray(result.warnings),
    project_brief: result.project_brief ?? null,
    start_here: startHere,
    architecture_map: architectureMap,
  };

  return {
    ...normalizedBase,
    ask_wajeez: deriveAskWajeez(normalizedBase, startHere),
    appendix: deriveAppendix(normalizedBase),
  };
};

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

const fetchLatestAnalysisSnapshot = async (repositoryId: string) => {
  try {
    const { data, error } = await supabase
      .from("analysis_history")
      .select("result_snapshot")
      .eq("repository_id", repositoryId)
      .order("created_at", { ascending: false })
      .limit(1)
      .maybeSingle();

    if (error) {
      throw new Error(ASK_PERSISTENCE_UNAVAILABLE_MESSAGE);
    }

    if (data === null) return null;
    const snapshot = asAnalyzeSnapshot(data?.result_snapshot);
    if (!snapshot) throw new Error(ASK_PERSISTENCE_UNAVAILABLE_MESSAGE);
    return snapshot;
  } catch {
    throw new Error(ASK_PERSISTENCE_UNAVAILABLE_MESSAGE);
  }
};

export default function Home() {
  const copy = APP_COPY.app;
  const errors = copy.errors;

  const [appView, setAppView] = useState<AppView>("create");
  const { viewRef, transitionTo } = useViewTransition(appView, setAppView);
  const [briefReturnView, setBriefReturnView] =
    useState<"create" | "saved">("create");
  const [repoUrl, setRepoUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [authRedirecting, setAuthRedirecting] = useState(false);
  const [result, setResult] = useState<AnalyzeResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("idle");
  const [dashboardRepos, setDashboardRepos] = useState<DashboardRepo[]>([]);
  const [loadingDashboard, setLoadingDashboard] = useState(false);
  const [dashboardError, setDashboardError] = useState<string | null>(null);
  const [openingRepoId, setOpeningRepoId] = useState<string | null>(null);
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [chatLoading, setChatLoading] = useState(false);
  const [chatRepositoryId, setChatRepositoryId] = useState<string | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [authLoading, setAuthLoading] = useState(true);

  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const askPanelRef = useRef<HTMLElement | null>(null);
  const chatInputRef = useRef<HTMLTextAreaElement | null>(null);
  const analyzeAbortController = useRef<AbortController | null>(null);
  const chatAbortController = useRef<AbortController | null>(null);
  const analyzeSubmittingRef = useRef(false);
  const chatSubmittingRef = useRef(false);
  const authEntryHandledRef = useRef(false);
  const dashboardUserIdRef = useRef<string | null>(null);
  const saveRequestIdRef = useRef(0);
  const openRequestIdRef = useRef(0);

  const fetchDashboard = useCallback(async (currentUser: User) => {
    setLoadingDashboard(true);
    setDashboardError(null);

    try {
      const { data, error } = await supabase
        .from("repositories")
        .select("*")
        .eq("user_id", currentUser.id)
        .order("updated_at", { ascending: false });

      if (error) throw error;

      setDashboardRepos(data || []);
    } catch {
      setDashboardError(APP_COPY.dashboard.errorMessage);
    } finally {
      setLoadingDashboard(false);
    }
  }, []);

  const applyAuthenticatedEntry = useCallback(
    (currentUser: User) => {
      setAuthRedirecting(false);
      setUser(currentUser);
      setAuthLoading(false);

      if (dashboardUserIdRef.current !== currentUser.id) {
        openRequestIdRef.current += 1;
        setOpeningRepoId(null);
        dashboardUserIdRef.current = currentUser.id;
        fetchDashboard(currentUser);
      }

      if (authEntryHandledRef.current) return;
      authEntryHandledRef.current = true;

      const intent = readPostLoginIntent();

      if (intent?.repoUrl) {
        setRepoUrl(intent.repoUrl);
        setAppView("create");
        setBriefReturnView("create");
      }
    },
    [fetchDashboard],
  );

  useEffect(() => {
    let active = true;
    let authEventReceived = false;

    const callbackError =
      new URL(window.location.href).searchParams.get(
        AUTH_CALLBACK_ERROR_PARAM,
      );
    let authErrorFrame: number | null = null;

    if (callbackError) {
      authErrorFrame = window.requestAnimationFrame(() => {
        if (active) setError(callbackError === "cancelled" ? errors.authCancelled : errors.authCallback);
      });
    }

    const applySignedOutState = (force = false) => {
      setAuthLoading(false);
      if (!force && isAuthCallbackPending()) return;

      openRequestIdRef.current += 1;
      setOpeningRepoId(null);
      authEntryHandledRef.current = false;
      dashboardUserIdRef.current = null;
      setAuthRedirecting(false);
      setUser(null);
      setDashboardRepos([]);
      setDashboardError(null);
    };

    const { data: listener } = supabase.auth.onAuthStateChange(
      (event, session) => {
        if (!active) return;

        if (
          event === "INITIAL_SESSION" ||
          event === "SIGNED_IN" ||
          event === "TOKEN_REFRESHED"
        ) {
          authEventReceived = true;

          if (session?.user) {
            applyAuthenticatedEntry(session.user);
          } else {
            applySignedOutState();
          }
        } else if (event === "SIGNED_OUT") {
          authEventReceived = true;
          applySignedOutState(true);
        }
      },
    );

    void supabase.auth
      .getSession()
      .then(({ data, error: sessionError }) => {
        if (!active || authEventReceived) return;

        if (sessionError) {
          console.error("Initial auth session check failed.");
          applySignedOutState();
          return;
        }

        if (data.session?.user) {
          applyAuthenticatedEntry(data.session.user);
        } else {
          applySignedOutState();
        }
      })
      .catch(() => {
        if (!active || authEventReceived) return;
        console.error("Initial auth session check failed.");
        applySignedOutState();
      })
      .finally(cleanAuthRedirectUrl);

    return () => {
      active = false;
      if (authErrorFrame !== null) {
        window.cancelAnimationFrame(authErrorFrame);
      }
      listener.subscription.unsubscribe();
    };
  }, [applyAuthenticatedEntry, errors.authCallback, errors.authCancelled]);

  useEffect(() => {
    const recoverFromOAuthNavigation = () => {
      clearAuthCallbackPending();
      setAuthRedirecting(false);
    };

    window.addEventListener("pageshow", recoverFromOAuthNavigation);
    return () => {
      window.removeEventListener("pageshow", recoverFromOAuthNavigation);
    };
  }, []);

  useEffect(() => {
    return () => {
      openRequestIdRef.current += 1;
      analyzeAbortController.current?.abort("clear");
      chatAbortController.current?.abort("clear");
      analyzeAbortController.current = null;
      chatAbortController.current = null;
      chatSubmittingRef.current = false;
    };
  }, []);

  const handleLogin = async () => {
    if (authRedirecting) return;

    setAuthRedirecting(true);
    setError(null);

    try {
      const availability = await getGitHubOAuthAvailability();

      if (availability !== "ready") {
        clearAuthCallbackPending();
        setAuthRedirecting(false);
        setError(
          availability === "provider_disabled"
            ? errors.authProviderDisabled
            : errors.authServiceUnavailable,
        );
        return;
      }

      writePostLoginIntent(repoUrl);
      markAuthCallbackPending();

      const { data, error } = await supabase.auth.signInWithOAuth({
        provider: "github",
        options: {
          redirectTo: getOAuthCallbackUrl(window.location.origin),
          skipBrowserRedirect: true,
        },
      });

      if (error || !data?.url) {
        clearAuthCallbackPending();
        setAuthRedirecting(false);
        setError(errors.authCallback);
        return;
      }

      window.location.assign(data.url);
    } catch {
      clearAuthCallbackPending();
      setAuthRedirecting(false);
      setError(errors.authCallback);
    }
  };

  const handleLogout = async () => {
    saveRequestIdRef.current += 1;
    openRequestIdRef.current += 1;
    setOpeningRepoId(null);
    await supabase.auth.signOut({ scope: "local" });
    setUser(null);
    setDashboardError(null);
    transitionTo("create", { scrollToTop: true });
    setChatRepositoryId(null);
    setSaveStatus(result ? "guest" : "idle");
    authEntryHandledRef.current = false;
    dashboardUserIdRef.current = null;
    clearAuthCallbackPending();
    setAuthRedirecting(false);
  };

  const loadSavedAnalysis = async (repo: DashboardRepo) => {
    const openRequestId = ++openRequestIdRef.current;
    setOpeningRepoId(repo.id);
    setDashboardError(null);
    setError(null);

    try {
      const { data, error } = await supabase
        .from("analysis_results")
        .select("*")
        .eq("repository_id", repo.id)
        .maybeSingle();

      if (error) throw error;

      const snapshot = await fetchLatestAnalysisSnapshot(repo.id);
      if (openRequestIdRef.current !== openRequestId) return;

      if (!data && !snapshot) {
        throw new Error(
          errors.savedBriefIncomplete,
        );
      }

      const reconstructed: AnalyzeResult = {
        analysis_context_id: snapshot?.analysis_context_id ?? null,
        repository_code_index: snapshot?.repository_code_index ?? null,
        owner: snapshot?.owner ?? repo.owner,
        repo: snapshot?.repo ?? repo.repo,
        status: snapshot?.status ?? data?.status ?? "completed",
        metadata:
          (snapshot?.metadata as RepoMetadata | null | undefined) ??
          (repo.metadata as unknown as RepoMetadata),
        file_tree: snapshot?.file_tree ?? data?.file_tree ?? null,
        important_files_content: snapshot?.important_files_content ?? null,
        tech_stack: snapshot?.tech_stack ?? data?.tech_stack ?? null,
        structure: snapshot?.structure ?? data?.structure ?? null,
        import_relationships:
          snapshot?.import_relationships ??
          data?.import_relationships ??
          null,
        graph_json: snapshot?.graph_json ?? data?.graph_json ?? null,
        ai_analysis: snapshot?.ai_analysis ?? data?.ai_analysis ?? null,
        reading_path: snapshot?.reading_path ?? data?.reading_path ?? [],
        rag_indexing: snapshot?.rag_indexing ?? data?.rag_indexing ?? null,
        ingestion_summary:
          snapshot?.ingestion_summary ?? data?.ingestion_summary ?? null,
        warnings: snapshot?.warnings ?? data?.warnings ?? [],
        project_brief:
          snapshot?.project_brief ?? data?.project_brief ?? null,
        start_here: snapshot?.start_here ?? data?.start_here ?? [],
        architecture_map:
          snapshot?.architecture_map ?? data?.architecture_map ?? null,
        ask_wajeez: snapshot?.ask_wajeez ?? data?.ask_wajeez ?? null,
        appendix: snapshot?.appendix ?? data?.appendix ?? null,
        professional_analysis:
          snapshot?.professional_analysis ?? data?.professional_analysis ?? null,
        analysis_mode:
          snapshot?.analysis_mode ?? data?.analysis_mode ?? "automatic",
        repository_size_mode:
          snapshot?.repository_size_mode ?? data?.repository_size_mode ?? "standard",
        surface_selection:
          snapshot?.surface_selection ?? data?.surface_selection ?? null,
      };

      const normalized = normalizeAnalyzeResult(reconstructed);
      chatAbortController.current?.abort("replaced");
      chatAbortController.current = null;
      chatSubmittingRef.current = false;
      setSaveStatus("saved");
      setChatRepositoryId(repo.id);
      setChatMessages([]);
      setChatInput("");
      setChatLoading(false);
      setBriefReturnView("saved");
      setResult(normalized);
      setRepoUrl(`https://github.com/${repo.owner}/${repo.repo}`);
      transitionTo("brief", { scrollToTop: true });
    } catch (err) {
      if (openRequestIdRef.current !== openRequestId) return;
      const message = err instanceof Error && err.message === errors.savedBriefIncomplete
        ? errors.savedBriefIncomplete
        : ASK_PERSISTENCE_UNAVAILABLE_MESSAGE;
      setError(message);
      setDashboardError(message);
    } finally {
      if (openRequestIdRef.current === openRequestId) setOpeningRepoId(null);
    }
  };

  const runAnalysis = async (surfaceId?: string) => {
    if (analyzeSubmittingRef.current) return;

    const validation = normalizeGitHubRepositoryUrl(repoUrl, errors);
    if (!validation.ok) {
      setError(validation.message);
      setResult(null);
      setSaveStatus("idle");
      return;
    }

    const url = validation.url;
    if (repoUrl !== url) {
      setRepoUrl(url);
    }

    analyzeSubmittingRef.current = true;
    setLoading(true);
    if (!surfaceId) {
      setResult(null);
    }
    setError(null);
    setSaveStatus("idle");
    setChatRepositoryId(null);
    setChatMessages([]);
    chatAbortController.current?.abort("replaced");
    chatAbortController.current = null;
    chatSubmittingRef.current = false;
    setChatLoading(false);
    if (!surfaceId) {
      setBriefReturnView("create");
    }

    if (analyzeAbortController.current) {
      analyzeAbortController.current.abort("replaced");
    }

    const controller = new AbortController();
    analyzeAbortController.current = controller;
    const timeoutId = setTimeout(() => controller.abort("timeout"), 120000);

    try {
      const {
        data: { session },
      } = await withAbortSignal(supabase.auth.getSession(), controller.signal);

      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };

      if (session?.access_token) {
        headers.Authorization = `Bearer ${session.access_token}`;
      }

      const apiBase = getApiBase(errors.apiBaseMissing);

      const res = await fetch(`${apiBase}/api/analyze`, {
        method: "POST",
        credentials: "include",
        headers,
        body: JSON.stringify({
          github_url: url,
          ...(surfaceId ? { surface_id: surfaceId } : {}),
        }),
        signal: controller.signal,
      });

      clearTimeout(timeoutId);

      if (!res.ok) {
        throw new Error(await getApiErrorMessage(res, "analyze", errors));
      }

      const data: AnalyzeResult = normalizeAnalyzeResult(
        await parseApiJson<AnalyzeResult>(res, "analyze", errors),
      );

      setResult(data);
      if (data.analysis_mode === "surface_selection_required") {
        transitionTo("surface", { scrollToTop: true });
        setSaveStatus("idle");
        return;
      }

      transitionTo("brief", { scrollToTop: true });

      if (!user) {
        setSaveStatus("guest");
      } else {
        setSaveStatus("saving");

        const saveRequestId = saveRequestIdRef.current + 1;
        saveRequestIdRef.current = saveRequestId;

        saveAnalysisToDB(data).then(({ success, repositoryId }) => {
          if (saveRequestIdRef.current !== saveRequestId) return;
          setSaveStatus(success ? "saved" : "failed");
          if (success) {
            if (repositoryId) {
              setChatRepositoryId(repositoryId);
            }
            fetchDashboard(user);
          }
        });
      }
    } catch (err) {
      clearTimeout(timeoutId);

      if (err instanceof Error && err.name === "AbortError") {
        if (controller.signal.reason === "timeout") {
          setError(
            errors.analyzeTimeout,
          );
        } else if (!["clear", "replaced"].includes(controller.signal.reason)) {
          setError(errors.analysisCancelled);
        }
      } else if (!["clear", "replaced"].includes(controller.signal.reason)) {
        setError(
          err instanceof TypeError
            ? getNetworkErrorMessage("analyze", errors)
            : err instanceof Error
              ? err.message
              : getNetworkErrorMessage("analyze", errors),
        );
      }
    } finally {
      if (analyzeAbortController.current === controller) {
        analyzeAbortController.current = null;
        analyzeSubmittingRef.current = false;
        setLoading(false);
      }
    }
  };

  const handleAnalyze = () => {
    void runAnalysis();
  };

  const handleSurfaceSelect = (surfaceId: string) => {
    void runAnalysis(surfaceId);
  };

  const formatDate = (iso: string | null) => {
    if (!iso) return "-";

    const date = new Date(iso);

    if (Number.isNaN(date.getTime())) {
      return "-";
    }

    return date.toLocaleDateString("en-US", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  };

  const saveAnalysisToDB = async (data: AnalyzeResult) => {
    try {
      const { data: savedRows, error } = await supabase.rpc(
        "save_repository_analysis",
        {
        p_result_snapshot: data,
        },
      );

      if (error) throw error;

      const savedRow = Array.isArray(savedRows) ? savedRows[0] : savedRows;
      const repositoryId =
        savedRow && typeof savedRow.repository_id === "string"
          ? savedRow.repository_id
          : null;
      return { success: true, repositoryId };
    } catch {
      return { success: false, repositoryId: null };
    }
  };

  const formatNumber = (n: number) => {
    if (!Number.isFinite(n)) return "0";
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return n.toString();
  };

  const sendChatMessage = async () => {
    const q = chatInput.trim();
    if (!q || !result || chatLoading || chatSubmittingRef.current) return;

    chatSubmittingRef.current = true;

    const userMsg: ChatMessage = {
      id: createChatMessageId("user"),
      role: "user",
      content: q,
    };

    setChatMessages((prev) => [...prev, userMsg]);
    setChatInput("");
    setChatLoading(true);

    if (chatAbortController.current) {
      chatAbortController.current.abort("replaced");
    }

    const controller = new AbortController();
    chatAbortController.current = controller;
    const timeoutId = setTimeout(() => controller.abort("timeout"), 60000);

    try {
      const {
        data: { session },
      } = await supabase.auth.getSession();

      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };

      if (session?.access_token) {
        headers.Authorization = `Bearer ${session.access_token}`;
      }

      const apiBase = getApiBase(errors.apiBaseMissing);
      const payload = buildChatRequestPayload({
        question: q,
        result,
        repositoryId: chatRepositoryId,
        messages: chatMessages,
      });

      const res = await fetch(`${apiBase}/api/chat`, {
        method: "POST",
        credentials: "include",
        headers,
        body: JSON.stringify(payload),
        signal: controller.signal,
      });

      if (!res.ok) {
        throw new Error(await getApiErrorMessage(res, "chat", errors));
      }

      const data = await parseApiJson<ChatApiResponse>(res, "chat", errors);
      if (typeof data.answer !== "string" || !data.answer.trim()) {
        throw new Error(errors.chatFallback);
      }

      const sources: ChatSource[] = Array.isArray(data.sources)
        ? data.sources.filter(
            (source): source is ChatSource =>
              Boolean(source) &&
              typeof source === "object" &&
              typeof (source as ChatSource).file_path === "string" &&
              typeof (source as ChatSource).chunk_index === "number" &&
              typeof (source as ChatSource).score === "number",
          )
        : [];
      const modes: ChatMessage["mode"][] = [
        "rag",
        "fallback",
        "not_configured",
        "error",
        "clarification_required",
      ];
      const confidences: ChatMessage["confidence"][] = [
        "high",
        "medium",
        "low",
      ];
      const confidenceBases: ChatMessage["confidence_basis"][] = [
        "retrieval",
        "analysis_context",
        "none",
      ];

      const assistantMsg: ChatMessage = {
        id: createChatMessageId("assistant"),
        role: "assistant",
        content: data.answer.trim(),
        sources,
        mode: modes.includes(data.mode as ChatMessage["mode"])
          ? (data.mode as ChatMessage["mode"])
          : "fallback",
        confidence: confidences.includes(
          data.confidence as ChatMessage["confidence"],
        )
          ? (data.confidence as ChatMessage["confidence"])
          : "low",
        confidence_basis: confidenceBases.includes(
          data.confidence_basis as ChatMessage["confidence_basis"],
        )
          ? (data.confidence_basis as ChatMessage["confidence_basis"])
          : "none",
        warnings: Array.isArray(data.warnings)
          ? data.warnings.filter(
              (warning): warning is string => typeof warning === "string",
            )
          : [],
        clarification_required: data.clarification_required === true,
        clarification_candidates: Array.isArray(data.clarification_candidates)
          ? data.clarification_candidates.filter(
              (candidate): candidate is NonNullable<ChatMessage["clarification_candidates"]>[number] =>
                Boolean(candidate) &&
                typeof candidate === "object" &&
                typeof (candidate as { file_path?: unknown }).file_path === "string" &&
                typeof (candidate as { symbol?: unknown }).symbol === "string" &&
                typeof (candidate as { line_start?: unknown }).line_start === "number" &&
                typeof (candidate as { line_end?: unknown }).line_end === "number",
            )
          : [],
      };

      setChatMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      if (["clear", "replaced"].includes(controller.signal.reason)) {
        return;
      }

      let errorMsg: string = errors.genericChat;

      if (
        err instanceof Error &&
        err.name === "AbortError" &&
        controller.signal.reason === "timeout"
      ) {
        errorMsg = errors.chatTimeout;
      } else if (err instanceof TypeError) {
        errorMsg = getNetworkErrorMessage("chat", errors);
      } else if (err instanceof Error) {
        errorMsg = err.message;
      }

      setChatMessages((prev) => [
        ...prev,
        {
          id: createChatMessageId("assistant"),
          role: "assistant",
          content: errorMsg,
          mode: "error",
          confidence: "low",
          warnings: [],
        },
      ]);
    } finally {
      clearTimeout(timeoutId);
      if (chatAbortController.current === controller) {
        chatAbortController.current = null;
      }

      setChatLoading(false);
      chatSubmittingRef.current = false;
    }
  };

  useEffect(() => {
    const scroller = chatEndRef.current?.closest("[data-chat-scroll]");
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }, [chatMessages, chatLoading]);

  const handleSuggestedPrompt = (prompt: string) => {
    setChatInput(prompt);
    transitionTo("brief");
    window.requestAnimationFrame(() => {
      chatInputRef.current?.focus({ preventScroll: true });
    });
  };

  const repoDescription =
    result?.metadata?.description ||
    result?.ai_analysis?.overview ||
    copy.repoFallback;

  const architectureSummary =
    result?.ai_analysis?.architecture_summary ||
    result?.structure?.project_type ||
    copy.architectureFallback;

  const isCreateView = appView === "create";
  const isSavedView = appView === "saved";
  const isSurfaceView = appView === "surface";
  const isBriefView = appView === "brief";

  useEffect(() => {
    document.documentElement.dataset.wajeezView = appView;

    return () => {
      delete document.documentElement.dataset.wajeezView;
    };
  }, [appView]);

  const viewSurfaceClass = isSavedView
    ? "!bg-[var(--saved-bg)]"
    : "bg-[var(--bg-page)]";

  const activeNavItem = isCreateView
    ? "create"
    : isSavedView
      ? "saved"
      : null;

  const handleNavToCreate = () => {
    openRequestIdRef.current += 1;
    setOpeningRepoId(null);
    transitionTo("create", { scrollToTop: true });
  };

  const handleNavToSaved = () => {
    transitionTo("saved", { scrollToTop: true });
  };

  const handleClearResults = () => {
    const returnView = briefReturnView;

    openRequestIdRef.current += 1;
    setOpeningRepoId(null);
    analyzeAbortController.current?.abort("clear");
    chatAbortController.current?.abort("clear");
    analyzeAbortController.current = null;
    chatAbortController.current = null;
    analyzeSubmittingRef.current = false;
    chatSubmittingRef.current = false;
    saveRequestIdRef.current += 1;

    setResult(null);
    setRepoUrl("");
    setLoading(false);
    setChatMessages([]);
    setChatInput("");
    setChatLoading(false);
    setSaveStatus("idle");
    setChatRepositoryId(null);
    transitionTo(returnView === "saved" ? "saved" : "create", {
      scrollToTop: true,
    });
  };

  return (
    <div
      data-wajeez-page={isSavedView ? "saved" : isCreateView ? "landing" : undefined}
      className={cn(
        "relative flex min-h-screen flex-1 flex-col items-center text-[var(--text-heading)]",
        isSavedView ? "!bg-[var(--saved-bg)]" : "bg-[var(--bg-page)]",
      )}
    >
      <AuthBar
        user={user}
        authLoading={authLoading}
        activeItem={activeNavItem}
        onLogin={handleLogin}
        authRedirecting={authRedirecting}
        onLogout={handleLogout}
        onCreateBrief={handleNavToCreate}
        onSavedBriefs={handleNavToSaved}
      />

      <main
        data-wajeez-page={isSavedView ? "saved" : undefined}
        className={cn(
          "flex w-full flex-1 flex-col items-center",
          viewSurfaceClass,

        )}
      >
        <div
          ref={viewRef}
          className="flex w-full flex-1 flex-col items-center"
        >
        {isCreateView && (
          <LandingPage
            repoUrl={repoUrl}
            setRepoUrl={setRepoUrl}
            loading={loading}
            error={error}
            navNoticeKey={null}
            onAnalyze={handleAnalyze}
            onClear={handleClearResults}
          />
        )}

        {isSavedView && user && (
          <Dashboard
            dashboardRepos={dashboardRepos}
            loadingDashboard={loadingDashboard}
            dashboardError={dashboardError}
            openingRepoId={openingRepoId}
            onRefresh={() => fetchDashboard(user)}
            onOpenSavedAnalysis={loadSavedAnalysis}
            onCreateAnalysis={handleNavToCreate}
            formatNumber={formatNumber}
            formatDate={formatDate}
          />
        )}

        {isSavedView && !user && (
          <section
            id="saved-briefs"
            aria-labelledby="saved-briefs-title"
            className="font-brand mx-auto w-full max-w-[1100px] bg-[var(--saved-bg)] px-4 pb-16 pt-7 sm:px-6 sm:pb-20 sm:pt-8 lg:px-8 lg:pb-24 lg:pt-9"
          >
            <header className="pb-4 sm:pb-5">
              <p className="text-[10.5px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--text-muted)]">
                {APP_COPY.dashboard.eyebrow}
              </p>

              <h1
                id="saved-briefs-title"
                className="mt-3 max-w-2xl text-[28px] font-bold leading-[1.06] tracking-[-0.038em] text-[var(--text-heading)] sm:text-[30px]"
              >
                {copy.savedTitle}
              </h1>

              <p className="mt-2 max-w-[620px] text-[13.5px] leading-[1.65] text-[var(--text-muted)] sm:text-[14.5px]">
                {copy.savedSubtitle}
              </p>
            </header>

            <section className="rounded-[16px] bg-[var(--status-neutral-bg)] px-5 py-6 sm:px-7 sm:py-7">
              <div className="max-w-[520px]">
                <h2 className="text-[20px] font-bold leading-tight tracking-[-0.026em] text-[var(--text-heading)] sm:text-[21px]">
                  {copy.savedSignInTitle}
                </h2>

                <p className="mt-2 max-w-[460px] text-[14px] leading-[1.6] text-[var(--text-muted)]">
                  {copy.savedSignInBody}
                </p>

                <button
                  type="button"
                  onClick={handleLogin}
                  className="mt-4 inline-flex h-11 min-w-[112px] items-center justify-center rounded-[12px] bg-[var(--button-bg)] px-5 text-[13px] font-semibold text-[var(--button-text)] transition-colors hover:bg-[var(--button-bg-hover)] active:translate-y-px focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page)]"
                >
                  {copy.savedSignInAction}
                </button>
              </div>
            </section>
          </section>
        )}
        {isSurfaceView && result && (
          <SurfaceSelectionStep
            result={result}
            loading={loading}
            error={error}
            onSelect={handleSurfaceSelect}
            onBack={handleClearResults}
          />
        )}
        {isBriefView && result && (
          <ResultsPage
            result={result}
            repoDescription={repoDescription}
            architectureSummary={architectureSummary}
            saveStatus={saveStatus}
            chatMessages={chatMessages}
            chatInput={chatInput}
            setChatInput={setChatInput}
            chatLoading={chatLoading}
            askPanelRef={askPanelRef}
            chatEndRef={chatEndRef}
            chatInputRef={chatInputRef}
            formatNumber={formatNumber}
            onClear={handleClearResults}
            onSuggestedPrompt={handleSuggestedPrompt}
            onSendChatMessage={sendChatMessage}
          />
        )}
        </div>
      </main>
    </div>
  );
}
