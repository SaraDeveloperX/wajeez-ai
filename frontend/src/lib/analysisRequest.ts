export type ApiErrorArea = "analyze" | "chat";

export const ASK_PERSISTENCE_UNAVAILABLE_MESSAGE =
  "Ask evidence storage is temporarily unavailable. Please retry.";

export interface AnalysisErrorMessages {
  apiBaseMissing: string;
  emptyAnalyze: string;
  invalidGithubUrl: string;
  tooManyRequests: string;
  usageLimitReached: string;
  githubRateLimit: string;
  chatTooLarge: string;
  analyzeTooLarge: string;
  invalidChat: string;
  invalidAnalyze: string;
  authRequired: string;
  repositoryInaccessible: string;
  repositoryNotFound: string;
  analysisUnavailable: string;
  chatForbidden: string;
  chatNotFound: string;
  chatUnavailable: string;
  chatFallback: string;
  analyzeFallback: string;
  chatNetwork: string;
  analyzeNetwork: string;
  analyzeTimeout: string;
  analysisCancelled: string;
  noAnswer: string;
  genericChat: string;
  chatTimeout: string;
}

export type RepositoryUrlValidation =
  | { ok: true; url: string }
  | { ok: false; message: string };

const GITHUB_OWNER_PATTERN =
  /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/;
const GITHUB_REPO_PATTERN = /^[A-Za-z0-9._-]{1,100}$/;
const URL_SCHEME_PATTERN = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//;

export const normalizeGitHubRepositoryUrl = (
  rawValue: string,
  errors: AnalysisErrorMessages,
): RepositoryUrlValidation => {
  const trimmed = rawValue.trim();

  if (!trimmed) {
    return { ok: false, message: errors.emptyAnalyze };
  }

  const withScheme = URL_SCHEME_PATTERN.test(trimmed)
    ? trimmed
    : `https://${trimmed}`;

  try {
    const parsed = new URL(withScheme);
    const parts = parsed.pathname.split("/").filter(Boolean);

    if (
      !["http:", "https:"].includes(parsed.protocol) ||
      parsed.hostname !== "github.com" ||
      parsed.username ||
      parsed.password ||
      parsed.port ||
      parts.length < 2
    ) {
      return { ok: false, message: errors.invalidGithubUrl };
    }

    const owner = parts[0];
    const repo = parts[1].endsWith(".git")
      ? parts[1].slice(0, -4)
      : parts[1];

    if (
      !GITHUB_OWNER_PATTERN.test(owner) ||
      !GITHUB_REPO_PATTERN.test(repo) ||
      repo === "." ||
      repo === ".."
    ) {
      return { ok: false, message: errors.invalidGithubUrl };
    }

    return {
      ok: true,
      url: `https://github.com/${owner}/${repo}`,
    };
  } catch {
    return { ok: false, message: errors.invalidGithubUrl };
  }
};

const readErrorDetail = async (response: Response) => {
  try {
    const body = (await response.json()) as { detail?: unknown };
    const structured = body.detail && typeof body.detail === "object" && !Array.isArray(body.detail)
      ? body.detail as { code?: unknown; retryable?: unknown }
      : null;
    return {
      message: typeof body.detail === "string" ? body.detail.trim() : "",
      persistenceUnavailable: structured?.code === "ask_persistence_unavailable" && structured.retryable === true,
    };
  } catch {
    return { message: "", persistenceUnavailable: false };
  }
};

const isPrivateRepositoryDetail = (detail: string) =>
  detail.startsWith("Private repositories are not supported") ||
  detail.startsWith("Repository not found or it is private");

const isGitHubRateLimitDetail = (detail: string) =>
  detail.startsWith("GitHub API rate limit reached");

const isUsageLimitDetail = (detail: string) =>
  detail.startsWith("Analysis limit reached") ||
  detail.startsWith("Rate limit exceeded");

export const getApiErrorMessage = async (
  response: Response,
  area: ApiErrorArea,
  errors: AnalysisErrorMessages,
) => {
  const errorDetail = await readErrorDetail(response);
  const detail = errorDetail.message;

  if (response.status === 503 && errorDetail.persistenceUnavailable) {
    return ASK_PERSISTENCE_UNAVAILABLE_MESSAGE;
  }

  if (response.status === 401) {
    return errors.authRequired;
  }

  if (response.status === 403) {
    return area === "chat"
      ? errors.chatForbidden
      : errors.repositoryInaccessible;
  }

  if (response.status === 404) {
    return area === "chat" ? errors.chatNotFound : errors.repositoryNotFound;
  }

  if (response.status === 429) {
    return area === "analyze" || isUsageLimitDetail(detail)
      ? errors.usageLimitReached
      : errors.tooManyRequests;
  }

  if (response.status === 413) {
    return area === "chat" ? errors.chatTooLarge : errors.analyzeTooLarge;
  }

  if (response.status === 422 || response.status === 400) {
    if (area === "analyze" && isPrivateRepositoryDetail(detail)) {
      return errors.repositoryInaccessible;
    }
    return area === "chat" ? errors.invalidChat : errors.invalidAnalyze;
  }

  if (response.status === 502 || response.status === 503) {
    if (area === "analyze" && isGitHubRateLimitDetail(detail)) {
      return errors.githubRateLimit;
    }
    return area === "chat" ? errors.chatUnavailable : errors.analysisUnavailable;
  }

  if (response.status === 504) {
    return area === "chat" ? errors.chatTimeout : errors.analyzeTimeout;
  }

  if (detail && detail.length <= 180 && response.status < 500) {
    return detail;
  }

  return area === "chat" ? errors.chatFallback : errors.analyzeFallback;
};

export const parseApiJson = async <T,>(
  response: Response,
  area: ApiErrorArea,
  errors: AnalysisErrorMessages,
): Promise<T> => {
  try {
    const value: unknown = await response.json();
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new Error("Invalid response shape");
    }
    return value as T;
  } catch {
    throw new Error(area === "chat" ? errors.chatFallback : errors.analyzeFallback);
  }
};

export const getNetworkErrorMessage = (
  area: ApiErrorArea,
  errors: AnalysisErrorMessages,
) => (area === "chat" ? errors.chatNetwork : errors.analyzeNetwork);
