from dataclasses import asdict
import unittest

from app.analyzers.evidence_architecture_graph import (
    build_evidence_architecture_graph,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.evidence_ir_models import make_relationship
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_component_contracts import (
    COMPONENT_ROLE_CONTRACTS,
    endpoint_key,
    validate_component_contracts,
)


def _details(
    paths: list[str],
    *,
    roles: dict[str, str] | None = None,
    anchors: dict[str, dict] | None = None,
) -> list[dict]:
    roles = roles or {}
    anchors = anchors or {}
    return [
        {
            "path": path,
            "detected_role": roles.get(path, "core_runtime"),
            "selection_reason": "component contract fixture",
            "selection_pass": 2,
            "dependency_expanded": False,
            "source_entry_point": None,
            "was_read": True,
            **anchors.get(path, {}),
        }
        for path in paths
    ]


def _register_relationship(ir, relationship) -> None:
    ir.relationships.append(relationship)
    ir.evidence_registry[relationship.evidence_id] = {
        "record_type": "relationship",
        **asdict(relationship),
    }


class SemanticComponentContractTests(unittest.TestCase):
    def test_positive_contracts_cover_every_professional_component_role(self) -> None:
        required = {
            "runtime",
            "route_api",
            "service_domain",
            "authentication",
            "data_persistence",
            "configuration",
            "external_integration",
            "worker_event",
            "cli",
            "library_framework_surface",
        }
        self.assertTrue(required <= set(COMPONENT_ROLE_CONTRACTS))
        for role in required:
            contract = COMPONENT_ROLE_CONTRACTS[role]
            self.assertTrue(contract.required_structural_evidence)
            self.assertTrue(contract.ownership_rule)
            self.assertTrue(contract.disqualifying_conditions)

    def test_mixed_file_is_split_by_exact_symbol_ownership(self) -> None:
        path = "app/api/users/route.ts"
        files = [
            {
                "path": path,
                "content": (
                    "export async function GET() { return queryUsers() }\n"
                    "export async function queryUsers() { return [] }\n"
                    "export function formatValue() { return 'users' }\n"
                ),
            }
        ]
        ir = build_evidence_ir(
            files,
            selection_details=_details([path], roles={path: "routes"}),
            known_paths={path},
        )
        database = make_relationship(
            source_file=path,
            source_symbol="queryUsers",
            source_line=2,
            external_target="sqlmodel.Session.exec",
            target_symbol="Session.exec",
            relationship_type="database_read",
            evidence_type="database_method_call",
            extraction_method="phase8b_fixture",
            evidence_text="session.exec(select(User))",
            semantic_state="semantically_verified",
            semantic_contract="database_read",
            semantic_reason="Resolved ORM session read.",
            receiver_identity="sqlmodel.Session",
            receiver_kind="instance",
            target_kind="method",
        )
        _register_relationship(ir, database)

        architecture = build_semantic_architecture(ir)
        route = next(
            item for item in architecture.components if item.type == "route_controller"
        )
        data = next(
            item for item in architecture.components if item.type == "data_access"
        )

        self.assertEqual(route.files, (path,))
        self.assertEqual(data.files, (path,))
        self.assertIn(endpoint_key(path, "GET"), route.owned_endpoints)
        self.assertNotIn(endpoint_key(path, "queryUsers"), route.owned_endpoints)
        self.assertIn(endpoint_key(path, "queryUsers"), data.owned_endpoints)
        self.assertFalse(
            any("formatValue" in endpoint for item in architecture.components for endpoint in item.owned_endpoints)
        )
        self.assertEqual(
            validate_component_contracts(
                architecture.components,
                ir,
                repository_profile=architecture.profile,
            ),
            [],
        )

        graph = build_evidence_architecture_graph(architecture, ir)
        nodes = {item.node_id: item for item in graph.nodes}
        self.assertTrue(
            any(
                nodes[edge.source_node_id].type in {"route_controller", "route_handler"}
                and nodes[edge.target_node_id].type == "data_access"
                for edge in graph.edges
            )
        )
        self.assertEqual(graph.validation_errors, [])

    def test_role_shaped_path_without_positive_evidence_stays_unresolved(self) -> None:
        path = "src/services/auth_database_config.py"
        ir = build_evidence_ir(
            [{"path": path, "content": "def helper(value):\n    return value\n"}],
            selection_details=_details([path], roles={path: "authentication"}),
            known_paths={path},
        )
        architecture = build_semantic_architecture(ir)
        self.assertEqual(architecture.components, [])
        self.assertEqual(architecture.semantic_transitions, [])

    def test_import_from_public_module_does_not_make_internal_helper_public(self) -> None:
        api = "src/requests/api.py"
        helper = "src/requests/helpers.py"
        ir = build_evidence_ir(
            [
                {
                    "path": api,
                    "content": (
                        "from .helpers import internal_helper\n"
                        "def request():\n    return internal_helper()\n"
                    ),
                },
                {
                    "path": helper,
                    "content": "def internal_helper():\n    return 'ok'\n",
                },
            ],
            selection_details=_details(
                [api, helper],
                roles={api: "entry_point", helper: "core_runtime"},
                anchors={
                    api: {
                        "primary_anchor": True,
                        "anchor_type": "public_library_api",
                        "anchor_symbol": "request",
                        "anchor_evidence": ("verified public export",),
                    }
                },
            ),
            known_paths={api, helper},
        )
        architecture = build_semantic_architecture(ir)
        public_endpoints = {
            endpoint
            for component in architecture.components
            if component.type == "public_library_api"
            for endpoint in component.owned_endpoints
        }
        self.assertIn(endpoint_key(api, "request"), public_endpoints)
        self.assertNotIn(endpoint_key(helper, "internal_helper"), public_endpoints)

    def test_api_client_does_not_become_routes(self) -> None:
        path = "src/client.ts"
        ir = build_evidence_ir(
            [
                {
                    "path": path,
                    "content": "export class ApiClient { get(path: string) { return path } }\n",
                }
            ],
            selection_details=_details([path], roles={path: "external_integration"}),
            known_paths={path},
        )
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(item.type == "route_controller" for item in architecture.components)
        )

    def test_adapter_shaped_import_does_not_create_external_integration(self) -> None:
        public = "src/package/__init__.py"
        adapter = "src/package/type_adapter.py"
        ir = build_evidence_ir(
            [
                {"path": public, "content": "from .type_adapter import TypeAdapter\n"},
                {
                    "path": adapter,
                    "content": "class TypeAdapter:\n    def validate(self, value):\n        return value\n",
                },
            ],
            selection_details=_details(
                [public, adapter],
                roles={public: "entry_point", adapter: "external_integration"},
                anchors={
                    public: {
                        "primary_anchor": True,
                        "anchor_type": "public_library_api",
                        "anchor_symbol": None,
                        "anchor_evidence": ("verified public package",),
                    }
                },
            ),
            known_paths={public, adapter},
        )
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(
                item.type == "external_integration"
                for item in architecture.components
            )
        )

    def test_mixed_config_file_owns_only_verified_config_symbol(self) -> None:
        path = "src/settings.py"
        ir = build_evidence_ir(
            [
                {
                    "path": path,
                    "content": (
                        "import os\n"
                        "def load_settings():\n    return os.getenv('PORT')\n"
                        "def format_label(value):\n    return str(value)\n"
                    ),
                }
            ],
            selection_details=_details([path], roles={path: "configuration"}),
            known_paths={path},
        )
        architecture = build_semantic_architecture(ir)
        config_endpoints = {
            endpoint
            for component in architecture.components
            if component.type == "configuration"
            for endpoint in component.owned_endpoints
        }
        self.assertIn(endpoint_key(path, "load_settings"), config_endpoints)
        self.assertNotIn(endpoint_key(path, "format_label"), config_endpoints)

    def test_entry_bucket_does_not_promote_helper_to_runtime(self) -> None:
        entry = "src/bootstrap.py"
        helper = "src/helper.py"
        ir = build_evidence_ir(
            [
                {"path": entry, "content": "from .helper import helper\ndef start():\n    return helper()\n"},
                {"path": helper, "content": "def helper():\n    return 1\n"},
            ],
            selection_details=_details(
                [entry, helper], roles={entry: "entry_point", helper: "core_runtime"}
            ),
            known_paths={entry, helper},
        )
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(
                endpoint_key(entry, "start") in item.owned_endpoints
                for item in architecture.components
            )
        )

    def test_subpackage_export_without_primary_surface_anchor_is_not_public_api(self) -> None:
        initializer = "src/product/helpers/__init__.py"
        helper = "src/product/helpers/formatting.py"
        ir = build_evidence_ir(
            [
                {
                    "path": initializer,
                    "content": "from .formatting import format_value\n",
                },
                {
                    "path": helper,
                    "content": "def format_value(value):\n    return str(value)\n",
                },
            ],
            selection_details=_details(
                [initializer, helper],
                roles={initializer: "entry_point", helper: "core_runtime"},
            ),
            known_paths={initializer, helper},
        )
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(
                item.type == "public_library_api"
                for item in architecture.components
            )
        )

    def test_optional_registered_module_does_not_become_core_runtime(self) -> None:
        loader = "src/extensions.py"
        optional = "src/optional.py"
        ir = build_evidence_ir(
            [
                {"path": loader, "content": "def register():\n    return None\n"},
                {"path": optional, "content": "def optional_plugin():\n    return None\n"},
            ],
            selection_details=_details([loader, optional]),
            known_paths={loader, optional},
        )
        registration = make_relationship(
            source_file=loader,
            source_symbol="register",
            source_line=1,
            target_file=optional,
            target_symbol="optional_plugin",
            relationship_type="module_registration",
            evidence_type="module_registration_call",
            extraction_method="phase8b_fixture",
            evidence_text="modules.register(optional_plugin)",
            semantic_state="semantically_verified",
            semantic_contract="module_registration",
            semantic_reason="Qualified module registration.",
            receiver_identity="framework.modules",
            receiver_kind="instance",
            target_kind="function",
        )
        _register_relationship(ir, registration)
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(item.type == "runtime_subsystem" for item in architecture.components)
        )

    def test_dom_event_callback_does_not_become_worker_component(self) -> None:
        path = "src/ui/tooltip.ts"
        ir = build_evidence_ir(
            [
                {
                    "path": path,
                    "content": (
                        "function focus() { return true }\n"
                        "element.addEventListener('focus', focus)\n"
                    ),
                }
            ],
            selection_details=_details([path], roles={path: "ui"}),
            known_paths={path},
        )
        architecture = build_semantic_architecture(ir)
        self.assertFalse(
            any(item.type == "worker_job" for item in architecture.components)
        )

    def test_qualified_worker_registration_creates_worker_component(self) -> None:
        runtime = "src/jobs/runtime.py"
        handler = "src/jobs/handlers.py"
        ir = build_evidence_ir(
            [
                {"path": runtime, "content": "def register():\n    return None\n"},
                {"path": handler, "content": "def process_order():\n    return None\n"},
            ],
            selection_details=_details([runtime, handler]),
            known_paths={runtime, handler},
        )
        registration = make_relationship(
            source_file=runtime,
            source_symbol="register",
            source_line=1,
            target_file=handler,
            target_symbol="process_order",
            relationship_type="event_registration",
            evidence_type="event_registration_call",
            extraction_method="phase8b_fixture",
            evidence_text="worker_queue.subscribe(process_order)",
            semantic_state="semantically_verified",
            semantic_contract="event_handling",
            semantic_reason="Qualified worker queue registration.",
            receiver_identity="worker_queue.consumer",
            receiver_kind="instance",
            target_kind="function",
        )
        _register_relationship(ir, registration)
        architecture = build_semantic_architecture(ir)
        worker = next(
            item for item in architecture.components if item.type == "worker_job"
        )
        self.assertIn(endpoint_key(handler, "process_order"), worker.owned_endpoints)

    def test_verified_network_wrapper_creates_external_integration_component(self) -> None:
        path = "src/integrations/provider.ts"
        ir = build_evidence_ir(
            [
                {
                    "path": path,
                    "content": (
                        "export async function sendUpdate() {\n"
                        "  return fetch('https://provider.example/v1/update')\n"
                        "}\n"
                    ),
                }
            ],
            selection_details=_details(
                [path], roles={path: "external_integration"}
            ),
            known_paths={path},
        )
        architecture = build_semantic_architecture(ir)
        integration = next(
            item
            for item in architecture.components
            if item.type == "external_integration"
        )
        self.assertIn(endpoint_key(path, "sendUpdate"), integration.owned_endpoints)

    def test_cli_call_does_not_make_optional_helper_core_runtime(self) -> None:
        entry = "src/tool/__main__.py"
        helper = "src/tool/restore.py"
        ir = build_evidence_ir(
            [
                {
                    "path": entry,
                    "content": "from .restore import restore\ndef main():\n    return restore()\n",
                },
                {"path": helper, "content": "def restore():\n    return True\n"},
            ],
            selection_details=_details(
                [entry, helper],
                roles={entry: "entry_point", helper: "core_runtime"},
                anchors={
                    entry: {
                        "primary_anchor": True,
                        "anchor_type": "cli_dispatcher",
                        "anchor_symbol": "main",
                        "anchor_evidence": ("project-script target",),
                    }
                },
            ),
            known_paths={entry, helper},
        )
        architecture = build_semantic_architecture(ir)
        helper_endpoints = {
            endpoint
            for item in architecture.components
            for endpoint in item.owned_endpoints
            if endpoint.startswith(f"{helper}#")
        }
        self.assertEqual(helper_endpoints, set())

    def test_registration_semantics_never_project_as_invocation(self) -> None:
        loader = "src/runtime.py"
        middleware = "src/middleware.py"
        ir = build_evidence_ir(
            [
                {"path": loader, "content": "def start():\n    return None\n"},
                {"path": middleware, "content": "def guard():\n    return None\n"},
            ],
            selection_details=_details([loader, middleware]),
            known_paths={loader, middleware},
        )
        registration = make_relationship(
            source_file=loader,
            source_symbol="start",
            source_line=1,
            target_file=middleware,
            target_symbol="guard",
            relationship_type="middleware_registration",
            evidence_type="middleware_use_call",
            extraction_method="phase8b_fixture",
            evidence_text="app.use(guard)",
            semantic_state="semantically_verified",
            semantic_contract="module_registration",
            semantic_reason="Qualified middleware registration.",
            receiver_identity="framework.app",
            receiver_kind="instance",
            target_kind="function",
        )
        _register_relationship(ir, registration)
        architecture = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(architecture, ir)

        self.assertFalse(
            any(
                registration.evidence_id in edge.evidence_ids
                for edge in graph.edges
            )
        )
        self.assertFalse(any(edge.relationship_type == "invokes" for edge in graph.edges))
        self.assertEqual(graph.validation_errors, [])


if __name__ == "__main__":
    unittest.main()
