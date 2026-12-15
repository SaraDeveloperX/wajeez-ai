import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import test from "node:test";
import ts from "typescript";
import * as analysisRequest from "../src/lib/analysisRequest.ts";
import * as chatRequest from "../src/lib/chatRequest.ts";
const landingExports = {};
vm.runInNewContext(ts.transpileModule(await readFile(new URL("../src/lib/landingCopy.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: landingExports });
const copyExports = {};
vm.runInNewContext(ts.transpileModule(await readFile(new URL("../src/lib/copy.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: copyExports, require: () => landingExports });
const { APP_COPY } = copyExports;

const source = await readFile(new URL("../src/app/page.tsx", import.meta.url), "utf8");
const parsed = ts.createSourceFile("page.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const home = parsed.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "Home");
const hookNames = home.body.statements.flatMap((statement) => {
  if (!ts.isVariableStatement(statement)) return [];
  return statement.declarationList.declarations.flatMap((declaration) => {
    const call = declaration.initializer;
    if (!call || !ts.isCallExpression(call) || !["useState", "useRef"].includes(call.expression.getText(parsed))) return [];
    return [ts.isArrayBindingPattern(declaration.name) ? declaration.name.elements[0].name.text : declaration.name.text];
  });
});
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
}).outputText;

const existing = {
  owner: "old", repo: "library", status: "completed", analysis_context_id: "existing-handle",
  repository_code_index: { descriptor: true, repository: "old/library", ref: "a".repeat(40) },
};
const target = { id: "target-repo", owner: "new", repo: "library", metadata: {} };
const retryMessage = "Ask evidence storage is temporarily unavailable. Please retry.";

function pageHarness(query) {
  const state = { appView: "saved", result: existing, user: { id: "fixture-user" }, chatRepositoryId: "existing-repo", saveStatus: "saved" };
  const refs = {};
  const effects = [];
  let authListener;
  let hook = 0;
  const transitions = [];
  const jsx = (type, props) => ({ type, props });
  const context = {
    exports: {}, console: { warn() {}, error() {} }, process: { env: {} },
    AbortController, Error, TypeError, Date, URL, TextEncoder,
    setTimeout, clearTimeout,
    window: { location: { href: "https://fixture.invalid", hash: "", pathname: "/", search: "" }, history: { replaceState() {} } },
    require(name) {
      if (name === "react") return {
        useState(initial) {
          const key = hookNames[hook++];
          if (!(key in state)) state[key] = initial;
          return [state[key], (next) => { state[key] = typeof next === "function" ? next(state[key]) : next; }];
        },
        useRef(initial) {
          const key = hookNames[hook++];
          return refs[key] ??= { current: initial };
        },
        useCallback(callback) { return callback; },
        useEffect(callback) { effects.push(callback); },
      };
      if (name === "react/jsx-runtime") return { jsx, jsxs: jsx };
      if (name === "@/lib/supabase") return { supabase: {
        from: query, auth: {
          async signOut() {},
          getSession() { return new Promise(() => {}); },
          onAuthStateChange(listener) { authListener = listener; return { data: { subscription: { unsubscribe() {} } } }; },
        },
      } };
      if (name === "@/lib/copy") return { APP_COPY };
      if (name === "@/lib/analysisRequest") return analysisRequest;
      if (name === "@/lib/chatRequest") return chatRequest;
      if (name === "@/lib/oauthCallback") return { clearAuthCallbackPending() {}, isAuthCallbackPending() { return false; } };
      if (name.endsWith("useViewTransition")) return { useViewTransition(view, setView) {
        return { viewRef: {}, transitionTo(next) { transitions.push(next); setView(next); } };
      } };
      if (name.endsWith("/results")) return { Dashboard: "Dashboard", ResultsPage: "ResultsPage", SurfaceSelectionStep: "SurfaceSelectionStep" };
      return { default: name };
    },
  };
  vm.runInNewContext(compiled, context, { filename: "page.js" });
  function find(node, type) {
    if (!node || typeof node !== "object") return null;
    if (node.type === type) return node;
    const children = node.props?.children;
    return (Array.isArray(children) ? children : [children]).map((child) => find(child, type)).find(Boolean);
  }
  const rendered = context.exports.default();
  return { state, refs, transitions, open: find(rendered, "Dashboard").props.onOpenSavedAnalysis,
    refresh: find(rendered, "Dashboard").props.onRefresh,
    navigateCreate: find(rendered, "Dashboard").props.onCreateAnalysis,
    mountAuth() {
      refs.dashboardUserIdRef.current = state.user.id;
      refs.authEntryHandledRef.current = true;
      effects[0]();
    },
    authEvent(event, user) { authListener(event, user ? { user } : null); },
    logout: find(rendered, "@/components/shared/AuthBar").props.onLogout };
}

function queries(responses) {
  return (table) => {
    const query = { select() { return query; }, eq() { return query; }, order() { return query; }, limit() { return query; },
      maybeSingle() { return Promise.resolve().then(() => responses[table]()); },
      then(resolve, reject) { return Promise.resolve().then(() => responses[table]()).then(resolve, reject); },
    };
    return query;
  };
}

test("structured retryable Ask storage errors map to trusted copy", async () => {
  const response = new Response(JSON.stringify({ detail: {
    code: "ask_persistence_unavailable", retryable: true, message: "sensitive internal endpoint",
  } }), { status: 503 });
  assert.equal(await analysisRequest.getApiErrorMessage(response, "chat", APP_COPY.app.errors), retryMessage);
});

test("unknown structured 503 details remain hidden", async () => {
  const response = new Response(JSON.stringify({ detail: { code: "unknown", message: "sensitive internal endpoint" } }), { status: 503 });
  assert.equal(await analysisRequest.getApiErrorMessage(response, "chat", APP_COPY.app.errors), APP_COPY.app.errors.chatUnavailable);
});

for (const failure of ["http", "transport", "malformed"]) {
  test(`History ${failure} failure preserves the displayed handle and repository`, async () => {
    const h = pageHarness(queries({
      analysis_results: () => ({ data: { status: "completed" }, error: null }),
      analysis_history: () => {
        if (failure === "transport") throw new TypeError("private storage endpoint");
        if (failure === "malformed") return { data: { result_snapshot: [] }, error: null };
        return { data: null, error: { status: 503, message: "private storage endpoint" } };
      },
    }));
    await h.open(target);
    assert.equal(h.state.result, existing);
    assert.equal(h.state.chatRepositoryId, "existing-repo");
    assert.equal(h.state.saveStatus, "saved");
    assert.deepEqual(h.transitions, []);
    assert.match(h.state.dashboardError, /temporarily unavailable.*retry/i);
    assert.equal(h.state.dashboardError.includes("private storage"), false);
  });
}

test("a successful History reopen preserves the saved immutable handle", async () => {
  const h = pageHarness(queries({
    analysis_results: () => ({ data: null, error: null }),
    analysis_history: () => ({ data: { result_snapshot: { ...existing, analysis_context_id: "saved-handle" } }, error: null }),
  }));
  await h.open(target);
  assert.equal(h.state.result.analysis_context_id, "saved-handle");
  assert.equal(h.state.chatRepositoryId, target.id);
  assert.deepEqual(h.transitions, ["brief"]);
});

test("proven absent History retains the existing legacy summary behavior", async () => {
  const h = pageHarness(queries({
    analysis_results: () => ({ data: { status: "completed" }, error: null }),
    analysis_history: () => ({ data: null, error: null }),
  }));
  await h.open(target);
  assert.equal(h.state.result.analysis_context_id, null);
  assert.deepEqual(h.transitions, ["brief"]);
});

test("an empty legacy History snapshot retains the saved summary fallback", async () => {
  const h = pageHarness(queries({
    analysis_results: () => ({ data: { status: "completed", project_brief: { identity: "legacy summary" } }, error: null }),
    analysis_history: () => ({ data: { result_snapshot: {} }, error: null }),
  }));
  await h.open(target);
  assert.equal(h.state.result.analysis_context_id, null);
  assert.equal(h.state.result.project_brief.identity, "legacy summary");
  assert.deepEqual(h.transitions, ["brief"]);
});

test("a slower History reopen cannot overwrite a newer successful reopen", async () => {
  let resolveFirst;
  let historyReads = 0;
  const pending = new Promise((resolve) => { resolveFirst = resolve; });
  const h = pageHarness(queries({
    analysis_results: () => ({ data: null, error: null }),
    analysis_history: () => ++historyReads === 1 ? pending : { data: { result_snapshot: { ...existing, analysis_context_id: "newer-handle" } }, error: null },
  }));
  const first = h.open({ ...target, id: "first" });
  await new Promise((resolve) => setImmediate(resolve));
  await h.open({ ...target, id: "second" });
  resolveFirst({ data: { result_snapshot: { ...existing, analysis_context_id: "older-handle" } }, error: null });
  await first;
  assert.equal(h.state.result.analysis_context_id, "newer-handle");
  assert.equal(h.state.chatRepositoryId, "second");
});

test("History completion after logout cannot restore a saved handle", async () => {
  let resolveHistory;
  const pending = new Promise((resolve) => { resolveHistory = resolve; });
  const h = pageHarness(queries({
    analysis_results: () => ({ data: null, error: null }),
    analysis_history: () => pending,
  }));
  const opening = h.open(target);
  await new Promise((resolve) => setImmediate(resolve));
  await h.logout();
  resolveHistory({ data: { result_snapshot: { ...existing, analysis_context_id: "late-handle" } }, error: null });
  await opening;
  assert.equal(h.state.result, existing);
  assert.equal(h.state.chatRepositoryId, null);
  assert.deepEqual(h.transitions, ["create"]);
});

test("History list refresh failure keeps existing saved rows", async () => {
  const h = pageHarness(queries({ repositories: () => ({ data: null, error: { status: 503 } }) }));
  h.state.dashboardRepos = [target];
  await h.refresh();
  assert.deepEqual(h.state.dashboardRepos, [target]);
  assert.equal(h.state.dashboardError, APP_COPY.dashboard.errorMessage);
});

for (const event of ["SIGNED_OUT", "SIGNED_IN", "TOKEN_REFRESHED"]) {
  test(`pending History completion respects the ${event} auth boundary`, async () => {
    let resolveHistory;
    const pending = new Promise((resolve) => { resolveHistory = resolve; });
    const h = pageHarness(queries({
      analysis_results: () => ({ data: null, error: null }),
      analysis_history: () => pending,
      repositories: () => ({ data: [], error: null }),
    }));
    h.mountAuth();
    const opening = h.open(target);
    await new Promise((resolve) => setImmediate(resolve));
    h.authEvent(event, event === "SIGNED_OUT" ? null : { id: event === "TOKEN_REFRESHED" ? "fixture-user" : "different-user" });
    resolveHistory({ data: { result_snapshot: { ...existing, analysis_context_id: "late-handle" } }, error: null });
    await opening;
    if (event === "TOKEN_REFRESHED") {
      assert.equal(h.state.result.analysis_context_id, "late-handle");
      assert.deepEqual(h.transitions, ["brief"]);
    } else {
      assert.equal(h.state.result, existing);
      assert.equal(h.state.chatRepositoryId, "existing-repo");
      assert.deepEqual(h.transitions, []);
      assert.equal(h.state.openingRepoId, null);
    }
  });
}

test("pending History cannot replace a new analysis after navigating to Create", async () => {
  let resolveHistory;
  const pending = new Promise((resolve) => { resolveHistory = resolve; });
  const h = pageHarness(queries({
    analysis_results: () => ({ data: null, error: null }),
    analysis_history: () => pending,
  }));
  const opening = h.open(target);
  await new Promise((resolve) => setImmediate(resolve));
  h.navigateCreate();
  const newerAnalysis = { ...existing, analysis_context_id: "new-analysis-handle" };
  h.state.result = newerAnalysis;
  resolveHistory({ data: { result_snapshot: { ...existing, analysis_context_id: "late-history-handle" } }, error: null });
  await opening;
  assert.equal(h.state.result, newerAnalysis);
  assert.deepEqual(h.transitions, ["create"]);
  assert.equal(h.state.openingRepoId, null);
});
