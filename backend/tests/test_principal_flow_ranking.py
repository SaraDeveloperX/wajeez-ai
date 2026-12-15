import unittest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)


def _details(files: list[dict], overrides: dict[str, dict] | None = None) -> list[dict]:
    overrides = overrides or {}
    output = []
    for item in files:
        path = item["path"]
        value = {
            "path": path,
            "detected_role": "core_runtime",
            "selection_reason": "Pinned Phase 7C regression evidence.",
            "selection_pass": 2,
            "dependency_expanded": False,
            "source_entry_point": None,
            "was_read": True,
            "runtime_id": "runtime:primary",
            "runtime_type": "library",
            "runtime_priority": "primary",
            "runtime_score": 900,
        }
        value.update(overrides.get(path, {}))
        output.append(value)
    return output


def _build(files: list[dict], details: list[dict], repository: str = "owner/repo"):
    paths = {item["path"] for item in files}
    ir = build_evidence_ir(files, selection_details=details, known_paths=paths)
    context = build_flow_ranking_context(files, details, repository=repository)
    architecture = build_semantic_architecture(
        ir, flow_ranking_context=context
    )
    return ir, architecture, context


class PrincipalFlowRankingTests(unittest.TestCase):
    def test_framework_profile_does_not_label_unrelated_cli_chain(self):
        files = [
            {
                "path": "README.md",
                "content": "A workflow tool with an HTTP API and a command-line runtime.",
            },
            {
                "path": "backend/app/api/routes/placeholder.py",
                "content": "PLACEHOLDER = True\n",
            },
            {
                "path": "src/__main__.py",
                "content": "from .cli import run\nrun()\n",
            },
            {
                "path": "src/cli.py",
                "content": "from .runtime import start\ndef run():\n    return start()\n",
            },
            {
                "path": "src/runtime.py",
                "content": "def start():\n    return True\n",
            },
        ]
        details = _details(
            files,
            {
                "README.md": {
                    "detected_role": "documentation",
                    "runtime_priority": "repository",
                },
                "src/__main__.py": {"detected_role": "entry_point"},
            },
        )
        _, architecture, _ = _build(files, details)

        self.assertEqual(architecture.profile, "fastapi_application")
        cli_flow = next(
            flow
            for flow in architecture.principal_flows
            if flow.steps and flow.steps[0].file == "src/__main__.py"
        )
        self.assertNotIn("fastapi", cli_flow.name.lower())

    def test_public_http_client_api_outranks_optional_asgi_helper(self):
        files = [
            {
                "path": "README.md",
                "content": "HTTPX is an HTTP client with a public request API and transport boundary.",
            },
            {
                "path": "httpx/__init__.py",
                "content": "from ._client import Client\nfrom ._api import request\n",
            },
            {
                "path": "httpx/_api.py",
                "content": (
                    "from ._client import Client\n"
                    "def request():\n"
                    "    return Client.request()\n"
                ),
            },
            {
                "path": "httpx/_client.py",
                "content": (
                    "class Client:\n"
                    "    def request(self):\n"
                    "        return self.send()\n"
                    "    def send(self):\n"
                    "        return self._transport_for_url()\n"
                    "    def _transport_for_url(self):\n"
                    "        return None\n"
                ),
            },
            {
                "path": "httpx/_transports/asgi.py",
                "content": (
                    "def helper():\n    return ready()\n"
                    "def ready():\n    return True\n"
                    "class ASGITransport:\n"
                    "    def handle_async_request(self):\n"
                    "        return helper()\n"
                ),
            },
        ]
        details = _details(
            files,
            {
                "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                "httpx/_transports/asgi.py": {"detected_role": "entry_point"},
            },
        )
        _, architecture, _ = _build(files, details, "encode/httpx")

        self.assertEqual(len(architecture.principal_flows), 1)
        flow = architecture.principal_flows[0]
        self.assertEqual(flow.steps[0].file, "httpx/_api.py")
        self.assertIn("public API", flow.name)
        self.assertFalse(
            any(step.file == "httpx/_transports/asgi.py" for step in flow.steps)
        )

    def test_celery_task_flows_are_primary_and_deduplicated_by_subsystem(self):
        files = [
            {"path": "README.rst", "content": "Pretix ticketing, carts, and event operations."},
            {
                "path": "src/pretix/services/tickets.py",
                "content": (
                    "from celery import Celery\napp = Celery()\n"
                    "@app.task()\n"
                    "def generate():\n    return generate_order()\n"
                    "def generate_order():\n    return Ticket.objects.filter()\n"
                ),
            },
            {
                "path": "src/pretix/services/cart.py",
                "content": (
                    "from celery import Celery\napp = Celery()\n"
                    "@app.task()\n"
                    "def add_items():\n    return persist_cart()\n"
                    "@app.task()\n"
                    "def clear_cart():\n    return persist_cart()\n"
                    "def persist_cart():\n    return Cart.objects.get()\n"
                ),
            },
        ]
        details = _details(
            files,
            {"README.rst": {"detected_role": "documentation", "runtime_priority": "repository"}},
        )
        ir, architecture, context = _build(files, details, "pretix/pretix")
        diagnostics = principal_flow_ranking_diagnostics(ir, architecture, context)

        self.assertEqual(len(architecture.principal_flows), 2)
        self.assertTrue(all(flow.type == "event_or_job_execution" for flow in architecture.principal_flows))
        self.assertTrue(
            all(item["runtime_priority"] == "primary" for item in diagnostics["selected"])
        )
        self.assertTrue(
            any(
                item["rejection_reason"] == "duplicates a higher-ranked flow in the same subsystem"
                for item in diagnostics["rejected_high_scoring_alternatives"]
            )
        )

    def test_primary_server_loader_prefers_api_and_rejects_admin_and_db_cli(self):
        files = [
            {"path": "README.md", "content": "Medusa is a commerce backend with an API runtime."},
            {
                "path": "packages/medusa/src/loaders/index.ts",
                "content": (
                    "import api from './api'\nimport admin from './admin'\n"
                    "export function loadEntrypoints() { api(); admin() }\n"
                    "export default async () => loadEntrypoints()\n"
                ),
            },
            {"path": "packages/medusa/src/loaders/api.ts", "content": "export default function api() {}\n"},
            {"path": "packages/medusa/src/loaders/admin.ts", "content": "export default function admin() {}\n"},
            {
                "path": "packages/medusa/src/commands/db/create.ts",
                "content": "export default async () => initializeContainer()\nfunction initializeContainer() {}\n",
            },
        ]
        details = _details(
            files,
            {
                "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                "packages/medusa/src/loaders/index.ts": {"detected_role": "core_runtime"},
                "packages/medusa/src/commands/db/create.ts": {"detected_role": "data"},
            },
        )
        _, architecture, _ = _build(files, details, "medusajs/medusa")

        self.assertEqual(len(architecture.principal_flows), 1)
        flow = architecture.principal_flows[0]
        self.assertEqual(flow.type, "runtime_startup")
        self.assertEqual(flow.steps[-1].file, "packages/medusa/src/loaders/api.ts")
        self.assertFalse(any("commands/db" in (step.file or "") for step in flow.steps))

    def test_internal_helper_chain_is_not_a_principal_flow(self):
        files = [
            {"path": "README.md", "content": "A survey application with authentication."},
            {
                "path": "app/auth/helpers.py",
                "content": "def validate():\n    return normalize()\ndef normalize():\n    return True\n",
            },
        ]
        details = _details(
            files,
            {"README.md": {"detected_role": "documentation", "runtime_priority": "repository"}},
        )
        _, architecture, _ = _build(files, details, "formbricks/formbricks")

        self.assertEqual(architecture.principal_flows, [])

    def test_next_route_reexport_is_an_eligible_verified_partial_flow(self):
        files = [
            {"path": "README.md", "content": "A survey application API."},
            {
                "path": "apps/web/app/api/surveys/route.ts",
                "content": (
                    "import { GET } from '@/modules/api/surveys/route'\n"
                    "export { GET }\n"
                ),
            },
        ]
        details = _details(
            files,
            {
                "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                "apps/web/app/api/surveys/route.ts": {
                    "detected_role": "route_handler",
                    "runtime_type": "server",
                },
            },
        )
        known = {
            *(item["path"] for item in files),
            "apps/web/modules/api/surveys/route.ts",
        }
        ir = build_evidence_ir(files, selection_details=details, known_paths=known)
        context = build_flow_ranking_context(
            files, details, repository="formbricks/formbricks"
        )
        architecture = build_semantic_architecture(ir, flow_ranking_context=context)

        flow = architecture.principal_flows[0]
        self.assertEqual(flow.type, "http_request")
        self.assertEqual(flow.steps[0].symbol, "export GET")
        self.assertEqual(
            flow.steps[-1].file,
            "apps/web/modules/api/surveys/route.ts",
        )
        self.assertEqual(flow.transitions[0].relationship_type, "route_registration")
        self.assertLess(flow.completeness, 1.0)
        self.assertTrue(flow.missing_evidence)

    def test_cli_native_boundary_is_selected_without_inventing_native_internals(self):
        files = [
            {"path": "README.md", "content": "dbt command-line data transformation runtime."},
            {
                "path": "crates/dbt-python/Cargo.toml",
                "content": (
                    "[package]\nname = 'dbt-python'\nversion = '1.0.0'\n"
                    "[lib]\nname = 'dbt_core_pyo3'\ncrate-type = ['cdylib']\n"
                    "[dependencies]\npyo3 = '0.29'\n"
                ),
            },
            {
                "path": "crates/dbt-python/python/dbt/cli/main.py",
                "content": (
                    "from dbt._core import run_cli as _run_cli\n"
                    "def cli():\n    _run_cli([])\n"
                ),
            },
        ]
        details = _details(
            files,
            {
                "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                "crates/dbt-python/Cargo.toml": {"detected_role": "manifest"},
                "crates/dbt-python/python/dbt/cli/main.py": {
                    "detected_role": "entry_point",
                    "runtime_type": "cli",
                },
            },
        )
        ir, architecture, _ = _build(files, details, "dbt-labs/dbt-core")

        flow = architecture.principal_flows[0]
        self.assertEqual(flow.type, "cli_execution")
        self.assertEqual(flow.steps[-1].label, "native:dbt._core")
        self.assertEqual(
            flow.transitions[0].relationship_type,
            "delegates_to_native_runtime",
        )
        self.assertTrue(flow.missing_evidence)
        limitation = next(
            item
            for item in architecture.missing_architecture_evidence
            if item.subject == "Native runtime internals"
        )
        self.assertIn("not analyzed", limitation.reason)

    def test_runtime_loader_flow_extends_to_verified_framework_boundary(self):
        files = [
            {"path": "README.md", "content": "Medusa is a commerce backend API runtime."},
            {
                "path": "package.json",
                "content": '{"dependencies":{"@medusajs/framework":"1.0.0"}}',
            },
            {
                "path": "packages/medusa/src/loaders/index.ts",
                "content": (
                    "import apiLoader from './api'\n"
                    "async function loadEntrypoints() { await apiLoader() }\n"
                    "export default async () => { await loadEntrypoints() }\n"
                ),
            },
            {
                "path": "packages/medusa/src/loaders/api.ts",
                "content": (
                    "import { ApiLoader } from '@medusajs/framework/http'\n"
                    "export default async () => { await new ApiLoader({}).load() }\n"
                ),
            },
        ]
        details = _details(
            files,
            {
                "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                "package.json": {"detected_role": "manifest", "runtime_priority": "repository"},
                "packages/medusa/src/loaders/index.ts": {
                    "detected_role": "entry_point",
                    "runtime_type": "server",
                },
            },
        )
        _, architecture, _ = _build(files, details, "medusajs/medusa")

        flow = architecture.principal_flows[0]
        self.assertEqual(
            [item.relationship_type for item in flow.transitions],
            ["invokes", "invokes", "loader_composition"],
        )
        self.assertEqual(
            flow.steps[-1].label,
            "@medusajs/framework/http.ApiLoader.load",
        )

    def test_unsupported_go_and_rust_remain_fail_closed(self):
        for repository, path, content in (
            ("charmbracelet/gum", "main.go", "package main\nfunc main() {}\n"),
            ("getsentry/relay", "relay/src/main.rs", "fn main() {}\n"),
        ):
            with self.subTest(repository=repository):
                files = [{"path": "README.md", "content": repository}, {"path": path, "content": content}]
                details = _details(
                    files,
                    {
                        "README.md": {"detected_role": "documentation", "runtime_priority": "repository"},
                        path: {"detected_role": "entry_point"},
                    },
                )
                _, architecture, _ = _build(files, details, repository)
                self.assertEqual(architecture.principal_flows, [])


if __name__ == "__main__":
    unittest.main()
