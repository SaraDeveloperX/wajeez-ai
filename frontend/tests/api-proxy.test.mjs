import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { registerHooks } from "node:module";
import test from "node:test";

let proxy;
// Next enforces this marker during bundling. Standalone Node tests run only the
// server module, so resolve the otherwise framework-owned marker locally.
const loader = registerHooks({ resolve(specifier, context, nextResolve) {
  return specifier === "server-only" ? { url: "data:text/javascript,export {};", shortCircuit: true } : nextResolve(specifier, context);
} });
try {
  proxy = await import("../src/lib/server/apiProxy.ts");
} catch (error) {
  if (error.code !== "ERR_MODULE_NOT_FOUND") throw error;
}
loader.deregister();

const secret = "ab".repeat(32);
const origin = "https://wajeez-staging-two.vercel.app";
const session = Buffer.alloc(32, 8).toString("base64url");
const env = {
  NEXT_PUBLIC_USE_API_PROXY: "true", NODE_ENV: "production", VERCEL: "1",
  WAJEEZ_API_UPSTREAM_URL: "https://wajeez-iz04.onrender.com", WAJEEZ_API_PROXY_SECRET: secret,
};
const sha256 = (value) => createHash("sha256").update(value).digest("hex");
function request(headers = {}, options = {}) {
  return new Request(`${origin}/api/chat`, {
    method: "POST", body: '{"question":"hello"}',
    headers: { "Content-Type": "application/json", Origin: origin,
      "Sec-Fetch-Site": "same-origin", "x-vercel-forwarded-for": "203.0.113.7", ...headers },
    ...options,
  });
}
function harness(overrides = {}) {
  const calls = [];
  const upstreamFetch = overrides.fetch ?? (async () => new Response('{"answer":"hello"}', {
    headers: { "Content-Type": "application/json" },
  }));
  const handler = proxy.createApiProxyHandler("/api/chat", {
    env, now: () => 1700000000000, nonce: () => "12".repeat(16),
    ...overrides,
    fetch: async (...args) => { calls.push(args); return upstreamFetch(...args); },
  });
  return { calls, handler };
}
function proxyTest(name, fn) { test(name, { skip: !proxy }, fn); }

test("the same-origin API proxy implementation exists", () => {
  assert.equal(typeof proxy?.createApiProxyHandler, "function");
});

proxyTest("fixed upstream receives only signed allowed headers and the original body", async () => {
  const { handler, calls } = harness();
  const res = await handler(request({
    Authorization: "Bearer user-token", Cookie: `other=private; wajeez_ask_session=${session}`,
    "X-Forwarded-For": "192.0.2.44", Forwarded: "for=192.0.2.44", "X-Real-IP": "192.0.2.44",
    "X-Wajeez-Proxy-IP": "192.0.2.44", "X-Wajeez-Proxy-Signature": "spoofed", "X-Private": "private",
  }));
  assert.equal(res.status, 200);
  const [url, init] = calls[0];
  assert.equal(url, "https://wajeez-iz04.onrender.com/api/chat");
  assert.equal(init.redirect, "manual");
  assert.equal(Buffer.from(init.body).toString(), '{"question":"hello"}');
  const headers = new Headers(init.headers);
  assert.equal(headers.get("authorization"), "Bearer user-token");
  assert.equal(headers.get("cookie"), `wajeez_ask_session=${session}`);
  assert.equal(headers.get("x-wajeez-proxy-ip"), "203.0.113.7");
  assert.equal(headers.get("x-forwarded-for"), null);
  assert.equal(headers.get("forwarded"), null);
  assert.equal(headers.get("x-real-ip"), null);
  assert.equal(headers.get("x-private"), null);
  const canonical = ["wajeez-proxy-v1", "1700000000", "12".repeat(16), "POST", "/api/chat",
    "203.0.113.7", sha256(init.body), origin, "", "same-origin", sha256("Bearer user-token"),
    sha256(`wajeez_ask_session=${session}`), "application/json"].join("\n");
  assert.equal(headers.get("x-wajeez-proxy-signature"),
    createHmac("sha256", Buffer.from(secret, "hex")).update(canonical).digest("hex"));
});

proxyTest("the envelope has a fixed cross-language signing vector", () => {
  const fields = { timestamp: "1700000000", nonce: "12".repeat(16), method: "POST", path: "/api/chat",
    ip: "203.0.113.7", bodyHash: sha256('{"question":"hello"}'), origin, referer: "",
    fetchSite: "same-origin", authorization: "Bearer user-token", cookie: `wajeez_ask_session=${session}`,
    contentType: "application/json" };
  assert.equal(proxy.signProxyEnvelope(fields, secret),
    "b83d5e6f22897186473ddeed122940317e8a3cd353f853caa0fc4d2e0cf57dc2");
});

proxyTest("untrusted and malformed browser origins are rejected before reading body or fetch", async () => {
  for (const hostile of ["https://attacker.invalid", "null", `${origin}/`, `${origin}, ${origin}`]) {
    const { handler, calls } = harness();
    let reads = 0;
    const req = request({ Origin: hostile });
    Object.defineProperty(req, "body", { get() { reads++; throw new Error("body must not be read"); } });
    const res = await handler(req);
    assert.equal(res.status, 403, hostile);
    assert.equal(reads, 0);
    assert.equal(calls.length, 0);
  }
});

proxyTest("cookies require same-origin browser provenance even with a bearer header", async () => {
  for (const headers of [
    { Cookie: `wajeez_ask_session=${session}`, Authorization: "Bearer token", Origin: "" },
    { Cookie: `wajeez_ask_session=${session}`, Origin: "", Referer: "https://attacker.invalid/read" },
    { Cookie: `wajeez_ask_session=${session}`, "Sec-Fetch-Site": "cross-site" },
  ]) {
    const { handler, calls } = harness();
    const res = await handler(request(headers));
    assert.equal(res.status, 403);
    assert.equal(calls.length, 0);
  }
});

proxyTest("same-origin Referer permits a browser request without Origin", async () => {
  const { handler, calls } = harness();
  const req = request({ Cookie: `wajeez_ask_session=${session}`, Referer: `${origin}/read` });
  req.headers.delete("origin");
  assert.equal((await handler(req)).status, 200);
  assert.equal(calls.length, 1);
});

proxyTest("originless cookie-free API bearer clients retain their authorization", async () => {
  const { handler, calls } = harness();
  const req = request({ Authorization: "Bearer user-token" });
  req.headers.delete("origin"); req.headers.delete("sec-fetch-site");
  assert.equal((await handler(req)).status, 200);
  assert.equal(new Headers(calls[0][1].headers).get("authorization"), "Bearer user-token");
});

proxyTest("production cannot obtain identity from user forwarding headers or missing platform identity", async () => {
  for (const platformIP of ["", "203.0.113.7, 192.0.2.4", "bad", "fe80::1%eth0"]) {
    const { handler, calls } = harness();
    const req = request({ "x-vercel-forwarded-for": platformIP, "X-Forwarded-For": "203.0.113.8" });
    assert.equal((await handler(req)).status, 503);
    assert.equal(calls.length, 0);
  }
  const { handler, calls } = harness({ env: { ...env, VERCEL: undefined } });
  assert.equal((await handler(request())).status, 503);
  assert.equal(calls.length, 0);
});

proxyTest("IP changes in the platform header leave the same opaque session unchanged", async () => {
  const { handler, calls } = harness();
  await handler(request({ Cookie: `wajeez_ask_session=${session}` }));
  await handler(request({ Cookie: `wajeez_ask_session=${session}`, "x-vercel-forwarded-for": "2001:db8::5" }));
  assert.equal(new Headers(calls[1][1].headers).get("cookie"), new Headers(calls[0][1].headers).get("cookie"));
  assert.equal(new Headers(calls[1][1].headers).get("x-wajeez-proxy-ip"), "2001:db8::5");
});

proxyTest("guest sessions remain distinct for different browsers with a shared IP", async () => {
  const { handler, calls } = harness();
  const anotherSession = Buffer.alloc(32, 9).toString("base64url");
  await handler(request({ Cookie: `wajeez_ask_session=${session}` }));
  await handler(request({ Cookie: `wajeez_ask_session=${anotherSession}` }));
  assert.equal(new Headers(calls[0][1].headers).get("x-wajeez-proxy-ip"), new Headers(calls[1][1].headers).get("x-wajeez-proxy-ip"));
  assert.notEqual(new Headers(calls[0][1].headers).get("cookie"), new Headers(calls[1][1].headers).get("cookie"));
});

proxyTest("duplicate or malformed guest cookies are rejected without forwarding", async () => {
  for (const cookie of [`wajeez_ask_session=${session}; wajeez_ask_session=${session}`, "wajeez_ask_session=bad",
    `wajeez_ask_session=${session.slice(0, -1)}B`]) {
    const { handler, calls } = harness();
    assert.equal((await handler(request({ Cookie: cookie }))).status, 400);
    assert.equal(calls.length, 0);
  }
});

proxyTest("guest Set-Cookie is restricted to the first-party secure HttpOnly API path", async () => {
  const { handler } = harness({ fetch: async () => {
    const headers = new Headers({ "Content-Type": "application/json" });
    headers.append("Set-Cookie", `wajeez_ask_session=${session}; Domain=onrender.com; Path=/; Max-Age=999999; HttpOnly; Secure; SameSite=None`);
    headers.append("Set-Cookie", "upstream_secret=hidden; HttpOnly; Secure");
    return new Response("{}", { headers });
  } });
  const response = await handler(request());
  const cookies = response.headers.getSetCookie();
  assert.deepEqual(cookies, [`wajeez_ask_session=${session}; Path=/api; Max-Age=86400; HttpOnly; Secure; SameSite=Lax`]);
  assert.equal(response.headers.get("cache-control"), "no-store");
});

proxyTest("guest deletion is preserved while invalid cookies fail safely", async () => {
  const deletion = harness({ fetch: async () => new Response("{}", { headers: {
    "Content-Type": "application/json", "Set-Cookie": "wajeez_ask_session=; Max-Age=0; Path=/api; HttpOnly",
  } }) });
  assert.equal((await deletion.handler(request())).headers.getSetCookie()[0],
    "wajeez_ask_session=; Path=/api; Max-Age=0; HttpOnly; Secure; SameSite=Lax");
  const invalid = harness({ fetch: async () => new Response("{}", { headers: {
    "Content-Type": "application/json", "Set-Cookie": "wajeez_ask_session=bad; Max-Age=86400",
  } }) });
  assert.equal((await invalid.handler(request())).status, 502);
});

proxyTest("upstream status and Retry-After reach the caller without internal headers", async () => {
  for (const status of [400, 401, 403, 404, 409, 422, 429, 503]) {
    const { handler } = harness({ fetch: async () => new Response('{"detail":"safe error"}', { status, headers: {
      "Content-Type": "application/json", "Retry-After": "60", "X-Internal": "secret", "Access-Control-Allow-Origin": "*",
    } }) });
    const response = await handler(request());
    assert.equal(response.status, status);
    assert.equal(await response.text(), '{"detail":"safe error"}');
    assert.equal(response.headers.get("retry-after"), "60");
    assert.equal(response.headers.get("x-internal"), null);
    assert.equal(response.headers.get("access-control-allow-origin"), null);
  }
});

proxyTest("unconfigured or disabled proxy fails closed without upstream calls or secrets", async () => {
  for (const change of [{ NEXT_PUBLIC_USE_API_PROXY: "false" }, { WAJEEZ_API_PROXY_SECRET: "bad" },
    { WAJEEZ_API_UPSTREAM_URL: "https://attacker.invalid" }, { WAJEEZ_API_UPSTREAM_URL: "https://user:secret@host.onrender.com" },
    { WAJEEZ_API_UPSTREAM_URL: "https://host.onrender.com/path" }, { WAJEEZ_API_UPSTREAM_URL: "http://host.onrender.com" },
    { WAJEEZ_API_UPSTREAM_URL: "https://host.onrender.com/?to=https://attacker.invalid" }]) {
    const { handler, calls } = harness({ env: { ...env, ...change } });
    const response = await handler(request());
    assert.equal(response.status, 503);
    assert.equal(calls.length, 0);
    assert.equal((await response.text()).includes(secret), false);
  }
});

proxyTest("methods, mismatched paths and query destinations cannot reach upstream", async () => {
  for (const req of [request({}, { method: "GET", body: undefined }),
    new Request(`${origin}/api/chat?url=https://attacker.invalid`, { method: "POST", body: "{}" }),
    new Request(`${origin}/api/analyze`, { method: "POST", body: "{}" })]) {
    const { handler, calls } = harness();
    assert.ok([400, 405].includes((await handler(req)).status));
    assert.equal(calls.length, 0);
  }
});

proxyTest("same-origin OPTIONS preflight is local and foreign preflight is denied", async () => {
  const { handler, calls } = harness();
  const options = request({}, { method: "OPTIONS", body: undefined });
  assert.equal((await handler(options)).status, 204);
  const hostile = request({ Origin: "https://attacker.invalid" }, { method: "OPTIONS", body: undefined });
  assert.equal((await handler(hostile)).status, 403);
  assert.equal(calls.length, 0);
});

proxyTest("JSON is required and malformed JSON fails before upstream", async () => {
  for (const req of [request({ "Content-Type": "text/plain" }), request({}, { body: "{" }),
    request({}, { body: '"scalar"' })]) {
    const { handler, calls } = harness();
    assert.ok([400, 415].includes((await handler(req)).status));
    assert.equal(calls.length, 0);
  }
});

proxyTest("request and response streams are bounded", async () => {
  const large = harness();
  assert.equal((await large.handler(request({}, { body: "x".repeat(1_048_577) }))).status, 413);
  assert.equal(large.calls.length, 0);
  let canceled = false;
  const stream = new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array(4_000_001)); },
    cancel() { canceled = true; },
  });
  const bounded = harness({ fetch: async () => new Response(stream, { headers: { "Content-Type": "application/json" } }) });
  assert.equal((await bounded.handler(request())).status, 502);
  assert.equal(canceled, true);
});

proxyTest("redirect and invalid JSON responses are not reflected or followed", async () => {
  for (const response of [new Response(null, { status: 302, headers: { Location: "https://attacker.invalid" } }),
    new Response("<html>proxy failure</html>", { status: 502, headers: { "Content-Type": "text/html" } }),
    new Response("broken", { headers: { "Content-Type": "application/json" } })]) {
    const { handler, calls } = harness({ fetch: async () => response });
    const result = await handler(request());
    assert.equal(result.status, 502);
    assert.equal(result.headers.get("location"), null);
    assert.equal(calls.length, 1);
  }
});

proxyTest("upstream disconnects return generic errors without retries", async () => {
  let calls = 0;
  const { handler } = harness({ fetch: async () => { calls++; throw new Error(`secret=${secret}`); } });
  const response = await handler(request());
  assert.equal(response.status, 502);
  assert.equal(calls, 1);
  assert.equal((await response.text()).includes(secret), false);
});

proxyTest("timeouts cover fetch and the response stream and abort upstream", async () => {
  let signal;
  const { handler } = harness({ timeoutMs: 10, fetch: async (_url, init) => {
    signal = init.signal;
    return new Promise((_resolve, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason)));
  } });
  assert.equal((await handler(request())).status, 504);
  assert.equal(signal.aborted, true);
  let canceled = false;
  const streamed = harness({ timeoutMs: 10, fetch: async () => new Response(new ReadableStream({ cancel() { canceled = true; } }), {
    headers: { "Content-Type": "application/json" },
  }) });
  assert.equal((await streamed.handler(request())).status, 504);
  assert.equal(canceled, true);
});

proxyTest("incoming disconnect aborts transport and does not trigger retries", async () => {
  const controller = new AbortController();
  let calls = 0;
  const { handler } = harness({ fetch: async (_url, init) => {
    calls++;
    controller.abort();
    return new Promise((_resolve, reject) => {
      if (init.signal.aborted) reject(init.signal.reason);
      else init.signal.addEventListener("abort", () => reject(init.signal.reason));
    });
  } });
  assert.equal((await handler(request({}, { signal: controller.signal }))).status, 499);
  assert.equal(calls, 1);
});

proxyTest("stalled incoming bodies time out and canceled requests never reach upstream", async () => {
  let canceled = false;
  const { handler, calls } = harness({ timeoutMs: 10 });
  const req = request({}, { duplex: "half", body: new ReadableStream({ cancel() { canceled = true; } }) });
  assert.equal((await handler(req)).status, 504);
  assert.equal(canceled, true);
  assert.equal(calls.length, 0);
  const controller = new AbortController();
  controller.abort();
  assert.equal((await handler(request({}, { signal: controller.signal }))).status, 499);
  assert.equal(calls.length, 0);
});

proxyTest("development loopback is fixed and never trusts arbitrary forwarding identity", async () => {
  const { handler, calls } = harness({ env: { ...env, NODE_ENV: "development", VERCEL: undefined,
    WAJEEZ_API_UPSTREAM_URL: "http://127.0.0.1:8000" } });
  const req = new Request("http://localhost:3000/api/chat", { method: "POST", body: "{}", headers: {
    "Content-Type": "application/json", Origin: "http://localhost:3000", "x-forwarded-for": "192.0.2.1",
  } });
  assert.equal((await handler(req)).status, 200);
  assert.equal(new Headers(calls[0][1].headers).get("x-wajeez-proxy-ip"), "127.0.0.1");
});
