import json
import logging
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import select_priority_files
from app.api import analyze as analyze_module
from app.schemas.analyze_schema import AnalyzeRequest, FileTreeSummary
from app.services import github_service


class LargeRepositoryFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_repository_returns_bounded_useful_analysis(self):
        tree = [
            {"path": "README.md", "type": "blob"},
            {"path": "package.json", "type": "blob"},
            {"path": "pnpm-workspace.yaml", "type": "blob"},
            {"path": "packages/react/index.js", "type": "blob"},
            {"path": "packages/react/src/ReactClient.js", "type": "blob"},
            {"path": "packages/react-dom/index.js", "type": "blob"},
            {"path": "docs/architecture.md", "type": "blob"},
            {"path": "examples/basic/index.js", "type": "blob"},
        ]
        tree.extend(
            {"path": f"packages/pkg-{index}/src/file-{index}.js", "type": "blob"}
            for index in range(1100)
        )
        tree.extend(
            {"path": f"vendor/generated-{index}.min.js", "type": "blob"}
            for index in range(100)
        )

        async def fake_metadata(owner, repo):
            self.assertEqual((owner, repo), ("facebook", "react"))
            return {
                "name": "react",
                "full_name": "react/react",
                "description": "A UI library",
                "language": "JavaScript",
                "private": False,
                "default_branch": "main",
                "canonical_owner": "react",
                "canonical_repo": "react",
                "redirect_count": 1,
            }

        async def fake_tree(owner, repo, branch):
            self.assertEqual((owner, repo, branch), ("react", "react", "main"))
            return {"tree": tree, "truncated": False}

        async def fake_read(owner, repo, branch, important_files, **selection_context):
            self.assertIn("candidate_files", selection_context)
            self.assertIn("folders", selection_context)
            self.assertEqual((owner, repo, branch), ("react", "react", "main"))
            selected = important_files[:6]
            files = [
                {
                    "path": path,
                    "size": 50,
                    "language_hint": "javascript",
                    "content_preview": "export const value = true;",
                    "content": "export const value = true;",
                }
                for path in selected
            ]
            return {"selected_paths": selected, "files": files, "skipped": []}

        with (
            patch.object(analyze_module, "fetch_github_metadata", side_effect=fake_metadata),
            patch.object(analyze_module, "fetch_file_tree", side_effect=fake_tree),
            patch.object(analyze_module, "read_important_files", side_effect=fake_read),
            patch.object(
                analyze_module,
                "build_repository_code_index",
                new=AsyncMock(return_value={"metrics": {}, "files": [], "symbols": [], "relationships": []}),
            ),
            patch.object(analyze_module, "run_ai_analysis", new=AsyncMock(return_value=None)),
        ):
            result = await analyze_module.analyze_repo(
                AnalyzeRequest(github_url="https://github.com/facebook/react"),
                user_id=None,
            )

        self.assertEqual(result.analysis_mode, "automatic")
        self.assertEqual(result.repository_size_mode, "large_repo")
        self.assertEqual((result.owner, result.repo), ("react", "react"))
        self.assertEqual(result.tree_count, len(tree))
        self.assertLessEqual(result.selected_files_count, 30)
        self.assertEqual(result.read_files_count, result.selected_files_count)
        self.assertEqual(result.skipped_files_count, 0)
        self.assertEqual(result.ingestion_summary.analysis_mode, "large_repo")
        self.assertEqual(result.coverage_notes[0], analyze_module.COVERAGE_NOTE)
        self.assertEqual(result.coverage_notes[1], analyze_module.COVERAGE_SECONDARY_NOTE)
        self.assertIsNotNone(result.ai_analysis)
        self.assertIn(
            "Available repository evidence is limited",
            result.ai_analysis.architecture_summary,
        )
        self.assertTrue(result.project_brief.what_it_does)
        rendered_copy = " ".join(result.coverage_notes + result.warnings).lower()
        self.assertNotIn("partial analysis", rendered_copy)
        self.assertNotIn("this is a large repository", rendered_copy)
        self.assertIn("prioritized first-pass", rendered_copy)

    def test_large_tree_classification_and_priorities_are_bounded(self):
        tree = [
            {"path": "README.md", "type": "blob"},
            {"path": "package.json", "type": "blob"},
            {"path": "packages/react/index.js", "type": "blob"},
            {"path": "packages/react-dom/index.js", "type": "blob"},
        ] + [
            {"path": f"packages/pkg-{index}/src/file.js", "type": "blob"}
            for index in range(1200)
        ]
        tree += [
            {"path": "package-lock.json", "type": "blob"},
            {"path": "dist/bundle.min.js", "type": "blob"},
            {"path": "assets/logo.png", "type": "blob"},
        ]

        summary = FileTreeSummary(**filter_tree(tree))

        self.assertEqual(analyze_module._analysis_mode(summary, False), "large_repo")
        self.assertLessEqual(len(summary.important_files), 120)
        self.assertIn("README.md", summary.important_files)
        self.assertNotIn("packages/react/index.js", summary.important_files)
        self.assertNotIn("package-lock.json", summary.important_files)
        self.assertNotIn("dist/bundle.min.js", summary.important_files)
        self.assertNotIn("assets/logo.png", summary.important_files)


    def test_priority_selection_balances_architecture_roles(self):
        high_value = [
            "README.md",
            "package.json",
            *[f"services/service-{index}.py" for index in range(28)],
        ]
        lower_value_areas = [
            f"packages/pkg-{index}/src/file.js" for index in range(12)
        ]

        selected = select_priority_files(
            lower_value_areas + high_value,
            candidate_files=lower_value_areas + high_value,
        )

        self.assertLessEqual(len(selected), 30)
        self.assertEqual(selected[:2], ["README.md", "package.json"])
        self.assertTrue(any(path.startswith("services/") for path in selected))
        self.assertTrue(any(path.startswith("packages/") for path in selected))

class SafeAnalysisLoggingTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _payloads(output: list[str]) -> list[dict]:
        return [
            json.loads(item.split("analysis_event ", 1)[1])
            for item in output
            if "analysis_event " in item
        ]

    def test_analysis_logger_writes_info_events_to_dedicated_handler(self):
        handlers = [
            handler
            for handler in analyze_module.logger.handlers
            if getattr(handler, "_wajeez_analysis_handler", False)
        ]

        self.assertEqual(analyze_module.logger.level, logging.INFO)
        self.assertFalse(analyze_module.logger.propagate)
        self.assertEqual(len(handlers), 1)
        self.assertEqual(handlers[0].level, logging.INFO)

    def test_structured_log_whitelists_fields_and_drops_secrets(self):
        secret = "sk-secret-value"
        with self.assertLogs(analyze_module.logger, level=logging.INFO) as captured:
            analyze_module._log_analysis_event(
                "file_reading",
                owner="facebook",
                repo="react",
                selected_files_count=30,
                api_key=secret,
                request_headers={"Authorization": secret},
                file_contents=secret,
            )

        output = " ".join(captured.output)
        self.assertIn('"stage":"file_reading"', output)
        self.assertIn('"owner":"facebook"', output)
        self.assertNotIn(secret, output)
        self.assertNotIn("api_key", output)
        self.assertNotIn("request_headers", output)
        self.assertNotIn("file_contents", output)

    def test_stage_logs_started_and_failed_with_same_request_id(self):
        tokens = analyze_module._start_request_context()
        try:
            with self.assertLogs(
                analyze_module.logger,
                level=logging.INFO,
            ) as captured:
                with self.assertRaises(RuntimeError):
                    with analyze_module._analysis_stage(
                        "file_reading",
                        "facebook",
                        "react",
                    ):
                        raise RuntimeError("sk-secret-stage-error")
        finally:
            analyze_module._reset_request_context(tokens)

        payloads = self._payloads(captured.output)
        self.assertEqual([item["event"] for item in payloads], ["started", "failed"])
        self.assertEqual(payloads[0]["request_id"], payloads[1]["request_id"])
        self.assertEqual(payloads[1]["error_type"], "RuntimeError")
        self.assertNotIn("sk-secret-stage-error", " ".join(captured.output))

    def test_github_error_fields_reach_correlated_analysis_stage_log(self):
        error = github_service.GitHubAPIError(
            status_code=503,
            detail="GitHub API rate limit reached. Please try again later.",
            error_type="GitHubRateLimitError",
            safe_log_fields={
                "endpoint_type": "repository_metadata",
                "upstream_status_code": 403,
                "rate_limit_remaining": "0",
                "authenticated": True,
            },
        )
        tokens = analyze_module._start_request_context()
        try:
            with self.assertLogs(
                analyze_module.logger,
                level=logging.INFO,
            ) as captured:
                with self.assertRaises(github_service.GitHubAPIError):
                    with analyze_module._analysis_stage(
                        "github_metadata_fetch",
                        "facebook",
                        "react",
                    ):
                        raise error
        finally:
            analyze_module._reset_request_context(tokens)

        payload = self._payloads(captured.output)[-1]
        self.assertEqual(payload["event"], "failed")
        self.assertEqual(payload["error_type"], "GitHubRateLimitError")
        self.assertEqual(payload["endpoint_type"], "repository_metadata")
        self.assertEqual(payload["upstream_status_code"], 403)
        self.assertEqual(payload["rate_limit_remaining"], "0")
        self.assertTrue(payload["authenticated"])

    async def test_unexpected_failure_returns_safe_generic_error(self):
        with patch.object(
            analyze_module,
            "_analyze_repo_workflow",
            new=AsyncMock(side_effect=RuntimeError("sk-secret-value")),
        ):
            with self.assertLogs(analyze_module.logger, level=logging.INFO) as captured:
                with self.assertRaises(HTTPException) as raised:
                    await analyze_module.analyze_repo(
                        AnalyzeRequest(github_url="https://github.com/facebook/react"),
                        user_id=None,
                    )

        self.assertEqual(raised.exception.status_code, 500)
        self.assertEqual(
            raised.exception.detail,
            analyze_module.GENERIC_ANALYSIS_ERROR_DETAIL,
        )
        output = " ".join(captured.output)
        payloads = self._payloads(captured.output)
        self.assertNotIn("sk-secret-value", output)
        self.assertEqual(payloads[0]["stage"], "request_received")
        self.assertEqual(payloads[0]["event"], "started")
        self.assertTrue(payloads[0]["request_id"])
        self.assertEqual(payloads[-1]["event"], "failed")
        self.assertEqual(payloads[-1]["error_type"], "RuntimeError")
        self.assertEqual(
            payloads[0]["request_id"],
            payloads[-1]["request_id"],
        )


class FakeGithubClient:
    def __init__(
        self,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        error: Exception | None = None,
    ):
        self.request = httpx.Request(
            "GET",
            "https://api.github.com/repos/owner/repo",
        )
        self.response = httpx.Response(
            status_code,
            headers=headers,
            json={},
            request=self.request,
        )
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def get(self, url, headers):
        if self.error is not None:
            raise self.error
        return self.response


def github_response(
    status_code: int,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers=headers,
        json=payload or {},
        request=httpx.Request("GET", url),
    )


class SequencedGithubClient:
    def __init__(self, responses: list[httpx.Response]):
        self.responses = list(responses)
        self.requested_urls: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def get(self, url, headers):
        self.requested_urls.append(url)
        if not self.responses:
            raise AssertionError("Unexpected extra GitHub request")
        return self.responses.pop(0)


class GithubRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_supported_redirects_use_canonical_repository_identity(self):
        original_url = "https://api.github.com/repos/facebook/react"
        canonical_url = "https://api.github.com/repos/react/react"

        for redirect_status in (301, 302, 307, 308):
            with self.subTest(redirect_status=redirect_status):
                client = SequencedGithubClient(
                    [
                        github_response(
                            redirect_status,
                            original_url,
                            headers={"location": canonical_url},
                        ),
                        github_response(
                            200,
                            canonical_url,
                            payload={
                                "name": "react",
                                "full_name": "react/react",
                                "default_branch": "main",
                            },
                        ),
                    ]
                )
                secret = "github-secret-redirect-value"
                with (
                    patch.dict(os.environ, {"GITHUB_TOKEN": secret}),
                    patch.object(
                        github_service.httpx,
                        "AsyncClient",
                        return_value=client,
                    ),
                    self.assertLogs(
                        github_service.logger,
                        level="INFO",
                    ) as captured,
                ):
                    result = await github_service.fetch_github_metadata(
                        "facebook",
                        "react",
                    )

                self.assertEqual(client.requested_urls, [original_url, canonical_url])
                self.assertEqual(result["full_name"], "react/react")
                self.assertEqual(result["canonical_owner"], "react")
                self.assertEqual(result["canonical_repo"], "react")
                self.assertEqual(result["redirect_count"], 1)
                output = " ".join(captured.output)
                self.assertIn('"redirect_count":1', output)
                self.assertIn('"original_owner":"facebook"', output)
                self.assertIn('"canonical_owner":"react"', output)
                self.assertIn(f'"upstream_status_code":{redirect_status}', output)
                self.assertNotIn(secret, output)
                self.assertNotIn("Authorization", output)
                self.assertNotIn("location", output.lower())

    async def test_normal_repository_metadata_request_does_not_redirect(self):
        url = "https://api.github.com/repos/octocat/Hello-World"
        client = SequencedGithubClient(
            [
                github_response(
                    200,
                    url,
                    payload={
                        "name": "Hello-World",
                        "full_name": "octocat/Hello-World",
                        "default_branch": "master",
                    },
                )
            ]
        )
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=client,
        ):
            result = await github_service.fetch_github_metadata(
                "octocat",
                "Hello-World",
            )

        self.assertEqual(client.requested_urls, [url])
        self.assertEqual(result["canonical_owner"], "octocat")
        self.assertEqual(result["canonical_repo"], "Hello-World")
        self.assertEqual(result["redirect_count"], 0)

    async def test_redirect_loop_returns_safe_502(self):
        original_url = "https://api.github.com/repos/facebook/react"
        canonical_url = "https://api.github.com/repos/react/react"
        client = SequencedGithubClient(
            [
                github_response(
                    301,
                    original_url,
                    headers={"location": canonical_url},
                ),
                github_response(
                    301,
                    canonical_url,
                    headers={"location": original_url},
                ),
            ]
        )
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=client,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("facebook", "react")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("redirect loop", raised.exception.detail)

    async def test_more_than_three_redirects_returns_safe_502(self):
        urls = [
            "https://api.github.com/repos/owner/repo",
            "https://api.github.com/repos/owner/repo-1",
            "https://api.github.com/repos/owner/repo-2",
            "https://api.github.com/repos/owner/repo-3",
            "https://api.github.com/repos/owner/repo-4",
        ]
        client = SequencedGithubClient(
            [
                github_response(
                    status,
                    urls[index],
                    headers={"location": urls[index + 1]},
                )
                for index, status in enumerate((301, 302, 307, 308))
            ]
        )
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=client,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("too many", raised.exception.detail)
        self.assertEqual(len(client.requested_urls), 4)

    async def test_redirect_to_unapproved_host_returns_safe_502(self):
        original_url = "https://api.github.com/repos/facebook/react"
        client = SequencedGithubClient(
            [
                github_response(
                    301,
                    original_url,
                    headers={"location": "https://example.com/repos/react/react"},
                )
            ]
        )
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=client,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("facebook", "react")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("invalid repository redirect", raised.exception.detail)

    async def test_missing_redirect_location_returns_safe_502(self):
        original_url = "https://api.github.com/repos/facebook/react"
        client = SequencedGithubClient(
            [github_response(301, original_url)]
        )
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=client,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("facebook", "react")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("invalid repository redirect", raised.exception.detail)


class GithubFailureMappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_repo_not_found_is_safe_404(self):
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=FakeGithubClient(404),
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 404)
        self.assertIn("Repository not found", raised.exception.detail)

    async def test_github_authentication_failure_is_safe_and_redacted(self):
        secret = "github-secret-value"
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": secret}),
            patch.object(
                github_service.httpx,
                "AsyncClient",
                return_value=FakeGithubClient(401),
            ),
            self.assertLogs(github_service.logger, level="WARNING") as captured,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("GitHub authentication failed", raised.exception.detail)
        output = " ".join(captured.output)
        self.assertIn('"endpoint_type":"repository_metadata"', output)
        self.assertIn('"upstream_status_code":401', output)
        self.assertIn('"authenticated":true', output)
        self.assertNotIn(secret, output)
        self.assertNotIn("Authorization", output)
        self.assertNotIn("api.github.com", output)

    async def test_github_403_with_rate_limit_evidence_is_safe_503(self):
        headers = {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": "1770000000",
            "retry-after": "60",
        }
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": ""}),
            patch.object(
                github_service.httpx,
                "AsyncClient",
                return_value=FakeGithubClient(403, headers=headers),
            ),
            self.assertLogs(github_service.logger, level="WARNING") as captured,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("GitHub API rate limit", raised.exception.detail)
        output = " ".join(captured.output)
        self.assertIn('"upstream_status_code":403', output)
        self.assertIn('"authenticated":false', output)
        self.assertIn('"rate_limit_remaining":"0"', output)
        self.assertIn('"rate_limit_reset":"1770000000"', output)
        self.assertIn('"retry_after":"60"', output)

    async def test_github_403_without_rate_limit_evidence_is_permission_error(self):
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=FakeGithubClient(403),
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("denied access", raised.exception.detail)

    async def test_github_429_is_safe_rate_limit_error(self):
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=FakeGithubClient(429),
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("rate limit", raised.exception.detail)

    async def test_github_5xx_is_safe_temporary_503(self):
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=FakeGithubClient(500),
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "GitHub is temporarily unavailable. Please try again later.",
        )

    async def test_github_unexpected_status_remains_safe_502(self):
        with patch.object(
            github_service.httpx,
            "AsyncClient",
            return_value=FakeGithubClient(422),
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("unexpected response", raised.exception.detail)

    async def test_github_timeout_is_safe_temporary_503(self):
        request = httpx.Request(
            "GET",
            "https://api.github.com/repos/owner/repo",
        )
        timeout = httpx.ReadTimeout("secret timeout detail", request=request)
        with (
            patch.object(
                github_service.httpx,
                "AsyncClient",
                return_value=FakeGithubClient(error=timeout),
            ),
            self.assertLogs(github_service.logger, level="WARNING") as captured,
        ):
            with self.assertRaises(HTTPException) as raised:
                await github_service.fetch_github_metadata("owner", "repo")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("timed out", raised.exception.detail)
        output = " ".join(captured.output)
        self.assertIn('"error_type":"GitHubTimeoutError"', output)
        self.assertNotIn("secret timeout detail", output)


if __name__ == "__main__":
    unittest.main()
