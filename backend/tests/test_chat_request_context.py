import unittest
from unittest.mock import AsyncMock, patch

from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRequest


class ChatRequestContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_context_cannot_replace_current_commit_or_surface(self):
        current = {
            "repository_code_index": {"descriptor": True, "repository": "owner/repo", "ref": "a" * 40},
            "surface_selection": {"analysis_mode": "selected_surface", "selected_surface_id": "api"},
        }
        for saved in (
            {**current, "surface_selection": {"selected_surface_id": "web"}},
            {**current, "repository_code_index": {"descriptor": True, "repository": "owner/repo", "ref": "b" * 40}},
        ):
            captured = []
            def stop_at_scope(context):
                captured.append(context)
                raise RuntimeError("scope captured")
            with patch.object(chat_module, "load_saved_analysis_context", AsyncMock(return_value=saved)), patch.object(
                chat_module, "analysis_known_paths", side_effect=stop_at_scope
            ):
                with self.assertRaisesRegex(RuntimeError, "scope captured"):
                    await chat_module.chat_with_repo(ChatRequest(
                        question="Where is choose defined?",
                        repository={"owner": "owner", "name": "repo", "full_name": "owner/repo"},
                        analysis_context=current,
                    ), user_id="user-1")
            self.assertEqual(captured[0]["repository_code_index"], current["repository_code_index"])
            self.assertEqual(captured[0]["surface_selection"], current["surface_selection"])

    def test_full_results_are_compacted_before_byte_enforcement(self):
        context = {
            "repository": {"owner": "owner", "name": "repo"},
            "project_overview": {"summary": "Small summary"},
            "graph_json": {
                "nodes": [{"content": "x" * 250_000} for _ in range(20)],
                "edges": [],
            },
            "appendix": {"raw": "y" * 250_000},
        }

        compact, _truncated = chat_module._compact_context_dict(context)

        self.assertEqual(compact["project_overview"]["summary"], "Small summary")
        self.assertNotIn("appendix", compact)
        self.assertLess(chat_module._analysis_context_size_bytes(compact), 2_000)

    async def test_saved_context_is_loaded_by_repository_identifier(self):
        captured: dict[str, str] = {}
        original_loader = chat_module.load_saved_analysis_context
        original_key = chat_module._get_api_key
        original_embed = chat_module.embed_texts
        original_llm = chat_module.call_llm

        async def fake_saved_context(**kwargs):
            self.assertEqual(kwargs["user_id"], "user-1")
            self.assertEqual(kwargs["owner"], "owner")
            self.assertEqual(kwargs["repo"], "repo")
            return {
                "owner": "owner",
                "repo": "repo",
                "metadata": {"full_name": "owner/repo"},
                "project_brief": {
                    "what_it_does": "Handles authenticated requests.",
                    "evidence_files": ["src/auth.py"],
                },
                "rag_indexing": {"status": "failed", "indexed_chunks": 0},
            }

        async def unexpected_embed(_texts):
            self.fail("RAG should not run when saved context says indexing failed")

        async def fake_llm(_system_prompt, user_prompt):
            self.fail("Unbound saved identity prose must fail before synthesis")

        chat_module.load_saved_analysis_context = fake_saved_context
        chat_module._get_api_key = lambda: "test-key"
        chat_module.embed_texts = unexpected_embed
        chat_module.call_llm = fake_llm
        try:
            response = await chat_module.chat_with_repo(
                ChatRequest(
                    question="What does this repository do?",
                    repository={
                        "owner": "owner",
                        "name": "repo",
                        "full_name": "owner/repo",
                    },
                    analysis_context={
                        "project_overview": {"summary": "client fallback"}
                    },
                ),
                user_id="user-1",
            )
        finally:
            chat_module.load_saved_analysis_context = original_loader
            chat_module._get_api_key = original_key
            chat_module.embed_texts = original_embed
            chat_module.call_llm = original_llm

        self.assertEqual(response.mode, "fallback")
        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(response.sources, [])
        self.assertNotIn("user_prompt", captured)


if __name__ == "__main__":
    unittest.main()
