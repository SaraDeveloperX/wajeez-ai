import json
import os
import unittest

from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import analyze as analyze_module
from app.api.chat import CHAT_CONTEXT_TOO_LARGE_DETAIL
from app.main import app, _unhandled_exception_handler, logger as main_logger
from app.services.rate_limit_service import (
    RATE_LIMIT_EXCEEDED_DETAIL,
    reset_rate_limits_for_tests,
)


class SecurityGuardrailTests(unittest.TestCase):
    ENV_KEYS = (
        "RATE_LIMIT_ENABLED",
        "ENVIRONMENT",
        "RATE_LIMIT_WINDOW_SECONDS",
        "ANALYZE_RATE_LIMIT",
        "ANALYSIS_RATE_LIMIT_PER_MINUTE",
        "CHAT_RATE_LIMIT",
        "CHAT_ANALYSIS_CONTEXT_MAX_BYTES",
        "REQUIRE_AUTH",
        "SUPABASE_SERVICE_ROLE_KEY",
        "RATE_LIMIT_IP_HASH_SECRET",
    )

    def setUp(self):
        self.env_backup = {key: os.environ.get(key) for key in self.ENV_KEYS}
        reset_rate_limits_for_tests()
        os.environ["REQUIRE_AUTH"] = "false"
        os.environ["ENVIRONMENT"] = "development"
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ.pop("RATE_LIMIT_IP_HASH_SECRET", None)
        self.client = TestClient(app)

    def tearDown(self):
        reset_rate_limits_for_tests()
        for key, value in self.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_chat_rejects_oversized_analysis_context(self):
        os.environ["RATE_LIMIT_ENABLED"] = "false"
        os.environ["CHAT_ANALYSIS_CONTEXT_MAX_BYTES"] = "64"

        response = self.client.post(
            "/api/chat",
            json={
                "question": "What is this repository?",
                "analysis_context": {
                    "project_overview": {"summary": "x" * 200}
                },
            },
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json(),
            {"detail": CHAT_CONTEXT_TOO_LARGE_DETAIL},
        )
        self.assertLess(len(response.text), 120)
        self.assertNotIn("x" * 20, response.text)

    def test_validation_errors_are_sanitized(self):
        os.environ["RATE_LIMIT_ENABLED"] = "false"
        long_question = "a" * 2001

        response = self.client.post(
            "/api/chat",
            json={
                "question": long_question,
                "analysis_context": {},
            },
        )

        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertIn("detail", body)
        self.assertIsInstance(body["detail"], list)
        self.assertTrue(body["detail"])

        for error in body["detail"]:
            self.assertEqual(set(error.keys()), {"type", "loc", "msg"})

        self.assertLess(len(response.text), 500)
        self.assertNotIn("input", response.text)
        self.assertNotIn(long_question[:100], response.text)

    def test_analyze_rate_limit_returns_compact_429(self):
        os.environ["RATE_LIMIT_ENABLED"] = "true"
        os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
        os.environ["ANALYSIS_RATE_LIMIT_PER_MINUTE"] = "1"

        first_response = self.client.post(
            "/api/analyze",
            json={"github_url": "https://example.com/not/github"},
        )
        second_response = self.client.post(
            "/api/analyze",
            json={"github_url": "https://example.com/not/github"},
        )

        self.assertEqual(first_response.status_code, 400)
        self.assertEqual(second_response.status_code, 429)
        self.assertEqual(
            second_response.json(),
            {"detail": RATE_LIMIT_EXCEEDED_DETAIL},
        )
        self.assertLess(len(second_response.text), 80)


class GlobalExceptionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unhandled_exception_response_and_log_are_safe(self):
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/analyze",
                "headers": [],
                "client": ("203.0.113.10", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "query_string": b"",
            }
        )

        tokens = analyze_module._start_request_context()
        analyze_module._log_analysis_event(
            "request_received",
            owner="facebook",
            repo="react",
            event="started",
        )
        try:
            with self.assertLogs(main_logger, level="ERROR") as captured:
                response = await _unhandled_exception_handler(
                    request,
                    RuntimeError("sk-secret-unhandled-error"),
                )
        finally:
            analyze_module._reset_request_context(tokens)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            json.loads(response.body),
            {"detail": "An internal error occurred. Please try again later."},
        )
        output = " ".join(captured.output)
        self.assertIn('"stage":"request_received"', output)
        self.assertIn('"request_id":', output)
        self.assertIn('"error_type":"RuntimeError"', output)
        self.assertNotIn("sk-secret-unhandled-error", output)


if __name__ == "__main__":
    unittest.main()
