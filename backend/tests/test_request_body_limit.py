import unittest

from app.services.request_body_limit import RequestBodyLimitMiddleware


class RequestBodyLimitTests(unittest.IsolatedAsyncioTestCase):
    async def run_request(self, *, headers=(), messages=(), path="/api/chat", method="POST"):
        seen = []
        sent = []
        pending = iter(messages)
        reads = 0

        async def receive():
            nonlocal reads
            reads += 1
            return next(pending, {"type": "http.disconnect"})

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            seen.append(await receive())
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware = RequestBodyLimitMiddleware(app, max_bytes=5)
        await middleware({"type": "http", "method": method, "path": path,
                          "headers": list(headers)}, receive, send)
        return seen, sent, reads

    async def test_declared_oversize_rejected_without_reading(self):
        seen, sent, reads = await self.run_request(headers=[(b"content-length", b"6")])
        self.assertFalse(seen)
        self.assertEqual(reads, 0)
        self.assertEqual(sent[0]["status"], 413)

    async def test_chunked_oversize_rejected_before_app(self):
        seen, sent, reads = await self.run_request(messages=[
            {"type": "http.request", "body": b"abc", "more_body": True},
            {"type": "http.request", "body": b"def", "more_body": False},
        ])
        self.assertFalse(seen)
        self.assertEqual(reads, 2)
        self.assertEqual(sent[0]["status"], 413)

    async def test_exact_limit_replayed_unchanged(self):
        seen, sent, _ = await self.run_request(headers=[(b"content-length", b"5")], messages=[
            {"type": "http.request", "body": b"ab", "more_body": True},
            {"type": "http.request", "body": b"cde", "more_body": False},
        ])
        self.assertEqual(seen, [{"type": "http.request", "body": b"abcde", "more_body": False}])
        self.assertEqual(sent[0]["status"], 200)

    async def test_invalid_or_duplicate_lengths_rejected(self):
        for headers in ([(b"content-length", b"invalid")],
                        [(b"content-length", b"1"), (b"content-length", b"1")]):
            with self.subTest(headers=headers):
                seen, sent, reads = await self.run_request(headers=headers)
                self.assertFalse(seen)
                self.assertEqual(reads, 0)
                self.assertEqual(sent[0]["status"], 400)

    async def test_declared_length_mismatch_rejected(self):
        seen, sent, _ = await self.run_request(headers=[(b"content-length", b"5")], messages=[
            {"type": "http.request", "body": b"abc", "more_body": False},
        ])
        self.assertFalse(seen)
        self.assertEqual(sent[0]["status"], 400)

    async def test_non_api_and_safe_methods_pass_through(self):
        for kwargs in ({"path": "/health"}, {"method": "OPTIONS"}):
            seen, sent, _ = await self.run_request(headers=[(b"content-length", b"99")], **kwargs)
            self.assertTrue(seen)
            self.assertEqual(sent[0]["status"], 200)

    async def test_disconnected_request_never_reaches_app(self):
        seen, sent, _ = await self.run_request()
        self.assertFalse(seen)
        self.assertFalse(sent)
