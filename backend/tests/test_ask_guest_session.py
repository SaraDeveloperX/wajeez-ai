import asyncio
import time
import importlib
import importlib.util
from http.cookies import SimpleCookie

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient


COOKIE_NAME = "wajeez_ask_session"
TOKEN_A = "A" * 43
TOKEN_B = "B" * 42 + "A"


def sessions():
    assert importlib.util.find_spec("app.services.ask_guest_session") is not None, (
        "Analyze must establish a guest session independent of the client IP"
    )
    return importlib.import_module("app.services.ask_guest_session")


def request(cookie=None, host="203.0.113.10", scheme="https", server="api.example.test"):
    headers = [] if cookie is None else [(b"cookie", f"{COOKIE_NAME}={cookie}".encode())]
    return Request({"type": "http", "method": "POST", "path": "/api/analyze",
                    "headers": headers, "client": (host, 1000), "scheme": scheme,
                    "server": (server, 443 if scheme == "https" else 80), "query_string": b""})


def session_app():
    service = sessions()
    app = FastAPI()
    app.add_middleware(service.AskGuestSessionMiddleware)

    @app.post("/api/analyze")
    @app.post("/api/chat")
    async def endpoint(request: Request):
        return {"session_available": service.get_guest_principal(request) is not None}

    return app


@pytest.fixture(autouse=True)
def development_environment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_ENV", "development")


def test_same_ip_different_sessions_have_distinct_access_principals():
    service = sessions()
    first = service.get_guest_principal(request(TOKEN_A))
    second = service.get_guest_principal(request(TOKEN_B))
    assert first and second and first != second
    assert first.startswith("guest-session:") and len(first) == 78
    assert TOKEN_A not in first and TOKEN_B not in second


def test_session_access_survives_client_ip_changes():
    service = sessions()
    assert service.get_guest_principal(request(TOKEN_A, host="203.0.113.10")) == (
        service.get_guest_principal(request(TOKEN_A, host="198.51.100.20"))
    )


@pytest.mark.parametrize("cookie", [None, "", "short", "A" * 42, "A" * 44,
                                    "!" * 43, "A" * 42 + "B"])
def test_missing_and_malformed_cookies_cannot_create_a_chat_principal(cookie):
    service = sessions()
    req = request(cookie)
    assert service.get_guest_principal(req) is None
    assert getattr(req.state, "ask_guest_session", None) is None


def test_analyze_issues_random_session_and_reuses_it_without_exposing_token():
    with TestClient(session_app(), base_url="https://api.example.test") as client:
        first = client.post("/api/analyze")
        cookie = SimpleCookie(first.headers["set-cookie"])[COOKIE_NAME]
        token = cookie.value
        assert len(token) == 43 and token not in first.text
        assert first.json() == {"session_available": True}
        assert client.post("/api/chat").json() == {"session_available": True}
        reused = client.post("/api/analyze")
        assert SimpleCookie(reused.headers["set-cookie"])[COOKIE_NAME].value == token
        client.cookies.clear()
        second = client.post("/api/analyze")
        assert SimpleCookie(second.headers["set-cookie"])[COOKIE_NAME].value != token


@pytest.mark.parametrize("base_url,production,secure,samesite", [
    ("http://localhost", False, False, "lax"),
    ("http://127.0.0.1", False, False, "lax"),
    ("https://localhost", False, True, "none"),
    ("https://api.example.test", False, True, "none"),
    ("http://localhost", True, True, "none"),
])
def test_issued_cookie_is_httponly_scoped_and_secure_outside_local_http(
    monkeypatch, base_url, production, secure, samesite,
):
    if production:
        monkeypatch.setenv("ENVIRONMENT", "production")
    with TestClient(session_app(), base_url=base_url) as client:
        response = client.post("/api/analyze")
    cookie = SimpleCookie(response.headers["set-cookie"])[COOKIE_NAME]
    assert cookie["httponly"]
    assert bool(cookie["secure"]) is secure
    assert cookie["samesite"].lower() == samesite
    assert cookie["path"] == "/api" and cookie["max-age"] == "86400"


def test_invalid_cookie_rotates_on_analyze_and_chat_never_mints():
    with TestClient(session_app(), base_url="https://api.example.test") as client:
        denied = client.post("/api/chat", headers={"Cookie": f"{COOKIE_NAME}=invalid"})
        assert denied.json() == {"session_available": False}
        assert "set-cookie" not in denied.headers
        analyzed = client.post("/api/analyze", headers={"Cookie": f"{COOKIE_NAME}=invalid"})
        token = SimpleCookie(analyzed.headers["set-cookie"])[COOKIE_NAME].value
        assert token != "invalid" and len(token) == 43
        assert analyzed.json() == {"session_available": True}


def test_new_analysis_refreshes_same_session_for_full_context_lifetime():
    with TestClient(session_app(), base_url="https://api.example.test") as client:
        client.post("/api/analyze")
        cookie = next(iter(client.cookies.jar))
        original = cookie.value
        cookie.expires = int(time.time()) + 10
        renewed = client.post("/api/analyze")
        assert "set-cookie" in renewed.headers
        refreshed = next(iter(client.cookies.jar))
        assert refreshed.value == original
        assert refreshed.expires > time.time() + 3600


def test_direct_analyze_call_establishes_guest_state(monkeypatch):
    service = sessions()
    from app.api import analyze
    from app.schemas.analyze_schema import AnalyzeRequest

    req = request()

    async def completed_workflow(body, user_id):
        return {"session_available": service.get_guest_principal(req) is not None}

    monkeypatch.setattr(analyze, "_analyze_repo_workflow", completed_workflow)
    result = asyncio.run(analyze.analyze_repo(
        AnalyzeRequest(github_url="https://github.com/example/repository"),
        user_id=None, request=req,
    ))
    assert result == {"session_available": True}


@pytest.mark.parametrize("failure", ["storage", "bundle_bound"])
def test_analyze_storage_failure_returns_recoverable_503(tmp_path, monkeypatch, failure):
    import httpx
    from app.api import analyze
    from app.schemas.analyze_schema import AnalyzeRequest
    from app.services import ask_evidence_bundle, github_service
    from test_performance_caching import Replay, surface_fixture

    monkeypatch.setenv("WAJEEZ_CODE_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("ENABLE_INITIAL_INDEXING", "false")
    fixture = surface_fixture()
    fixture["contents"] = {path: text for path, text in fixture["contents"].items() if "beta" not in path}
    fixture["tree"] = [row for row in fixture["tree"] if row["path"] in fixture["contents"]]
    replay = Replay(fixture)
    original_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(replay.handle)
        return original_client(*args, **kwargs)

    async def unavailable(bundle, *, principal):
        raise ask_evidence_bundle.AskPersistenceError("private storage error details")

    monkeypatch.setattr(github_service.httpx, "AsyncClient", client)
    monkeypatch.setattr(analyze, "save_ask_evidence_bundle", unavailable)
    if failure == "bundle_bound":
        monkeypatch.setenv("ENVIRONMENT", "production")
        def oversized(*args, **kwargs):
            raise ValueError("private evidence bound details")
        monkeypatch.setattr(analyze, "build_ask_evidence_bundle", oversized)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(analyze.analyze_repo(
            AnalyzeRequest(github_url="https://github.com/" + fixture["repository"]),
            user_id="alice", request=request(),
        ))
    assert raised.value.status_code == 503
    assert raised.value.detail["code"] == "ask_persistence_unavailable"
    assert raised.value.detail["retryable"] is True
    assert "private storage error" not in str(raised.value.detail)
