"""Signed Next.js ingress must authenticate IP before guest/quota side effects."""

from contextlib import ExitStack
import asyncio
import hashlib
import hmac
import importlib
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch


SECRET = "a1" * 32
ORIGIN = "https://frontend.example.test"
BODY = b'{"github_url":"https://github.com/example/repository"}'
CHAT_BODY = b'{"question":"What does this repository do?"}'


def envelope(*, body=BODY, method="POST", path="/api/analyze", ip="203.0.113.9",
             timestamp=None, fields=None):
    fields = {"origin": ORIGIN, "content-type": "application/json", **(fields or {})}
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    nonce = "b2" * 16
    digest = hashlib.sha256(body).hexdigest()
    canonical = "\n".join([
        "wajeez-proxy-v1", timestamp, nonce, method, path, ip, digest,
        fields.get("origin", ""), fields.get("referer", ""), fields.get("sec-fetch-site", ""),
        hashlib.sha256(fields.get("authorization", "").encode()).hexdigest(),
        hashlib.sha256(fields.get("cookie", "").encode()).hexdigest(),
        fields.get("content-type", ""),
    ])
    return {**fields, "x-wajeez-proxy-timestamp": timestamp,
            "x-wajeez-proxy-nonce": nonce, "x-wajeez-proxy-ip": ip,
            "x-wajeez-proxy-body-sha256": digest,
            "x-wajeez-proxy-signature": hmac.new(bytes.fromhex(SECRET), canonical.encode(), hashlib.sha256).hexdigest()}


class ApiProxyIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.environment = ExitStack()
        configuration = {name: os.environ[name] for name in (
            "SystemRoot", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP",
        ) if name in os.environ}
        configuration.update({"CORS_ORIGINS": ORIGIN, "ENVIRONMENT": "development",
                              "APP_ENV": "development", "REQUIRE_AUTH": "false",
                              "SUPABASE_JWT_SECRET": "proxy-test-jwt-secret-for-tests-only",
                              "SUPABASE_URL": "https://proxy-test.supabase.co",
                              "SUPABASE_SERVICE_ROLE_KEY": "", "GITHUB_TOKEN": "",
                              "RATE_LIMIT_IP_HASH_SECRET": "proxy-test-rate-secret",
                              "OPENAI_API_KEY": "", "PINECONE_API_KEY": ""})
        cls.environment.enter_context(patch.dict(os.environ, configuration, clear=True))
        import dotenv
        cls.environment.enter_context(patch.object(dotenv, "load_dotenv", return_value=False))
        cls.main = (importlib.reload(sys.modules["app.main"])
                    if "app.main" in sys.modules else importlib.import_module("app.main"))
        cls.analyze = importlib.import_module("app.api.analyze")
        cls.chat = importlib.import_module("app.api.chat")
        cls.sessions = importlib.import_module("app.services.ask_guest_session")
        cls.limits = importlib.import_module("app.services.rate_limit_service")
        from fastapi.testclient import TestClient
        cls.client_class = TestClient

    @classmethod
    def tearDownClass(cls):
        cls.environment.close()

    def setUp(self):
        self.patches = ExitStack()
        self.patches.enter_context(patch.dict(os.environ, {"WAJEEZ_API_PROXY_SECRET": SECRET,
                                                           "REQUIRE_AUTH": "false"}))
        self.effects = {}
        for module, name, double in (
            (self.analyze, "enforce_rate_limit", Mock()),
            (self.analyze, "acquire_analysis_quota", AsyncMock(return_value=object())),
            (self.analyze, "release_analysis_quota", AsyncMock()),
            (self.analyze, "_analyze_repo_workflow", AsyncMock(return_value={"owner": "example", "repo": "repository"})),
            (self.chat, "enforce_rate_limit", Mock()),
            (self.chat, "load_saved_analysis_context", AsyncMock(return_value=None)),
            (self.sessions, "ensure_guest_session", Mock(wraps=self.sessions.ensure_guest_session)),
        ):
            self.effects[(module.__name__, name)] = double
            self.patches.enter_context(patch.object(module, name, double))
        self.client = self.client_class(self.main.app, base_url="https://api.example.test")

    def tearDown(self):
        self.client.close()
        self.patches.close()

    def effect(self, module, name):
        return self.effects[(module.__name__, name)]

    def assert_rejected(self, response, status=403):
        self.assertEqual(response.status_code, status, response.text)
        self.assertNotIn("set-cookie", response.headers)
        for label, effect in self.effects.items():
            self.assertEqual(effect.call_count, 0, label)
        self.assertNotIn(SECRET, response.text)

    def test_signed_ipv4_reaches_existing_quota_with_real_identity(self):
        response = self.client.post("/api/analyze", content=BODY, headers=envelope())
        self.assertEqual(response.status_code, 200, response.text)
        request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        self.assertEqual(request.client.host, "203.0.113.9")
        expected = hmac.new(b"proxy-test-rate-secret", b"203.0.113.9", hashlib.sha256).hexdigest()
        self.assertEqual(self.limits._quota_identity(request, None), ("guest:" + expected, "guest_ip"))
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])

    def test_signed_ipv6_canonicalizes_identity_without_trusting_forwarding_headers(self):
        headers = envelope(ip="2001:0db8:0000:0000:0000:0000:0000:0007")
        headers.update({"x-forwarded-for": "198.51.100.99", "forwarded": "for=198.51.100.99"})
        response = self.client.post("/api/analyze", content=BODY, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        self.assertEqual(request.client.host, "2001:db8::7")
        expected = hmac.new(b"proxy-test-rate-secret", b"2001:db8::7", hashlib.sha256).hexdigest()
        self.assertEqual(self.limits._quota_identity(request, None), ("guest:" + expected, "guest_ip"))
        self.assertFalse(any(name.startswith(b"x-wajeez-proxy-") for name, _ in request.scope["headers"]))

    def test_configured_unsigned_api_request_denied_before_guest_and_quota(self):
        self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers={"origin": ORIGIN}))

    def test_unknown_partial_duplicate_proxy_envelopes_reject(self):
        for mutation in ("unknown", "partial", "duplicate"):
            with self.subTest(mutation=mutation):
                headers = envelope()
                if mutation == "unknown":
                    headers["x-wajeez-proxy-extra"] = "untrusted"
                elif mutation == "partial":
                    del headers["x-wajeez-proxy-nonce"]
                headers = list(headers.items())
                if mutation == "duplicate":
                    headers.append(("x-wajeez-proxy-ip", "198.51.100.1"))
                self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers=headers))

    def test_changed_signed_headers_reject(self):
        for name, value in (("x-wajeez-proxy-ip", "198.51.100.1"),
                            ("x-wajeez-proxy-signature", "0" * 64),
                            ("authorization", "Bearer forged"), ("cookie", "wajeez_ask_session=" + "A" * 43),
                            ("origin", "https://api.example.test"), ("referer", ORIGIN + "/forged"),
                            ("sec-fetch-site", "same-origin"), ("content-type", "text/plain")):
            with self.subTest(name=name):
                headers = envelope()
                headers[name] = value
                self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers=headers))

    def test_changed_method_path_query_and_body_reject(self):
        for method, path, body in (("PUT", "/api/analyze", BODY),
                                   ("POST", "/api/chat", BODY),
                                   ("POST", "/api/analyze?mode=test", BODY),
                                   ("POST", "/api/analyze", BODY + b" ")):
            with self.subTest(method=method, path=path):
                self.assert_rejected(self.client.request(method, path, content=body, headers=envelope()))

    def test_unknown_api_path_cannot_be_signed(self):
        self.assert_rejected(self.client.post("/api/future", content=BODY, headers=envelope(path="/api/future")))

    def test_invalid_timestamps_and_freshness_reject(self):
        for timestamp in (int(time.time()) - 61, int(time.time()) + 61, "01", "-1", "1.5", " 1", "1\n"):
            with self.subTest(timestamp=timestamp):
                # Newline must be checked with raw ASGI, rather than HTTPX validation.
                if timestamp == "1\n":
                    continue
                self.assert_rejected(self.client.post("/api/analyze", content=BODY,
                                                     headers=envelope(timestamp=timestamp)))

    def test_malformed_ip_nonce_digest_and_signature_reject(self):
        for name, values in (
            ("x-wajeez-proxy-ip", ("invalid", "203.0.113.1, 203.0.113.2", "fe80::1%eth0", "")),
            ("x-wajeez-proxy-nonce", ("a" * 31, "A" * 32, "x" * 32)),
            ("x-wajeez-proxy-body-sha256", ("a" * 63, "A" * 64, "x" * 64)),
            ("x-wajeez-proxy-signature", ("a" * 63, "A" * 64, "x" * 64)),
        ):
            for value in values:
                with self.subTest(name=name, value=value):
                    headers = envelope()
                    headers[name] = value
                    self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers=headers))

    def test_invalid_configured_keys_fail_closed(self):
        for key in ("change-me", "a" * 63, "A" * 64, "g" * 64, " " + SECRET):
            with self.subTest(key=key):
                with patch.dict(os.environ, {"WAJEEZ_API_PROXY_SECRET": key}):
                    self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers=envelope()), 503)

    def test_unconfigured_unsigned_direct_client_preserves_existing_behavior(self):
        with patch.dict(os.environ, {"WAJEEZ_API_PROXY_SECRET": ""}):
            response = self.client.post("/api/analyze", content=BODY,
                                        headers={"origin": ORIGIN, "content-type": "application/json",
                                                 "x-forwarded-for": "203.0.113.1"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0].client.host, "testclient")

    def test_unconfigured_proxy_headers_are_never_trusted(self):
        with patch.dict(os.environ, {"WAJEEZ_API_PROXY_SECRET": ""}):
            self.assert_rejected(self.client.post("/api/analyze", content=BODY, headers=envelope()))

    def test_trusted_preflight_still_bypasses_signature_and_quota(self):
        response = self.client.options("/api/analyze", headers={"origin": ORIGIN,
                                                               "access-control-request-method": "POST"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("set-cookie", response.headers)
        for effect in self.effects.values():
            self.assertEqual(effect.call_count, 0)

    def test_safe_and_health_requests_never_trust_proxy_ip(self):
        for path in ("/health", "/api/analyze"):
            with self.subTest(path=path):
                response = self.client.get(path, headers={"x-wajeez-proxy-ip": "203.0.113.1"})
                self.assertIn(response.status_code, (200, 405))
        for effect in self.effects.values():
            self.assertEqual(effect.call_count, 0)

    def test_valid_signed_auth_still_uses_verified_user_quota(self):
        import jwt
        token = jwt.encode({"sub": "proxy-user", "aud": "authenticated", "exp": int(time.time()) + 300,
                            "iss": "https://proxy-test.supabase.co/auth/v1", "role": "authenticated"},
                           "proxy-test-jwt-secret-for-tests-only", algorithm="HS256")
        with patch.dict(os.environ, {"REQUIRE_AUTH": "true"}):
            response = self.client.post("/api/analyze", content=BODY,
                                        headers=envelope(fields={"authorization": "Bearer " + token}))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_args.args[1], "proxy-user")

    def test_valid_signed_invalid_bearer_remains_unauthorized(self):
        with patch.dict(os.environ, {"REQUIRE_AUTH": "true"}):
            response = self.client.post("/api/analyze", content=BODY,
                                        headers=envelope(fields={"authorization": "Bearer invalid"}))
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_count, 0)

    def test_hostile_origin_stops_before_body_even_with_valid_signature(self):
        self.assert_rejected(self.client.post("/api/analyze", content=BODY,
                                             headers=envelope(fields={"origin": "https://attacker.example"})))

    def raw_call(self, headers, *, messages=None, path="/api/analyze", method="POST", receive_error=False):
        sent = []
        reads = []
        queued = list(messages or [{"type": "http.request", "body": BODY, "more_body": False}])
        async def receive():
            reads.append(True)
            if receive_error:
                raise AssertionError("Envelope rejection must precede body read")
            return queued.pop(0)
        async def send(message):
            sent.append(message)
        asyncio.run(self.main.app({"type": "http", "method": method, "path": path,
                                   "raw_path": path.encode(), "scheme": "https", "query_string": b"",
                                   "server": ("api.example.test", 443), "client": ("198.51.100.3", 1000),
                                   "headers": [(b"host", b"api.example.test"), *headers]}, receive, send))
        return sent, reads

    def test_bad_signature_rejected_before_body_read(self):
        headers = envelope()
        headers["x-wajeez-proxy-signature"] = "0" * 64
        sent, reads = self.raw_call([(k.encode(), v.encode()) for k, v in headers.items()], receive_error=True)
        self.assertEqual(sent[0]["status"], 403)
        self.assertEqual(reads, [])
        for effect in self.effects.values():
            self.assertEqual(effect.call_count, 0)

    def test_duplicate_and_non_ascii_signed_fields_reject_before_body(self):
        for extra in ((b"cookie", b"forged"), (b"referer", b"https://frontend.example.test/\xff"),
                      (b"authorization", b"Bearer forged\nvalue"), (b"cookie", b"x=" + b"a" * 8193)):
            with self.subTest(extra=extra[0]):
                original = envelope(fields={"cookie": "x=y"})
                headers = [(k.encode(), v.encode()) for k, v in original.items()]
                headers.append(extra)
                sent, reads = self.raw_call(headers, receive_error=True)
                self.assertEqual(sent[0]["status"], 403)
                self.assertEqual(reads, [])

    def test_oversized_signed_fields_reject_even_with_matching_signature(self):
        for field, value in (("referer", ORIGIN + "/" + "a" * 4096),
                             ("authorization", "Bearer " + "a" * 8192),
                             ("cookie", "x=" + "a" * 8192),
                             ("content-type", "application/json; x=" + "a" * 256)):
            with self.subTest(field=field):
                headers = envelope(fields={field: value})
                sent, reads = self.raw_call([(k.encode(), v.encode()) for k, v in headers.items()], receive_error=True)
                self.assertEqual(sent[0]["status"], 403)
                self.assertEqual(reads, [])

    def test_control_and_non_ascii_envelope_fields_reject_before_body(self):
        for field, value in (("x-wajeez-proxy-timestamp", b"1\n"),
                             ("referer", b"https://frontend.example.test/\xff"),
                             ("authorization", b"Bearer forged\nvalue")):
            with self.subTest(field=field):
                headers = [(k.encode(), value if k == field else v.encode()) for k, v in envelope().items()]
                if field not in envelope():
                    headers.append((field.encode(), value))
                sent, reads = self.raw_call(headers, receive_error=True)
                self.assertEqual(sent[0]["status"], 403)
                self.assertEqual(reads, [])

    def test_signed_multichunk_body_replayed_to_existing_route(self):
        headers = [(k.encode(), v.encode()) for k, v in envelope().items()]
        sent, reads = self.raw_call(headers, messages=[{"type": "http.request", "body": BODY[:12], "more_body": True},
                                                     {"type": "http.request", "body": BODY[12:], "more_body": False}])
        self.assertEqual(sent[0]["status"], 200)
        self.assertEqual(len(reads), 2)
        self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_count, 1)

    def test_oversized_signed_body_rejected_before_guest_and_quota(self):
        body = b"x" * (1_048_576 + 1)
        self.assert_rejected(self.client.post("/api/analyze", content=body, headers=envelope(body=body)), 413)

    def test_body_at_exact_bound_remains_usable(self):
        body = BODY + b" " * (1_048_576 - len(BODY))
        response = self.client.post("/api/analyze", content=body, headers=envelope(body=body))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_count, 1)

    def test_body_read_timeout_is_bounded_before_guest_and_quota(self):
        from app.services import api_proxy_identity
        async def slow_receive():
            await asyncio.sleep(1)
            return {"type": "http.request", "body": BODY, "more_body": False}
        sent = []
        async def send(message):
            sent.append(message)
        headers = [(k.encode(), v.encode()) for k, v in envelope().items()]
        with patch.object(api_proxy_identity, "PROXY_BODY_TIMEOUT_SECONDS", 0.01):
            asyncio.run(self.main.app({"type": "http", "method": "POST", "path": "/api/analyze",
                                       "raw_path": b"/api/analyze", "scheme": "https", "query_string": b"",
                                       "server": ("api.example.test", 443), "client": ("198.51.100.3", 1000),
                                       "headers": [(b"host", b"api.example.test"), *headers]}, slow_receive, send))
        self.assertEqual(sent[0]["status"], 408)
        for effect in self.effects.values():
            self.assertEqual(effect.call_count, 0)

    def test_disconnected_body_never_mints_guest_or_acquires_quota(self):
        sent, reads = self.raw_call([(k.encode(), v.encode()) for k, v in envelope().items()],
                                   messages=[{"type": "http.disconnect"}])
        self.assertEqual(sent[0]["status"], 400)
        self.assertEqual(len(reads), 1)
        for effect in self.effects.values():
            self.assertEqual(effect.call_count, 0)

    def test_existing_rate_limit_uses_verified_ip_and_remains_enforced(self):
        self.limits.reset_rate_limits_for_tests()
        try:
            with patch.dict(os.environ, {"ANALYSIS_RATE_LIMIT_PER_MINUTE": "1", "RATE_LIMIT_ENABLED": "true"}), \
                    patch.object(self.analyze, "enforce_rate_limit", wraps=self.limits.enforce_rate_limit):
                first = self.client.post("/api/analyze", content=BODY, headers=envelope())
                self.assertEqual(first.status_code, 200, first.text)
                self.client.cookies.clear()
                same_ip = self.client.post("/api/analyze", content=BODY, headers=envelope())
                self.assertEqual(same_ip.status_code, 429, same_ip.text)
                self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_count, 1)
                self.client.cookies.clear()
                different_ip = self.client.post("/api/analyze", content=BODY,
                                                headers=envelope(ip="198.51.100.8"))
                self.assertEqual(different_ip.status_code, 200, different_ip.text)
                self.assertEqual(self.effect(self.analyze, "acquire_analysis_quota").call_count, 2)
        finally:
            self.limits.reset_rate_limits_for_tests()

    def test_independent_cross_language_fixture_is_accepted(self):
        from app.services.api_proxy_identity import ApiProxyIdentityMiddleware
        fixture_body = b'{"question":"hello"}'
        fixture_cookie = "wajeez_ask_session=CAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAg"
        fixture_headers = {
            "origin": "https://wajeez-staging-two.vercel.app", "sec-fetch-site": "same-origin",
            "authorization": "Bearer user-token", "cookie": fixture_cookie,
            "content-type": "application/json", "x-wajeez-proxy-timestamp": "1700000000",
            "x-wajeez-proxy-nonce": "12" * 16, "x-wajeez-proxy-ip": "203.0.113.7",
            "x-wajeez-proxy-body-sha256": hashlib.sha256(fixture_body).hexdigest(),
            "x-wajeez-proxy-signature": "b83d5e6f22897186473ddeed122940317e8a3cd353f853caa0fc4d2e0cf57dc2",
        }
        received = []
        sent = []
        async def probe(scope, receive, send):
            received.append((scope["client"][0], (await receive())["body"]))
        async def receive():
            return {"type": "http.request", "body": fixture_body, "more_body": False}
        async def send(message):
            sent.append(message)
        scope = {"type": "http", "method": "POST", "path": "/api/chat", "raw_path": b"/api/chat",
                 "query_string": b"", "client": ("198.51.100.3", 1000),
                 "headers": [(k.encode(), v.encode()) for k, v in fixture_headers.items()]}
        with patch.dict(os.environ, {"WAJEEZ_API_PROXY_SECRET": "ab" * 32}), \
                patch("app.services.api_proxy_identity.time.time", return_value=1700000000):
            asyncio.run(ApiProxyIdentityMiddleware(probe)(scope, receive, send))
        self.assertEqual(sent, [])
        self.assertEqual(received, [("203.0.113.7", fixture_body)])

    def test_guest_principal_survives_ip_change_and_shared_ip_sessions_are_isolated(self):
        first = self.client.post("/api/analyze", content=BODY, headers=envelope())
        self.assertEqual(first.status_code, 200)
        first_cookie = self.client.cookies.get("wajeez_ask_session")
        first_request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        first_principal = self.sessions.get_guest_principal(first_request)
        self.assertTrue(first_principal)
        second = self.client.post("/api/analyze", content=BODY,
                                 headers=envelope(ip="198.51.100.5", fields={"cookie": "wajeez_ask_session=" + first_cookie}))
        self.assertEqual(second.status_code, 200)
        changed_request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        self.assertEqual(self.sessions.get_guest_principal(changed_request), first_principal)
        self.assertNotEqual(self.limits._quota_identity(first_request, None), self.limits._quota_identity(changed_request, None))
        self.client.cookies.clear()
        third = self.client.post("/api/analyze", content=BODY, headers=envelope())
        self.assertEqual(third.status_code, 200)
        other_request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        self.assertNotEqual(self.sessions.get_guest_principal(other_request), first_principal)
        self.assertEqual(self.limits._quota_identity(first_request, None), self.limits._quota_identity(other_request, None))

    def test_signed_analyze_to_chat_reuses_guest_session_with_changed_ip(self):
        analyze = self.client.post("/api/analyze", content=BODY, headers=envelope())
        self.assertEqual(analyze.status_code, 200)
        cookie = self.client.cookies.get("wajeez_ask_session")
        analyze_request = self.effect(self.analyze, "acquire_analysis_quota").call_args.args[0]
        response = self.client.post("/api/chat", content=CHAT_BODY,
                                    headers=envelope(body=CHAT_BODY, path="/api/chat", ip="198.51.100.22",
                                                     fields={"cookie": "wajeez_ask_session=" + cookie}))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("set-cookie", response.headers)
        chat_request = self.effect(self.chat, "enforce_rate_limit").call_args.kwargs["request"]
        self.assertEqual(chat_request.client.host, "198.51.100.22")
        self.assertEqual(self.sessions.get_guest_principal(chat_request),
                         self.sessions.get_guest_principal(analyze_request))
        self.assertEqual(self.effect(self.chat, "load_saved_analysis_context").call_count, 1)


if __name__ == "__main__":
    unittest.main()
