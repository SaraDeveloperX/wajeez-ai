import unittest

from app.analyzers.architecture_coverage import build_repository_architecture_coverage
from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.file_reader import RuntimeCandidate
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.repository_anchors import (
    build_repository_anchor_model,
    build_repository_identity,
)
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.unified_analysis import build_unified_professional_analysis


def _runtime(*, runtime_type: str = "cli") -> RuntimeCandidate:
    return RuntimeCandidate(
        runtime_id="runtime:.",
        root=".",
        runtime_type=runtime_type,
        score=120,
        reasons=("test primary runtime",),
        auxiliary=False,
        primary=True,
        connected=False,
        entry_points=("src/acme/cli.py",),
        manifests=("pyproject.toml",),
        source_files=2,
    )


def _supported_fixture():
    files = [
        {
            "path": "README.md",
            "content": "Acme is a command-line workflow tool for running project jobs.\n",
        },
        {
            "path": "pyproject.toml",
            "content": (
                '[project]\nname="acme"\ndescription="Workflow command-line tool"\n'
                '[project.scripts]\nacme="acme.cli:main"\n'
            ),
        },
        {
            "path": "src/acme/cli.py",
            "content": "from .service import run\ndef main():\n    return run()\n",
        },
        {
            "path": "src/acme/service.py",
            "content": "def run():\n    return 'ok'\n",
        },
        {
            "path": "src/acme/utils.py",
            "content": "def format_name(value):\n    return value.strip()\n",
        },
    ]
    known = {item["path"] for item in files}
    runtime = _runtime()
    identity = build_repository_identity("owner/acme", files, known, [runtime])
    anchor_model = build_repository_anchor_model(
        identity,
        files,
        known,
        [runtime],
        [{"source": "src/acme/cli.py", "target": "src/acme/service.py", "type": "internal_import"}],
    )
    anchor = anchor_model.anchor_for_path("src/acme/cli.py")
    details = []
    for item in files:
        path = item["path"]
        details.append(
            {
                "path": path,
                "detected_role": (
                    "manifest" if path == "pyproject.toml"
                    else "documentation" if path == "README.md"
                    else "entry_point" if path.endswith("cli.py")
                    else "services_business_logic" if path.endswith("service.py")
                    else "core_runtime_package_internals"
                ),
                "selection_reason": "generic coverage fixture",
                "selection_pass": 1 if path in {"README.md", "pyproject.toml", "src/acme/cli.py"} else 2,
                "dependency_expanded": path.endswith("service.py"),
                "source_entry_point": "src/acme/cli.py" if path.endswith("service.py") else None,
                "was_read": True,
                "anchor_id": anchor.anchor_id if path in {"src/acme/cli.py", "src/acme/service.py"} else None,
                "anchor_type": anchor.anchor_type if path in {"src/acme/cli.py", "src/acme/service.py"} else None,
                "primary_anchor": path == "src/acme/cli.py",
                "anchor_score": anchor.score if path in {"src/acme/cli.py", "src/acme/service.py"} else 0,
                "anchor_distance": 0 if path == "src/acme/cli.py" else 1 if path == "src/acme/service.py" else None,
                "anchor_source_path": "src/acme/cli.py" if path == "src/acme/service.py" else None,
                "runtime_id": "runtime:.",
                "runtime_type": "cli",
                "runtime_priority": "primary",
                "runtime_score": 120,
            }
        )
    ir = build_evidence_ir(files, selection_details=details, known_paths=known)
    context = build_flow_ranking_context(
        files, details, repository="owner/acme", anchor_model=anchor_model
    )
    architecture = build_semantic_architecture(ir, flow_ranking_context=context)
    graph = build_evidence_architecture_graph(architecture, ir)
    return files, ir, architecture, graph, anchor_model, runtime


class ArchitectureCoverageTests(unittest.TestCase):
    def test_verified_shallow_path_does_not_become_high_repository_confidence(self):
        files, ir, architecture, graph, anchor_model, runtime = _supported_fixture()
        coverage = build_repository_architecture_coverage(
            ir=ir,
            architecture=architecture,
            graph=graph,
            anchor_model=anchor_model,
            runtime_candidates=[runtime],
        )

        self.assertEqual(coverage.evidence_confidence, "high")
        self.assertNotEqual(coverage.architecture_confidence, "high")
        self.assertIn("configuration", coverage.missing_surfaces)
        for flow in coverage.flow_coverage:
            self.assertEqual(flow.transition_correctness, 1.0)
            self.assertLess(flow.repository_coverage, 1.0)

        unified = build_unified_professional_analysis(
            repository="owner/acme",
            ir=ir,
            architecture=architecture,
            graph=graph,
            read_files_content=files,
            anchor_model=anchor_model,
            runtime_candidates=[runtime],
        )
        self.assertEqual(
            unified.architecture_summary.confidence,
            coverage.architecture_confidence,
        )
        self.assertIn("partial architecture coverage", unified.architecture_summary.summary.lower())
        self.assertTrue(
            any("configuration" in item.reason.lower() for item in unified.limitations)
        )
        self.assertNotIn("src/acme/utils.py", {item.path for item in unified.important_files})
        self.assertEqual(unified.validation_errors, [])

    def test_unsupported_primary_language_stays_low_with_auxiliary_typescript(self):
        files = [
            {"path": "README.md", "content": "Forge is a Go server application.\n"},
            {"path": "go.mod", "content": "module example.com/forge\n"},
            {"path": "main.go", "content": "package main\nfunc main() {}\n"},
            {"path": "web/vite.config.ts", "content": "export default {}\n"},
        ]
        details = [
            {
                "path": item["path"],
                "detected_role": "entry_point" if item["path"] == "main.go" else "manifest" if item["path"] == "go.mod" else "documentation",
                "selection_reason": "orientation fixture",
                "selection_pass": 1,
                "dependency_expanded": False,
                "source_entry_point": None,
                "was_read": True,
                "primary_anchor": item["path"] == "main.go",
                "anchor_type": "server_startup" if item["path"] == "main.go" else None,
                "anchor_distance": 0 if item["path"] == "main.go" else None,
                "runtime_id": "runtime:.",
                "runtime_type": "server",
                "runtime_priority": "primary" if not item["path"].startswith("web/") else "auxiliary",
            }
            for item in files
        ]
        ir = build_evidence_ir(
            files, selection_details=details, known_paths={item["path"] for item in files}
        )
        architecture = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(architecture, ir)
        coverage = build_repository_architecture_coverage(
            ir=ir,
            architecture=architecture,
            graph=graph,
            runtime_candidates=[
                {"runtime_id": "runtime:.", "root": ".", "type": "server", "primary": True}
            ],
        )

        self.assertEqual(coverage.architecture_confidence, "low")
        self.assertFalse(coverage.runtime_tracks[0].supported_deep_analysis)
        self.assertEqual(graph.nodes, [])
        self.assertEqual(graph.edges, [])
        self.assertEqual(coverage.flow_coverage, ())


if __name__ == "__main__":
    unittest.main()
