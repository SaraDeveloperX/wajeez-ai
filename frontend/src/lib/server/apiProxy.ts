import "server-only";
import { createHash, createHmac, randomBytes } from "node:crypto";
import { isIP } from "node:net";

const GUEST_COOKIE = "wajeez_ask_session";
const MAX_REQUEST_BYTES = 1_048_576;
const MAX_RESPONSE_BYTES = 4_000_000;
const MAX_GUEST_AGE = 86_400;
const ALLOWED_PATHS = new Set(["/api/analyze", "/api/chat"]);
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
type ProxyEnvironment = Readonly<Record<string, string | undefined>>;
type ProxyOptions = {
  env?: ProxyEnvironment;
  fetch?: typeof fetch;
  now?: () => number;
  nonce?: () => string;
  timeoutMs?: number;
};
type Envelope = {
  timestamp: string; nonce: string; method: string; path: string; ip: string;
  bodyHash: string; origin: string; referer: string; fetchSite: string;
  authorization: string; cookie: string; contentType: string;
};

const sha256 = (value: string | Uint8Array) => createHash("sha256").update(value).digest("hex");

/** This format is shared with the backend verifier. No key reaches client code. */
export function signProxyEnvelope(fields: Envelope, secret: string): string {
  const canonical = ["wajeez-proxy-v1", fields.timestamp, fields.nonce, fields.method, fields.path,
    fields.ip, fields.bodyHash, fields.origin, fields.referer, fields.fetchSite,
    sha256(fields.authorization), sha256(fields.cookie), fields.contentType].join("\n");
  return createHmac("sha256", Buffer.from(secret, "hex")).update(canonical).digest("hex");
}

function errorResponse(status: number, detail: string): Response {
  return Response.json({ detail }, { status, headers: { "Cache-Control": "no-store" } });
}

function serializedOrigin(value: string): string | null {
  if (!value || /[\s\\%,?#*]|[^\x21-\x7e]/.test(value)) return null;
  try {
    const parsed = new URL(value);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password &&
      parsed.origin === value ? value : null;
  } catch { return null; }
}

function refererOrigin(value: string): string | null {
  if (!value || /[\s\\#]|[^\x21-\x7e]/.test(value)) return null;
  try {
    const parsed = new URL(value);
    return !parsed.username && !parsed.password && serializedOrigin(parsed.origin) ? parsed.origin : null;
  } catch { return null; }
}

function allowedBrowserRequest(request: Request, ownOrigin: string): boolean {
  const origin = request.headers.get("origin");
  const referer = request.headers.get("referer");
  const fetchSite = request.headers.get("sec-fetch-site");
  if (fetchSite !== null && !["same-origin", "same-site", "none"].includes(fetchSite)) return false;
  if (origin !== null && serializedOrigin(origin) !== ownOrigin) return false;
  if (referer !== null && refererOrigin(referer) !== ownOrigin) return false;
  // All cookies require browser provenance. Bearer clients can omit cookies.
  return !request.headers.has("cookie") || origin !== null || referer !== null;
}

function upstreamOrigin(env: ProxyEnvironment): string | null {
  const value = env.WAJEEZ_API_UPSTREAM_URL ?? "";
  if (serializedOrigin(value) !== value) return null;
  const parsed = new URL(value);
  if (parsed.protocol === "https:" && parsed.hostname.endsWith(".onrender.com") && !parsed.port) return value;
  if (env.NODE_ENV !== "production" && parsed.protocol === "http:" && LOOPBACK.has(parsed.hostname)) return value;
  return null;
}

function clientIP(request: Request, url: URL, env: ProxyEnvironment): string | null {
  if (env.VERCEL === "1") {
    // Vercel overwrites this header with the connecting client's address. No
    // X-Forwarded-For, Forwarded, X-Real-IP or user-signed envelope is trusted.
    const value = request.headers.get("x-vercel-forwarded-for") ?? "";
    return !/[%,\s]/.test(value) && isIP(value) ? value : null;
  }
  return env.NODE_ENV !== "production" && LOOPBACK.has(url.hostname) ? "127.0.0.1" : null;
}

function canonicalSession(value: string): boolean {
  return /^[A-Za-z0-9_-]{43}$/.test(value) && Buffer.from(value, "base64url").length === 32 &&
    Buffer.from(value, "base64url").toString("base64url") === value;
}

function guestCookie(request: Request): string | null {
  const cookies = (request.headers.get("cookie") ?? "").split(";").map((part) => part.trim());
  const selected = cookies.filter((part) => part.split("=", 1)[0] === GUEST_COOKIE);
  if (selected.length === 0) return "";
  if (selected.length !== 1) return null;
  const value = selected[0].slice(GUEST_COOKIE.length + 1);
  return canonicalSession(value) ? `${GUEST_COOKIE}=${value}` : null;
}

function sessionSetCookies(headers: Headers): string[] | null {
  const retained: string[] = [];
  for (const raw of headers.getSetCookie()) {
    const parts = raw.split(";").map((part) => part.trim());
    const separator = parts[0].indexOf("=");
    if (separator < 0 || parts[0].slice(0, separator) !== GUEST_COOKIE) continue;
    if (retained.length) return null;
    const value = parts[0].slice(separator + 1);
    const attributes = new Map<string, string>();
    for (const part of parts.slice(1)) {
      const index = part.indexOf("=");
      const name = (index < 0 ? part : part.slice(0, index)).toLowerCase();
      if (attributes.has(name)) return null;
      attributes.set(name, index < 0 ? "" : part.slice(index + 1));
    }
    const rawAge = attributes.get("max-age");
    if (rawAge !== undefined && !/^-?\d+$/.test(rawAge)) return null;
    const age = rawAge === undefined ? undefined : Number(rawAge);
    if (age !== undefined && !Number.isSafeInteger(age)) return null;
    const expires = attributes.get("expires");
    const expiresAt = expires === undefined ? undefined : Date.parse(expires);
    if (expiresAt !== undefined && !Number.isFinite(expiresAt)) return null;
    const deleting = (age !== undefined && age <= 0) || (age === undefined && expiresAt !== undefined && expiresAt <= Date.now());
    if ((!canonicalSession(value) && !(deleting && value === "")) || (!deleting && age === undefined && expiresAt === undefined)) return null;
    let cookie = `${GUEST_COOKIE}=${value}; Path=/api; Max-Age=${deleting ? 0 : Math.min(MAX_GUEST_AGE,
      age ?? Math.max(0, Math.floor((expiresAt! - Date.now()) / 1000)))}`;
    if (expiresAt !== undefined) cookie += `; Expires=${new Date(Math.min(expiresAt, Date.now() + MAX_GUEST_AGE * 1000)).toUTCString()}`;
    cookie += "; HttpOnly; Secure; SameSite=Lax";
    retained.push(cookie);
  }
  return retained;
}

class StreamLimitError extends Error {}

/** Cancel bounded streams on either a deadline or caller disconnect. */
async function readBounded(stream: ReadableStream<Uint8Array> | null, maximum: number, signal: AbortSignal): Promise<Uint8Array<ArrayBuffer>> {
  if (signal.aborted) throw signal.reason;
  if (!stream) return new Uint8Array();
  const reader = stream.getReader();
  let aborted = false;
  const abort = () => { aborted = true; void reader.cancel(signal.reason).catch(() => {}); };
  signal.addEventListener("abort", abort, { once: true });
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    for (;;) {
      const result = await reader.read();
      if (aborted || signal.aborted) throw signal.reason;
      if (result.done) break;
      size += result.value.byteLength;
      if (size > maximum) {
        void reader.cancel().catch(() => {});
        throw new StreamLimitError();
      }
      chunks.push(result.value);
    }
  } finally {
    signal.removeEventListener("abort", abort);
    reader.releaseLock();
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
  return body;
}

function jsonObject(bytes: Uint8Array): boolean {
  try {
    const value: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    return value !== null && typeof value === "object" && !Array.isArray(value);
  } catch { return false; }
}

/** Opt-in transport only: authorization, quota and repository behavior remain backend-owned. */
export function createApiProxyHandler(path: "/api/analyze" | "/api/chat", options: ProxyOptions = {}) {
  return async (request: Request): Promise<Response> => {
    const env = options.env ?? process.env;
    const url = new URL(request.url);
    if (!ALLOWED_PATHS.has(path) || url.pathname !== path || url.search) return errorResponse(400, "Invalid API request.");
    if (!["POST", "OPTIONS"].includes(request.method)) return errorResponse(405, "Method is not allowed.");
    if (!allowedBrowserRequest(request, url.origin)) return errorResponse(403, "Request origin is not allowed.");
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { "Cache-Control": "no-store", Allow: "POST, OPTIONS" } });
    const upstream = upstreamOrigin(env);
    const secret = env.WAJEEZ_API_PROXY_SECRET ?? "";
    const ip = clientIP(request, url, env);
    if (env.NEXT_PUBLIC_USE_API_PROXY !== "true" || !upstream || !/^[0-9a-f]{64}$/.test(secret) || !ip) {
      return errorResponse(503, "API transport is temporarily unavailable. Please retry.");
    }
    const cookie = guestCookie(request);
    if (cookie === null) return errorResponse(400, "Invalid guest session.");
    const contentType = request.headers.get("content-type") ?? "";
    if (!/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(contentType)) return errorResponse(415, "JSON content is required.");
    const declaredSize = request.headers.get("content-length");
    if (declaredSize !== null && (!/^\d+$/.test(declaredSize) || Number(declaredSize) > MAX_REQUEST_BYTES)) {
      return errorResponse(413, "API request is too large.");
    }
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => { timedOut = true; controller.abort(new Error("Deadline exceeded")); },
      options.timeoutMs ?? (path === "/api/analyze" ? 110_000 : 55_000));
    const disconnected = () => controller.abort(request.signal.reason);
    request.signal.addEventListener("abort", disconnected, { once: true });
    if (request.signal.aborted) disconnected();
    let readingRequest = true;
    try {
      const body = await readBounded(request.body, MAX_REQUEST_BYTES, controller.signal);
      readingRequest = false;
      if (!jsonObject(body)) return errorResponse(400, "Invalid JSON request.");
      const fields: Envelope = {
        timestamp: Math.floor((options.now?.() ?? Date.now()) / 1000).toString(),
        nonce: options.nonce?.() ?? randomBytes(16).toString("hex"), method: "POST", path, ip,
        bodyHash: sha256(body), origin: request.headers.get("origin") ?? "", referer: request.headers.get("referer") ?? "",
        fetchSite: request.headers.get("sec-fetch-site") ?? "", authorization: request.headers.get("authorization") ?? "",
        cookie, contentType,
      };
      const headers = new Headers({ "Content-Type": contentType,
        "x-wajeez-proxy-timestamp": fields.timestamp, "x-wajeez-proxy-nonce": fields.nonce,
        "x-wajeez-proxy-ip": ip, "x-wajeez-proxy-body-sha256": fields.bodyHash,
        "x-wajeez-proxy-signature": signProxyEnvelope(fields, secret) });
      for (const [header, value] of [["Authorization", fields.authorization], ["Cookie", fields.cookie],
        ["Origin", fields.origin], ["Referer", fields.referer], ["Sec-Fetch-Site", fields.fetchSite]]) {
        if (value) headers.set(header, value);
      }
      const response = await (options.fetch ?? fetch)(`${upstream}${path}`, {
        method: "POST", headers, body, redirect: "manual", cache: "no-store", signal: controller.signal,
      });
      if (response.status >= 300 && response.status < 400) {
        void response.body?.cancel().catch(() => {});
        return errorResponse(502, "API upstream is temporarily unavailable. Please retry.");
      }
      const bytes = await readBounded(response.body, MAX_RESPONSE_BYTES, controller.signal);
      if (!/^application\/json(?:\s*;[^\r\n]*)?$/i.test(response.headers.get("content-type") ?? "") || !jsonObject(bytes)) {
        return errorResponse(502, "API upstream is temporarily unavailable. Please retry.");
      }
      const cookies = sessionSetCookies(response.headers);
      if (cookies === null) return errorResponse(502, "API upstream is temporarily unavailable. Please retry.");
      const responseHeaders = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store" });
      const retryAfter = response.headers.get("retry-after");
      if (retryAfter !== null && retryAfter.length <= 128 && !/[\r\n]/.test(retryAfter)) responseHeaders.set("Retry-After", retryAfter);
      for (const cookie of cookies) responseHeaders.append("Set-Cookie", cookie);
      return new Response(bytes, { status: response.status, headers: responseHeaders });
    } catch (error) {
      if (timedOut) return errorResponse(504, "API request timed out. Please retry.");
      if (request.signal.aborted) return errorResponse(499, "API request was canceled.");
      if (error instanceof StreamLimitError && readingRequest) return errorResponse(413, "API request is too large.");
      return errorResponse(502, "API upstream is temporarily unavailable. Please retry.");
    } finally {
      clearTimeout(timeout);
      request.signal.removeEventListener("abort", disconnected);
    }
  };
}
