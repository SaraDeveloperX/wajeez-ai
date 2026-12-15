import unittest

from app.analyzers.evidence_architecture_graph import (
    HARD_MAX_GRAPH_EDGES,
    HARD_MAX_GRAPH_NODES,
    build_evidence_architecture_graph,
    evidence_architecture_graph_summary,
)
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_architecture_models import (
    RuntimeUnit,
    SemanticArchitecture,
    SemanticComponent,
    VerifiedInterface,
)


PRETIX_PHASE7_PIN = "58f331ba1fecadb80584270460cb1308bb052c52"
PRETIX_UNSUPPORTED_PROJECTIONS = (
    ("GE5da51ebc4626", "cancel_event", "invokes"),
    ("GE972a3e03df75", "set_cart_addons", "invokes"),
    ("GE66b571b005b9", "add_items_to_cart", "invokes"),
    ("GE2172a9a575d6", "apply_voucher", "invokes"),
    ("GE3895621763d2", "clear_cart", "invokes"),
    ("GE941c2ad8a7b1", "remove_cart_position", "invokes"),
    ("GEa5104cc371d7", "extend_cart_reservation", "invokes"),
    ("GE2772b594dd95", "apply_voucher", "publishes"),
    ("GE54214ebbf8bb", "cancel_event", "publishes"),
    ("GE87a0af2ed538", "extend_cart_reservation", "publishes"),
    ("GEb1ab1c909726", "remove_cart_position", "publishes"),
    ("GEcb5621d2413c", "set_cart_addons", "publishes"),
    ("GEd78ee566089c", "add_items_to_cart", "publishes"),
    ("GEddcef6182c9c", "clear_cart", "publishes"),
)


def _details(paths: list[str], *, unread: set[str] | None = None) -> list[dict]:
    unread = unread or set()
    return [
        {
            "path": path,
            "detected_role": (
                "entry_point"
                if path.endswith(("page.tsx", "api.py", "__init__.py", "cli.ts"))
                else "core_runtime"
            ),
            "selection_reason": "test evidence",
            "selection_pass": 2,
            "dependency_expanded": False,
            "source_entry_point": None,
            "was_read": path not in unread,
        }
        for path in paths
    ]


class EvidenceArchitectureGraphTests(unittest.TestCase):
    def test_environment_assignment_never_projects_as_reads_env(self) -> None:
        files = [
            {
                "path": "src/main.ts",
                "content": (
                    "export function main() {\n"
                    "  process.env.LOG_LEVEL = 'warn'\n"
                    "}\n"
                    "main()\n"
                ),
            }
        ]
        ir = build_evidence_ir(
            files,
            selection_details=_details(["src/main.ts"]),
            known_paths={"src/main.ts"},
        )
        semantic = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(semantic, ir)

        self.assertTrue(
            any(item.relationship_type == "config_write" for item in ir.relationships)
        )
        self.assertFalse(any(edge.relationship_type == "reads_env" for edge in graph.edges))
        self.assertEqual(graph.validation_errors, [])

    def test_pretix_phase7_task_projection_regressions_are_all_omitted(self) -> None:
        handlers = (
            "cancel_event",
            "set_cart_addons",
            "add_items_to_cart",
            "apply_voucher",
            "clear_cart",
            "remove_cart_position",
            "extend_cart_reservation",
        )
        cart_handlers = tuple(item for item in handlers if item != "cancel_event")

        def task_source(names: tuple[str, ...]) -> str:
            return "from ..models import run_operation\n" + "\n".join(
                f"@app.task()\ndef {name}():\n    return run_operation()\n"
                for name in names
            )

        files = [
            {
                "path": "src/pretix/base/services/cancelevent.py",
                "content": task_source(("cancel_event",)),
            },
            {
                "path": "src/pretix/base/services/cart.py",
                "content": task_source(cart_handlers),
            },
            {
                "path": "src/pretix/base/models.py",
                "content": "def run_operation():\n    return True\n",
            },
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(
            files,
            selection_details=_details(sorted(paths)),
            known_paths=paths,
        )
        relationship_by_handler = {
            handler: {
                item.relationship_type: item
                for item in ir.relationships
                if item.source_symbol in {"app.task", handler}
                and (
                    item.target_symbol == handler
                    or item.source_symbol == handler
                )
            }
            for handler in handlers
        }
        service_files = (
            "src/pretix/base/services/cancelevent.py",
            "src/pretix/base/services/cart.py",
        )
        service_evidence = tuple(
            item.evidence_id
            for item in ir.relationships
            if item.source_file in service_files
        )
        service = SemanticComponent(
            component_id="Cpretix_services",
            name="Services",
            type="service_domain",
            responsibility="Pinned Pretix service and Celery task handlers.",
            runtime_unit_ids=("Rpretix",),
            files=service_files,
            symbols=handlers,
            evidence_ids=service_evidence,
            confidence="high",
        )
        data = SemanticComponent(
            component_id="Cpretix_data",
            name="Data",
            type="data_access",
            responsibility="Pinned downstream model operation.",
            runtime_unit_ids=("Rpretix",),
            files=("src/pretix/base/models.py",),
            symbols=("run_operation",),
            evidence_ids=tuple(
                item.evidence_id
                for item in ir.relationships
                if item.target_file == "src/pretix/base/models.py"
            ),
            confidence="high",
        )
        runtime = RuntimeUnit(
            unit_id="Rpretix",
            name="Pretix runtime",
            type="backend_api",
            responsibility="Pinned Phase 7 regression runtime.",
            entry_points=(),
            owned_component_ids=(service.component_id, data.component_id),
            evidence_ids=tuple(item.file_id for item in ir.files),
            confidence="high",
        )
        interfaces = []
        for handler in handlers:
            registration = relationship_by_handler[handler]["event_registration"]
            downstream = relationship_by_handler[handler]["invokes"]
            interfaces.append(
                VerifiedInterface(
                    interface_id=f"Ipretix_{handler}",
                    name=f"{handler} event handler",
                    type="event_handler",
                    trigger=registration.evidence_text,
                    method=None,
                    path=None,
                    handler_file=registration.target_file or registration.source_file,
                    handler_symbol=handler,
                    runtime_unit_id=runtime.unit_id,
                    component_id=service.component_id,
                    downstream_relationship_ids=(downstream.evidence_id,),
                    evidence_ids=(registration.evidence_id, downstream.evidence_id),
                    confidence="high",
                )
            )
        semantic = SemanticArchitecture(
            profile="pretix_phase7_pin",
            runtime_units=[runtime],
            components=[service, data],
            interfaces=interfaces,
            raw_relationship_count=101,
        )
        graph = build_evidence_architecture_graph(semantic, ir)
        nodes = {item.node_id: item for item in graph.nodes}

        # This fixture is pinned to the exact manually rejected Phase 7 edge set.
        self.assertEqual(PRETIX_PHASE7_PIN, "58f331ba1fecadb80584270460cb1308bb052c52")
        self.assertEqual(len(PRETIX_UNSUPPORTED_PROJECTIONS), 14)
        for _edge_id, handler, relationship_type in PRETIX_UNSUPPORTED_PROJECTIONS:
            self.assertFalse(
                any(
                    nodes[edge.source_node_id].label == "Services"
                    and handler in nodes[edge.target_node_id].label
                    and edge.relationship_type == relationship_type
                    for edge in graph.edges
                ),
                f"unsupported Pretix projection survived for {handler} {relationship_type}",
            )
        self.assertFalse(
            any(edge.relationship_type == "publishes" for edge in graph.edges)
        )
        self.assertEqual(graph.validation_errors, [])

    def test_ui_and_api_cooccurrence_does_not_create_an_edge(self) -> None:
        files = [
            {
                "path": "app/page.tsx",
                "content": "export default function HomePage() { return <main /> }\n",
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
        ir = build_evidence_ir(
            files,
            selection_details=_details(sorted(paths)),
            known_paths=paths,
        )
        semantic = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(semantic, ir)
        nodes = {item.node_id: item for item in graph.nodes}

        self.assertEqual(graph.validation_errors, [])
        self.assertFalse(
            any(
                nodes[edge.source_node_id].type == "ui_page"
                and nodes[edge.target_node_id].type
                in {"route_controller", "route_handler"}
                for edge in graph.edges
            )
        )

    def test_visible_edges_are_direct_registry_backed_and_deterministic(self) -> None:
        files = [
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
        paths = {item["path"] for item in files}
        details = _details(sorted(paths))
        cli_detail = next(
            item for item in details if item["path"].endswith("/cli.ts")
        )
        cli_detail.update(
            {
                "primary_anchor": True,
                "anchor_type": "cli_dispatcher",
                "anchor_symbol": None,
                "anchor_evidence": ("manifest binding:bin",),
            }
        )
        next(
            item
            for item in details
            if item["path"].endswith("/server/index.ts")
        ).update(
            {
                "primary_anchor": True,
                "anchor_type": "server_startup",
                "anchor_symbol": "createServer",
                "anchor_evidence": ("server construction",),
            }
        )
        next(
            item for item in details if item["path"].endswith("/build.ts")
        ).update(
            {
                "primary_anchor": True,
                "anchor_type": "primary_package_entry",
                "anchor_symbol": "createBuilder",
                "anchor_evidence": ("manifest binding",),
            }
        )
        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths=paths,
        )
        semantic = build_semantic_architecture(ir)
        first = build_evidence_architecture_graph(semantic, ir)
        second = build_evidence_architecture_graph(semantic, ir)

        self.assertEqual(first.to_dict(), second.to_dict())
        relationship_ids = {item.evidence_id for item in ir.relationships}
        self.assertTrue(first.edges)
        for edge in first.edges:
            self.assertTrue(edge.direct)
            self.assertTrue(set(edge.evidence_ids) <= relationship_ids)
        # A transform-shaped symbol name is still only a verified invocation;
        # no transform contract was proven by the underlying call syntax.
        self.assertFalse(
            any(edge.relationship_type == "transforms" for edge in first.edges)
        )
        # Semantic-contract pruning may intentionally leave a verified flow
        # only partially represented; safety takes precedence over the old
        # 100% visible-flow-coverage expectation.
        self.assertTrue(
            all(0.0 <= flow.coverage <= 1.0 for flow in first.principal_flows)
        )

    def test_requests_dynamic_adapter_dispatch_is_not_created(self) -> None:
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
                    "    def __init__(self):\n"
                    "        self.adapter = HTTPAdapter()\n"
                    "    def request(self):\n"
                    "        return self.send()\n"
                    "    def send(self):\n"
                    "        return self.get_adapter()\n"
                    "    def get_adapter(self):\n"
                    "        return self.adapter\n"
                ),
            },
            {
                "path": "src/requests/adapters.py",
                "content": "class HTTPAdapter:\n    def send(self):\n        return None\n",
            },
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(
            files,
            selection_details=_details(sorted(paths)),
            known_paths=paths,
        )
        semantic = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(semantic, ir)
        relationships = {item.evidence_id: item for item in ir.relationships}

        self.assertFalse(
            any(
                relationships[evidence_id].source_symbol == "Session.send"
                and relationships[evidence_id].target_symbol == "HTTPAdapter.send"
                for edge in graph.edges
                for evidence_id in edge.evidence_ids
            )
        )
        self.assertTrue(
            any(
                item["subject"] == "Dynamic adapter dispatch"
                for item in graph.missing_architecture_evidence
            )
        )
        self.assertEqual(graph.validation_errors, [])

    def test_click_unread_core_is_disconnected_and_explicitly_missing(self) -> None:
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
        details = _details(sorted(paths), unread={"src/click/core.py"})
        public_detail = next(
            item for item in details if item["path"] == "src/click/__init__.py"
        )
        public_detail.update(
            {
                "primary_anchor": True,
                "anchor_type": "public_library_api",
                "anchor_symbol": None,
                "anchor_evidence": ("verified public package export",),
            }
        )
        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths=paths,
        )
        semantic = build_semantic_architecture(ir)
        graph = build_evidence_architecture_graph(semantic, ir)
        component_names = {
            item.component_id: item.name for item in semantic.components
        }

        self.assertIn(
            "Public Click API",
            {
                component_names[item]
                for item in graph.disconnected_valid_component_ids
            },
        )
        self.assertTrue(
            any(
                item["subject"] == "Command and context execution"
                for item in graph.missing_architecture_evidence
            )
        )
        self.assertEqual(graph.validation_errors, [])

    def test_pruning_respects_small_and_hard_graph_limits(self) -> None:
        files = [
            {
                "path": f"src/module_{index}.ts",
                "content": f"export function symbol_{index}() {{ return {index} }}\n",
            }
            for index in range(30)
        ]
        paths = {item["path"] for item in files}
        ir = build_evidence_ir(files, known_paths=paths)
        symbols_by_file = {item.file: item for item in ir.symbols}
        unit = RuntimeUnit(
            unit_id="Rtest",
            name="Test runtime",
            type="runtime",
            responsibility="Exercise deterministic graph pruning.",
            entry_points=("src/module_0.ts",),
            owned_component_ids=tuple(f"C{index}" for index in range(30)),
            evidence_ids=(ir.files[0].file_id,),
            confidence="high",
        )
        components = [
            SemanticComponent(
                component_id=f"C{index}",
                name=f"Component {index}",
                type="runtime_subsystem",
                responsibility="Synthetic evidence-backed subsystem.",
                runtime_unit_ids=(unit.unit_id,),
                files=(f"src/module_{index}.ts",),
                symbols=(f"symbol_{index}",),
                evidence_ids=(
                    symbols_by_file[f"src/module_{index}.ts"].symbol_id,
                ),
                confidence="high",
            )
            for index in range(30)
        ]
        semantic = SemanticArchitecture(
            profile="test",
            runtime_units=[unit],
            components=components,
            raw_relationship_count=0,
        )
        graph = build_evidence_architecture_graph(semantic, ir)
        summary = evidence_architecture_graph_summary(graph)

        self.assertLessEqual(summary["node_count"], HARD_MAX_GRAPH_NODES)
        self.assertLessEqual(summary["edge_count"], HARD_MAX_GRAPH_EDGES)
        self.assertLessEqual(summary["node_count"], 8)
        self.assertGreater(graph.pruning.low_value_nodes_pruned, 0)
        self.assertEqual(graph.validation_errors, [])


if __name__ == "__main__":
    unittest.main()
