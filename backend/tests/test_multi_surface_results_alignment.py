import unittest

from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.repository_anchors import (
    RepositoryAnchor,
    RepositoryAnchorModel,
    RepositoryIdentity,
)
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.unified_analysis import build_unified_professional_analysis


class MultiSurfaceResultsAlignmentTests(unittest.TestCase):
    def _build(self):
        files = [
            {
                "path": "README.md",
                "content": "# Aurora\n\nAurora is a product with an API server and a command-line client.\n",
            },
            {
                "path": "apps/api/main.py",
                "content": "from .service import serve\ndef main():\n    return serve()\n",
            },
            {
                "path": "apps/api/service.py",
                "content": "def serve():\n    return {'status': 'ok'}\n",
            },
            {
                "path": "packages/cli/cli.py",
                "content": "from .commands import run\ndef main():\n    return run()\n",
            },
            {
                "path": "packages/cli/commands.py",
                "content": "def run():\n    return 'done'\n",
            },
            {
                "path": "apps/worker/main.py",
                "content": "def helper():\n    return normalize()\ndef normalize():\n    return True\n",
            },
        ]
        anchors = (
            RepositoryAnchor(
                anchor_id="A-api",
                path="apps/api/main.py",
                anchor_type="server_startup",
                runtime_id="runtime:apps/api",
                symbol="main",
                score=900,
                primary=True,
                public=True,
                evidence=("verified server entry",),
                implementation_targets=("apps/api/service.py",),
                confidence="high",
            ),
            RepositoryAnchor(
                anchor_id="A-cli",
                path="packages/cli/cli.py",
                anchor_type="cli_dispatcher",
                runtime_id="runtime:packages/cli",
                symbol="main",
                score=850,
                primary=True,
                public=True,
                evidence=("verified console entry",),
                implementation_targets=("packages/cli/commands.py",),
                confidence="high",
            ),
        )
        model = RepositoryAnchorModel(
            identity=RepositoryIdentity(
                project_name="Aurora",
                purpose="Aurora provides an API server and command-line client.",
                project_kind="monorepo/product",
                runtime_surfaces=("backend/API", "CLI"),
                canonical_document_path="README.md",
                source_paths=("README.md",),
                source_hierarchy=("canonical root project documentation",),
                confidence="high",
            ),
            anchors=anchors,
            primary_anchor_ids=("A-api", "A-cli"),
            primary_anchor_paths=("apps/api/main.py", "packages/cli/cli.py"),
            anchor_reachable_paths=("apps/api/service.py", "packages/cli/commands.py"),
        )
        runtime_candidates = [
            {
                "runtime_id": "runtime:apps/api",
                "root": "apps/api",
                "runtime_type": "backend_api",
                "score": 900,
                "primary": True,
            },
            {
                "runtime_id": "runtime:packages/cli",
                "root": "packages/cli",
                "runtime_type": "cli",
                "score": 850,
                "primary": True,
            },
            {
                "runtime_id": "runtime:apps/worker",
                "root": "apps/worker",
                "runtime_type": "worker",
                "score": 700,
                "primary": True,
            },
        ]
        runtime_by_path = {
            "apps/api/main.py": "runtime:apps/api",
            "apps/api/service.py": "runtime:apps/api",
            "packages/cli/cli.py": "runtime:packages/cli",
            "packages/cli/commands.py": "runtime:packages/cli",
            "apps/worker/main.py": "runtime:apps/worker",
        }
        detail_by_anchor = {item.path: item for item in anchors}
        details = []
        for item in files:
            path = item["path"]
            anchor = detail_by_anchor.get(path)
            details.append(
                {
                    "path": path,
                    "detected_role": "documentation" if path == "README.md" else "entry_point" if anchor or path.endswith("/main.py") else "core_runtime",
                    "selection_reason": "generic multi-surface fixture",
                    "selection_pass": 1 if path == "README.md" else 2,
                    "dependency_expanded": not bool(anchor) and path != "README.md",
                    "source_entry_point": None,
                    "was_read": True,
                    "runtime_id": runtime_by_path.get(path),
                    "runtime_type": next((item["runtime_type"] for item in runtime_candidates if item["runtime_id"] == runtime_by_path.get(path)), None),
                    "runtime_priority": "repository" if path == "README.md" else "primary",
                    "runtime_score": next((item["score"] for item in runtime_candidates if item["runtime_id"] == runtime_by_path.get(path)), 0),
                    "anchor_id": anchor.anchor_id if anchor else None,
                    "anchor_type": anchor.anchor_type if anchor else None,
                    "primary_anchor": bool(anchor),
                    "anchor_score": anchor.score if anchor else 0,
                    "anchor_distance": 0 if anchor else 1 if path != "README.md" else None,
                    "anchor_source_path": anchor.path if anchor else (
                        "apps/api/main.py" if path == "apps/api/service.py" else
                        "packages/cli/cli.py" if path == "packages/cli/commands.py" else None
                    ),
                }
            )
        ir = build_evidence_ir(files, selection_details=details, known_paths={item["path"] for item in files})
        context = build_flow_ranking_context(files, details, repository="owner/aurora", anchor_model=model)
        architecture = build_semantic_architecture(ir, flow_ranking_context=context)
        graph = build_evidence_architecture_graph(architecture, ir)
        unified = build_unified_professional_analysis(
            repository="owner/aurora",
            ir=ir,
            architecture=architecture,
            graph=graph,
            read_files_content=files,
            anchor_model=model,
            runtime_candidates=runtime_candidates,
        )
        return ir, architecture, graph, unified

    def test_flows_originate_at_distinct_primary_surface_anchors(self):
        _ir, architecture, _graph, _unified = self._build()
        starts = {flow.steps[0].file for flow in architecture.principal_flows}
        self.assertEqual(starts, {"apps/api/main.py", "packages/cli/cli.py"})
        self.assertTrue(
            all(flow.steps[0].file in starts for flow in architecture.principal_flows)
        )

    def test_important_files_and_reading_plan_represent_each_anchored_surface(self):
        _ir, _architecture, _graph, unified = self._build()
        important = {item.path for item in unified.important_files}
        reading = [item.path for item in unified.start_here]
        for path in ("apps/api/main.py", "packages/cli/cli.py"):
            self.assertIn(path, important)
            self.assertIn(path, reading)
        self.assertNotIn("apps/worker/main.py", important)
        self.assertNotIn("apps/worker/main.py", reading)
        self.assertLess(reading.index("README.md"), reading.index("apps/api/main.py"))
        self.assertLess(reading.index("README.md"), reading.index("packages/cli/cli.py"))
        self.assertTrue(
            any("runtime:apps/worker" in item.subject for item in unified.limitations)
        )
        self.assertEqual(unified.validation_errors, [])


if __name__ == "__main__":
    unittest.main()
