import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL("../src/", import.meta.url));
const compilerOptions = { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  target: ts.ScriptTarget.ES2022, esModuleInterop: true };

function load(file) {
  const code = ts.transpileModule(readFileSync(file, "utf8"), { compilerOptions }).outputText;
  const loadedModule = { exports: {} };
  const localRequire = (name) => {
    if (name.endsWith(".css")) return {};
    if (name === "next/image") return { __esModule: true, default: (props) => {
      const imageProps = { ...props };
      delete imageProps.priority;
      return React.createElement("img", imageProps);
    } };
    if (name.startsWith("@/")) return load(path.join(root, name.slice(2) + ".ts"));
    if (name.startsWith(".")) return load(path.resolve(path.dirname(file), name + ".ts"));
    return require(name);
  };
  new Function("require", "module", "exports", code)(localRequire, loadedModule, loadedModule.exports);
  return loadedModule.exports;
}

const { default: AuthBar } = load(path.join(root, "components/shared/AuthBar.tsx"));
const { APP_COPY } = load(path.join(root, "lib/copy.ts"));
const user = { id: "fixture-user", email: "reader@example.invalid", user_metadata: { full_name: "Repository Reader" }, identities: [] };
const props = { user: null, activeItem: "create", onLogin() {}, onLogout() {}, onCreateBrief() {}, onSavedBriefs() {} };
const render = (overrides = {}) => renderToStaticMarkup(React.createElement(AuthBar, { ...props, ...overrides }));
const control = (html, attribute) => html.match(new RegExp(`<button(?=[^>]*${attribute})[^>]*>`))?.[0];
const classes = (tag) => tag?.match(/class="([^"]*)"/)?.[1];

test("initial account resolution reserves a non-actionable navbar slot", () => {
  const pending = render({ authLoading: true });
  assert.match(pending, /class="[^"]*wajeez-auth-slot/);
  assert.match(pending, /role="status"[^>]*aria-label="Loading account"|aria-label="Loading account"[^>]*role="status"/);
  assert.doesNotMatch(pending, /aria-haspopup="(?:dialog|menu)"/);
  assert.doesNotMatch(pending, new RegExp(`>${APP_COPY.nav.signIn}<`));
});

test("a known account takes precedence over initial loading", () => {
  const account = render({ user, authLoading: true });
  assert.ok(control(account, 'aria-haspopup="menu"'));
  assert.doesNotMatch(account, /Loading account|aria-haspopup="dialog"/);
  assert.match(account, /Repository Reader/);
});

test("guest, pending, account and redirecting states retain the same landing shell and logo geometry", () => {
  const variants = [render(), render({ authLoading: true }), render({ user }), render({ authRedirecting: true })];
  const shared = variants.map((html) => html.slice(0, html.indexOf('aria-label="' + APP_COPY.nav.primaryNavigation + '"')));
  assert.ok(shared[0].includes("wajeez-logo.svg"));
  assert.ok(shared.every((html) => html === shared[0]));
  const logo = variants[0].match(/<img[^>]*src="\/wajeez-logo\.svg"[^>]*>/)?.[0];
  assert.match(logo, /width="1449"/);
  assert.match(logo, /height="601"/);
  assert.match(logo, /wajeez-navbar-logo/);
});

test("landing, History and Results share navbar shell and logo geometry while retaining their navigation", () => {
  const modes = ["create", "saved", null].map((activeItem) => render({ activeItem }));
  const navClass = (html) => classes(html.match(/<nav[^>]*>/)?.[0]);
  const logoClass = (html) => classes(html.match(/<img[^>]*src="\/wajeez-logo\.svg"[^>]*>/)?.[0]);
  assert.ok(modes.every((html) => navClass(html) === navClass(modes[0])));
  assert.ok(modes.every((html) => logoClass(html) === logoClass(modes[0])), "page changes must not resize the logo");
  assert.doesNotMatch(navClass(modes[0]), /landing-container/);
  assert.match(modes[0], new RegExp(`>${APP_COPY.nav.whyWajeez}<`));
  assert.match(modes[0], new RegExp(`>${APP_COPY.nav.howItWorks}<`));
  for (const html of modes.slice(1)) {
    assert.match(html, new RegExp(`>${APP_COPY.nav.create}<`));
    assert.match(html, new RegExp(`>${APP_COPY.nav.saved}<`));
  }
});

test("OAuth redirection preserves the sign-in control's geometry classes", () => {
  const idle = control(render(), 'aria-haspopup="dialog"');
  const redirecting = control(render({ authRedirecting: true }), 'aria-haspopup="dialog"');
  assert.ok(idle && redirecting);
  assert.equal(classes(redirecting)?.replace(/\s*wajeez-auth-progress\b/, ""), classes(idle));
  assert.match(redirecting, /disabled=""/);
  assert.match(redirecting, /aria-busy="true"/);
});

const pageSource = readFileSync(path.join(root, "app/page.tsx"), "utf8");
const parsed = ts.createSourceFile("page.tsx", pageSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const home = parsed.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "Home");
const hookNames = home.body.statements.flatMap((statement) => {
  if (!ts.isVariableStatement(statement)) return [];
  return statement.declarationList.declarations.flatMap((declaration) => {
    const call = declaration.initializer;
    if (!call || !ts.isCallExpression(call) || !["useState", "useRef"].includes(call.expression.getText(parsed))) return [];
    return [ts.isArrayBindingPattern(declaration.name) ? declaration.name.elements[0].name.text : declaration.name.text];
  });
});

function pageHarness({ callbackPending = false } = {}) {
  const state = {};
  const refs = {};
  const effects = [];
  let hook = 0;
  let authListener;
  let resolveSession;
  let rejectSession;
  const session = new Promise((resolve, reject) => { resolveSession = resolve; rejectSession = reject; });
  const jsx = (type, values) => ({ type, props: values });
  const query = { select() { return query; }, eq() { return query; }, order() { return Promise.resolve({ data: [], error: null }); } };
  const context = {
    exports: {}, console: { error() {}, warn() {} }, process: { env: {} }, URL, Date, AbortController,
    window: { location: { href: "https://fixture.invalid/", hash: "", pathname: "/", search: "" },
      history: { replaceState() {} }, sessionStorage: { getItem() { return null; }, removeItem() {} } },
    require(name) {
      if (name === "react") return {
        useState(initial) { const key = hookNames[hook++]; if (!(key in state)) state[key] = initial;
          return [state[key], (next) => { state[key] = typeof next === "function" ? next(state[key]) : next; }]; },
        useRef(initial) { const key = hookNames[hook++]; return refs[key] ??= { current: initial }; },
        useCallback(callback) { return callback; }, useEffect(callback) { effects.push(callback); },
      };
      if (name === "react/jsx-runtime") return { jsx, jsxs: jsx };
      if (name === "@/lib/supabase") return { supabase: { from() { return query; }, auth: {
        getSession() { return session; }, onAuthStateChange(listener) { authListener = listener; return { data: { subscription: { unsubscribe() {} } } }; },
      } } };
      if (name === "@/lib/copy") return { APP_COPY };
      if (name === "@/lib/oauthCallback") return { isAuthCallbackPending() { return callbackPending; }, clearAuthCallbackPending() {} };
      if (name.endsWith("useViewTransition")) return { useViewTransition(_view, setView) { return { viewRef: {}, transitionTo: setView }; } };
      return { __esModule: true, default: name };
    },
  };
  vm.runInNewContext(ts.transpileModule(pageSource, { compilerOptions }).outputText, context);
  function find(node) {
    if (!node || typeof node !== "object") return null;
    if (node.type === "@/components/shared/AuthBar") return node;
    const children = node.props?.children;
    return (Array.isArray(children) ? children : [children]).map(find).find(Boolean);
  }
  const renderPage = () => { hook = 0; effects.length = 0; return find(context.exports.default()).props; };
  return { render: renderPage, mount() { effects[0](); }, resolveSession, rejectSession,
    event(event, sessionUser) { authListener(event, sessionUser ? { user: sessionUser } : null); } };
}

test("the page keeps account loading until session resolution, including signed-out and error outcomes", async () => {
  for (const outcome of ["guest", "account", "session-error", "error"]) {
    const h = pageHarness();
    assert.equal(h.render().authLoading, true);
    h.mount();
    assert.equal(h.render().authLoading, true);
    if (outcome === "error") h.rejectSession(new Error("session unavailable"));
    else h.resolveSession({ data: { session: outcome === "account" ? { user } : null },
      error: outcome === "session-error" ? new Error("session unavailable") : null });
    await new Promise(setImmediate);
    const settled = h.render();
    assert.equal(settled.authLoading, false);
    assert.equal(settled.user, outcome === "account" ? user : null);
  }
});

test("an initial auth event settles loading and takes precedence over a stale session check", async () => {
  const h = pageHarness();
  h.render();
  h.mount();
  h.event("INITIAL_SESSION", user);
  const known = h.render();
  assert.equal(known.authLoading, false);
  assert.equal(known.user, user);
  h.resolveSession({ data: { session: null }, error: null });
  await new Promise(setImmediate);
  assert.equal(h.render().user, user);
});

test("a pending OAuth callback does not strand the visual loading placeholder after a null session", async () => {
  const h = pageHarness({ callbackPending: true });
  assert.equal(h.render().authLoading, true);
  h.mount();
  h.resolveSession({ data: { session: null }, error: null });
  await new Promise(setImmediate);
  assert.equal(h.render().authLoading, false);
  assert.equal(h.render().user, null);
});

test("explicit sign-out clears a known account even when an OAuth callback is pending", () => {
  const h = pageHarness({ callbackPending: true });
  h.render();
  h.mount();
  h.event("INITIAL_SESSION", user);
  assert.equal(h.render().user, user);
  h.event("SIGNED_OUT", null);
  assert.equal(h.render().user, null);
  assert.equal(h.render().authLoading, false);
});
