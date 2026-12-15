import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import {
  getApiErrorMessage,
  normalizeGitHubRepositoryUrl,
  parseApiJson,
} from "../src/lib/analysisRequest.ts";
import {
  buildChatRequestPayload,
  MAX_CHAT_FALLBACK_CONTEXT_BYTES,
} from "../src/lib/chatRequest.ts";
import { probeGitHubOAuthAvailability } from "../src/lib/oauthCallback.ts";

test("guest chat preserves the immutable index handle without sending index internals", () => {
  const result = {
    owner: "owner", repo: "repo", status: "completed",
    repository_code_index: {
      descriptor: true, repository: "owner/repo", ref: "a".repeat(40),
      metrics: { large: "x".repeat(100_000) },
    },
  };
  const payload = buildChatRequestPayload({ question: "Where is choose defined?", result, messages: [] });
  assert.deepEqual(payload.analysis_context.repository_code_index, {
    descriptor: true, repository: "owner/repo", ref: "a".repeat(40),
  });
  assert.ok(JSON.stringify(payload).length < MAX_CHAT_FALLBACK_CONTEXT_BYTES);
});

test("chat with an analysis context ID sends only identity metadata", () => {
  const result = {
    owner: "owner", repo: "repo", status: "completed",
    analysis_context_id: "analysis-context-123",
    repository_code_index: {
      descriptor: true, repository: "owner/repo", ref: "a".repeat(40),
    },
    surface_selection: {
      analysis_mode: "automatic", selected_surface_id: "surface:library",
      confidence: "high",
    },
    professional_analysis: { project_brief: { identity: "private evidence bundle" } },
    important_files_content: [{ path: "src/a.py", content_preview: "private source preview" }],
  };
  const payload = buildChatRequestPayload({ question: "How does it run?", result, messages: [] });
  assert.equal(payload.analysis_context_id, "analysis-context-123");
  assert.deepEqual(payload.analysis_context, {
    repository: { owner: "owner", name: "repo", full_name: "owner/repo" },
    repository_code_index: {
      descriptor: true, repository: "owner/repo", ref: "a".repeat(40),
    },
    surface_selection: {
      analysis_mode: "automatic", selected_surface_id: "surface:library",
    },
  });
  assert.equal(JSON.stringify(payload).includes("private evidence bundle"), false);
  assert.equal(JSON.stringify(payload).includes("private source preview"), false);
});

test("a malformed context ID does not downgrade Ask to client supplied evidence", () => {
  assert.throws(() => buildChatRequestPayload({
    question: "How does it run?",
    result: { owner: "owner", repo: "repo", analysis_context_id: "  " },
    messages: [],
  }), /Invalid analysis context ID/);
});

const errors = {
  apiBaseMissing: "api missing",
  emptyAnalyze: "empty",
  invalidGithubUrl: "invalid github",
  tooManyRequests: "too many",
  usageLimitReached: "usage limit",
  githubRateLimit: "github limit",
  chatTooLarge: "chat too large",
  analyzeTooLarge: "analysis too large",
  invalidChat: "invalid chat",
  invalidAnalyze: "invalid analysis",
  authRequired: "auth required",
  repositoryInaccessible: "repository inaccessible",
  repositoryNotFound: "repository not found",
  analysisUnavailable: "analysis unavailable",
  chatForbidden: "chat forbidden",
  chatNotFound: "chat not found",
  chatUnavailable: "chat unavailable",
  chatFallback: "chat fallback",
  analyzeFallback: "analysis fallback",
  chatNetwork: "chat network",
  analyzeNetwork: "analysis network",
  analyzeTimeout: "analysis timeout",
  analysisCancelled: "analysis cancelled",
  noAnswer: "no answer",
  genericChat: "generic chat",
  chatTimeout: "chat timeout",
};

test("GitHub repository URLs normalize without accepting lookalike hosts", () => {
  assert.deepEqual(
    normalizeGitHubRepositoryUrl("github.com/octocat/Hello-World.git", errors),
    { ok: true, url: "https://github.com/octocat/Hello-World" },
  );
  assert.deepEqual(
    normalizeGitHubRepositoryUrl("https://github.com.evil.test/a/b", errors),
    { ok: false, message: errors.invalidGithubUrl },
  );
  assert.deepEqual(normalizeGitHubRepositoryUrl("", errors), {
    ok: false,
    message: errors.emptyAnalyze,
  });
});

test("analysis failures map known backend cases to safe useful messages", async () => {
  assert.equal(
    await getApiErrorMessage(
      new Response(
        JSON.stringify({ detail: "GitHub API rate limit reached. Please try again later." }),
        { status: 503, headers: { "content-type": "application/json" } },
      ),
      "analyze",
      errors,
    ),
    errors.githubRateLimit,
  );
  assert.equal(
    await getApiErrorMessage(
      new Response(
        JSON.stringify({ detail: "Private repositories are not supported. Please submit a public GitHub repository." }),
        { status: 400, headers: { "content-type": "application/json" } },
      ),
      "analyze",
      errors,
    ),
    errors.repositoryInaccessible,
  );
  assert.equal(
    await getApiErrorMessage(
      new Response(JSON.stringify({ detail: "Analysis limit reached." }), {
        status: 429,
        headers: { "content-type": "application/json" },
      }),
      "analyze",
      errors,
    ),
    errors.usageLimitReached,
  );
  assert.equal(
    await getApiErrorMessage(new Response("unauthorized", { status: 401 }), "analyze", errors),
    errors.authRequired,
  );
  assert.equal(
    await getApiErrorMessage(new Response("forbidden", { status: 403 }), "analyze", errors),
    errors.repositoryInaccessible,
  );
  assert.equal(
    await getApiErrorMessage(new Response("missing", { status: 404 }), "analyze", errors),
    errors.repositoryNotFound,
  );
  assert.equal(
    await getApiErrorMessage(new Response("broken", { status: 500 }), "analyze", errors),
    errors.analyzeFallback,
  );
  assert.equal(
    await getApiErrorMessage(new Response("unavailable", { status: 503 }), "analyze", errors),
    errors.analysisUnavailable,
  );
});

test("malformed success JSON becomes a retryable analysis error", async () => {
  await assert.rejects(
    parseApiJson(
      new Response("not-json", { status: 200, headers: { "content-type": "text/plain" } }),
      "analyze",
      errors,
    ),
    new RegExp(errors.analyzeFallback),
  );
});

test("GitHub OAuth readiness distinguishes provider and network failures", async () => {
  assert.equal(
    await probeGitHubOAuthAvailability({
      supabaseUrl: "https://project.supabase.co",
      anonKey: "public-key",
      fetchImpl: async () =>
        new Response(JSON.stringify({ external: { github: true } }), { status: 200 }),
    }),
    "ready",
  );
  assert.equal(
    await probeGitHubOAuthAvailability({
      supabaseUrl: "https://project.supabase.co",
      anonKey: "public-key",
      fetchImpl: async () =>
        new Response(JSON.stringify({ external: { github: false } }), { status: 200 }),
    }),
    "provider_disabled",
  );
  assert.equal(
    await probeGitHubOAuthAvailability({
      supabaseUrl: "https://missing.supabase.co",
      anonKey: "public-key",
      fetchImpl: async () => {
        throw new TypeError("network unavailable");
      },
    }),
    "unavailable",
  );
});

test("analysis submission retains duplicate and finally recovery guards", async () => {
  const source = await readFile(new URL("../src/app/page.tsx", import.meta.url), "utf8");
  assert.match(source, /if \(analyzeSubmittingRef\.current\) return;/);
  assert.match(source, /analyzeSubmittingRef\.current = true;/);
  assert.match(
    source,
    /finally\s*{[\s\S]*analyzeSubmittingRef\.current = false;[\s\S]*setLoading\(false\);/,
  );
});

test("chat request compacts large analyses before enforcing its byte limit", () => {
  const hugePreview = "x".repeat(250_000);
  const result = {
    owner: "octocat",
    repo: "Hello-World",
    status: "completed",
    metadata: { full_name: "octocat/Hello-World" },
    file_tree: {
      important_files: Array.from({ length: 80 }, (_, index) =>
        `src/file-${index}.ts`,
      ),
    },
    important_files_content: Array.from({ length: 20 }, (_, index) => ({
      path: `src/file-${index}.ts`,
      language_hint: "typescript",
      content_preview: hugePreview,
    })),
    project_brief: {
      what_it_does: hugePreview,
      how_it_works: hugePreview,
      most_important_thing: "Start with src/index.ts",
      evidence_files: ["src/index.ts"],
    },
    start_here: Array.from({ length: 20 }, (_, index) => ({
      path: `src/file-${index}.ts`,
      reason: hugePreview,
      what_to_notice: hugePreview,
      category: "core_flow",
    })),
    architecture_map: {
      summary: hugePreview,
      nodes: Array.from({ length: 30 }, (_, index) => ({
        id: `node-${index}`,
        label: `Node ${index}`,
        type: "service",
        description: hugePreview,
        files: [`src/file-${index}.ts`],
      })),
      edges: Array.from({ length: 40 }, (_, index) => ({
        source: `node-${index}`,
        target: `node-${index + 1}`,
        relationship: hugePreview,
        evidence_files: [`src/file-${index}.ts`],
      })),
    },
    surface_selection: {
      analysis_mode: "automatic",
      selected_surface_id: "surface:web",
      reason: "Selected verified web surface",
      confidence: "high",
      candidate_surfaces: [
        {
          surface_id: "surface:web",
          label: "Web product",
          product_role: "Web application",
          root: "src",
          verified_anchors: [
            {
              path: "src/index.ts",
              anchor_type: "package_entry",
              evidence: "package.json:main",
              symbol: "main",
            },
          ],
          reason: "Verified package entry",
          confidence: "high",
        },
      ],
    },
    professional_analysis: {
      profile: "professional",
      repository: "octocat/Hello-World",
      project_brief: {
        identity: "A verified web product",
        behavior: "Processes requests",
        users_and_triggers: "HTTP clients",
        runtime_model: "TypeScript web runtime",
        execution_model: "The route invokes the service",
        confidence: "high",
        evidence: [
          {
            path: "src/index.ts",
            symbol: "main",
            line: 8,
            direct: true,
            confidence: "high",
          },
        ],
      },
      capabilities: [],
      important_files: [],
      reading_plan: [],
      architecture_summary: {
        summary: "Verified architecture",
        runtime_units: [],
        components: [],
        interfaces: [],
        principal_flows: [],
        concern_ids: [],
        confidence: "high",
        evidence: [],
      },
      architecture_graph: {
        nodes: [],
        edges: [],
        groups: [],
        principal_flows: [],
        disconnected_valid_component_ids: [],
        limitations: [],
      },
      technology_roles: [],
      concerns: [],
      confidence: "high",
      section_confidence: {},
      limitations: [],
      suggested_questions: [],
    },
    symbols: [
      { name: "main", kind: "function", path: "src/index.ts", line: 8 },
      { name: "unrelated", kind: "function", path: "tools/release.ts", line: 2 },
    ],
    graph_json: { nodes: [{ raw: hugePreview }], edges: [] },
    appendix: { raw_imports: [hugePreview], readable_file_previews: [] },
  };
  const messages = Array.from({ length: 10 }, (_, index) => ({
    role: index % 2 === 0 ? "user" : "assistant",
    content: hugePreview,
  }));

  const payload = buildChatRequestPayload({
    question: "Which files matter most?",
    result,
    repositoryId: null,
    messages,
  });
  const contextBytes = new TextEncoder().encode(
    JSON.stringify(payload.analysis_context),
  ).byteLength;

  assert.equal(payload.question, "Which files matter most?");
  assert.deepEqual(payload.repository, {
    owner: "octocat",
    name: "Hello-World",
    full_name: "octocat/Hello-World",
  });
  assert.equal(contextBytes <= MAX_CHAT_FALLBACK_CONTEXT_BYTES, true);
  assert.equal(payload.recent_messages.length, 6);
  assert.equal(
    payload.recent_messages.every((message) => message.content.length <= 2_020),
    true,
  );
  assert.equal("graph_json" in payload.analysis_context, false);
  assert.equal("appendix" in payload.analysis_context, false);
  assert.equal(
    payload.analysis_context.surface_selection.selected_surface_id,
    "surface:web",
  );
  assert.equal(
    payload.analysis_context.professional_evidence.project_brief.evidence[0].line,
    8,
  );
  assert.deepEqual(
    payload.analysis_context.professional_evidence.verified_symbols,
    [{ name: "main", kind: "function", path: "src/index.ts", line: 8 }],
  );
  assert.equal(
    payload.analysis_context.selected_source_previews.length <= 6,
    true,
  );
});

test("chat submission posts once to the configured API and resets loading in finally", async () => {
  const source = await readFile(new URL("../src/app/page.tsx", import.meta.url), "utf8");

  assert.equal(source.includes("fetch(`${apiBase}/api/chat`"), true);
  assert.equal(source.includes("buildChatAnalysisContext"), false);
  assert.match(source, /parseApiJson<ChatApiResponse>/);
  assert.match(source, /finally\s*{[\s\S]*setChatLoading\(false\);[\s\S]*chatSubmittingRef\.current = false;/);
});
