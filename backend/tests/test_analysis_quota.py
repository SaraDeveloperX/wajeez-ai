import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import analyze as analyze_module
from app.main import app
from app.services import rate_limit_service


def make_request(ip: str = "203.0.113.10") -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/analyze",
            "headers": [],
            "client": (ip, 12345),
            "server": ("testserver", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )


class AnalysisQuotaTests(unittest.IsolatedAsyncioTestCase):
    ENV_KEYS = (
        "ENVIRONMENT",
        "RATE_LIMIT_ENABLED",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "RATE_LIMIT_IP_HASH_SECRET",
        "GUEST_DAILY_ANALYSIS_LIMIT",
        "USER_DAILY_ANALYSIS_LIMIT",
        "ANALYSIS_RATE_LIMIT_PER_MINUTE",
        "MAX_ACTIVE_ANALYSES_PER_KEY",
    )

    def setUp(self):
        self.env_backup = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ.update(
            {
                "ENVIRONMENT": "production",
                "RATE_LIMIT_ENABLED": "true",
                "SUPABASE_URL": "https://project.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "test-service-role-secret",
                "RATE_LIMIT_IP_HASH_SECRET": "test-ip-hash-secret",
                "GUEST_DAILY_ANALYSIS_LIMIT": "3",
                "USER_DAILY_ANALYSIS_LIMIT": "20",
                "ANALYSIS_RATE_LIMIT_PER_MINUTE": "3",
                "MAX_ACTIVE_ANALYSES_PER_KEY": "1",
            }
        )

    def tearDown(self):
        for key, value in self.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    async def test_guest_quota_allowed_under_limit_uses_hashed_ip(self):
        rpc = AsyncMock(
            return_value=[
                {
                    "allowed": True,
                    "reason": None,
                    "quota_day": "2026-06-29",
                    "used_count": 1,
                    "active_count": 1,
                }
            ]
        )
        with patch.object(rate_limit_service, "_call_quota_rpc", rpc):
            lease = await rate_limit_service.acquire_analysis_quota(
                make_request(), None
            )

        payload = rpc.await_args.args[1]
        self.assertEqual(payload["p_quota_type"], "guest_ip")
        self.assertEqual(payload["p_daily_limit"], 3)
        self.assertEqual(payload["p_minute_limit"], 3)
        self.assertEqual(payload["p_max_active"], 1)
        self.assertTrue(payload["p_quota_key"].startswith("guest:"))
        self.assertNotIn("203.0.113.10", payload["p_quota_key"])
        self.assertEqual(lease.quota_type, "guest_ip")

    async def test_guest_quota_blocked_over_limit(self):
        rpc = AsyncMock(
            return_value=[
                {
                    "allowed": False,
                    "reason": "daily",
                    "quota_day": "2026-06-29",
                    "used_count": 3,
                    "active_count": 0,
                }
            ]
        )
        with patch.object(rate_limit_service, "_call_quota_rpc", rpc):
            with self.assertRaises(HTTPException) as raised:
                await rate_limit_service.acquire_analysis_quota(
                    make_request(), None
                )

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(
            raised.exception.detail,
            rate_limit_service.ANALYSIS_LIMIT_REACHED_DETAIL,
        )
        self.assertNotIn("daily", raised.exception.detail.lower())

    async def test_authenticated_user_quota_allowed_under_limit(self):
        rpc = AsyncMock(
            return_value=[
                {
                    "allowed": True,
                    "reason": None,
                    "quota_day": "2026-06-29",
                    "used_count": 1,
                    "active_count": 1,
                }
            ]
        )
        with patch.object(rate_limit_service, "_call_quota_rpc", rpc):
            lease = await rate_limit_service.acquire_analysis_quota(
                make_request(), "user-123"
            )

        payload = rpc.await_args.args[1]
        self.assertEqual(payload["p_quota_key"], "user:user-123")
        self.assertEqual(payload["p_quota_type"], "user")
        self.assertEqual(payload["p_daily_limit"], 20)
        self.assertEqual(lease.quota_type, "user")

    async def test_authenticated_user_quota_blocked_over_limit(self):
        rpc = AsyncMock(
            return_value=[
                {
                    "allowed": False,
                    "reason": "daily",
                    "quota_day": "2026-06-29",
                    "used_count": 20,
                    "active_count": 0,
                }
            ]
        )
        with patch.object(rate_limit_service, "_call_quota_rpc", rpc):
            with self.assertRaises(HTTPException) as raised:
                await rate_limit_service.acquire_analysis_quota(
                    make_request(), "user-123"
                )

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(
            raised.exception.detail,
            rate_limit_service.ANALYSIS_LIMIT_REACHED_DETAIL,
        )

    async def test_concurrent_analysis_is_blocked_for_same_key(self):
        rpc = AsyncMock(
            return_value=[
                {
                    "allowed": False,
                    "reason": "concurrent",
                    "quota_day": "2026-06-29",
                    "used_count": 1,
                    "active_count": 1,
                }
            ]
        )
        with patch.object(rate_limit_service, "_call_quota_rpc", rpc):
            with self.assertRaises(HTTPException) as raised:
                await rate_limit_service.acquire_analysis_quota(
                    make_request(), None
                )

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(
            raised.exception.detail,
            rate_limit_service.ANALYSIS_LIMIT_REACHED_DETAIL,
        )

    async def test_active_count_is_released_after_analysis_failure(self):
        lease = rate_limit_service.AnalysisQuotaLease(
            quota_key="guest:hashed",
            quota_type="guest_ip",
            day="2026-06-29",
        )
        acquire = AsyncMock(return_value=lease)
        release = AsyncMock()

        with (
            patch.object(analyze_module, "enforce_rate_limit"),
            patch.object(analyze_module, "acquire_analysis_quota", acquire),
            patch.object(analyze_module, "release_analysis_quota", release),
        ):
            dependency = analyze_module._enforce_analyze_rate_limit(
                make_request(), None
            )
            await anext(dependency)
            with self.assertRaises(RuntimeError):
                await dependency.athrow(RuntimeError("analysis failed"))

        release.assert_awaited_once_with(lease)

    async def test_quota_release_error_does_not_replace_analysis_response(self):
        lease = rate_limit_service.AnalysisQuotaLease(
            quota_key="guest:hashed",
            quota_type="guest_ip",
            day="2026-06-29",
        )
        acquire = AsyncMock(return_value=lease)
        release = AsyncMock(side_effect=RuntimeError("sk-secret-release-error"))

        with (
            patch.object(analyze_module, "enforce_rate_limit"),
            patch.object(analyze_module, "acquire_analysis_quota", acquire),
            patch.object(analyze_module, "release_analysis_quota", release),
            self.assertLogs(analyze_module.logger, level="INFO") as captured,
        ):
            dependency = analyze_module._enforce_analyze_rate_limit(
                make_request(), None
            )
            await anext(dependency)
            await dependency.aclose()

        release.assert_awaited_once_with(lease)
        output = " ".join(captured.output)
        self.assertIn('"stage":"quota_release"', output)
        self.assertIn('"error_type":"RuntimeError"', output)
        self.assertNotIn("sk-secret-release-error", output)

    async def test_production_fails_closed_without_service_role_key(self):
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)

        with self.assertRaises(HTTPException) as raised:
            await rate_limit_service.acquire_analysis_quota(
                make_request(), None
            )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            rate_limit_service.ANALYSIS_QUOTA_UNAVAILABLE_DETAIL,
        )


class AnalysisQuotaResponseTests(unittest.TestCase):
    def test_quota_429_response_is_safe(self):
        async def blocked_quota():
            raise HTTPException(
                status_code=429,
                detail=rate_limit_service.ANALYSIS_LIMIT_REACHED_DETAIL,
            )

        app.dependency_overrides[
            analyze_module._enforce_analyze_rate_limit
        ] = blocked_quota
        try:
            response = TestClient(app).post(
                "/api/analyze",
                json={"github_url": "https://github.com/owner/repo"},
            )
        finally:
            app.dependency_overrides.pop(
                analyze_module._enforce_analyze_rate_limit,
                None,
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(),
            {"detail": rate_limit_service.ANALYSIS_LIMIT_REACHED_DETAIL},
        )
        self.assertNotIn("quota_key", response.text)
        self.assertNotIn("service_role", response.text)
        self.assertLess(len(response.text), 120)


if __name__ == "__main__":
    unittest.main()
