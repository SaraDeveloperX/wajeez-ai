import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL("../src/", import.meta.url));
function load(file, expose = "") {
  const source = readFileSync(file, "utf8") + expose;
  const code = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  } }).outputText;
  const loadedModule = { exports: {} };
  const localRequire = (name) => {
    if (name.endsWith(".css")) return {};
    if (name.startsWith("@/")) return load(path.join(root, name.slice(2) + ".ts"));
    if (name.startsWith(".")) return load(path.resolve(path.dirname(file), name + ".ts"));
    return require(name);
  };
  new Function("require", "module", "exports", code)(localRequire, loadedModule, loadedModule.exports);
  return loadedModule.exports;
}
const { default: Map, SelectionDetails, buildProfessionalGraph, mapViewport } = load(
  path.join(root, "components/results/ArchitectureMapSection.tsx"),
  "\nexport { SelectionDetails, buildProfessionalGraph, mapViewport };",
);
const edge = {
  id: "e", source: "core", target: "types", relationship: "constructs",
  source_symbol: "Option._pick_type", source_file: "src/click/core.py",
  target_symbol: "IntRange", target_file: "src/click/types.py",
  label: "Option._pick_type constructs IntRange if count", conditional: true,
  direct: true, confidence: "high", principal_flow_ids: [],
  evidence: [{ path: "src/click/core.py", line: 3300, symbol: "Option._pick_type",
    target: "IntRange", relationship: "constructs", confidence: "high", direct: true }],
};
const node = (id, label) => ({ id, label, type: "public_library_api", responsibility: "API container",
  owned_files: [], owned_symbols: [], principal_flow_ids: [], group_ids: [], evidence: [], confidence: "high" });
const professional = {
  architecture_graph: { nodes: [node("core", "Command"), node("types", "ParamType")],
    edges: [edge], groups: [], principal_flows: [] },
  architecture_summary: { runtime_units: [], components: [], interfaces: [], principal_flows: [] },
  concerns: [], limitations: [],
};

test("initial framing keeps graph bounds clear of the zoom controls on desktop and mobile", () => {
  for (const [width, height] of [[848, 600], [390, 440], [320, 280]]) {
    const bounds = { x: 32, y: 20, width: 860, height: 960 };
    const viewport = mapViewport(bounds, width, height);
    assert.ok(bounds.x * viewport.zoom + viewport.x >= 0);
    assert.ok(bounds.y * viewport.zoom + viewport.y >= 0);
    assert.ok((bounds.x + bounds.width) * viewport.zoom + viewport.x <= width);
    assert.ok((bounds.y + bounds.height) * viewport.zoom + viewport.y <= height - 64);
  }
});

test("graph, inspector and connection list distinguish exact endpoints from containers", () => {
  const graph = buildProfessionalGraph(professional, null, { kind: "edge", id: "e" }, null);
  assert.equal(graph.flowEdges[0].label, "1");
  assert.equal(graph.flowEdges[0].source, "core");
  assert.equal(graph.flowEdges[0].target, "types");
  const inspector = renderToStaticMarkup(React.createElement(SelectionDetails, {
    professional, selection: { kind: "edge", id: "e" },
  }));
  assert.match(inspector, /Option\._pick_type<\/span> → <span[^>]*>IntRange/);
  assert.match(inspector, /Components: Command → ParamType/);
  assert.match(inspector, /title="src\/click\/types.py"/);
  const map = renderToStaticMarkup(React.createElement(Map, { professionalAnalysis: professional }));
  assert.match(map, /Option\._pick_type constructs IntRange if count/);
  assert.match(map, /components: Command → ParamType/);
  assert.doesNotMatch(map, /Command constructs if count/);
});

test("overview groups parallel relationships without losing individual evidence or direction", () => {
  const edges = Array.from({ length: 6 }, (_, index) => ({ ...edge, id: `e${index}`,
    label: `Option._pick_type constructs IntRange if count_${index}`,
    evidence: [{ ...edge.evidence[0], line: 3300 + index }],
  }));
  edges.push({ ...edge, id: "reverse", source: "types", target: "core" });
  const saved = { ...professional, architecture_graph: { ...professional.architecture_graph, edges } };
  const before = JSON.stringify(saved);
  const idle = buildProfessionalGraph(saved, null, null, null);
  assert.equal(idle.flowEdges.length, 2);
  assert.deepEqual(idle.flowEdges[0].data.relationshipIds, ["e0", "e1", "e2", "e3", "e4", "e5"]);
  assert.equal(idle.flowEdges[0].label, "6");
  assert.equal(idle.flowEdges[1].source, "types");
  const hovered = buildProfessionalGraph(saved, null, null, idle.flowEdges[0].id);
  const selected = buildProfessionalGraph(saved, null, { kind: "edge", id: "e2" }, null);
  assert.notDeepEqual(hovered.flowEdges[0].style, idle.flowEdges[0].style);
  assert.ok(selected.flowEdges[0].selected);
  assert.ok(!selected.flowEdges[1].selected);
  assert.ok(selected.flowEdges.every(item => item.focusable && item.selectable));
  assert.deepEqual(selected.flowNodes.map(n => n.position), idle.flowNodes.map(n => n.position));
  const groupDetails = renderToStaticMarkup(React.createElement(SelectionDetails, {
    professional: saved, selection: { kind: "group", id: idle.flowEdges[0].id },
  }));
  assert.equal((groupDetails.match(/<button/g) ?? []).length, 6);
  assert.equal(JSON.stringify(saved), before);
  for (let index = 0; index < 6; index++) {
    assert.ok(groupDetails.includes(`count_${index}`));
    const inspector = renderToStaticMarkup(React.createElement(SelectionDetails, {
      professional: saved, selection: { kind: "edge", id: `e${index}` },
    }));
    assert.ok(inspector.includes(`src/click/core.py:${3300 + index}`));
    assert.ok(inspector.includes(`count_${index}`));
  }
});

test("single-role graphs pack all components without empty stage columns or a tall stack", () => {
  const nodes = Array.from({ length: 7 }, (_, index) => node(`n${index}`, `API ${index}`));
  const saved = { ...professional, architecture_graph: { nodes, edges: [], groups: [], principal_flows: [] } };
  const graph = buildProfessionalGraph(saved, null, null, null);
  const visible = graph.flowNodes.filter(item => item.type === "professionalNode");
  assert.deepEqual(visible.map(item => item.id), nodes.map(item => item.id));
  assert.ok(Math.min(...visible.map(item => item.position.x)) < 100);
  assert.ok(new Set(visible.map(item => item.position.y)).size <= 3);
  for (let index = 0; index < visible.length; index++) {
    for (const other of visible.slice(index + 1)) {
      const a = visible[index];
      assert.ok(Math.abs(a.position.x - other.position.x) >= 206 || Math.abs(a.position.y - other.position.y) >= 116);
    }
  }
});

const overlaps = (a, b) => a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y;
const segmentHits = (a, b, box) => a.x === b.x
  ? a.x > box.x && a.x < box.x + box.width && Math.max(a.y, b.y) > box.y && Math.min(a.y, b.y) < box.y + box.height
  : a.y > box.y && a.y < box.y + box.height && Math.max(a.x, b.x) > box.x && Math.min(a.x, b.x) < box.x + box.width;

test("busy components retain every route with visible stroke clearance", () => {
  const nodes = Array.from({ length: 12 }, (_, i) => node(`n${i}`, `API ${i}`));
  const edges = Array.from({ length: 14 }, (_, i) => ({ ...edge, id: `e${i}`, source: `n${i < 10 ? 0 : i - 8}`, target: `n${i < 10 ? i + 1 : 11}` }));
  const saved = { ...professional, architecture_graph: { nodes, edges, groups: [], principal_flows: [] } };
  for (const mobile of [false, true]) {
    const graph = buildProfessionalGraph(saved, null, null, null, mobile);
    assert.equal(graph.flowEdges.length, 14);
    assert.ok(graph.flowEdges.every(edge => edge.data.points.length >= 2), "a count badge must not block another connection's port");
    const runs = graph.flowEdges.flatMap(edge => edge.data.points.slice(1).map((b, i) => ({ a: edge.data.points[i], b, id: edge.id })));
    for (const [index, s] of runs.entries()) for (const t of runs.slice(index + 1).filter(t => t.id !== s.id)) {
      if (s.a.x === s.b.x && t.a.x === t.b.x && Math.min(Math.max(s.a.y, s.b.y), Math.max(t.a.y, t.b.y)) > Math.max(Math.min(s.a.y, s.b.y), Math.min(t.a.y, t.b.y))) {
        assert.ok(Math.abs(s.a.x - t.a.x) >= 6, "parallel vertical strokes need visible clearance");
      }
      if (s.a.y === s.b.y && t.a.y === t.b.y && Math.min(Math.max(s.a.x, s.b.x), Math.max(t.a.x, t.b.x)) > Math.max(Math.min(s.a.x, s.b.x), Math.min(t.a.x, t.b.x))) {
        assert.ok(Math.abs(s.a.y - t.a.y) >= 6, "parallel horizontal strokes need visible clearance");
      }
    }
  }
});

for (const mobile of [false, true]) {
  test(`routing avoids components, headings, badges and shared line segments (${mobile ? "mobile" : "desktop"})`, () => {
    const nodes = Array.from({ length: 9 }, (_, index) => ({ ...node(`n${index}`, `API ${index}`),
      type: index < 5 ? "public_library_api" : index < 7 ? "entry_point" : "models_schema" }));
    const pairs = [[0, 4], [0, 7], [7, 0], [1, 6], [2, 8], [4, 5], [3, 3], [0, 1], [5, 8]];
    const edges = pairs.map(([s, t], index) => ({ ...edge, id: `e${index}`, source: `n${s}`, target: `n${t}` }));
    const saved = { ...professional, architecture_graph: { nodes, edges, groups: [], principal_flows: [] } };
    const before = JSON.stringify(saved);
    const graph = buildProfessionalGraph(saved, null, null, null, mobile);
    assert.equal(graph.flowEdges.length, pairs.length);
    const boxes = graph.flowNodes.map(n => ({ ...n.position, width: n.initialWidth, height: n.initialHeight }));
    for (const [index, box] of boxes.entries()) for (const other of boxes.slice(index + 1)) assert.ok(!overlaps(box, other));
    const segments = [];
    const badges = [];
    for (const e of graph.flowEdges) {
      assert.ok(e.data.points?.length >= 2, "every overview edge has an obstacle-aware route");
      const badge = e.data.badge;
      if (badge) {
        assert.ok(boxes.every(box => !overlaps(badge, box)));
        assert.ok(badges.every(box => !overlaps(badge, box)));
        badges.push(badge);
      }
      e.data.points.slice(1).forEach((b, index) => {
        const a = e.data.points[index];
        assert.ok(a.x === b.x || a.y === b.y, "routes use reserved horizontal/vertical corridors");
        assert.ok(boxes.every(box => !segmentHits(a, b, box)), `edge ${e.id} crosses a node or heading`);
        segments.push({ a, b, id: e.id });
      });
    }
    for (const e of graph.flowEdges) if (e.data.badge) {
      assert.ok(segments.filter(s => s.id !== e.id).every(s => !segmentHits(s.a, s.b, e.data.badge)), "badge overlaps another route");
    }
    for (const [index, s] of segments.entries()) for (const t of segments.slice(index + 1).filter(t => t.id !== s.id)) {
      if (s.a.x === s.b.x && t.a.x === t.b.x && s.a.x === t.a.x) {
        assert.ok(Math.min(Math.max(s.a.y, s.b.y), Math.max(t.a.y, t.b.y)) <= Math.max(Math.min(s.a.y, s.b.y), Math.min(t.a.y, t.b.y)), "vertical routes overlap");
      }
      if (s.a.y === s.b.y && t.a.y === t.b.y && s.a.y === t.a.y) {
        assert.ok(Math.min(Math.max(s.a.x, s.b.x), Math.max(t.a.x, t.b.x)) <= Math.max(Math.min(s.a.x, s.b.x), Math.min(t.a.x, t.b.x)), "horizontal routes overlap");
      }
    }
    assert.equal(JSON.stringify(saved), before);
  });
}

test("existing snapshots without symbol endpoints retain their previous rendering", () => {
  const legacy = { ...edge, source_symbol: undefined, target_symbol: undefined, label: "constructs if count" };
  const saved = { ...professional, architecture_graph: { ...professional.architecture_graph, edges: [legacy] } };
  const inspector = renderToStaticMarkup(React.createElement(SelectionDetails, {
    professional: saved, selection: { kind: "edge", id: "e" },
  }));
  assert.match(inspector, />Command<\/span> → <span[^>]*>ParamType/);
  assert.doesNotMatch(inspector, /Components:/);
  const map = renderToStaticMarkup(React.createElement(Map, { professionalAnalysis: saved }));
  assert.match(map, /constructs if count/);
  assert.doesNotMatch(map, /components: Command/);
});
