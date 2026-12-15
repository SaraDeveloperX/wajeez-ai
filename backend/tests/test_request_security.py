"""HTTP origin rejection must precede cookies, quotas and external work.

This unittest suite also runs under the newer backend/.venv without pytest.
It disables dotenv before importing the app and uses only dummy configuration.
"""

from contextlib import ExitStack
import asyncio
import importlib
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch


TRUSTED_ORIGIN = "https://frontend.example.test"
API_ORIGIN = "https://api.example.test"
COOKIE = "wajeez_ask_session=" + "A" * 43
JWT_SECRET = "request-security-test-only-secret"
ANALYZE_BODY = {"github_url": "https://github.com/example/repository"}
CHAT_BODY = {"question": "What does this repository do?"}


class RequestSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.environment = ExitStack()
        # Windows socket/DLL initialization needs these OS runtime variables.
        test_environment = {name: os.environ[name] for name in (
            "SystemRoot", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP",
        ) if name in os.environ}
        test_environment.update({
            "CORS_ORIGINS": TRUSTED_ORIGIN,
            "ENVIRONMENT": "development",
            "APP_ENV": "development",
            "REQUIRE_AUTH": "false",
            "SUPABASE_JWT_SECRET": JWT_SECRET,
            "SUPABASE_URL": "https://request-security.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "",
            "OPENAI_API_KEY": "",
            "PINECONE_API_KEY": "",
            "GITHUB_TOKEN": "",
        })
        cls.environment.enter_context(patch.dict(os.environ, test_environment, clear=True))
        import dotenv
        cls.environment.enter_context(patch.object(dotenv, "load_dotenv", return_value=False))
        cls.main = (importlib.reload(sys.modules["app.main"])
                    if "app.main" in sys.modules else importlib.import_module("app.main"))
        cls.analyze = importlib.import_module("app.api.analyze")
        cls.chat = importlib.import_module("app.api.chat")
        cls.sessions = importlib.import_module("app.services.ask_guest_session")
        from fastapi.testclient import TestClient
        cls.client_class = TestClient

    @classmethod
    def tearDownClass(cls):
        cls.environment.close()

    def setUp(self):
        self.patches = ExitStack()
        self.patches.enter_context(patch.dict(os.environ, {"REQUIRE_AUTH": "false"}))
        self.effects = {}

        def track(module, name, double):
            self.effects[name] = double
            self.patches.enter_context(patch.object(module, name, double))

        track(self.analyze, "enforce_rate_limit", Mock())
        self.chat_limit = Mock()
        self.effects["chat_rate_limit"] = self.chat_limit
        self.patches.enter_context(patch.object(self.chat, "enforce_rate_limit", self.chat_limit))
        track(self.analyze, "acquire_analysis_quota", AsyncMock(return_value=object()))
        track(self.analyze, "release_analysis_quota", AsyncMock())
        track(self.analyze, "_analyze_repo_workflow", AsyncMock(return_value={
            "owner": "example", "repo": "repository",
        }))
        track(self.chat, "load_saved_analysis_context", AsyncMock(return_value=None))
        track(self.chat, "load_ask_evidence_bundle", AsyncMock(return_value=None))
        track(self.chat, "answer_bundle_question", AsyncMock())
        track(self.chat, "call_llm", AsyncMock())
        track(self.chat, "search_chunks", AsyncMock(return_value=[]))
        track(self.chat, "embed_texts", AsyncMock(return_value=[]))
        track(self.sessions, "ensure_guest_session", Mock(wraps=self.sessions.ensure_guest_session))
        # Request tests deliberately do not enter lifespan; no cleanup worker starts.
        self.client = self.client_class(self.main.app, base_url=API_ORIGIN)

    def tearDown(self):
        self.client.close()
        self.patches.close()

    def bearer(self):
        import jwt
        token = jwt.encode({"sub": "security-test-user", "aud": "authenticated",
                            "iss": "https://request-security.supabase.co/auth/v1", "role": "authenticated",
                            "exp": int(time.time()) + 300}, JWT_SECRET, algorithm="HS256")
        return "Bearer " + token

    def post(self, path="/api/analyze", headers=None, **kwargs):
        if not kwargs:
            kwargs["json"] = ANALYZE_BODY if path == "/api/analyze" else CHAT_BODY
        return self.client.post(path, headers=headers, **kwargs)

    def assert_rejected(self, response):
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json(), {"detail": "Request origin is not allowed."})
        self.assertNotIn("set-cookie", response.headers)
        for name, effect in self.effects.items():
            self.assertEqual(effect.call_count, 0, name)

    def test_untrusted_origin_rejects_every_body_before_side_effects(self):
        cases = [
            ({"Content-Type": "application/json"}, b'{"invalid":'),
            ({}, b'{"github_url":"https://github.com/example/repository"}'),
            ({"Content-Type": "text/plain"}, b'{"github_url":"https://github.com/example/repository"}'),
            ({"Content-Type": "application/x-www-form-urlencoded"}, b"question=Hello"),
        ]
        for path in ("/api/analyze", "/api/chat"):
            for body_headers, content in cases:
                with self.subTest(path=path, body_headers=body_headers):
                    headers = {"Origin": "https://attacker.example", "Cookie": COOKIE,
                               **body_headers}
                    self.assert_rejected(self.post(path, headers, content=content))

    def test_null_malformed_and_non_exact_origins_reject(self):
        for origin in ("null", "", TRUSTED_ORIGIN + "/", TRUSTED_ORIGIN + "/path",
                       TRUSTED_ORIGIN + "?x=1", TRUSTED_ORIGIN + "#fragment",
                       "https://frontend.example.test.attacker.example",
                       "https://user@frontend.example.test", "https://frontend.example.test:bad",
                       "https://frontend.example.test:99999", "https://front end.example.test",
                       "https://frontend.example.test\\@attacker.example",
                       TRUSTED_ORIGIN + ", https://attacker.example", "https://[broken"):
            with self.subTest(origin=origin):
                self.assert_rejected(self.post(headers={"Origin": origin}))

    def test_duplicate_origin_and_referer_headers_reject(self):
        for headers in (
            [("Origin", TRUSTED_ORIGIN), ("Origin", "https://attacker.example")],
            [("Referer", TRUSTED_ORIGIN + "/page"), ("Referer", TRUSTED_ORIGIN + "/other")],
            [("Origin", TRUSTED_ORIGIN), ("Referer", TRUSTED_ORIGIN + "/page"),
             ("Referer", "https://attacker.example/page")],
        ):
            with self.subTest(headers=headers):
                self.assert_rejected(self.post(headers=headers))

    def test_cookie_without_origin_or_trusted_referer_rejects(self):
        for path in ("/api/analyze", "/api/chat"):
            for authorization in (None, "Bearer invalid-token"):
                with self.subTest(path=path, authorization=authorization):
                    headers = {"Cookie": COOKIE}
                    if authorization:
                        headers["Authorization"] = authorization
                    self.assert_rejected(self.post(path, headers))

    def test_originless_untrusted_or_malformed_referer_rejects_even_without_cookie(self):
        for referer in ("https://attacker.example/page", "null", "", "/relative",
                        "https://user@frontend.example.test/page", TRUSTED_ORIGIN + "/page#fragment"):
            for cookie in (None, COOKIE):
                with self.subTest(referer=referer, cookie=cookie):
                    headers = {"Referer": referer}
                    if cookie:
                        headers["Cookie"] = cookie
                    self.assert_rejected(self.post(headers=headers))

    def test_originless_cross_site_or_invalid_fetch_metadata_rejects(self):
        for site in ("cross-site", "invalid", "", "same-origin, cross-site"):
            with self.subTest(site=site):
                self.assert_rejected(self.post(headers={"Sec-Fetch-Site": site,
                                                        "Authorization": self.bearer()}))

    def test_cross_site_fetch_metadata_without_origin_cannot_override_trusted_referer(self):
        self.assert_rejected(self.post(headers={"Sec-Fetch-Site": "cross-site",
                                                "Referer": TRUSTED_ORIGIN + "/page"}))

    def test_valid_bearer_cannot_override_untrusted_origin(self):
        self.assert_rejected(self.post(headers={"Origin": "https://attacker.example",
                                                "Authorization": self.bearer()}))

    def test_trusted_json_browser_analyze_passes_and_retains_cors_and_cookie(self):
        response = self.post(headers={"Origin": TRUSTED_ORIGIN, "Cookie": COOKIE})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["repo"], "repository")
        self.assertEqual(response.headers["access-control-allow-origin"], TRUSTED_ORIGIN)
        self.assertEqual(response.headers["access-control-allow-credentials"], "true")
        self.assertIn("set-cookie", response.headers)
        self.assertEqual(self.effects["acquire_analysis_quota"].call_count, 1)
        self.assertEqual(self.effects["_analyze_repo_workflow"].call_count, 1)

    def test_trusted_json_browser_chat_passes(self):
        response = self.post("/api/chat", headers={"Origin": TRUSTED_ORIGIN, "Cookie": COOKIE})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.chat_limit.call_count, 1)
        self.assertEqual(self.effects["load_saved_analysis_context"].call_count, 1)

    def test_trusted_cross_site_frontend_origin_passes(self):
        response = self.post(headers={"Origin": TRUSTED_ORIGIN, "Cookie": COOKIE,
                                      "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(response.status_code, 200, response.text)

    def test_rejection_never_reads_the_request_body(self):
        messages = []
        reads = []

        async def receive():
            reads.append(True)
            raise AssertionError("Rejected origin must not read the body")

        async def send(message):
            messages.append(message)

        asyncio.run(self.main.app({
            "type": "http", "method": "POST", "path": "/api/analyze",
            "scheme": "https", "server": ("api.example.test", 443),
            "client": ("203.0.113.1", 1000), "query_string": b"",
            "headers": [(b"host", b"api.example.test"), (b"origin", b"https://attacker.example")],
        }, receive, send))
        self.assertEqual(messages[0]["status"], 403)
        self.assertEqual(reads, [])
        for name, effect in self.effects.items():
            self.assertEqual(effect.call_count, 0, name)

    def test_guard_covers_future_unsafe_api_methods_and_routes(self):
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/api/future", headers={
                    "Origin": "https://attacker.example",
                })
                self.assert_rejected(response)

    def test_configured_origins_reject_malformed_authorities_and_url_delimiters(self):
        for origin in ("https://example.test?", "https://example.test#", "https://bad..example",
                       "https://example.test..",
                       "https://example.test:", "https://example.test:99999",
                       "https://exa mple.test", "https://%65xample.test", "https://@example.test"):
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    self.main._normalize_cors_origins(origin)

    def test_same_origin_browser_json_passes(self):
        response = self.post(headers={"Origin": API_ORIGIN, "Cookie": COOKIE})
        self.assertEqual(response.status_code, 200, response.text)

    def test_cookie_browser_can_use_trusted_referer_when_origin_missing(self):
        response = self.post(headers={"Cookie": COOKIE, "Referer": TRUSTED_ORIGIN + "/results?q=1",
                                      "Sec-Fetch-Site": "same-site"})
        self.assertEqual(response.status_code, 200, response.text)

    def test_originless_cookie_free_legacy_api_client_passes(self):
        self.assertEqual(self.post().status_code, 200)

    def test_originless_authenticated_api_client_uses_existing_auth(self):
        os.environ["REQUIRE_AUTH"] = "true"
        response = self.post(headers={"Authorization": self.bearer()})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effects["acquire_analysis_quota"].call_args.args[1], "security-test-user")

    def test_originless_authenticated_non_browser_api_client_can_have_incidental_cookie(self):
        os.environ["REQUIRE_AUTH"] = "true"
        response = self.post(headers={"Authorization": self.bearer(), "Cookie": COOKIE})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effects["acquire_analysis_quota"].call_args.args[1], "security-test-user")

    def test_es256_identity_reaches_analyze_chat_and_cookie_origin_guard(self):
        import json
        import httpx
        import jwt
        from cryptography.hazmat.primitives.asymmetric import ec
        from app.services import auth_service

        private = ec.generate_private_key(ec.SECP256R1())
        public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
        public.update(kid="staging-current", alg="ES256", use="sig")
        token = jwt.encode({"sub": "security-test-user", "aud": "authenticated",
                            "iss": "https://request-security.supabase.co/auth/v1",
                            "role": "authenticated", "exp": int(time.time()) + 300},
                           private, algorithm="ES256", headers={"kid": "staging-current"})
        discoveries = []

        def serve(request):
            discoveries.append(str(request.url))
            self.assertEqual(str(request.url),
                             "https://request-security.supabase.co/auth/v1/.well-known/jwks.json")
            return httpx.Response(200, json={"keys": [public]})

        original_client = httpx.Client
        with patch.dict(os.environ, {"REQUIRE_AUTH": "true", "SUPABASE_JWT_SECRET": ""}), \
                patch.object(auth_service, "_jwks_cache", auth_service._JWKSCache()), \
                patch.object(httpx, "Client", side_effect=lambda **kwargs: original_client(
                    **kwargs, transport=httpx.MockTransport(serve))):
            for path in ("/api/analyze", "/api/chat"):
                response = self.post(path, headers={"Authorization": "Bearer " + token, "Cookie": COOKIE})
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effects["acquire_analysis_quota"].call_args.args[1], "security-test-user")
        self.assertEqual(self.effects["load_saved_analysis_context"].call_args.kwargs["user_id"],
                         "security-test-user")
        self.assertEqual(len(discoveries), 1)

    def test_optional_auth_rejects_invalid_bearer_before_analyze_or_chat_work(self):
        for path in ("/api/analyze", "/api/chat"):
            self.client.cookies.clear()
            response = self.post(path, headers={"Authorization": "Bearer invalid-token"})
            self.assertEqual(response.status_code, 401, response.text)
        for name, effect in self.effects.items():
            if name != "ensure_guest_session":
                self.assertEqual(effect.call_count, 0, name)

    def test_cookie_request_with_browser_metadata_cannot_use_bearer_exception(self):
        self.assert_rejected(self.post(headers={"Authorization": self.bearer(), "Cookie": COOKIE,
                                                "Sec-Fetch-Site": "same-origin"}))

    def test_originless_api_invalid_bearer_still_gets_existing_401(self):
        os.environ["REQUIRE_AUTH"] = "true"
        response = self.post(headers={"Authorization": "Bearer invalid-token"})
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.effects["acquire_analysis_quota"].call_count, 0)
        self.assertEqual(self.effects["_analyze_repo_workflow"].call_count, 0)

    def test_options_preflight_is_handled_without_quota_or_cookie(self):
        response = self.client.options("/api/analyze", headers={
            "Origin": TRUSTED_ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["access-control-allow-origin"], TRUSTED_ORIGIN)
        self.assertNotIn("set-cookie", response.headers)
        for name, effect in self.effects.items():
            self.assertEqual(effect.call_count, 0, name)

    def test_trusted_origin_malformed_json_remains_validation_error(self):
        response = self.post(headers={"Origin": TRUSTED_ORIGIN, "Content-Type": "application/json"},
                             content=b'{"invalid":')
        self.assertEqual(response.status_code, 422, response.text)


if __name__ == "__main__":
    unittest.main()
