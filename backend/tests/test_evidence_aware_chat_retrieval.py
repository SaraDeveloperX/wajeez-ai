import unittest

from app.analyzers.evidence_aware_retrieval import (
    build_retrieval_scope,
    exact_verified_relationship_chunks,
    structured_evidence_chunks,
)
from app.analyzers.claim_grounding import (
    unsupported_existence_question,
    validate_claim_sources,
)
from app.analyzers.retrieval_grounding import (
    analysis_known_paths,
    classify_query_intent,
    exact_verified_lookup_chunks,
    intent_relevant_chunks,
    rerank_chunks,
    sanitize_answer,
    select_chunks,
)
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRequest


def professional_context(*, rag_status: str = "failed") -> dict:
    route_ref = {
        "path": "apps/web/src/route.ts",
        "symbol": "POST",
        "line": 12,
        "relationship": "invokes",
        "target": "checkout",
        "direct": True,
        "confidence": "high",
    }
    service_ref = {
        "path": "apps/web/src/checkout.ts",
        "symbol": "checkout",
        "line": 7,
        "direct": True,
        "confidence": "high",
    }
    return {
        "metadata": {"full_name": "owner/product", "language": "TypeScript"},
        "surface_selection": {
            "analysis_mode": "automatic",
            "selected_surface_id": "surface:web",
            "reason": "The user selected the verified web product surface.",
            "confidence": "high",
            "candidate_surfaces": [
                {
                    "surface_id": "surface:web",
                    "label": "Web product",
                    "product_role": "Web application",
                    "root": "apps/web",
                    "reason": "Verified deployable web application.",
                    "confidence": "high",
                    "verified_anchors": [
                        {
                            "path": "apps/web/src/route.ts",
                            "anchor_type": "route_handler",
                            "evidence": "package.json:exports",
                            "symbol": "POST",
                        }
                    ],
                },
                {
                    "surface_id": "surface:admin",
                    "label": "Admin tool",
                    "product_role": "Supporting application",
                    "root": "apps/admin",
                    "reason": "Separate supporting tool.",
                    "confidence": "high",
                    "verified_anchors": [
                        {
                            "path": "apps/admin/src/main.ts",
                            "anchor_type": "package_entry",
                            "evidence": "package.json:main",
                        }
                    ],
                },
            ],
        },
        "professional_analysis": {
            "project_brief": {
                "identity": "A product for processing verified checkout requests.",
                "behavior": "Accepts a checkout request and delegates to checkout logic.",
                "users_and_triggers": "HTTP clients trigger POST checkout.",
                "runtime_model": "A TypeScript web runtime.",
                "execution_model": "The route invokes the checkout service.",
                "confidence": "high",
                "evidence": [route_ref],
            },
            "capabilities": [],
            "important_files": [
                {
                    "path": "apps/web/src/route.ts",
                    "role": "route/API",
                    "why_it_matters": "Defines the public checkout handler.",
                    "important_symbols": ["POST"],
                    "components": ["route"],
                    "principal_flows": ["checkout-flow"],
                    "confidence": "high",
                    "evidence": [route_ref],
                }
            ],
            "reading_plan": [
                {
                    "order": 1,
                    "path": "apps/web/src/route.ts",
                    "why_now": "Start at the verified public route.",
                    "what_to_understand": "How POST dispatches checkout.",
                    "connects_to_next": ["apps/web/src/checkout.ts"],
                    "principal_flows": ["checkout-flow"],
                    "confidence": "high",
                    "evidence": [route_ref],
                }
            ],
            "architecture_summary": {
                "summary": "A route delegates to checkout logic.",
                "runtime_units": [
                    {
                        "id": "runtime:web",
                        "name": "Web runtime",
                        "type": "backend/API",
                        "responsibility": "Serve checkout requests.",
                        "entry_points": ["apps/web/src/route.ts"],
                        "confidence": "high",
                        "evidence": [route_ref],
                    }
                ],
                "components": [
                    {
                        "id": "component:checkout",
                        "name": "Checkout service",
                        "type": "service/domain",
                        "responsibility": "Process checkout.",
                        "files": ["apps/web/src/checkout.ts"],
                        "symbols": ["checkout"],
                        "confidence": "high",
                        "evidence": [service_ref],
                    }
                ],
                "interfaces": [],
                "principal_flows": [
                    {
                        "id": "checkout-flow",
                        "name": "POST checkout",
                        "type": "HTTP",
                        "steps": [
                            {
                                "id": "route",
                                "label": "POST route",
                                "file": "apps/web/src/route.ts",
                                "symbol": "POST",
                                "external": False,
                            },
                            {
                                "id": "service",
                                "label": "Checkout service",
                                "file": "apps/web/src/checkout.ts",
                                "symbol": "checkout",
                                "external": False,
                            },
                        ],
                        "transitions": [
                            {
                                "source": "route",
                                "target": "service",
                                "relationship": "invokes",
                                "direct": True,
                                "confidence": "high",
                                "evidence": [route_ref],
                            }
                        ],
                        "completeness": 1.0,
                        "confidence": "high",
                        "limitations": [],
                    }
                ],
                "confidence": "high",
                "evidence": [route_ref, service_ref],
            },
            "architecture_graph": {"nodes": [], "edges": [], "limitations": []},
            "technology_roles": [],
            "concerns": [],
            "confidence": "high",
            "limitations": [],
        },
        "important_files_content": [
            {
                "path": "apps/web/src/route.ts",
                "content_preview": "export async function POST() { return checkout(); }",
            },
            {
                "path": "apps/web/src/checkout.ts",
                "content_preview": "export function checkout() { return true; }",
            },
            {
                "path": "apps/admin/src/main.ts",
                "content_preview": "startAdminTool();",
            },
        ],
        "symbols": [
            {
                "name": "checkout",
                "kind": "function",
                "path": "apps/web/src/checkout.ts",
                "line": 7,
            }
        ],
        "file_tree": {
            "important_files": [
                "README.md",
                "apps/web/src/route.ts",
                "apps/web/src/checkout.ts",
                "apps/admin/src/main.ts",
            ]
        },
        "rag_indexing": {"status": rag_status, "indexed_chunks": 3},
    }


class EvidenceAwareRetrievalTests(unittest.TestCase):
    def test_selected_surface_scope_excludes_secondary_surface(self):
        context = professional_context()
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)

        self.assertIn("README.md", scope.allowed_paths)
        self.assertIn("apps/web/src/route.ts", scope.allowed_paths)
        self.assertIn("apps/web/src/checkout.ts", scope.allowed_paths)
        self.assertNotIn("apps/admin/src/main.ts", scope.allowed_paths)

    def test_root_surface_excludes_competing_nested_surface(self):
        context = professional_context()
        context["surface_selection"]["selected_surface_id"] = "surface:web"
        context["surface_selection"]["candidate_surfaces"][0]["root"] = "."
        context["surface_selection"]["candidate_surfaces"][1]["root"] = "apps/admin"
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)

        self.assertIn("apps/web/src/route.ts", scope.allowed_paths)
        self.assertNotIn("apps/admin/src/main.ts", scope.allowed_paths)

    def test_automatic_scope_cannot_be_widened_by_raw_preview(self):
        context = professional_context()
        context["surface_selection"] = {
            "analysis_mode": "automatic",
            "selected_surface_id": None,
            "candidate_surfaces": [],
        }
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)

        self.assertIn("apps/web/src/route.ts", scope.allowed_paths)
        self.assertNotIn("apps/admin/src/main.ts", scope.allowed_paths)

    def test_http_route_strings_are_not_treated_as_repository_paths(self):
        context = professional_context()
        context["professional_analysis"]["architecture_summary"]["interfaces"] = [{
            "name": "Checkout endpoint",
            "type": "HTTP route",
            "method": "POST",
            "path": "/api/checkout",
            "handler_file": "apps/web/src/route.ts",
            "handler_symbol": "POST",
            "evidence": context["professional_analysis"]["project_brief"]["evidence"],
        }]
        known = analysis_known_paths(context)
        self.assertIn("apps/web/src/route.ts", known)
        self.assertNotIn("api/checkout", known)

    def test_structured_flow_evidence_preserves_symbol_line_and_direction(self):
        context = professional_context()
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)
        chunks = structured_evidence_chunks(context, set(scope.allowed_paths))
        ranked = rerank_chunks(
            "How does the checkout request flow execute?",
            chunks,
            set(scope.allowed_paths),
            intent="execution_data_flow",
        )
        selected, _ = select_chunks(
            ranked,
            max_chunks=5,
            max_chars=15_000,
            minimum_score=0.25,
            intent="execution_data_flow",
        )

        relationship = next(
            item for item in selected
            if item.get("source_type") == "verified_relationship"
        )
        self.assertEqual(relationship["file_path"], "apps/web/src/route.ts")
        self.assertEqual(relationship["relationship_target_path"], "apps/web/src/checkout.ts")
        self.assertEqual(relationship["relationship_type"], "invokes")
        self.assertEqual(relationship["symbol"], "POST")
        self.assertEqual(relationship["line_start"], 12)
        self.assertEqual(relationship["semantic_state"], "semantically_verified")

    def test_legacy_context_remains_backward_compatible(self):
        context = {
            "file_tree": {"important_files": ["src/main.py", "src/helper.py"]}
        }
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)
        self.assertFalse(scope.scoped)
        self.assertEqual(set(scope.allowed_paths), known)

    def test_verified_auth_concern_satisfies_auth_existence_without_name_guessing(self):
        chunks = [{
            "file_path": "src/auth.ts",
            "source_type": "cross_cutting_concern",
            "text": "Verified authentication concern: session verification.",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
        }]
        self.assertFalse(
            unsupported_existence_question("Where is authentication?", chunks)
        )

    def test_question_intents_prefer_compact_professional_records(self):
        context = professional_context()
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)
        allowed = set(scope.allowed_paths)
        chunks = structured_evidence_chunks(context, allowed)
        cases = (
            ("What does this repository do?", "repository_identity"),
            ("Where should I start reading?", "reading_plan"),
            ("Where is `checkout` implemented?", "verified_symbol"),
            ("What are the main components and architecture?", "semantic_component"),
            ("How does the checkout request flow execute?", "verified_relationship"),
        )
        for question, expected_type in cases:
            intent = classify_query_intent(question, allowed)
            ranked = rerank_chunks(question, chunks, allowed, intent=intent)
            selected, _ = select_chunks(
                ranked,
                max_chunks=3,
                max_chars=15_000,
                minimum_score=0.25,
                intent=intent,
            )
            self.assertIn(
                expected_type,
                {item.get("source_type") for item in selected},
                question,
            )

    def test_explicit_symbol_lookup_precedes_incidental_semantic_keyword(self):
        self.assertEqual(
            classify_query_intent(
                "Where is BaseModel implemented?",
                {"package/main.py"},
            ),
            "exact_symbol",
        )
        self.assertEqual(
            classify_query_intent(
                "How does the public Pydantic API flow into validation runtime?",
                {"package/__init__.py"},
            ),
            "execution_data_flow",
        )

    def test_arabic_web_entry_question_uses_entry_point_intent(self):
        self.assertEqual(
            classify_query_intent(
                "\u0623\u064a\u0646 \u062a\u0648\u062c\u062f \u0646\u0642\u0637\u0629 \u0627\u0644\u062f\u062e\u0648\u0644 \u0627\u0644\u0645\u0648\u062b\u0642\u0629 \u0644\u0648\u0627\u062c\u0647\u0629 \u0627\u0644\u0648\u064a\u0628\u061f",
                {"apps/remix/app/entry.server.tsx"},
            ),
            "entry_point",
        )

    def test_exact_verified_lookup_uses_symbol_metadata_not_prose(self):
        chunks = [
            {
                "file_path": "package/main.py",
                "chunk_index": 1,
                "text": "Verified symbol BaseModel is defined here.",
                "symbol": "BaseModel",
                "structured_evidence": True,
            },
            {
                "file_path": "docs/models.md",
                "chunk_index": 2,
                "text": "The documentation mentions BaseModel.",
                "source_type": "documentation",
            },
        ]
        matches = exact_verified_lookup_chunks(
            "Where is BaseModel implemented?",
            chunks,
            {"package/main.py", "docs/models.md"},
        )
        self.assertEqual([item["file_path"] for item in matches], ["package/main.py"])
        self.assertTrue(matches[0]["exact_symbol_match"])

    def test_repository_identity_uses_root_orientation_source(self):
        context = professional_context()
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)
        chunks = structured_evidence_chunks(context, set(scope.allowed_paths))
        identity = next(
            item for item in chunks
            if item.get("source_type") == "repository_identity"
        )
        self.assertEqual(identity["file_path"], "README.md")
        answer, paths = validate_claim_sources(
            [{
                "text": "This product processes verified checkout requests.",
                "source_paths": [],
            }],
            [identity],
            set(scope.allowed_paths),
            intent="general_repository_purpose",
            context=context,
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["README.md"])

    def test_repository_identity_includes_explicit_root_manifest_description(self):
        context = professional_context()
        context["important_files_content"].append({
            "path": "pyproject.toml",
            "content_preview": (
                "[project]\nname = 'example-product'\n"
                "description = 'Verified data validation toolkit'\n"
            ),
        })
        context["file_tree"]["important_files"].append("pyproject.toml")
        chunks = structured_evidence_chunks(
            context,
            analysis_known_paths(context),
        )
        metadata = next(
            item for item in chunks
            if item.get("source_type") == "repository_identity"
            and item.get("file_path") == "pyproject.toml"
        )

        self.assertIn("name: example-product", metadata["text"])
        self.assertIn("Verified data validation toolkit", metadata["text"])

    def test_runtime_without_verified_entry_does_not_license_location_claim(self):
        context = professional_context()
        runtime = context["professional_analysis"]["architecture_summary"][
            "runtime_units"
        ][0]
        runtime["entry_points"] = []
        runtime["evidence"] = [{
            "path": "apps/web/src/checkout.ts",
            "symbol": "checkout",
            "line": 7,
            "direct": True,
            "confidence": "high",
        }]
        chunks = structured_evidence_chunks(
            context,
            analysis_known_paths(context),
        )

        self.assertFalse(any(
            item.get("source_type") == "runtime_unit" for item in chunks
        ))

    def test_onboarding_question_with_project_name_is_not_exact_symbol(self):
        self.assertEqual(
            classify_query_intent(
                "Where should I start to understand Click's command lifecycle?",
                {"src/click/__init__.py"},
            ),
            "setup_documentation",
        )

    def test_project_identity_question_is_not_displaced_by_uses_word(self):
        self.assertEqual(
            classify_query_intent(
                "What is this project and who uses its public API?",
                {"README.md", "pyproject.toml"},
            ),
            "general_repository_purpose",
        )

    def test_execution_work_question_uses_flow_retrieval(self):
        self.assertEqual(
            classify_query_intent(
                "How does checkout execution work in the selected surface?",
                {"apps/product/api.ts"},
            ),
            "execution_data_flow",
        )

    def test_cli_helper_is_not_request_routing_evidence(self):
        chunks = [{
            "file_path": "src/flask/cli.py",
            "text": "run_command invokes get_debug_flag.",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
        }]
        self.assertEqual(intent_relevant_chunks("routing", chunks), [])

    def test_english_limitation_is_not_mixed_into_arabic_answer(self):
        self.assertEqual(
            chat_module._validated_limitations(
                {"limitations": [
                    "I could not confirm an unrelated persistence step."
                ]},
                "أين يُعرَّف الصنف Master؟",
            ),
            [],
        )

    def test_verified_relationship_licenses_equivalent_wording_and_target_path(self):
        chunk = {
            "file_path": "apps/web/src/route.ts",
            "chunk_index": 1,
            "text": "POST invokes checkout.",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "invokes",
            "relationship_target_path": "apps/web/src/checkout.ts",
            "symbol": "POST",
        }
        claim = (
            "apps/web/src/route.ts calls apps/web/src/checkout.ts."
        )
        answer, paths = validate_claim_sources(
            [{"text": claim, "source_paths": ["apps/web/src/route.ts"]}],
            [chunk],
            {"apps/web/src/route.ts", "apps/web/src/checkout.ts"},
            intent="execution_data_flow",
        )
        self.assertEqual(answer, claim)
        self.assertEqual(paths, ["apps/web/src/route.ts"])
        cleaned, invalid = sanitize_answer(
            answer,
            known_paths={"apps/web/src/route.ts", "apps/web/src/checkout.ts"},
            source_paths=set(paths),
            licensed_paths={"apps/web/src/checkout.ts"},
        )
        self.assertEqual(cleaned, claim)
        self.assertEqual(invalid, [])

    def test_import_only_relationship_is_not_an_execution_flow(self):
        claim = "src/public.py imports src/config.py."
        answer, paths = validate_claim_sources(
            [{
                "text": claim,
                "source_paths": ["src/public.py", "src/config.py"],
            }],
            [{
                "file_path": "src/public.py",
                "text": "from src.config import Config",
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": "imports",
                "relationship_target_path": "src/config.py",
            }],
            {"src/public.py", "src/config.py"},
            intent="execution_data_flow",
        )

        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_verified_relationship_rejects_reversed_direction(self):
        chunk = {
            "file_path": "src/route.ts",
            "text": "route invokes service",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "invokes",
            "relationship_target_path": "src/service.ts",
        }
        answer, paths = validate_claim_sources(
            [{
                "text": "src/service.ts calls src/route.ts.",
                "source_paths": ["src/service.ts", "src/route.ts"],
            }],
            [chunk],
            {"src/route.ts", "src/service.ts"},
            intent="execution_data_flow",
        )
        self.assertEqual(answer, "")
        self.assertEqual(paths, [])

    def test_exact_file_relationship_uses_resolved_import_evidence(self):
        context = professional_context()
        context["import_relationships"] = [{
            "source": "apps/web/src/route.ts",
            "target": "apps/web/src/checkout.ts",
            "type": "internal_import",
            "raw_import": "./checkout",
        }]
        known = analysis_known_paths(context)
        scope = build_retrieval_scope(context, known)
        question = (
            "How do apps/web/src/route.ts and apps/web/src/checkout.ts relate?"
        )
        self.assertEqual(
            classify_query_intent(question, set(scope.allowed_paths)),
            "cross_file_relationship",
        )
        chunks = exact_verified_relationship_chunks(
            context,
            ["apps/web/src/route.ts", "apps/web/src/checkout.ts"],
            set(scope.allowed_paths),
        )
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["relationship_type"], "imports")
        self.assertEqual(
            chunks[0]["relationship_target_path"],
            "apps/web/src/checkout.ts",
        )


class EvidenceAwareChatIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.originals = {
            "_get_api_key": chat_module._get_api_key,
            "embed_texts": chat_module.embed_texts,
            "search_chunks": chat_module.search_chunks,
            "call_llm": chat_module.call_llm,
            "load_saved_analysis_context": chat_module.load_saved_analysis_context,
            "acquire_on_demand_evidence": chat_module.acquire_on_demand_evidence,
        }
        chat_module._get_api_key = lambda: "test-key"

        async def no_saved_context(**_kwargs):
            return None

        chat_module.load_saved_analysis_context = no_saved_context

    async def asyncTearDown(self):
        for key, value in self.originals.items():
            setattr(chat_module, key, value)

    async def test_structured_evidence_answers_when_indexing_is_unavailable(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_llm(system_prompt, user_prompt):
            self.assertEqual(system_prompt, chat_module.ARCHITECTURE_SYSTEM_PROMPT)
            self.assertIn("apps/web/src/route.ts:12-12", user_prompt)
            self.assertIn("invokes apps/web/src/checkout.ts", user_prompt)
            self.assertNotIn("apps/admin/src/main.ts", user_prompt)
            return {
                "answer": "apps/web/src/route.ts invokes apps/web/src/checkout.ts.",
                "supported": True,
                "source_paths": ["apps/web/src/route.ts"],
                "claims": [
                    {
                        "text": "apps/web/src/route.ts invokes apps/web/src/checkout.ts.",
                        "source_paths": ["apps/web/src/route.ts"],
                    }
                ],
            }

        chat_module.embed_texts = no_embed
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="How does the checkout request flow execute?",
                analysis_context=professional_context(),
            ),
            user_id=None,
        )

        self.assertEqual(response.mode, "analysis_context")
        self.assertEqual(response.grounding, "partial")
        self.assertEqual(response.sources[0].file_path, "apps/web/src/route.ts")
        self.assertEqual(response.sources[0].line_start, 12)
        self.assertFalse(any(
            "bounded file previews" in warning for warning in response.warnings
        ))

    async def test_exact_symbol_lookup_reaches_verified_definition_before_semantic_ranking(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_llm(_system_prompt, _user_prompt):
            self.fail(
                "A fully licensed exact symbol location must bypass synthesis"
            )

        context = professional_context()
        context["symbols"].append({
            "name": "BaseModel",
            "kind": "class",
            "path": "apps/web/src/model.ts",
            "line": 44,
        })
        context["important_files_content"].extend(
            {"path": f"apps/web/src/filler-{index}.ts", "content_preview": "export {};"}
            for index in range(10)
        )
        context["important_files_content"].append({
            "path": "apps/web/src/model.ts",
            "content_preview": "export class BaseModel {}",
        })
        chat_module.embed_texts = no_embed
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="Where is BaseModel implemented?",
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.grounding, "strong")
        self.assertEqual(
            response.answer,
            "`BaseModel` is defined in `apps/web/src/model.ts` at line 44.",
        )
        self.assertEqual(response.sources[0].file_path, "apps/web/src/model.ts")
        self.assertEqual(response.sources[0].symbol, "BaseModel")
        self.assertEqual(response.sources[0].line_start, 44)

    async def test_compound_symbol_synthesis_refusal_returns_verified_core(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def refusing_llm(_system_prompt, _user_prompt):
            return {
                "answer": chat_module.ARABIC_UNSUPPORTED_ANSWER,
                "supported": False,
                "source_paths": [],
                "claims": [],
                "limitations": ["The role was not verified."],
            }

        context = professional_context()
        context["symbols"].append({
            "name": "Master",
            "kind": "class",
            "path": "apps/web/src/master.py",
            "line": 19,
        })
        context["important_files_content"].append({
            "path": "apps/web/src/master.py",
            "content_preview": "class Master:\n    pass",
        })
        chat_module.embed_texts = no_embed
        chat_module.call_llm = refusing_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="أين يُعرَّف الصنف Master، وما دوره المثبت؟",
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])

    async def test_identity_claim_without_model_citation_is_licensed_to_readme(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_llm(_system_prompt, user_prompt):
            self.assertIn("Path: README.md", user_prompt)
            self.assertIn("Source type: repository_identity", user_prompt)
            return {
                "answer": "This product processes verified checkout requests.",
                "supported": True,
                "source_paths": [],
                "claims": [{
                    "text": "This product processes verified checkout requests.",
                    "source_paths": [],
                }],
            }

        chat_module.embed_texts = no_embed
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="What does this repository do?",
                analysis_context=professional_context(),
            ),
            user_id=None,
        )

        self.assertEqual(response.answer, chat_module.UNSUPPORTED_ANSWER)
        self.assertEqual(response.sources, [])

    async def test_exact_relationship_validation_uses_full_scoped_import_registry(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_llm(_system_prompt, user_prompt):
            self.assertIn(
                "Verified internal import: apps/web/src/route.ts imports "
                "apps/web/src/checkout.ts.",
                user_prompt,
            )
            return {
                "answer": (
                    "apps/web/src/route.ts imports apps/web/src/checkout.ts."
                ),
                "supported": True,
                "source_paths": [
                    "apps/web/src/route.ts",
                    "apps/web/src/checkout.ts",
                ],
                "claims": [{
                    "text": (
                        "apps/web/src/route.ts imports "
                        "apps/web/src/checkout.ts."
                    ),
                    "source_paths": [
                        "apps/web/src/route.ts",
                        "apps/web/src/checkout.ts",
                    ],
                }],
            }

        context = professional_context()
        context["import_relationships"] = [
            {
                "source": f"apps/web/src/unavailable-{index}.ts",
                "target": f"apps/web/src/other-{index}.ts",
                "type": "internal_import",
                "resolved": True,
            }
            for index in range(20)
        ] + [{
            "source": "apps/web/src/route.ts",
            "target": "apps/web/src/checkout.ts",
            "type": "internal_import",
            "raw_import": "./checkout",
            "resolved": True,
        }]
        chat_module.embed_texts = no_embed
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question=(
                    "How do apps/web/src/route.ts and "
                    "apps/web/src/checkout.ts relate?"
                ),
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])

    def test_source_line_prefers_most_specific_claimed_symbol(self):
        sources = chat_module._validated_sources(
            {
                "source_paths": ["lib/payments/stripe.ts"],
                "claims": [{
                    "text": (
                        "createCheckoutSession uses stripe to create the session."
                    ),
                    "source_paths": ["lib/payments/stripe.ts"],
                }],
            },
            [{
                "file_path": "lib/payments/stripe.ts",
                "chunk_index": 1,
                "text": "createCheckoutSession uses stripe.",
                "score": 0.7,
                "source_type": "implementation",
                "line_start": 1,
                "line_end": 20,
                "symbols": ["stripe", "createCheckoutSession"],
                "symbol_lines": {
                    "stripe": 9,
                    "createCheckoutSession": 13,
                },
            }],
            {"lib/payments/stripe.ts"},
        )

        self.assertEqual(sources[0].symbol, "createCheckoutSession")
        self.assertEqual(sources[0].line_start, 13)

    async def test_vector_results_cannot_leak_from_secondary_surface(self):
        captured = {}

        async def fake_embed(texts):
            return [[0.1, 0.2] for _ in texts]

        async def fake_search(**_kwargs):
            return [{
                "file_path": "apps/admin/src/main.ts",
                "chunk_index": 1,
                "text": "startAdminTool();",
                "score": 0.99,
            }]

        async def fake_llm(_system_prompt, user_prompt):
            captured["prompt"] = user_prompt
            return {
                "answer": "apps/web/src/route.ts invokes apps/web/src/checkout.ts.",
                "supported": True,
                "source_paths": ["apps/web/src/route.ts"],
                "claims": [
                    {
                        "text": "apps/web/src/route.ts invokes apps/web/src/checkout.ts.",
                        "source_paths": ["apps/web/src/route.ts"],
                    }
                ],
            }

        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = fake_search
        chat_module.call_llm = fake_llm
        context = professional_context(rag_status="completed")
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="How does the checkout request flow execute?",
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.mode, "analysis_context")
        self.assertNotIn("apps/admin/src/main.ts", captured["prompt"])
        self.assertTrue(all(
            source.file_path.startswith("apps/web/")
            for source in response.sources
        ))

    async def test_same_scope_preview_is_used_only_when_structured_evidence_is_insufficient(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_llm(_system_prompt, user_prompt):
            self.assertIn("Path: apps/web/src/notes.ts", user_prompt)
            self.assertIn("legacyOnly", user_prompt)
            return {
                "answer": "apps/web/src/notes.ts defines legacyOnly.",
                "supported": True,
                "source_paths": ["apps/web/src/notes.ts"],
                "claims": [{
                    "text": "apps/web/src/notes.ts defines legacyOnly.",
                    "source_paths": ["apps/web/src/notes.ts"],
                }],
            }

        context = professional_context()
        context["important_files_content"].append({
            "path": "apps/web/src/notes.ts",
            "content_preview": "export const legacyOnly = 'verified';",
        })
        chat_module.embed_texts = no_embed
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="What is implemented in apps/web/src/notes.ts?",
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])

    async def test_unsupported_question_fails_closed_with_professional_context(self):
        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def no_llm(_system_prompt, _user_prompt):
            self.fail("Unsupported repository claims must fail before synthesis")

        chat_module.embed_texts = no_embed
        chat_module.call_llm = no_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="Does this implement quantum biometric authentication?",
                analysis_context=professional_context(),
            ),
            user_id=None,
        )

        self.assertEqual(response.answer, chat_module.UNSUPPORTED_ANSWER)
        self.assertEqual(response.sources, [])
        self.assertEqual(response.confidence, "low")

    async def test_failed_architecture_closure_cannot_reuse_unrelated_saved_edge(self):
        from app.analyzers.on_demand_evidence import OnDemandEvidenceResult

        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def no_llm(_system_prompt, _user_prompt):
            self.fail("Failed architecture closure must stop before synthesis")

        async def no_closure(**_kwargs):
            return OnDemandEvidenceResult(
                status="no_verified_evidence",
                trigger_reason="verified_execution_anchor_missing",
            )

        chat_module.embed_texts = no_embed
        chat_module.call_llm = no_llm
        chat_module.acquire_on_demand_evidence = no_closure
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question=(
                    "How does a document-signing request move from a verified "
                    "public entry into the next internal component?"
                ),
                analysis_context=professional_context(),
            ),
            user_id=None,
        )

        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])

    async def test_missing_saved_symbol_uses_bounded_on_demand_evidence(self):
        from app.analyzers.on_demand_evidence import OnDemandEvidenceResult

        async def no_embed(_texts):
            self.fail("Indexing status should prevent vector retrieval")

        async def fake_acquire(**kwargs):
            self.assertEqual(kwargs["intent"], "exact_symbol")
            return OnDemandEvidenceResult(
                status="completed",
                trigger_reason="exact_symbol_missing",
                known_paths={"apps/web/src/LateModel.ts"},
                files_read=["apps/web/src/LateModel.ts"],
                bytes_read=51,
                chunks=[{
                    "file_path": "apps/web/src/LateModel.ts",
                    "chunk_index": 2_000_001,
                    "text": "Verified class definition LateModel.",
                    "score": 0.98,
                    "source_type": "verified_symbol",
                    "line_start": 14,
                    "line_end": 18,
                    "symbol": "LateModel",
                    "matched_symbol": "LateModel",
                    "structured_evidence": True,
                    "evidence_direct": True,
                    "evidence_confidence": "high",
                    "semantic_state": "semantically_verified",
                    "exact_symbol_match": True,
                    "on_demand_verified": True,
                }],
            )

        async def fake_llm(_system_prompt, user_prompt):
            self.assertIn("apps/web/src/LateModel.ts:14-18", user_prompt)
            return {
                "answer": "LateModel is defined in apps/web/src/LateModel.ts.",
                "supported": True,
                "source_paths": ["apps/web/src/LateModel.ts"],
                "claims": [{
                    "text": "LateModel is defined in apps/web/src/LateModel.ts.",
                    "source_paths": ["apps/web/src/LateModel.ts"],
                }],
            }

        context = professional_context()
        context["metadata"]["default_branch"] = "abc123"
        chat_module.embed_texts = no_embed
        chat_module.acquire_on_demand_evidence = fake_acquire
        chat_module.call_llm = fake_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="Where is `LateModel` implemented?",
                repository={"owner": "owner", "name": "product"},
                analysis_context=context,
            ),
            user_id=None,
        )

        self.assertEqual(response.sources[0].file_path, "apps/web/src/LateModel.ts")
        self.assertEqual(response.sources[0].line_start, 14)
        self.assertTrue(any(
            "bounded set of additional" in warning for warning in response.warnings
        ))

    def test_validated_source_uses_exact_claim_binding_not_same_path_neighbor(self):
        relationship = {
            "file_path": "src/transport.ts",
            "chunk_index": 2,
            "text": "Transport.send sends request to fetch.",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "external_api_call",
            "relationship_target": "fetch",
            "symbol": "Transport.send",
            "line_start": 73,
            "line_end": 73,
        }
        bindings = {"src/transport.ts": relationship}
        sources = chat_module._validated_sources(
            {
                "source_paths": ["src/transport.ts"],
                "claims": [{
                    "text": "Transport.send sends request to fetch.",
                    "source_paths": ["src/transport.ts"],
                }],
            },
            [{
                "file_path": "src/transport.ts",
                "chunk_index": 1,
                "text": "Transport class.",
                "source_type": "verified_symbol",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "symbol": "Transport",
                "line_start": 30,
                "line_end": 50,
            }, relationship],
            {"src/transport.ts"},
            bindings,
        )
        self.assertEqual(sources[0].line_start, 73)
        self.assertEqual(sources[0].symbol, "Transport.send")

    def test_validated_sources_keep_distinct_bound_lines_in_one_file(self):
        first = {
            "file_path": "src/runtime.ts",
            "chunk_index": 11,
            "text": "start invokes configure",
            "source_type": "verified_relationship",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "relationship_type": "invokes",
            "relationship_target": "configure",
            "symbol": "start",
            "line_start": 12,
            "line_end": 12,
        }
        second = {
            **first,
            "chunk_index": 12,
            "text": "configure invokes serve",
            "relationship_target": "serve",
            "symbol": "configure",
            "line_start": 24,
            "line_end": 24,
        }
        bindings = {
            "src/runtime.ts": {**first, "_bindings": [first, second]},
        }
        sources = chat_module._validated_sources(
            {
                "source_paths": ["src/runtime.ts"],
                "claims": [
                    {"text": "start invokes configure", "source_paths": ["src/runtime.ts"]},
                    {"text": "configure invokes serve", "source_paths": ["src/runtime.ts"]},
                ],
            },
            [first, second],
            {"src/runtime.ts"},
            bindings,
        )
        self.assertEqual([source.line_start for source in sources], [12, 24])


if __name__ == "__main__":
    unittest.main()
