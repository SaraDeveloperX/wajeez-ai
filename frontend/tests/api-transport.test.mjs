import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/app/page.tsx", import.meta.url), "utf8");
const parsed = ts.createSourceFile("page.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const declaration = parsed.statements.flatMap((statement) =>
  ts.isVariableStatement(statement) ? [...statement.declarationList.declarations] : [],
).find((item) => item.name.getText(parsed) === "getApiBase");
const helper = ts.transpileModule(`const getApiBase = ${declaration.initializer.getText(parsed)}; exports.getApiBase = getApiBase;`, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function apiBase(env) {
  const context = { process: { env }, exports: {} };
  vm.runInNewContext(helper, context);
  return context.exports.getApiBase;
}

test("proxy opt-in sends Analyze and Ask to first-party API paths", () => {
  const base = apiBase({ NEXT_PUBLIC_USE_API_PROXY: "true", NEXT_PUBLIC_API_URL: "https://fixture.onrender.com" })();
  assert.equal(`${base}/api/analyze`, "/api/analyze");
  assert.equal(`${base}/api/chat`, "/api/chat");
});

test("proxy opt-in works without a public backend URL", () => {
  assert.equal(apiBase({ NEXT_PUBLIC_USE_API_PROXY: "true" })(), "");
});

test("disabled proxy preserves the current direct API transport", () => {
  assert.equal(apiBase({ NEXT_PUBLIC_API_URL: "https://fixture.onrender.com/" })(), "https://fixture.onrender.com");
  assert.equal(apiBase({ NEXT_PUBLIC_USE_API_PROXY: "false", NEXT_PUBLIC_API_URL: "https://fixture.onrender.com" })(), "https://fixture.onrender.com");
});

test("disabled proxy still fails clearly when direct API configuration is absent", () => {
  assert.throws(() => apiBase({})(), /NEXT_PUBLIC_API_URL is not configured/);
});
