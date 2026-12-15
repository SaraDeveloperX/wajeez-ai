import asyncio
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from app.api import analyze as analyze_module
from app.schemas.analyze_schema import AnalyzeRequest
from app.services import embedding_service


class InitialIndexingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_flag = os.environ.get("ENABLE_INITIAL_INDEXING")

    def tearDown(self):
        if self.original_flag is None:
            os.environ.pop("ENABLE_INITIAL_INDEXING", None)
        else:
            os.environ["ENABLE_INITIAL_INDEXING"] = self.original_flag

    async def test_initial_analysis_skips_indexing_by_default(self):
        os.environ["ENABLE_INITIAL_INDEXING"] = "false"

        with (
            patch.object(analyze_module, "build_chunks") as build_chunks,
            patch.object(
                analyze_module,
                "embed_texts",
                new=AsyncMock(),
            ) as embed_texts,
            patch.object(
                analyze_module,
                "delete_repo_chunks",
                new=AsyncMock(),
            ) as delete_chunks,
            patch.object(
                analyze_module,
                "upsert_chunks",
                new=AsyncMock(),
            ) as upsert_chunks,
        ):
            result = await analyze_module._run_initial_indexing(
                "owner",
                "repo",
                [{"path": "README.md", "content": "Repository overview"}],
            )

        self.assertEqual(result.status, "indexing_skipped")
        self.assertFalse(result.enabled)
        self.assertEqual(result.indexed_chunks, 0)
        self.assertEqual(
            result.reason,
            "File indexing was skipped for this analysis.",
        )
        build_chunks.assert_not_called()
        embed_texts.assert_not_awaited()
        delete_chunks.assert_not_awaited()
        upsert_chunks.assert_not_awaited()

    async def test_enabling_indexing_runs_bounded_indexing_path(self):
        os.environ["ENABLE_INITIAL_INDEXING"] = "true"
        chunks = [
            {"text": "first", "file_path": "a.py", "chunk_index": 0},
            {"text": "second", "file_path": "b.py", "chunk_index": 0},
        ]
        embeddings = [[0.1], [0.2]]

        with (
            patch.object(analyze_module, "build_chunks", return_value=chunks),
            patch.object(analyze_module, "_rag_env_missing", return_value=[]),
            patch.object(
                analyze_module,
                "embed_texts",
                new=AsyncMock(return_value=embeddings),
            ) as embed_texts,
            patch.object(
                analyze_module,
                "delete_repo_chunks",
                new=AsyncMock(return_value=True),
            ) as delete_chunks,
            patch.object(
                analyze_module,
                "upsert_chunks",
                new=AsyncMock(return_value=2),
            ) as upsert_chunks,
        ):
            result = await analyze_module._run_initial_indexing(
                "owner",
                "repo",
                [{"path": "README.md", "content": "Repository overview"}],
            )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.indexed_chunks, 2)
        embed_texts.assert_awaited_once_with(["first", "second"])
        delete_chunks.assert_awaited_once_with("owner/repo")
        upsert_chunks.assert_awaited_once_with(chunks, embeddings)


class AnalysisTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_returns_safe_controlled_error(self):
        original_timeout = os.environ.get("ANALYSIS_TIMEOUT_SECONDS")
        os.environ["ANALYSIS_TIMEOUT_SECONDS"] = "0.01"

        async def slow_workflow(body, user_id):
            del body, user_id
            await asyncio.sleep(1)

        try:
            with patch.object(
                analyze_module,
                "_analyze_repo_workflow",
                side_effect=slow_workflow,
            ):
                with self.assertRaises(HTTPException) as raised:
                    await analyze_module.analyze_repo(
                        AnalyzeRequest(
                            github_url="https://github.com/owner/repo"
                        ),
                        user_id=None,
                    )
        finally:
            if original_timeout is None:
                os.environ.pop("ANALYSIS_TIMEOUT_SECONDS", None)
            else:
                os.environ["ANALYSIS_TIMEOUT_SECONDS"] = original_timeout

        self.assertEqual(raised.exception.status_code, 504)
        self.assertEqual(
            raised.exception.detail,
            analyze_module.ANALYSIS_TIMEOUT_DETAIL,
        )
        self.assertNotIn("TimeoutError", raised.exception.detail)


class FakeEmbeddingResponse:
    def __init__(self, batch_size: int):
        self.batch_size = batch_size

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "data": [
                {"index": index, "embedding": [float(index)]}
                for index in range(self.batch_size)
            ]
        }


class FakeEmbeddingClient:
    def __init__(self):
        self.batch_sizes: list[int] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def post(self, url, headers, json):
        del url, headers
        batch_size = len(json["input"])
        self.batch_sizes.append(batch_size)
        return FakeEmbeddingResponse(batch_size)


class EmbeddingBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_embedding_requests_are_capped_at_hard_batch_limit(self):
        original_key = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-key"
        client = FakeEmbeddingClient()

        try:
            with patch.object(
                embedding_service.httpx,
                "AsyncClient",
                return_value=client,
            ) as client_factory:
                result = await embedding_service.embed_texts(
                    [f"text-{index}" for index in range(130)]
                )
        finally:
            if original_key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = original_key

        self.assertEqual(client.batch_sizes, [64, 64, 2])
        self.assertEqual(len(result), 130)
        self.assertTrue(
            all(
                size <= embedding_service.MAX_EMBEDDING_BATCH_SIZE
                for size in client.batch_sizes
            )
        )
        client_factory.assert_called_once_with(
            timeout=embedding_service.EMBEDDING_REQUEST_TIMEOUT_SECONDS
        )


if __name__ == "__main__":
    unittest.main()
