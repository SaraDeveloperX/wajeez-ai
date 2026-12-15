import unittest

from app.main import _normalize_cors_origins, app


class CorsConfigurationTests(unittest.TestCase):
    def test_origins_are_exact_deduplicated_and_ignore_trailing_slashes(self):
        self.assertEqual(
            _normalize_cors_origins(
                " https://wajeez.example/,https://wajeez.example,"
                "https://preview.example/ "
            ),
            ["https://wajeez.example", "https://preview.example"],
        )

    def test_api_enables_cookie_credentials_for_exact_origins(self):
        cors_middleware = next(
            middleware
            for middleware in app.user_middleware
            if middleware.cls.__name__ == "CORSMiddleware"
        )
        self.assertTrue(cors_middleware.kwargs["allow_credentials"])
        self.assertNotIn("*", cors_middleware.kwargs["allow_origins"])

    def test_credentialed_origins_reject_wildcards_and_non_origin_urls(self):
        for origin in ("*", "https://*.example", "https://example/path",
                       "https://user:password@example", "https://example?x=1"):
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    _normalize_cors_origins(origin)


if __name__ == "__main__":
    unittest.main()
