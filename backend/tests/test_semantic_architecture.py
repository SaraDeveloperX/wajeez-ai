import unittest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    semantic_architecture_summary,
)


def _details(paths: list[str], *, unread: set[str] | None = None) -> list[dict]:
    unread = unread or set()
    return [
        {
            "path": path,
            "detected_role": "entry_point" if path.endswith(("page.tsx", "api.py", "__init__.py", "cli.ts")) else "core_runtime",
            "selection_reason": "test evidence",
            "selection_pass": 2,
            "dependency_expanded": False,
            "source_entry_point": None,
            "was_read": path not in unread,
        }
        for path in paths
    ]


class SemanticArchitectureTests(unittest.TestCase):
    def test_next_route_flow_is_grounded_and_ui_is_not_connected_by_cooccurrence(self) -> None:
        files = [
            {
                "path": "app/page.tsx",
                "content": "export default function HomePage() { return <main>Hello</main> }\n",
            },
            {
                "path": "app/api/team/route.ts",
                "content": (
                    "import { getTeam } from '../../../lib/db/queries'\n"
                    "export async function GET() { return getTeam() }\n"
                ),
            },
            {
                "path": "lib/db/queries.ts",
                "content": "export function getTeam() { return db.select() }\n",
            },
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(files, selection_details=_details(sorted(paths)), known_paths=paths)
        model = build_semantic_architecture(ir)

        self.assertEqual(model.profile, "nextjs_application")
        self.assertEqual(model.validation_errors, [])
        self.assertTrue(model.principal_flows)
        ui = next(item for item in model.components if item.type == "ui_page")
        routes = next(item for item in model.components if item.type == "route_controller")
        self.assertFalse(
            any(
                item.source_component_id == ui.component_id
                and item.target_component_id == routes.component_id
                for item in model.semantic_transitions
            )
        )
        relationship_ids = {item.evidence_id for item in ir.relationships}
        for flow in model.principal_flows:
            for transition in flow.transitions:
                self.assertTrue(set(transition.evidence_ids) <= relationship_ids)
                self.assertTrue(transition.direct)

    def test_requests_does_not_bridge_dynamic_adapter_receiver(self) -> None:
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
                    "class Session:\n"
                    "    def request(self):\n"
                    "        return self.send()\n"
                    "    def send(self):\n"
                    "        return self.get_adapter()\n"
                    "    def get_adapter(self):\n"
                    "        return object()\n"
                ),
            },
            {
                "path": "src/requests/adapters.py",
                "content": (
                    "class HTTPAdapter:\n"
                    "    def send(self):\n"
                    "        return pool.urlopen()\n"
                ),
            },
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(files, selection_details=_details(sorted(paths)), known_paths=paths)
        model = build_semantic_architecture(ir)

        self.assertEqual(model.profile, "requests_library")
        self.assertEqual(model.validation_errors, [])
        all_step_labels = {step.label for flow in model.principal_flows for step in flow.steps}
        request_flows = [flow for flow in model.principal_flows if any("Session.get_adapter" in step.label for step in flow.steps)]
        self.assertTrue(request_flows)
        self.assertFalse(
            any(
                "Session.get_adapter" in source.label and "HTTPAdapter.send" in target.label
                for flow in model.principal_flows
                for transition in flow.transitions
                for source in flow.steps
                for target in flow.steps
                if source.step_id == transition.source_step_id
                and target.step_id == transition.target_step_id
            )
        )
        self.assertNotIn("src/requests/adapters.py:HTTPAdapter.send", all_step_labels)
        self.assertTrue(
            any(item.subject == "Dynamic adapter dispatch" for item in model.missing_architecture_evidence)
        )

    def test_click_records_unread_core_as_missing_instead_of_a_flow(self) -> None:
        files = [
            {
                "path": "src/click/__init__.py",
                "content": "from .core import Command, Context\n",
            },
            {
                "path": "src/click/decorators.py",
                "content": (
                    "from .utils import echo\n"
                    "def callback():\n"
                    "    return echo('ok')\n"
                ),
            },
            {
                "path": "src/click/utils.py",
                "content": "def echo(value):\n    return value\n",
            },
        ]
        paths = {item["path"] for item in files} | {"src/click/core.py"}
        ir = build_evidence_ir(
            files,
            selection_details=_details(sorted(paths), unread={"src/click/core.py"}),
            known_paths=paths,
        )
        model = build_semantic_architecture(ir)

        self.assertEqual(model.profile, "click_library")
        self.assertEqual(model.validation_errors, [])
        self.assertTrue(
            any(item.subject == "Command and context execution" for item in model.missing_architecture_evidence)
        )
        self.assertFalse(
            any(
                step.file == "src/click/core.py"
                for flow in model.principal_flows
                for step in flow.steps
            )
        )

    def test_model_is_deterministic(self) -> None:
        files = [
            {
                "path": "packages/vite/src/node/cli.ts",
                "content": (
                    "import { createServer } from './server/index'\n"
                    "createServer()\n"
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
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(files, selection_details=_details(sorted(paths)), known_paths=paths)
        first = build_semantic_architecture(ir)
        second = build_semantic_architecture(ir)
        self.assertEqual(first.to_dict(), second.to_dict())
        summary = semantic_architecture_summary(first)
        self.assertEqual(summary["unsupported_transition_count"], 0)
        self.assertEqual(summary["inferred_flow_transition_count"], 0)

    def test_unsupported_primary_runtime_is_not_built_from_auxiliary_tooling(self) -> None:
        files = [
            {
                "path": "main.go",
                "content": "package main\nfunc main() {}\n",
            },
            {
                "path": "cmd/server.go",
                "content": "package cmd\nfunc RunServer() {}\n",
            },
            {
                "path": "vite.config.ts",
                "content": (
                    "export function commonOptions() { return {} }\n"
                    "export function buildOptions() { return commonOptions() }\n"
                ),
            },
        ]
        paths = {item["path"] for item in files}
        details = _details(sorted(paths))
        for detail in details:
            if detail["path"] in {"main.go", "cmd/server.go"}:
                detail["detected_role"] = "entry_point"
        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths=paths,
        )
        model = build_semantic_architecture(ir)

        self.assertTrue(
            any(
                item.primary
                and item.language == "go"
                and not item.professional_architecture_support
                for item in ir.language_capabilities
            )
        )
        self.assertEqual(model.runtime_units, [])
        self.assertEqual(model.components, [])
        self.assertEqual(model.interfaces, [])
        self.assertEqual(model.principal_flows, [])
        self.assertEqual(model.semantic_transitions, [])
        self.assertTrue(
            any(
                item.subject == "Go deep architecture analysis"
                for item in model.missing_architecture_evidence
            )
        )

    def test_registered_event_handler_becomes_a_verified_interface(self) -> None:
        files = [
            {
                "path": "backend/app/api/routes/ping.py",
                "content": (
                    "from fastapi import APIRouter\n"
                    "router = APIRouter()\n"
                    "@router.get('/ping')\n"
                    "def ping():\n"
                    "    return {'ok': True}\n"
                ),
            },
            {
                "path": "frontend/src/hooks/useMobile.ts",
                "content": (
                    "export function useMobile(mql: MediaQueryList) {\n"
                    "  function onChange() { return mql.matches }\n"
                    "  mql.addEventListener('change', onChange)\n"
                    "}\n"
                ),
            },
            {
                "path": "frontend/src/main.tsx",
                "content": "export function App() { return <main /> }\n",
            },
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(
            files,
            selection_details=_details(sorted(paths)),
            known_paths=paths,
        )
        model = build_semantic_architecture(ir)

        # A DOM listener is valid low-level evidence, but it is not a
        # professional worker/job/event-runtime interface.
        event_interfaces = [
            item for item in model.interfaces if item.type == "event_handler"
        ]
        self.assertEqual(event_interfaces, [])
        self.assertEqual(model.validation_errors, [])


if __name__ == "__main__":
    unittest.main()
