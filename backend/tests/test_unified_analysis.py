import unittest

from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.tech_stack import analyze_tech_stack
from app.analyzers.unified_analysis import (
    build_unified_professional_analysis,
    project_ai_analysis,
    project_important_file_details,
    project_public_professional_analysis,
    project_start_here,
    project_tech_stack,
)
from app.schemas.analyze_schema import AnalyzeResponse, ProfessionalAnalysis


def _details(
    paths: list[str],
    *,
    unread: set[str] | None = None,
    anchors: dict[str, dict] | None = None,
) -> list[dict]:
    unread = unread or set()
    anchors = anchors or {}
    return [
        {
            "path": path,
            "detected_role": (
                "entry_point"
                if path.endswith(("cli.ts", "api.py", "__init__.py", "main.go", "main.rs"))
                else "core_runtime"
            ),
            "selection_reason": "test evidence",
            "selection_pass": 2,
            "dependency_expanded": False,
            "source_entry_point": None,
            "was_read": path not in unread,
            **anchors.get(path, {}),
        }
        for path in paths
    ]


def _analysis(
    repository: str,
    files: list[dict],
    *,
    known_paths: set[str] | None = None,
    unread: set[str] | None = None,
    anchors: dict[str, dict] | None = None,
):
    paths = known_paths or {item["path"] for item in files}
    ir = build_evidence_ir(
        files,
        selection_details=_details(sorted(paths), unread=unread, anchors=anchors),
        known_paths=paths,
    )
    semantic = build_semantic_architecture(ir)
    graph = build_evidence_architecture_graph(semantic, ir)
    unified = build_unified_professional_analysis(
        repository=repository,
        ir=ir,
        architecture=semantic,
        graph=graph,
        legacy_tech_stack=analyze_tech_stack(files),
        read_files_content=files,
    )
    return ir, semantic, graph, unified


class UnifiedAnalysisTests(unittest.TestCase):
    def test_project_brief_uses_readme_product_identity_not_framework_label(self) -> None:
        files = [
            {
                "path": "README.md",
                "content": (
                    "# Formbricks\n\n"
                    "Formbricks provides a free and open source surveying platform. "
                    "It gathers customer feedback across the user journey.\n"
                ),
            },
            {
                "path": "app/page.tsx",
                "content": "export default function Page(){return <main/>}\n",
            },
        ]
        _ir, _semantic, _graph, unified = _analysis("formbricks/formbricks", files)

        self.assertIn("surveying platform", unified.project_brief.project_identity)
        self.assertNotEqual(unified.project_brief.project_identity, "a Next.js application")
        self.assertIn("README.md", {item.path for item in unified.important_files})

    def test_sections_are_deterministic_and_registry_grounded(self) -> None:
        files = [
            {
                "path": "package.json",
                "content": '{"dependencies":{"vite":"1","typescript":"1"}}',
            },
            {
                "path": "packages/vite/src/node/cli.ts",
                "content": (
                    "import { createServer } from './server/index'\n"
                    "import { createBuilder } from './build'\n"
                    "createServer()\ncreateBuilder()\n"
                ),
            },
            {
                "path": "packages/vite/src/node/server/index.ts",
                "content": (
                    "import { createPluginContainer } from './pluginContainer'\n"
                    "export function createServer() { return createPluginContainer() }\n"
                ),
            },
            {
                "path": "packages/vite/src/node/server/pluginContainer.ts",
                "content": "export function createPluginContainer() { return {} }\n",
            },
            {
                "path": "packages/vite/src/node/build.ts",
                "content": "export function createBuilder() { return {} }\n",
            },
            {
                "path": "packages/vite/src/node/server/transformRequest.ts",
                "content": (
                    "export function transformRequest() { return doTransform() }\n"
                    "function doTransform() { return loadAndTransform() }\n"
                    "function loadAndTransform() { return null }\n"
                ),
            },
        ]
        ir, semantic, graph, first = _analysis("vitejs/vite", files)
        second = build_unified_professional_analysis(
            repository="vitejs/vite",
            ir=ir,
            architecture=semantic,
            graph=graph,
            legacy_tech_stack=analyze_tech_stack(files),
            read_files_content=files,
        )

        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.validation_errors, [])
        self.assertTrue(first.capabilities)
        self.assertTrue(first.important_files)
        self.assertTrue(first.start_here)
        self.assertTrue(first.architecture_summary)
        self.assertTrue(first.suggested_questions)
        registry = set(ir.evidence_registry)
        for capability in first.capabilities:
            self.assertTrue(set(capability.evidence_ids) <= registry)
        for item in first.important_files:
            self.assertTrue(set(item.evidence_ids) <= registry)

    def test_important_files_follow_library_flow_not_all_read_files(self) -> None:
        files = [
            {
                "path": "README.md",
                "content": "Requests documentation.\n",
            },
            {
                "path": "src/requests/api.py",
                "content": (
                    "from .sessions import Session\n"
                    "def request():\n"
                    "    session = Session()\n"
                    "    return session.request()\n"
                ),
            },
            {
                "path": "src/requests/sessions.py",
                "content": (
                    "from .adapters import HTTPAdapter\n"
                    "class Session:\n"
                    "    def __init__(self): self.adapter = HTTPAdapter()\n"
                    "    def request(self): return self.send()\n"
                    "    def send(self): return self.get_adapter()\n"
                    "    def get_adapter(self): return self.adapter\n"
                ),
            },
            {
                "path": "src/requests/adapters.py",
                "content": "class HTTPAdapter:\n    def send(self): return None\n",
            },
            {
                "path": "tests/test_help.py",
                "content": "def test_docs(): assert True\n",
            },
        ]
        _ir, _semantic, _graph, unified = _analysis(
            "psf/requests",
            files,
            anchors={
                "src/requests/api.py": {
                    "primary_anchor": True,
                    "anchor_type": "public_library_api",
                    "anchor_symbol": "request",
                    "anchor_evidence": ("verified public export",),
                },
                "src/requests/sessions.py": {
                    "primary_anchor": True,
                    "anchor_type": "public_library_api",
                    "anchor_symbol": "Session",
                    "anchor_evidence": ("verified public client",),
                },
            },
        )
        paths = [item.path for item in unified.important_files]

        self.assertIn("src/requests/api.py", paths)
        self.assertIn("src/requests/sessions.py", paths)
        self.assertNotIn("src/requests/adapters.py", paths)
        self.assertNotIn("tests/test_help.py", paths)
        self.assertTrue(all(item.read_status == "read" for item in unified.important_files))
        projected = project_important_file_details(unified)
        self.assertTrue(all(item["was_read"] for item in projected))

    def test_start_here_uses_flow_order_and_specific_connections(self) -> None:
        files = [
            {
                "path": "src/requests/api.py",
                "content": (
                    "from .sessions import Session\n"
                    "def request():\n"
                    "    session = Session()\n"
                    "    return session.request()\n"
                ),
            },
            {
                "path": "src/requests/sessions.py",
                "content": (
                    "from .adapters import HTTPAdapter\n"
                    "class Session:\n"
                    "    def __init__(self): self.adapter = HTTPAdapter()\n"
                    "    def request(self): return self.send()\n"
                    "    def send(self): return self.get_adapter()\n"
                    "    def get_adapter(self): return self.adapter\n"
                ),
            },
            {
                "path": "src/requests/adapters.py",
                "content": "class HTTPAdapter:\n    def send(self): return None\n",
            },
        ]
        _ir, _semantic, _graph, unified = _analysis("psf/requests", files)
        plan = project_start_here(unified)
        paths = [item["path"] for item in plan]

        self.assertLess(paths.index("src/requests/api.py"), paths.index("src/requests/sessions.py"))
        self.assertTrue(any(item["connects_to"] for item in plan[:-1]))
        self.assertFalse(
            any("Open this file to build context" in item["reason"] for item in plan)
        )

    def test_click_unread_core_is_a_visible_limitation_not_an_important_file(self) -> None:
        files = [
            {
                "path": "src/click/__init__.py",
                "content": "from .core import Command, Context\n",
            },
            {
                "path": "src/click/decorators.py",
                "content": "from .utils import echo\ndef callback(): return echo('ok')\n",
            },
            {
                "path": "src/click/utils.py",
                "content": "def echo(value): return value\n",
            },
        ]
        paths = {item["path"] for item in files} | {"src/click/core.py"}
        _ir, _semantic, _graph, unified = _analysis(
            "pallets/click",
            files,
            known_paths=paths,
            unread={"src/click/core.py"},
        )

        self.assertNotIn(
            "src/click/core.py", {item.path for item in unified.important_files}
        )
        self.assertTrue(
            any(
                item.subject == "Command and context execution"
                for item in unified.limitations
            )
        )
        self.assertTrue(
            any(
                item.basis_type == "evidence_limitation"
                for item in unified.suggested_questions
            )
        )
        self.assertEqual(unified.validation_errors, [])

    def test_public_projections_contain_no_graph_and_no_manifest_only_technology(self) -> None:
        files = [
            {
                "path": "package.json",
                "content": '{"dependencies":{"react":"1","openai":"1"}}',
            },
            {
                "path": "app/page.tsx",
                "content": "import React from 'react'\nexport default function Page(){return <main/>}\n",
            },
        ]
        _ir, _semantic, _graph, unified = _analysis("owner/app", files)
        ai_projection = project_ai_analysis(unified)
        tech_projection = project_tech_stack(unified)

        self.assertNotIn("graph", ai_projection)
        self.assertIn("React", tech_projection["frontend"])
        self.assertNotIn("OpenAI", tech_projection["ai"])
        self.assertEqual(unified.validation_errors, [])

    def test_phase6_public_projection_is_concise_grounded_and_backward_compatible(self) -> None:
        files = [
            {
                "path": "src/requests/api.py",
                "content": (
                    "from .sessions import Session\n"
                    "def request():\n"
                    "    session = Session()\n"
                    "    return session.request()\n"
                ),
            },
            {
                "path": "src/requests/sessions.py",
                "content": (
                    "from .adapters import HTTPAdapter\n"
                    "class Session:\n"
                    "    def __init__(self): self.adapter = HTTPAdapter()\n"
                    "    def request(self): return self.send()\n"
                    "    def send(self): return self.get_adapter()\n"
                    "    def get_adapter(self): return self.adapter\n"
                ),
            },
            {
                "path": "src/requests/adapters.py",
                "content": "class HTTPAdapter:\n    def send(self): return None\n",
            },
        ]
        ir, semantic, graph, unified = _analysis(
            "psf/requests",
            files,
            anchors={
                "src/requests/api.py": {
                    "primary_anchor": True,
                    "anchor_type": "public_library_api",
                    "anchor_symbol": "request",
                    "anchor_evidence": ("verified public export",),
                },
                "src/requests/sessions.py": {
                    "primary_anchor": True,
                    "anchor_type": "public_library_api",
                    "anchor_symbol": "Session",
                    "anchor_evidence": ("verified public client",),
                },
            },
        )
        projection = project_public_professional_analysis(
            unified, ir, semantic, graph
        )
        public = ProfessionalAnalysis(**projection)
        dumped = public.model_dump()

        self.assertTrue(public.important_files)
        self.assertTrue(public.architecture_graph.nodes)
        self.assertTrue(public.architecture_graph.edges)
        self.assertNotIn("evidence_ids", str(dumped))
        self.assertNotIn("evidence_registry", str(dumped))
        self.assertTrue(
            all(edge.evidence for edge in public.architecture_graph.edges)
        )
        self.assertTrue(
            all(reference.path for edge in public.architecture_graph.edges for reference in edge.evidence)
        )

        legacy = AnalyzeResponse(owner="owner", repo="repo")
        self.assertIsNone(legacy.professional_analysis)

    def test_unsupported_deep_languages_emit_explicit_professional_limitations(self) -> None:
        cases = (
            (
                "charmbracelet/gum",
                "main.go",
                "package main\nfunc main() {}\n",
                "Go",
                "go.mod",
                "module github.com/charmbracelet/gum\n",
                "Gum provides ready-to-use utilities for useful shell scripts.",
            ),
            (
                "getsentry/relay",
                "relay/src/main.rs",
                "fn main() {}\n",
                "Rust",
                "Cargo.toml",
                "[workspace]\nmembers = [\"relay\"]\n",
                "Sentry Relay is a service that runs as a proxy process.",
            ),
        )
        for repository, path, content, label, manifest, manifest_content, description in cases:
            with self.subTest(repository=repository):
                ir, _semantic, graph, unified = _analysis(
                    repository,
                    [
                        {"path": "README.md", "content": description + "\n"},
                        {"path": manifest, "content": manifest_content},
                        {"path": path, "content": content},
                    ],
                )
                capability = next(
                    item for item in ir.language_capabilities if item.language == label.lower()
                )
                self.assertFalse(capability.professional_architecture_support)
                self.assertEqual(graph.nodes, [])
                self.assertEqual(graph.edges, [])
                limitation = next(
                    item
                    for item in unified.limitations
                    if item.subject == f"{label} deep architecture analysis"
                )
                self.assertIn("currently supported language analysis", limitation.reason)
                self.assertIn(path, limitation.related_paths)
                self.assertIn(path, {item.path for item in unified.important_files})
                self.assertIn(manifest, {item.path for item in unified.important_files})
                self.assertGreaterEqual(len(unified.start_here), 3)
                self.assertNotEqual(unified.project_brief.confidence, "high")
                self.assertIn(label.lower(), unified.project_brief.execution_model.lower())

if __name__ == "__main__":
    unittest.main()
