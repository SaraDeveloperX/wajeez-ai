"""Ask evidence handoff contracts independent of vector availability."""

import unittest
from unittest.mock import patch

from app.api import chat
from app.schemas.analyze_schema import ChatRequest


class AskBundleChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_context_id_fails_before_retrieval(self):
        calls = {"embed": 0, "llm": 0}

        async def embed(_queries):
            calls["embed"] += 1
            return []

        async def llm(_system, _prompt):
            calls["llm"] += 1
            return {"supported": False}

        request = ChatRequest(
            question="What is the role of WorkflowEngine?",
            repository={"owner": "example", "name": "library"},
            analysis_context_id="missing-bound-analysis",
            analysis_context={
                "repository": {"owner": "example", "name": "library"},
                "repository_code_index": {
                    "descriptor": True,
                    "repository": "example/library",
                    "ref": "1" * 40,
                },
            },
        )
        with patch.object(chat, "embed_texts", embed), patch.object(chat, "call_llm", llm):
            response = await chat.chat_with_repo(request, user_id=None)

        self.assertEqual(response.sources, [])
        self.assertEqual(response.grounding, "insufficient")
        self.assertEqual(calls, {"embed": 0, "llm": 0})
        self.assertTrue(any("analysis evidence" in item.lower() for item in response.warnings))


if __name__ == "__main__":
    unittest.main()
