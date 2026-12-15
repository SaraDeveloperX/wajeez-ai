import unittest

from app.analyzers.claim_grounding import validate_claim_sources
from app.analyzers.on_demand_evidence import (
    _acquired_chunks,
    _symbol_source_chunks,
)
from app.analyzers.query_modes import mode_evidence_chunks, route_query


class QueryModeRoutingTests(unittest.TestCase):
    def test_component_role_question_uses_architecture_intent(self):
        route = route_query("What is the role of WorkflowEngine?")
        self.assertEqual(route.mode, "architecture")
        self.assertEqual(route.retrieval_intent, "architecture")

    def test_unquoted_dotted_call_keeps_method_owner(self):
        route = route_query("How does WorkflowBuilder.compile() lead to execution?")
        self.assertEqual(route.requested_symbols, ("WorkflowBuilder.compile",))

    def test_short_dotted_call_keeps_method_owner(self):
        route = route_query("How does A.f() return its result?")
        self.assertEqual(route.requested_symbol, "A.f")

    def test_backticked_dotted_call_keeps_exact_method_owner(self):
        route = route_query("How does `Worker.run()` handle input?")
        self.assertEqual(route.requested_symbol, "Worker.run")
        self.assertEqual(route.requested_symbols, ("Worker.run",))

    def test_mixed_location_and_role_cannot_use_factual_bypass(self):
        route = route_query(
            "Where is `Master` defined, and what responsibility does it have?"
        )
        self.assertTrue(route.compound)
        self.assertEqual(route.mode, "code_behavior")

    def test_arabic_routing_preserves_identifier_bytes(self):
        question = "أين يُعرّف `Master`، وما مسؤوليته؟"
        route = route_query(question)
        self.assertEqual(route.mode, "code_behavior")
        self.assertEqual(route.requested_symbols, ("Master",))
        self.assertEqual(question.encode("utf-8").decode("utf-8"), question)

    def test_arabic_behavior_inflections_route_without_model_input(self):
        questions = (
            "كيف ينفذ `dispatch` معالجة الطلب؟",
            "كيف تنفذ الدالة `dispatch` معالجة الطلب؟",
            "ماذا يفعل `dispatch` عند الخطأ؟",
            "ماذا تفعل الدالة `dispatch` عند الخطأ؟",
        )
        self.assertEqual(
            [route_query(question).mode for question in questions],
            ["code_behavior"] * len(questions),
        )

    def test_compound_behavior_does_not_escalate_without_architecture_scope(self):
        route = route_query(
            "How does `verify` iterate fixes, and when does it stop?"
        )
        self.assertTrue(route.compound)
        self.assertEqual(route.mode, "code_behavior")

    def test_exact_symbol_location_remains_factual(self):
        route = route_query(
            "Where is `module.Worker.run` defined in `src/config/worker.ts`?",
            {"src/config/worker.ts"},
        )
        self.assertEqual(route.mode, "factual_lookup")
        self.assertEqual(route.retrieval_intent, "exact_symbol")

    def test_from_which_file_reexport_lookup_is_factual(self):
        route = route_query(
            "From which implementation file does `src/index.ts` re-export `createClient`?",
            {"src/index.ts", "src/createClient.ts"},
        )
        self.assertEqual(route.mode, "factual_lookup")
        self.assertEqual(route.retrieval_intent, "exact_symbol")

    def test_file_and_symbol_produce_one_owned_exact_symbol_contract(self):
        route = route_query(
            "Locate the top-level `run` in `pkg/worker.py`, not the nested "
            "same-named implementation owned by `factory`.",
            {"pkg/worker.py", "other/worker.py"},
        )
        self.assertEqual(route.intent, "factual")
        self.assertEqual(route.retrieval_intent, "exact_symbol")
        self.assertEqual(route.requested_symbol, "run")
        self.assertEqual(route.requested_symbols, ("run",))
        self.assertEqual(route.explicit_owner_file, "pkg/worker.py")
        self.assertEqual(route.excluded_symbols, ("factory",))
        self.assertEqual(route.ambiguity_state, "unresolved")

    def test_behavior_contract_uses_primary_symbol_and_typed_points(self):
        route = route_query(
            "How does `Worker.run` in `pkg/worker.py` choose `fast_mode`, "
            "return a cached value, and raise on invalid input?",
            {"pkg/worker.py"},
        )
        self.assertEqual(route.mode, "code_behavior")
        self.assertEqual(route.requested_symbols, ("Worker.run",))
        self.assertEqual(route.resolution_target, "concrete_implementation")
        self.assertEqual(
            tuple(point.point_id for point in route.behavior_points),
            ("P1", "P2", "P3"),
        )
        self.assertIn("fast_mode", {
            identifier
            for point in route.behavior_points
            for identifier in point.identifiers
        })

    def test_behavior_contract_encodes_alternatives_and_negative_outcome(self):
        route = route_query(
            "How does `run` translate outcomes versus fallback, and raise "
            "without retaining cycles?",
            {"pkg/run.py"},
        )
        self.assertEqual(route.intent, "code_behavior")
        self.assertTrue(route.behavior_points[0].complete_control_flow)
        self.assertGreaterEqual(route.behavior_points[0].minimum_proofs, 2)
        self.assertEqual(
            [point.text for point in route.behavior_points[-2:]],
            ["raise", "without retaining cycles"],
        )

    def test_behavior_contract_atomizes_coordinated_operations(self):
        route = route_query(
            "How does `finish` validate and serialize body, form, and JSON inputs?",
            {"pkg/request.ts"},
        )
        self.assertEqual(
            [point.text for point in route.behavior_points[:2]],
            ["validate body", "serialize body"],
        )
        self.assertTrue(route.behavior_points[0].complete_control_flow)

    def test_arabic_reexport_contract_matches_english_semantics(self):
        known = {"pkg/index.ts", "pkg/worker.ts"}
        english = route_query(
            "From which file does `pkg/index.ts` re-export `Worker`, and "
            "what is the final endpoint?",
            known,
        )
        arabic = route_query(
            "من أي ملف يعيد `pkg/index.ts` تصدير `Worker`، وما نقطة النهاية؟",
            known,
        )
        for route in (english, arabic):
            self.assertEqual(route.intent, "factual")
            self.assertEqual(route.retrieval_intent, "exact_symbol")
            self.assertEqual(route.requested_symbol, "Worker")
            self.assertEqual(route.explicit_owner_file, "pkg/index.ts")
            self.assertEqual(route.export_intent, "reexport_endpoint")

    def test_explicit_module_ownership_is_typed_without_a_file_path(self):
        route = route_query(
            "Where is `Worker.run` in module `pkg.worker` defined?",
            {"pkg/worker.py", "other/worker.py"},
        )
        self.assertEqual(route.requested_symbol, "Worker.run")
        self.assertEqual(route.explicit_owner_module, "pkg.worker")
        self.assertEqual(route.explicit_owner_package, "pkg")


class QueryModeEvidenceTests(unittest.TestCase):
    def test_architecture_excludes_local_source_and_on_demand_edges(self):
        chunks = [
            {
                "file_path": "src/local.py",
                "source_type": "licensed_source_slice",
                "line_start": 1,
                "line_end": 3,
                "evidence_direct": True,
            },
            {
                "file_path": "src/runtime.py",
                "source_type": "verified_relationship",
                "line_start": 9,
                "line_end": 9,
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "on_demand_verified": True,
            },
            {
                "file_path": "src/entry.py",
                "source_type": "verified_relationship",
                "line_start": 12,
                "line_end": 12,
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
            },
        ]
        selected = mode_evidence_chunks("architecture", chunks)
        self.assertEqual([item["file_path"] for item in selected], ["src/entry.py"])

    def test_large_symbol_slice_owns_exact_nonzero_range(self):
        prefix = "# filler\n" * 9000
        content = prefix + (
            "class BrowserSession:\n"
            "    \"\"\"Owns the event-driven browser session.\"\"\"\n"
            "    async def start(self):\n"
            "        return await self.connection.start()\n"
        )
        chunks = _symbol_source_chunks(
            [{"path": "browser/session.py", "content": content}],
            "What responsibility does `BrowserSession` have?",
        )
        self.assertTrue(chunks)
        self.assertGreater(chunks[0]["line_start"], 9000)
        self.assertIn("event-driven browser session", chunks[0]["text"])
        self.assertEqual(chunks[0]["source_type"], "licensed_source_slice")

    def test_qualified_typescript_method_gets_its_own_source_slice(self):
        content = (
            "export class McpServer {\n"
            "  async connect(transport: Transport): Promise<void> {\n"
            "    return await this.server.connect(transport);\n"
            "  }\n"
            "}\n"
        )
        chunks = _symbol_source_chunks(
            [{"path": "server/mcp.ts", "content": content}],
            "How does `McpServer.connect` pass a transport to the protocol server?",
        )
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["symbol"], "McpServer.connect")
        self.assertEqual((chunks[0]["line_start"], chunks[0]["line_end"]), (2, 4))

    def test_wildcard_compatibility_export_binds_definition_endpoint(self):
        raw = [
            {
                "path": "instructor/mode.py",
                "content": "from instructor.v2.core.mode import *\n",
            },
            {
                "path": "instructor/v2/core/mode.py",
                "content": "class Mode:\n    pass\n",
            },
        ]
        chunks = _acquired_chunks(
            admitted=raw,
            orientation=[],
            known_paths={"instructor/mode.py", "instructor/v2/core/mode.py"},
            question="Where is `Mode` defined and re-exported?",
            intent="exact_symbol",
            exact_file_lookup=False,
            identity="",
            query_mode="factual_lookup",
        )
        relationship = next(
            item for item in chunks
            if item.get("relationship_type") == "re_exports"
        )
        self.assertEqual(relationship["file_path"], "instructor/mode.py")
        self.assertEqual(
            relationship["relationship_target_path"],
            "instructor/v2/core/mode.py",
        )

    def test_generic_path_does_not_license_code_behavior(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "src/session.py manages browser authentication state.",
                "source_paths": ["src/session.py"],
            }],
            [{
                "file_path": "src/session.py",
                "text": "class Session: pass",
                "source_type": "implementation",
                "line_start": 1,
                "line_end": 1,
            }],
            {"src/session.py"},
            query_mode="code_behavior",
        )
        self.assertEqual((answer, paths), ("", []))

    def test_symbol_and_member_names_do_not_license_generic_behavior(self):
        answer, paths = validate_claim_sources(
            [{
                "text": (
                    "WebStandardStreamableHTTPServerTransport handles "
                    "incoming requests."
                ),
                "source_paths": ["server/transport.ts"],
            }],
            [{
                "file_path": "server/transport.ts",
                "text": (
                    "249: export class WebStandardStreamableHTTPServerTransport "
                    "implements Transport {\n"
                    "255: private _requestToStreamMapping = new Map();"
                ),
                "source_type": "licensed_source_slice",
                "symbol": "WebStandardStreamableHTTPServerTransport",
                "symbols": ["WebStandardStreamableHTTPServerTransport"],
                "line_start": 249,
                "line_end": 255,
                "evidence_direct": True,
            }],
            {"server/transport.ts"},
            query_mode="code_behavior",
        )
        self.assertEqual((answer, paths), ("", []))

    def test_helper_name_does_not_license_unread_guarantee_semantics(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "treeify uses node to prevent inherited property collisions.",
                "source_paths": ["errors.ts"],
            }],
            [{
                "file_path": "errors.ts",
                "text": "40: current = node(current.properties, key, () => ({ errors: [] }));",
                "source_type": "licensed_source_slice",
                "symbol": "treeify",
                "line_start": 40,
                "line_end": 40,
                "evidence_direct": True,
                "exact_symbol_match": True,
            }],
            {"errors.ts"},
            query_mode="code_behavior",
        )
        self.assertEqual((answer, paths), ("", []))

    def test_arabic_invocation_claim_binds_exact_relationship_line(self):
        bindings = {}
        answer, paths = validate_claim_sources(
            [{
                "text": (
                    "تستدعي `Transport.handleRequest` الدالة "
                    "`validateRequestHeaders` والدالة `handlePostRequest`."
                ),
                "source_paths": ["server/transport.ts"],
            }],
            [
                {
                    "file_path": "server/transport.ts",
                    "text": "249: export class Transport implements BaseTransport {}",
                    "source_type": "licensed_source_slice",
                    "symbol": "Transport",
                    "line_start": 249,
                    "line_end": 249,
                    "evidence_direct": True,
                },
                {
                    "file_path": "server/transport.ts",
                    "text": (
                        "Verified relationship: Transport.handleRequest invokes "
                        "Transport.validateRequestHeaders."
                    ),
                    "source_type": "verified_relationship",
                    "symbol": "Transport.handleRequest",
                    "relationship_target": "Transport.validateRequestHeaders",
                    "relationship_type": "invokes",
                    "line_start": 398,
                    "line_end": 398,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
                {
                    "file_path": "server/transport.ts",
                    "text": (
                        "Verified relationship: Transport.handleRequest invokes "
                        "Transport.handlePostRequest."
                    ),
                    "source_type": "verified_relationship",
                    "symbol": "Transport.handleRequest",
                    "relationship_target": "Transport.handlePostRequest",
                    "relationship_type": "invokes",
                    "line_start": 405,
                    "line_end": 405,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
            ],
            {"server/transport.ts"},
            evidence_bindings=bindings,
            query_mode="code_behavior",
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["server/transport.ts"])
        self.assertEqual(
            sorted(
                item["line_start"]
                for item in bindings["server/transport.ts"]["_bindings"]
            ),
            [398, 405],
        )

    def test_non_relationship_claim_binds_raw_slice_not_incidental_caller(self):
        bindings = {}
        answer, _ = validate_claim_sources(
            [{
                "text": "The ping function validates the request address.",
                "source_paths": ["api/views.py"],
            }],
            [
                {
                    "file_path": "api/views.py",
                    "text": "181: def ping(request):\n182: if not valid_ip(request.address):",
                    "source_type": "licensed_source_slice",
                    "symbol": "ping",
                    "line_start": 181,
                    "line_end": 182,
                    "evidence_direct": True,
                },
                {
                    "file_path": "api/views.py",
                    "text": "283: response = ping(request)",
                    "source_type": "verified_relationship",
                    "symbol": "ping_by_slug",
                    "relationship_target": "ping",
                    "relationship_type": "invokes",
                    "line_start": 283,
                    "line_end": 283,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
            ],
            {"api/views.py"},
            evidence_bindings=bindings,
            query_mode="code_behavior",
        )
        self.assertTrue(answer)
        self.assertEqual(bindings["api/views.py"]["line_start"], 181)

    def test_complete_implementation_slice_owns_broad_behavior_claim(self):
        bindings = {}
        answer, _ = validate_claim_sources(
            [{
                "text": "dispatch validates options and calls run with those options.",
                "source_paths": ["src/dispatch.ts"],
            }],
            [
                {
                    "file_path": "src/dispatch.ts",
                    "text": (
                        "10: export function dispatch(options) {\n"
                        "11: validate(options);\n"
                        "12: return run(options);\n"
                        "13: }"
                    ),
                    "source_type": "licensed_source_slice",
                    "symbol": "dispatch",
                    "matched_symbol": "dispatch",
                    "line_start": 10,
                    "line_end": 13,
                    "evidence_direct": True,
                    "exact_symbol_match": True,
                },
                {
                    "file_path": "src/dispatch.ts",
                    "text": "12: return run(options);",
                    "source_type": "verified_relationship",
                    "symbol": "dispatch",
                    "relationship_target": "run",
                    "relationship_type": "invokes",
                    "line_start": 12,
                    "line_end": 12,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
            ],
            {"src/dispatch.ts"},
            evidence_bindings=bindings,
            query_mode="code_behavior",
        )
        self.assertTrue(answer)
        self.assertEqual(bindings["src/dispatch.ts"]["source_type"], "licensed_source_slice")
        self.assertEqual(
            (bindings["src/dispatch.ts"]["line_start"], bindings["src/dispatch.ts"]["line_end"]),
            (10, 13),
        )

    def test_arabic_behavior_claim_can_bind_a_concrete_code_identifier(self):
        answer, paths = validate_claim_sources(
            [{
                "text": "تنشئ الدالة `DispatchContext` للسياق.",
                "source_paths": ["src/main.py"],
            }],
            [{
                "file_path": "src/main.py",
                "text": "20: ctx = DispatchContext(args=args)",
                "source_type": "licensed_source_slice",
                "symbol": "run_command",
                "matched_symbol": "run_command",
                "line_start": 20,
                "line_end": 20,
                "evidence_direct": True,
                "exact_symbol_match": True,
            }],
            {"src/main.py"},
            query_mode="code_behavior",
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["src/main.py"])

    def test_wrapper_choice_claim_requires_and_binds_both_call_edges(self):
        bindings = {}
        answer, _ = validate_claim_sources(
            [{
                "text": (
                    "patch_v2 chooses either _create_async_wrapper or "
                    "_create_sync_wrapper."
                ),
                "source_paths": ["core/patch.py"],
            }],
            [
                {
                    "file_path": "core/patch.py",
                    "text": "111: return _create_async_wrapper(func)",
                    "source_type": "verified_relationship",
                    "symbol": "patch_v2",
                    "relationship_target": "_create_async_wrapper",
                    "relationship_type": "invokes",
                    "line_start": 111,
                    "line_end": 111,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
                {
                    "file_path": "core/patch.py",
                    "text": "112: return _create_sync_wrapper(func)",
                    "source_type": "verified_relationship",
                    "symbol": "patch_v2",
                    "relationship_target": "_create_sync_wrapper",
                    "relationship_type": "invokes",
                    "line_start": 112,
                    "line_end": 112,
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "semantic_state": "semantically_verified",
                },
            ],
            {"core/patch.py"},
            evidence_bindings=bindings,
            query_mode="code_behavior",
        )
        self.assertTrue(answer)
        self.assertEqual(
            sorted(
                item["line_start"]
                for item in bindings["core/patch.py"]["_bindings"]
            ),
            [111, 112],
        )

    def test_locate_definition_routes_to_factual_lookup(self):
        route = route_query(
            "Locate the definition of `MemoryStore.get` and report its range.",
            {"litestar/stores/memory.py"},
        )
        self.assertEqual(route.mode, "factual_lookup")


if __name__ == "__main__":
    unittest.main()
