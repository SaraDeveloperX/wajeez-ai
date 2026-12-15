export const AUTH_CALLBACK_PATH = "/auth/callback";
export const AUTH_CALLBACK_ERROR_PARAM = "auth_error";
export const AUTH_CALLBACK_ERROR_MESSAGE =
  "Sign in could not be completed. Please try again.";
export const AUTH_SERVICE_UNAVAILABLE_MESSAGE =
  "Sign in is temporarily unavailable. Please try again later.";
export const AUTH_PROVIDER_DISABLED_MESSAGE =
  "GitHub sign in is not available right now. Please try again later.";

const AUTH_CALLBACK_PENDING_KEY = "wajeez:auth-callback-pending";
const DEFAULT_OAUTH_EXCHANGE_TIMEOUT_MS = 15_000;
export const LANDING_MOTION_SKIP_ONCE_KEY =
  "wajeez:skip-next-landing-motion";

type OAuthExchangeClient = {
  auth: {
    exchangeCodeForSession: (code: string) => Promise<{
      data: { session: unknown | null } | null;
      error: unknown;
    }>;
  };
};

type LoadOAuthExchangeClient = () => Promise<OAuthExchangeClient>;

const exchangeOAuthCode = async (
  code: string | null,
  loadClient: LoadOAuthExchangeClient,
  timeoutMs: number,
) => {
  if (!code?.trim()) return false;

  let timeoutId: ReturnType<typeof setTimeout> | null = null;

  try {
    const exchange = (async () => {
      const client = await loadClient();
      const { data, error } = await client.auth.exchangeCodeForSession(code);
      return !error && Boolean(data?.session);
    })();

    const timedOut = new Promise<false>((resolve) => {
      timeoutId = setTimeout(() => resolve(false), timeoutMs);
    });

    return await Promise.race([exchange, timedOut]);
  } catch {
    return false;
  } finally {
    if (timeoutId !== null) clearTimeout(timeoutId);
  }
};

export const createOAuthCallbackExchange = (
  loadClient: LoadOAuthExchangeClient,
  timeoutMs = DEFAULT_OAUTH_EXCHANGE_TIMEOUT_MS,
) => {
  let completion: Promise<boolean> | null = null;
  let completionCode: string | null = null;

  return (code: string | null) => {
    if (!code?.trim()) return Promise.resolve(false);

    if (!completion || completionCode !== code) {
      completionCode = code;
      completion = exchangeOAuthCode(code, loadClient, timeoutMs).then(
        (succeeded) => {
          if (!succeeded && completionCode === code) completion = null;
          return succeeded;
        },
      );
    }

    return completion;
  };
};

export type GitHubOAuthAvailability =
  | "ready"
  | "provider_disabled"
  | "unavailable";

type OAuthAvailabilityOptions = {
  supabaseUrl: string;
  anonKey: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
};

export const probeGitHubOAuthAvailability = async ({
  supabaseUrl,
  anonKey,
  fetchImpl = fetch,
  timeoutMs = 8000,
}: OAuthAvailabilityOptions): Promise<GitHubOAuthAvailability> => {
  let settingsUrl: URL;

  try {
    settingsUrl = new URL("/auth/v1/settings", supabaseUrl);
    if (
      !["http:", "https:"].includes(settingsUrl.protocol) ||
      !anonKey.trim()
    ) {
      return "unavailable";
    }
  } catch {
    return "unavailable";
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort("timeout"), timeoutMs);

  try {
    const response = await fetchImpl(settingsUrl, {
      method: "GET",
      headers: { apikey: anonKey },
      cache: "no-store",
      signal: controller.signal,
    });

    if (!response.ok) return "unavailable";

    const settings = (await response.json()) as {
      external?: { github?: unknown };
    };
    return settings.external?.github === true
      ? "ready"
      : "provider_disabled";
  } catch {
    return "unavailable";
  } finally {
    clearTimeout(timeoutId);
  }
};

export const getOAuthCallbackUrl = (origin: string) => {
  // Authentication must return to the build that initiated it. The canonical
  // metadata URL may point to a different deployment with an older landing.
  return new URL(AUTH_CALLBACK_PATH, origin).toString();
};

export const readOAuthCallback = (url: URL) => {
  const params = [url.searchParams, new URLSearchParams(url.hash.slice(1))];
  const hasError = params.some((part) =>
    ["error", "error_code", "error_description"].some((key) => part.has(key)),
  );
  return {
    code: hasError ? null : url.searchParams.get("code"),
    cancelled: params.some((part) => part.get("error") === "access_denied"),
  };
};

export const getOAuthCallbackDestination = (succeeded: boolean, cancelled = false) =>
  succeeded ? "/" : "/?" + AUTH_CALLBACK_ERROR_PARAM + (cancelled ? "=cancelled" : "=1");

type FinishOAuthCallbackOptions = {
  code: string | null;
  cancelled?: boolean;
  completeExchange: (code: string | null) => Promise<boolean>;
  cleanUrl: () => void;
  navigate: (destination: string) => void;
};

export const finishOAuthCallback = async ({
  code,
  cancelled = false,
  completeExchange,
  cleanUrl,
  navigate,
}: FinishOAuthCallbackOptions) => {
  const succeeded = !cancelled && await completeExchange(code);

  if (succeeded && typeof window !== "undefined") {
    try {
      window.sessionStorage.setItem(LANDING_MOTION_SKIP_ONCE_KEY, "1");
    } catch {
      // Motion can safely replay if browser storage is unavailable.
    }
  }

  cleanUrl();
  navigate(getOAuthCallbackDestination(succeeded, cancelled));
  return succeeded;
};

export const markAuthCallbackPending = () => {
  if (typeof window === "undefined") return;

  try {
    window.sessionStorage.setItem(AUTH_CALLBACK_PENDING_KEY, "1");
  } catch {
    // The PKCE exchange will fail safely if browser storage is unavailable.
  }
};

export const clearAuthCallbackPending = () => {
  if (typeof window === "undefined") return;

  try {
    window.sessionStorage.removeItem(AUTH_CALLBACK_PENDING_KEY);
  } catch {
    // Nothing else is required when browser storage is unavailable.
  }
};

export const isAuthCallbackPending = () => {
  if (typeof window === "undefined") return false;

  try {
    return window.sessionStorage.getItem(AUTH_CALLBACK_PENDING_KEY) === "1";
  } catch {
    return false;
  }
};
