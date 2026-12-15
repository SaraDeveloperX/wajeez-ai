import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import HTTPException

from app.services import github_service


class PublicGitHubBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_cannot_read_private_or_unverified_tree(self):
        for metadata in (
            {"private": True, "canonical_owner": "owner", "canonical_repo": "repo"},
            {"canonical_owner": "owner", "canonical_repo": "repo"},
            {"private": False, "canonical_owner": "other", "canonical_repo": "repo"},
        ):
            with self.subTest(metadata=metadata), patch.dict(os.environ, {"GITHUB_TOKEN": "test-only-token"}), \
                    patch.object(github_service, "fetch_github_metadata", AsyncMock(return_value=metadata)), \
                    patch.object(github_service.httpx, "AsyncClient") as client:
                with self.assertRaises(HTTPException) as exc:
                    await github_service.fetch_file_tree("owner", "repo", "a" * 40)
                self.assertEqual(exc.exception.status_code, 404)
                client.assert_not_called()

    async def test_token_can_read_verified_public_tree(self):
        ref = "a" * 40
        response = httpx.Response(200, request=httpx.Request("GET", "https://api.github.com/"),
                                  json={"tree": [], "truncated": False})
        client = MagicMock()
        client.get = AsyncMock(return_value=response)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        metadata = {"private": False, "canonical_owner": "Owner", "canonical_repo": "Repo"}
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test-only-token"}), \
                patch.object(github_service, "fetch_github_metadata", AsyncMock(return_value=metadata)), \
                patch.object(github_service.httpx, "AsyncClient", return_value=client):
            result = await github_service.fetch_file_tree("owner", "repo", ref)
        self.assertEqual(result["commit_sha"], ref)
        self.assertEqual(client.get.call_args.kwargs["headers"]["Authorization"], "Bearer test-only-token")

    async def test_raw_content_never_uses_api_token(self):
        response = MagicMock()
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=False)
        response.status_code = 404
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.stream.return_value = response
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test-only-token"}), \
                patch.object(github_service.httpx, "AsyncClient", return_value=client):
            result = await github_service.fetch_file_content("owner", "repo", "main", "README.md")
        self.assertFalse(result["ok"])
        self.assertNotIn("Authorization", client.stream.call_args.kwargs["headers"])

    async def test_invalid_repository_and_traversal_rejected_before_network(self):
        with patch.object(github_service.httpx, "AsyncClient") as client:
            for owner, repo in (("../owner", "repo"), ("owner", ".."), ("owner", "other/repo")):
                with self.subTest(owner=owner, repo=repo), self.assertRaises(HTTPException):
                    await github_service.fetch_file_tree(owner, repo, "main")
            for path in ("../other.txt", "dir/../../README.md", "/README.md"):
                with self.subTest(path=path), self.assertRaises(HTTPException):
                    await github_service.fetch_file_content("owner", "repo", "main", path)
            client.assert_not_called()
