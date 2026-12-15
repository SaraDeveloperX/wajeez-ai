import unittest

from app.analyzers import on_demand_evidence as module
from app.analyzers.claim_grounding import validate_claim_sources


def _context(root="apps/web", selected=False):
    selection = {
        "analysis_mode": "automatic",
        "selected_surface_id": None,
        "candidate_surfaces": [],
    }
    if selected:
        selection = {
            "analysis_mode": "surface_selection_required",
            "selected_surface_id": "surface:web",
            "candidate_surfaces": [{
                "surface_id": "surface:web",
                "root": root,
                "verified_anchors": [{
                    "path": f"{root}/main.ts",
                    "anchor_type": "package_entry",
                    "evidence": "package.json:exports",
                }],
            }],
        }
    return {
        "surface_selection": selection,
        "professional_analysis": {
            "project_brief": {
                "identity": "A verified example web product.",
                "behavior": "It handles public requests.",
            },
            "architecture_summary": {
                "runtime_units": [{
                    "entry_points": [f"{root}/main.ts"],
                }],
            },
            "architecture_coverage": {
                "runtime_tracks": [{"runtime_id": f"runtime:{root}"}],
            },
        },
        "important_files_content": [{
            "path": "README.md",
            "content_preview": "# Example\nA verified example web product.",
        }],
    }


class OnDemandEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        module._TREE_CACHE.clear()
        self.original_tree = module.fetch_file_tree
        self.original_content = module.fetch_file_content
        self.contents = {
            "README.md": "# Example\nA verified example web product.",
            "apps/web/main.ts": (
                "import { handleRequest } from './service';\n"
                "export async function POST() { return handleRequest(); }\n"
            ),
            "apps/web/service.ts": (
                "export function handleRequest() { return true; }\n"
            ),
            "apps/admin/AdminModel.ts": "export class AdminModel {}\n",
        }

        async def fake_tree(_owner, _repo, _ref):
            return {
                "tree": [
                    {"type": "blob", "path": path, "size": len(content)}
                    for path, content in self.contents.items()
                ],
                "truncated": False,
            }

        async def fake_content(_owner, _repo, _ref, path, max_size=100_000):
            content = self.contents.get(path, "")
            size = len(content.encode())
            return {
                "content": content if size <= max_size else "",
                "size": size,
                "ok": bool(content) and size <= max_size,
                "skip_reason": None if size <= max_size else "oversized",
            }

        module.fetch_file_tree = fake_tree
        module.fetch_file_content = fake_content

    async def asyncTearDown(self):
        module.fetch_file_tree = self.original_tree
        module.fetch_file_content = self.original_content

    async def test_anchor_expansion_admits_verified_relationship_only(self):
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="How does the verified request execution flow work?",
            intent="execution_data_flow",
            context=_context(),
            current_chunks=[],
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.files_read[0], "apps/web/main.ts")
        self.assertLessEqual(len(result.files_read), module.MAX_ON_DEMAND_FILES)
        self.assertLessEqual(result.bytes_read, module.MAX_ON_DEMAND_TOTAL_BYTES)
        relationships = [
            item for item in result.chunks
            if item.get("source_type") == "verified_relationship"
            and item.get("relationship_type") == "invokes"
        ]
        self.assertTrue(relationships)
        self.assertEqual(relationships[0]["file_path"], "apps/web/main.ts")
        self.assertEqual(
            relationships[0]["relationship_target_path"],
            "apps/web/service.ts",
        )
        self.assertEqual(relationships[0]["semantic_state"], "semantically_verified")

    async def test_iterative_closure_stops_when_two_hop_execution_path_is_verified(self):
        self.contents.update({
            "apps/web/main.ts": (
                "import { handleRequest } from './service';\n"
                "export function POST() { return handleRequest(); }\n"
            ),
            "apps/web/service.ts": (
                "import { runRuntime } from './runtime';\n"
                "export function handleRequest() { return runRuntime(); }\n"
            ),
            "apps/web/runtime.ts": (
                "import { saveRecord } from './store';\n"
                "export function runRuntime() { return saveRecord(); }\n"
            ),
            "apps/web/store.ts": "export function saveRecord() { return true; }\n",
        })
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="How does the verified request execution flow work?",
            intent="execution_data_flow",
            context=_context(),
            current_chunks=[],
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.rounds_completed, 2, result.rounds)
        self.assertEqual(
            result.files_read,
            ["apps/web/main.ts", "apps/web/service.ts"],
        )
        self.assertNotIn("apps/web/runtime.ts", result.files_read)
        self.assertTrue(result.rounds[-1]["sufficient"])

    async def test_iterative_closure_reaches_only_verified_relationship_frontiers(self):
        self.contents.update({
            "apps/web/main.ts": (
                "import { handleRequest } from './service';\n"
                "export function POST() { return handleRequest(); }\n"
            ),
            "apps/web/service.ts": (
                "import { runRuntime } from './runtime';\n"
                "export function handleRequest() { return runRuntime(); }\n"
            ),
            "apps/web/runtime.ts": (
                "import { saveRecord } from './store';\n"
                "export function runRuntime() { return saveRecord(); }\n"
            ),
            "apps/web/store.ts": "export function saveRecord() { return true; }\n",
            "apps/web/unrelated-database.ts": (
                "export function databaseGuess() { return true; }\n"
            ),
        })
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question=(
                "How does the verified public entry reach the downstream data "
                "storage component?"
            ),
            intent="execution_data_flow",
            context=_context(),
            current_chunks=[],
        )

        self.assertLessEqual(result.rounds_completed, module.MAX_ON_DEMAND_ROUNDS)
        self.assertLessEqual(result.depth_reached, module.MAX_ON_DEMAND_DEPTH)
        self.assertLessEqual(len(result.files_read), module.MAX_ON_DEMAND_FILES)
        self.assertLessEqual(result.bytes_read, module.MAX_ON_DEMAND_TOTAL_BYTES)
        self.assertNotIn("apps/web/unrelated-database.ts", result.files_read)
        for round_record in result.rounds[1:]:
            self.assertNotIn(
                "surface_scoped_symbol_candidate",
                round_record["frontier_type"],
            )

    async def test_selected_surface_exact_lookup_cannot_cross_surface(self):
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Where is `AdminModel` implemented?",
            intent="exact_symbol",
            context=_context(selected=True),
            current_chunks=[],
        )

        self.assertNotIn("apps/admin/AdminModel.ts", result.known_paths)
        self.assertFalse(any(
            item.get("symbol") == "AdminModel" for item in result.chunks
        ))

    async def test_unselected_exact_lookup_may_search_repository_wide(self):
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Where is `AdminModel` implemented?",
            intent="exact_symbol",
            context=_context(),
            current_chunks=[],
        )

        match = next(
            item for item in result.chunks
            if item.get("symbol") == "AdminModel"
        )
        self.assertEqual(match["file_path"], "apps/admin/AdminModel.ts")
        self.assertEqual(match["line_start"], 1)
        self.assertTrue(match["exact_symbol_match"])

    async def test_ambiguous_architecture_requires_surface_selection(self):
        context = _context()
        context["surface_selection"] = {
            "analysis_mode": "surface_selection_required",
            "selected_surface_id": None,
            "candidate_surfaces": [],
        }
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Explain the architecture execution flow.",
            intent="architecture",
            context=context,
            current_chunks=[],
        )
        self.assertEqual(result.status, "scope_required")
        self.assertEqual(result.files_read, [])

    async def test_ambiguous_exact_symbol_does_not_cross_surfaces(self):
        context = _context()
        context["surface_selection"] = {
            "analysis_mode": "surface_selection_required",
            "selected_surface_id": None,
            "candidate_surfaces": [],
        }
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Where is `AdminModel` implemented?",
            intent="exact_symbol",
            context=context,
            current_chunks=[],
        )

        self.assertEqual(result.status, "scope_required")
        self.assertEqual(result.files_read, [])

    async def test_hard_byte_and_file_bounds_apply_to_every_result(self):
        self.contents.update({
            f"apps/web/feature{index}.ts": (
                f"export function feature{index}() {{ return {index}; }}\n" * 200
            )
            for index in range(20)
        })
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Where is `feature5` implemented?",
            intent="exact_symbol",
            context=_context(),
            current_chunks=[],
        )
        self.assertLessEqual(len(result.files_read), module.MAX_ON_DEMAND_FILES)
        self.assertLessEqual(result.bytes_read, module.MAX_ON_DEMAND_TOTAL_BYTES)

    async def test_identity_acquisition_binds_canonical_source_line(self):
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="What does this repository do?",
            intent="general_repository_purpose",
            context=_context(),
            current_chunks=[{
                "file_path": "README.md",
                "source_type": "repository_identity",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "line_start": 0,
            }],
        )

        identity = next(
            item for item in result.chunks
            if item.get("source_type") == "repository_identity"
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(identity["file_path"], "README.md")
        self.assertEqual(identity["line_start"], 2)

    def test_arabic_exact_symbol_is_detected_without_backticks(self):
        self.assertIn(
            "handleRequest",
            module.requested_symbols("أين يعرف الرمز handleRequest؟"),
        )

    async def test_exact_exported_constant_is_verified_without_role_promotion(self):
        self.contents["apps/web/initRuntime.ts"] = (
            "// builder\n\nexport const initRuntime = new RuntimeBuilder();\n"
        )
        result = await module.acquire_on_demand_evidence(
            owner="owner",
            repo="product",
            ref="abc123",
            question="Where is `initRuntime` defined?",
            intent="exact_symbol",
            context=_context(),
            current_chunks=[],
        )
        match = next(
            item for item in result.chunks
            if item.get("symbol") == "initRuntime"
        )
        self.assertEqual(match["file_path"], "apps/web/initRuntime.ts")
        self.assertEqual(match["line_start"], 3)
        self.assertNotIn("relationship_type", match)

    def test_verified_context_neighbors_support_bounded_caller_lookup(self):
        context = _context()
        context["import_relationships"] = [{
            "source": "apps/web/main.ts",
            "target": "apps/web/service.ts",
            "type": "resolved_internal_import",
            "resolved": True,
        }]
        self.assertEqual(
            module._verified_context_neighbors(
                context,
                {"apps/web/service.ts"},
                {"apps/web/main.ts", "apps/web/service.ts"},
            ),
            ["apps/web/main.ts"],
        )


class ClaimBindingTests(unittest.TestCase):
    def test_application_helper_is_not_mistaken_for_routing_evidence(self):
        chunks = [{
            "file_path": "src/flask/sansio/app.py",
            "text": "App.__init__ invokes App.make_config.",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "invokes",
            "relationship_target_path": "src/flask/sansio/app.py",
            "relationship_target": "App.make_config",
            "symbol": "App.__init__",
        }]
        self.assertEqual(
            module._query_relevant_execution_chunks(
                "What verified relationship connects the Flask application object to request routing?",
                chunks,
                set(),
            ),
            [],
        )

    def test_exact_relationship_record_binds_citation_line(self):
        chunks = [
            {
                "file_path": "src/client.ts",
                "text": "Client class begins here.",
                "source_type": "verified_symbol",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "symbol": "Client",
                "line_start": 10,
                "line_end": 30,
            },
            {
                "file_path": "src/client.ts",
                "text": "Client.send sends request to fetch.",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "semantic_contract": "http_network_request",
                "relationship_type": "external_api_call",
                "relationship_target": "fetch",
                "symbol": "Client.send",
                "line_start": 73,
                "line_end": 73,
            },
        ]
        bindings = {}
        answer, paths = validate_claim_sources(
            [{
                "text": "Client.send sends request to fetch.",
                "source_paths": ["src/client.ts"],
            }],
            chunks,
            {"src/client.ts"},
            intent="execution_data_flow",
            evidence_bindings=bindings,
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["src/client.ts"])
        self.assertEqual(bindings["src/client.ts"]["line_start"], 73)

    def test_verified_invocation_accepts_line_bound_source_path(self):
        chunks = [{
            "file_path": "mitmproxy/tools/main.py",
            "text": (
                "Verified relationship at mitmproxy/tools/main.py:149: "
                "mitmproxy invokes run.\n"
                "run(console.master.ConsoleMaster, cmdline.mitmproxy, args)"
            ),
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "invokes",
            "relationship_target_path": "mitmproxy/tools/main.py",
            "relationship_target": "run",
            "symbol": "mitmproxy",
            "line_start": 149,
            "line_end": 149,
        }]
        bindings = {}
        answer, paths = validate_claim_sources(
            [{
                "text": (
                    "The `mitmproxy` symbol invokes `run` in "
                    "`mitmproxy/tools/main.py`."
                ),
                "source_paths": ["mitmproxy/tools/main.py:149-149"],
            }],
            chunks,
            {"mitmproxy/tools/main.py"},
            intent="execution_data_flow",
            evidence_bindings=bindings,
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["mitmproxy/tools/main.py"])
        self.assertEqual(bindings["mitmproxy/tools/main.py"]["line_start"], 149)

    def test_real_file_alone_does_not_license_runtime_role(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "src/helper.py is the primary runtime surface.",
                "source_paths": ["src/helper.py"],
            }],
            [{
                "file_path": "src/helper.py",
                "text": "def helper(): return True",
                "source_type": "implementation",
            }],
            {"src/helper.py"},
            intent="general_repository_purpose",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_unqualified_runtime_record_cannot_override_product_identity(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "packages/helper/index.ts is a runtime surface that delivers the product.",
                "source_paths": ["packages/helper/index.ts"],
            }],
            [{
                "file_path": "packages/helper/index.ts",
                "text": "Runtime Repository runtime contains library components.",
                "source_type": "runtime_unit",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
            }],
            {"packages/helper/index.ts"},
            intent="general_repository_purpose",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_identity_claim_prefers_exactly_bound_repository_source(self):
        bindings = {}
        answer, paths = validate_claim_sources(
            [{
                "text": "Example is an application for verified work.",
                "source_paths": ["README.md"],
            }],
            [
                {
                    "file_path": "README.md",
                    "text": "Project identity: Example application for verified work.",
                    "source_type": "repository_identity",
                    "structured_evidence": True,
                    "semantic_state": "semantically_verified",
                    "line_start": 0,
                },
                {
                    "file_path": "pyproject.toml",
                    "text": "description = Example application for verified work",
                    "source_type": "repository_identity",
                    "structured_evidence": True,
                    "semantic_state": "semantically_verified",
                    "line_start": 4,
                    "line_end": 4,
                },
            ],
            {"README.md", "pyproject.toml"},
            intent="general_repository_purpose",
            evidence_bindings=bindings,
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["pyproject.toml"])
        self.assertEqual(bindings["pyproject.toml"]["line_start"], 4)

    def test_import_does_not_license_routing_semantics(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "src/urls.py imports src/views.py, establishing request routing.",
                "source_paths": ["src/urls.py"],
            }],
            [{
                "file_path": "src/urls.py",
                "text": "src/urls.py imports src/views.py",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": "imports",
                "relationship_target_path": "src/views.py",
            }],
            {"src/urls.py", "src/views.py"},
            intent="routing",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_import_cannot_license_invocation_by_mentioning_entry_point(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "src/cli.py invokes the main entry point for the application.",
                "source_paths": ["src/cli.py"],
            }],
            [{
                "file_path": "src/cli.py",
                "text": "src/cli.py imports annotations",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": "imports",
                "relationship_target": "annotations",
            }],
            {"src/cli.py"},
            intent="routing",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_local_interface_cannot_be_projected_as_public_entry_flow(self):
        answer, paths = validate_claim_sources(
            [{
                "text": (
                    "The request moves from the verified public entry point "
                    "through src/email.ts."
                ),
                "source_paths": ["src/email.ts"],
            }],
            [{
                "file_path": "src/email.ts",
                "text": "Verified external client interface send.",
                "source_type": "verified_interface",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "symbol": "EmailTransport.send",
                "line_start": 73,
                "line_end": 73,
            }],
            {"src/email.ts"},
            intent="execution_data_flow",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_multiple_claims_keep_distinct_same_file_evidence_records(self):
        chunks = [
            {
                "file_path": "src/runtime.ts",
                "text": "start invokes configure",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": "invokes",
                "relationship_target_path": "src/runtime.ts",
                "relationship_target": "configure",
                "symbol": "start",
                "line_start": 12,
                "line_end": 12,
                "evidence_id": "E1",
            },
            {
                "file_path": "src/runtime.ts",
                "text": "configure invokes serve",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": "invokes",
                "relationship_target_path": "src/runtime.ts",
                "relationship_target": "serve",
                "symbol": "configure",
                "line_start": 24,
                "line_end": 24,
                "evidence_id": "E2",
            },
        ]
        bindings = {}
        answer, paths = validate_claim_sources(
            [
                {"text": "start invokes configure.", "source_paths": ["src/runtime.ts"]},
                {"text": "configure invokes serve.", "source_paths": ["src/runtime.ts"]},
            ],
            chunks,
            {"src/runtime.ts"},
            intent="execution_data_flow",
            evidence_bindings=bindings,
        )
        self.assertIn("start invokes configure", answer)
        self.assertIn("configure invokes serve", answer)
        self.assertEqual(paths, ["src/runtime.ts"])
        self.assertEqual(
            {item["line_start"] for item in bindings["src/runtime.ts"]["_bindings"]},
            {12, 24},
        )


if __name__ == "__main__":
    unittest.main()
