import unittest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)


def _details(files: list[dict], *, anchor: str | None = None) -> list[dict]:
    output = []
    for item in files:
        path = item["path"]
        output.append(
            {
                "path": path,
                "detected_role": (
                    "entry_point" if path == anchor else
                    "documentation" if path.lower().startswith("readme") else
                    "manifest" if path.endswith("pyproject.toml") else
                    "core_runtime"
                ),
                "selection_reason": "Generic control-flow fixture.",
                "selection_pass": 2,
                "dependency_expanded": False,
                "source_entry_point": anchor if path != anchor else None,
                "was_read": True,
                "runtime_id": "runtime:primary",
                "runtime_type": "server" if anchor else "library",
                "runtime_priority": "primary" if not path.lower().startswith("readme") else "repository",
                "runtime_score": 900,
                "primary_anchor": path == anchor,
                "anchor_distance": 0 if path == anchor else 1,
                "anchor_source_path": anchor,
            }
        )
    return output


def _ir(files: list[dict], *, anchor: str | None = None):
    paths = {item["path"] for item in files}
    return build_evidence_ir(
        files,
        selection_details=_details(files, anchor=anchor),
        known_paths=paths,
    )


class ControlFlowContextTests(unittest.TestCase):
    def test_python_ast_classifies_normal_error_cleanup_and_optional_regions(self):
        files = [
            {
                "path": "app/main.py",
                "content": (
                    "from .ops import run, recover, close, optional_run\n"
                    "def execute():\n"
                    "    try:\n"
                    "        return run()\n"
                    "    except ValueError:\n"
                    "        recover()\n"
                    "    finally:\n"
                    "        close()\n"
                    "try:\n"
                    "    optional_run()\n"
                    "except ImportError:\n"
                    "    recover()\n"
                ),
            },
            {
                "path": "app/ops.py",
                "content": (
                    "def run(): return True\n"
                    "def recover(): return False\n"
                    "def close(): return None\n"
                    "def optional_run(): return True\n"
                ),
            },
        ]
        ir = _ir(files)
        contexts = {
            (item.target_symbol, item.source_line): item.control_flow_context
            for item in ir.relationships
            if item.relationship_type == "invokes"
        }

        self.assertEqual(contexts[("run", 4)], "normal_execution")
        self.assertEqual(contexts[("recover", 6)], "error_exception")
        self.assertEqual(contexts[("close", 8)], "cleanup")
        self.assertEqual(contexts[("optional_run", 10)], "optional_compatibility")
        self.assertEqual(contexts[("recover", 12)], "optional_compatibility")

    def test_javascript_lexical_regions_classify_branches_without_name_heuristics(self):
        files = [
            {
                "path": "src/main.ts",
                "content": (
                    "import { run, recover, close, compat } from './ops'\n"
                    "export function execute() {\n"
                    "  try {\n"
                    "    run()\n"
                    "  } catch (error) {\n"
                    "    recover()\n"
                    "  } finally {\n"
                    "    close()\n"
                    "  }\n"
                    "  if (typeof window !== 'undefined') {\n"
                    "    compat()\n"
                    "  }\n"
                    "}\n"
                ),
            },
            {
                "path": "src/ops.ts",
                "content": (
                    "export function run() {}\n"
                    "export function recover() {}\n"
                    "export function close() {}\n"
                    "export function compat() {}\n"
                ),
            },
        ]
        ir = _ir(files)
        contexts = {
            item.target_symbol: item.control_flow_context
            for item in ir.relationships
            if item.relationship_type == "invokes"
        }

        self.assertEqual(contexts["run"], "normal_execution")
        self.assertEqual(contexts["recover"], "error_exception")
        self.assertEqual(contexts["close"], "cleanup")
        self.assertEqual(contexts["compat"], "optional_compatibility")

    def test_principal_flow_chooses_normal_route_path_and_rejects_error_branch(self):
        files = [
            {"path": "README.md", "content": "A web API for executing work."},
            {
                "path": "pyproject.toml",
                "content": "[project]\nname='work-api'\ndependencies=['fastapi']\n",
            },
            {
                "path": "app/api.py",
                "content": (
                    "from fastapi import FastAPI\n"
                    "from .service import execute_work, recover_work\n"
                    "app = FastAPI()\n"
                    "@app.get('/work')\n"
                    "def get_work():\n"
                    "    try:\n"
                    "        return execute_work()\n"
                    "    except RuntimeError:\n"
                    "        return recover_work()\n"
                ),
            },
            {
                "path": "app/service.py",
                "content": (
                    "def execute_work(): return {'ok': True}\n"
                    "def recover_work(): return {'ok': False}\n"
                ),
            },
        ]
        details = _details(files, anchor="app/api.py")
        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths={item["path"] for item in files},
        )
        context = build_flow_ranking_context(files, details, repository="example/work-api")
        architecture = build_semantic_architecture(ir, flow_ranking_context=context)
        diagnostics = principal_flow_ranking_diagnostics(ir, architecture, context)

        self.assertTrue(architecture.principal_flows)
        self.assertTrue(
            any(step.symbol == "execute_work" for step in architecture.principal_flows[0].steps)
        )
        self.assertFalse(
            any(
                step.symbol == "recover_work"
                for flow in architecture.principal_flows
                for step in flow.steps
            )
        )
        self.assertTrue(
            all(flow.execution_context == "normal_execution" for flow in architecture.principal_flows)
        )
        error_candidates = [
            item
            for item in diagnostics["rejected_high_scoring_alternatives"]
            if item["execution_context"] == "error_exception"
        ]
        self.assertTrue(error_candidates)
        self.assertTrue(all(item["rejection_reason"] for item in error_candidates))

    def test_setup_only_runtime_does_not_become_principal_execution(self):
        files = [
            {"path": "README.md", "content": "A server application."},
            {
                "path": "pyproject.toml",
                "content": "[project]\nname='server'\ndependencies=['fastapi']\n",
            },
            {
                "path": "app/main.py",
                "content": (
                    "from fastapi import FastAPI\n"
                    "from .service import warm_cache\n"
                    "app = FastAPI()\n"
                    "@app.on_event('startup')\n"
                    "def startup():\n"
                    "    warm_cache()\n"
                ),
            },
            {"path": "app/service.py", "content": "def warm_cache(): return None\n"},
        ]
        details = _details(files, anchor="app/main.py")
        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths={item["path"] for item in files},
        )
        context = build_flow_ranking_context(files, details, repository="example/server")
        architecture = build_semantic_architecture(ir, flow_ranking_context=context)

        startup_call = next(
            item
            for item in ir.relationships
            if item.target_symbol == "warm_cache"
            and item.relationship_type == "invokes"
        )
        self.assertEqual(startup_call.control_flow_context, "setup_bootstrap")
        self.assertEqual(architecture.principal_flows, [])

    def test_structural_exception_owner_and_branch_only_helper_propagate_error_context(self):
        files = [
            {
                "path": "lib/errors.py",
                "content": (
                    "from .output import show_message, normalize\n"
                    "class UsageFailure(Exception):\n"
                    "    def show(self):\n"
                    "        return show_message()\n"
                    "def recover():\n"
                    "    return normalize()\n"
                    "def run():\n"
                    "    try:\n"
                    "        return True\n"
                    "    except RuntimeError:\n"
                    "        return recover()\n"
                ),
            },
            {
                "path": "lib/output.py",
                "content": "def show_message(): return None\ndef normalize(): return None\n",
            },
        ]
        ir = _ir(files)
        relationships = {
            (item.source_symbol, item.target_symbol): item.control_flow_context
            for item in ir.relationships
            if item.relationship_type == "invokes"
        }

        self.assertEqual(
            relationships[("UsageFailure.show", "show_message")],
            "error_exception",
        )
        self.assertEqual(relationships[("run", "recover")], "error_exception")
        self.assertEqual(relationships[("recover", "normalize")], "error_exception")

    def test_module_bootstrap_propagates_but_main_guard_remains_normal(self):
        files = [
            {
                "path": "lib/version.py",
                "content": (
                    "def check(): return True\n"
                    "def ensure(): return check()\n"
                    "ensure()\n"
                    "def main(): return check()\n"
                    "if __name__ == '__main__':\n"
                    "    main()\n"
                ),
            }
        ]
        ir = _ir(files)
        relationships = [
            item for item in ir.relationships if item.relationship_type == "invokes"
        ]
        by_endpoint = {
            (item.source_symbol, item.target_symbol, item.source_line): item.control_flow_context
            for item in relationships
        }

        self.assertEqual(by_endpoint[(None, "ensure", 3)], "setup_bootstrap")
        self.assertEqual(by_endpoint[("ensure", "check", 2)], "setup_bootstrap")
        self.assertEqual(by_endpoint[(None, "main", 6)], "normal_execution")
        self.assertEqual(by_endpoint[("main", "check", 4)], "normal_execution")

    def test_import_record_does_not_cancel_cross_file_bootstrap_propagation(self):
        files = [
            {
                "path": "pkg/__init__.py",
                "content": "from .version import ensure\nensure()\n",
            },
            {
                "path": "pkg/version.py",
                "content": "def check(): return True\ndef ensure(): return check()\n",
            },
        ]
        ir = _ir(files)
        relationships = [
            item for item in ir.relationships if item.relationship_type == "invokes"
        ]

        self.assertEqual(
            next(item for item in relationships if item.source_symbol is None).control_flow_context,
            "setup_bootstrap",
        )
        self.assertEqual(
            next(item for item in relationships if item.source_symbol == "ensure").control_flow_context,
            "setup_bootstrap",
        )


if __name__ == "__main__":
    unittest.main()
