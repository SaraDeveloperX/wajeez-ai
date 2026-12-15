import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const read = (path) => readFile(new URL(path, import.meta.url), "utf8");

test("Important Files treats the professional ranking as authoritative", async () => {
  const source = await read("../src/components/results/ImportantFilesSection.tsx");

  assert.match(source, /result\.professional_analysis\?\.important_files/);
  assert.equal(source.includes("result.important_files_content"), false);
  assert.equal(source.includes("result.project_brief?.evidence_files"), false);
  assert.match(source, /professional\.length > 0/);
});

test("Results wires professional reading, graph, technology, and questions", async () => {
  const source = await read("../src/components/results/ResultsPage.tsx");

  assert.match(source, /professional_analysis\?\.reading_plan/);
  assert.match(source, /professionalAnalysis={result\.professional_analysis}/);
  assert.match(source, /professional_analysis\?\.technology_roles/);
  assert.match(source, /professional_analysis\?\.suggested_questions/);
});

test("professional graph presents flows with compact responsive details", async () => {
  const source = await read("../src/components/results/ArchitectureMapSection.tsx");

  assert.match(source, /shortRelationship\(edge\.relationship\)/);
  assert.match(source, /edge\.direct \? "Direct relationship" : "Architectural relationship"/);
  assert.match(source, /Select a component or connection to see how it fits into the project/);
  assert.match(source, /ArchitectureAtAGlance/);
  assert.match(source, /Explore a flow/);
  assert.match(source, /Source details/);
  assert.match(source, /data-node-muted={data.muted}/);
  assert.equal(source.includes("MobileProfessionalGraph"), false);
  assert.match(source, /results-map-canvas w-full/);
  assert.match(source, /zoomOnPinch/);
  assert.equal(source.includes("UI exists"), false);
});

test("empty professional graph fails closed instead of rendering the legacy map", async () => {
  const source = await read("../src/components/results/ArchitectureMapSection.tsx");

  assert.match(source, /if \(professionalAnalysis\)/);
  assert.match(source, /LimitedProfessionalArchitecture/);
  assert.match(source, /There is not enough source detail to draw a useful project map/);
  assert.equal(
    source.includes("professionalAnalysis?.architecture_graph.nodes.length"),
    false,
  );
});

test("saved snapshots preserve the professional response payload", async () => {
  const source = await read("../src/app/page.tsx");

  assert.match(
    source,
    /snapshot\?\.professional_analysis \?\? data\?\.professional_analysis \?\? null/,
  );
});
