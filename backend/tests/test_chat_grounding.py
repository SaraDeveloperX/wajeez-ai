import json
import unittest

from app.api import chat as chat_module
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.schemas.analyze_schema import ChatRequest


class ChatGroundingTests(unittest.IsolatedAsyncioTestCase):
    def test_parser_behavior_binding_excludes_same_named_other_owner(self):
        primary = {
            "file_path": "packages/a/run.ts",
            "source_type": "licensed_source_slice",
            "exact_symbol_match": True,
            "behavior_primary": True,
            "behavior_binding_id": "owner-a",
        }
        neighbor = {
            "file_path": "packages/a/helper.ts",
            "source_type": "verified_relationship",
            "behavior_binding_id": "owner-a",
        }
        unrelated = {
            "file_path": "packages/b/run.ts",
            "source_type": "licensed_source_slice",
            "exact_symbol_match": True,
            "behavior_binding_id": "owner-b",
        }
        self.assertEqual(
            chat_module._bound_code_behavior_chunks([primary, neighbor, unrelated]),
            [primary, neighbor],
        )

    def test_multiple_primary_behavior_bindings_fail_closed(self):
        chunks = [
            {
                "source_type": "licensed_source_slice",
                "exact_symbol_match": True,
                "behavior_primary": True,
                "behavior_binding_id": binding,
            }
            for binding in ("one", "two")
        ]
        self.assertEqual(chat_module._bound_code_behavior_chunks(chunks), [])

    async def asyncSetUp(self):
        self.originals = {
            "_get_api_key": chat_module._get_api_key,
            "embed_texts": chat_module.embed_texts,
            "search_chunks": chat_module.search_chunks,
            "call_llm": chat_module.call_llm,
        }
        chat_module._get_api_key = lambda: "test-key"

    async def asyncTearDown(self):
        for name, value in self.originals.items():
            setattr(chat_module, name, value)

    @staticmethod
    def analysis_context(rag_status: str = "completed") -> dict:
        return {
            "owner": "owner",
            "repo": "repo",
            "metadata": {
                "full_name": "owner/repo",
                "default_branch": "main",
            },
            "project_brief": {
                "what_it_does": "Handles authenticated requests.",
                "evidence_files": ["src/auth.py"],
            },
            "important_files_content": [
                {
                    "path": "src/auth.py",
                    "language_hint": "python",
                    "content_preview": "def authenticate(token): ...",
                }
            ],
            "rag_indexing": {
                "status": rag_status,
                "indexed_chunks": 2 if rag_status == "completed" else 0,
            },
            "ingestion_summary": {
                "total_files": 40,
                "selected_files_count": 10,
                "read_files_count": 8,
                "skipped_oversized_files_count": 1,
                "github_tree_truncated": False,
            },
        }

    async def test_rag_answer_uses_recent_history_and_validated_sources(self):
        captured: dict[str, str] = {}

        async def fake_embed(texts):
            captured["retrieval_query"] = texts[0]
            return [[0.1, 0.2]]

        async def fake_search(**kwargs):
            self.assertEqual(kwargs["repo_full_name"], "owner/repo")
            return [
                {
                    "file_path": "src/auth.py",
                    "chunk_index": 2,
                    "text": "def authenticate(token): return verify(token)",
                    "score": 0.72,
                },
                {
                    "file_path": "src/routes.py",
                    "chunk_index": 0,
                    "text": "from .auth import authenticate",
                    "score": 0.61,
                },
            ]

        async def fake_llm(system_prompt, user_prompt):
            self.fail("Unlicensed retrieval chunks must not reach synthesis")

        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = fake_search
        chat_module.call_llm = fake_llm

        history = [
            {"role": "user" if index % 2 == 0 else "assistant", "content": f"old-{index}"}
            for index in range(8)
        ]
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="How does it authenticate?",
                analysis_context=self.analysis_context(),
                recent_messages=history,
            ),
            user_id=None,
        )

        self.assertEqual(response.mode, "rag")
        self.assertEqual(response.confidence, "low")
        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])
        self.assertIn("old-6", captured["retrieval_query"])
        self.assertTrue(any("40-file" in warning for warning in response.warnings))
        self.assertTrue(any("too large" in warning for warning in response.warnings))

    async def test_verified_ambiguity_returns_before_any_model_or_retrieval_call(self):
        index = build_repository_code_index_from_contents(
            [
                {"path": "one/service.py", "content": "def run():\n    return 1\n"},
                {"path": "two/service.py", "content": "def run():\n    return 2\n"},
            ],
            known_paths={"one/service.py", "two/service.py"},
            repository="owner/repo",
            ref="commit",
            lazy_relationships=False,
        )

        async def unexpected_embed(_texts):
            self.fail("Clarification must return before retrieval")

        async def unexpected_llm(_system_prompt, _user_prompt):
            self.fail("Clarification must not call a model")

        chat_module.embed_texts = unexpected_embed
        chat_module.call_llm = unexpected_llm
        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="Where is `run` defined?",
                analysis_context={
                    "metadata": {"default_branch": "commit"},
                    "repository_code_index": index,
                    "surface_selection": {
                        "analysis_mode": "automatic",
                        "selected_surface_id": None,
                        "candidate_surfaces": [],
                    },
                },
            ),
            user_id=None,
        )

        self.assertEqual(response.mode, "clarification_required")
        self.assertEqual(response.sources, [])
        self.assertEqual(
            [(item.file_path, item.symbol) for item in response.clarification_candidates],
            [("one/service.py", "run"), ("two/service.py", "run")],
        )

    async def test_rag_unavailable_uses_bounded_analysis_preview(self):
        async def unexpected_embed(_texts):
            self.fail("Embedding should not run when the current analysis says RAG failed")

        async def fake_llm(system_prompt, user_prompt):
            self.fail("Unbound identity evidence must fail before synthesis")

        chat_module.embed_texts = unexpected_embed
        chat_module.call_llm = fake_llm

        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="What does this repository do?",
                analysis_context=self.analysis_context(rag_status="failed"),
            ),
            user_id=None,
        )

        self.assertEqual(response.sources, [])
        self.assertEqual(response.grounding, "insufficient")
        self.assertTrue(any("retrieval is unavailable" in warning for warning in response.warnings))

    async def test_indexing_skipped_uses_bounded_preview_without_retrieval(self):
        async def unexpected_embed(_texts):
            self.fail("Embedding should not run when initial indexing was skipped")

        async def unexpected_search(**_kwargs):
            self.fail("Pinecone search should not run when initial indexing was skipped")

        async def fake_llm(system_prompt, user_prompt):
            self.fail("Unbound identity evidence must fail before synthesis")

        chat_module.embed_texts = unexpected_embed
        chat_module.search_chunks = unexpected_search
        chat_module.call_llm = fake_llm

        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="What does this repository do?",
                analysis_context=self.analysis_context(
                    rag_status="indexing_skipped"
                ),
            ),
            user_id=None,
        )

        self.assertEqual(response.sources, [])
        self.assertEqual(response.grounding, "insufficient")
        self.assertTrue(
            any("retrieval is unavailable" in warning for warning in response.warnings)
        )

    async def test_outside_context_replaces_unsupported_answer(self):
        async def fake_embed(_texts):
            return [[0.1, 0.2]]

        async def fake_search(**_kwargs):
            return [
                {
                    "file_path": "README.md",
                    "chunk_index": 0,
                    "text": "Repository overview",
                    "score": 0.12,
                }
            ]

        async def fake_llm(_system_prompt, _user_prompt):
            return {
                "answer": "An unsupported guess.",
                "supported": False,
                "source_paths": ["README.md"],
            }

        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = fake_search
        chat_module.call_llm = fake_llm

        response = await chat_module.chat_with_repo(
            ChatRequest(
                question="What production incidents has this project had?",
                analysis_context=self.analysis_context(),
            ),
            user_id=None,
        )

        self.assertEqual(response.answer, chat_module.UNSUPPORTED_ANSWER)
        self.assertEqual(response.mode, "fallback")
        self.assertEqual(response.sources, [])
        self.assertTrue(any("No relevant indexed" in warning for warning in response.warnings))
        self.assertTrue(any("outside" in warning for warning in response.warnings))

    def test_compact_context_truncation_keeps_valid_json(self):
        text, truncated = chat_module._fit_compact_summary(
            {"project_brief": {"what_it_does": "x" * 100_000}}
        )

        self.assertTrue(truncated)
        self.assertLessEqual(len(text), chat_module.MAX_COMPACT_CONTEXT_CHARS)
        self.assertIsInstance(json.loads(text), dict)

    def test_request_without_history_remains_backward_compatible(self):
        request = ChatRequest(question="What does this do?", analysis_context={})
        self.assertEqual(request.recent_messages, [])

    def test_standalone_retrieval_query_is_not_diluted_by_history(self):
        question = "What text is shown in the repository README?"
        history = [
            {"role": "user", "content": "An unrelated earlier topic"},
            {"role": "assistant", "content": "An unrelated earlier answer"},
        ]

        self.assertEqual(chat_module._retrieval_query(question, history), question)


if __name__ == "__main__":
    unittest.main()
