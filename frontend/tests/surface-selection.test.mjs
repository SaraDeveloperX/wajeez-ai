import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const read = (path) => readFile(new URL(path, import.meta.url), "utf8");

test("ambiguous analysis pauses for a verified surface choice", async () => {
  const page = await read("../src/app/page.tsx");

  assert.match(page, /data\.analysis_mode === "surface_selection_required"/);
  assert.match(page, /transitionTo\("surface"/);
  assert.match(page, /surface_id: surfaceId/);
  assert.match(page, /onSelect=\{handleSurfaceSelect\}/);
});

test("surface choices present verified product context without architecture claims", async () => {
  const source = await read("../src/components/results/SurfaceSelectionStep.tsx");

  assert.match(source, /choice\.product_role/);
  assert.match(source, /choice\.reason/);
  assert.match(source, /choice\.verified_anchors\[0\]/);
  assert.match(source, /Entry: \{primaryAnchor\.path\}/);
  assert.match(source, /min-h-11/);
  assert.equal(source.includes("architecture_graph"), false);
  assert.equal(source.includes("principal_flows"), false);
});
