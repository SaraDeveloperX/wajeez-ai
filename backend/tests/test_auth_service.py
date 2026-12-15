"""Real signatures and a transport-level JWKS fixture; no Supabase calls."""

import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from starlette.requests import Request

from app.services import auth_service


PROJECT_URL = "https://auth-fixture.supabase.co"
ISSUER = PROJECT_URL + "/auth/v1"
JWKS_URL = ISSUER + "/.well-known/jwks.json"
SECRET = "explicit-legacy-test-secret-with-enough-entropy"
USER_ID = "71ad563c-0139-44f1-a363-1e13b662ab85"


def key_pair(kid="current"):
    private = ec.generate_private_key(ec.SECP256R1())
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    public.update(kid=kid, alg="ES256", use="sig", key_ops=["verify"])
    return private, public


def claims(**changes):
    return {"iss": ISSUER, "aud": "authenticated", "sub": USER_ID,
            "role": "authenticated", "exp": int(time.time()) + 300, **changes}


def token(private, kid="current", payload=None, headers=None):
    return jwt.api_jws.encode(json.dumps(payload if payload is not None else claims()).encode(),
                              private, algorithm="ES256", headers={"kid": kid, **(headers or {})})


def request(authorization=None):
    headers = [] if authorization is None else [(b"authorization", authorization.encode())]
    return Request({"type": "http", "headers": headers})


def verify(encoded):
    return auth_service.get_optional_user_id(request("Bearer " + encoded))


def reject(encoded, status=401):
    with pytest.raises(HTTPException) as error:
        verify(encoded)
    assert error.value.status_code == status


@pytest.fixture
def jwks(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", PROJECT_URL)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    # Each test owns its clock and cache, including when run against the old verifier.
    cache_type = getattr(auth_service, "_JWKSCache", None)
    if cache_type is not None:
        monkeypatch.setattr(auth_service, "_jwks_cache", cache_type())
    state = {"time": 1000.0, "keys": [], "requests": [], "status": 200}
    monkeypatch.setattr(auth_service, "_monotonic", lambda: state["time"], raising=False)

    def serve(incoming):
        state["requests"].append(str(incoming.url))
        assert str(incoming.url) == state.get("url", JWKS_URL)
        if state.get("error"):
            raise httpx.ConnectError("fixture outage", request=incoming)
        if "body" in state:
            return httpx.Response(state["status"], content=state["body"])
        return httpx.Response(state["status"], json={"keys": state["keys"]},
                              headers=state.get("headers", {}))

    client_type = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_type(
        **kwargs, transport=httpx.MockTransport(serve)))
    return state


def test_valid_es256_without_legacy_secret(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    assert verify(token(private)) == USER_ID
    assert verify(token(private)) == USER_ID
    assert jwks["requests"] == [JWKS_URL]


@pytest.mark.parametrize("required", ["true", "false"])
def test_invalid_supplied_credentials_never_become_guest(jwks, monkeypatch, required):
    monkeypatch.setenv("REQUIRE_AUTH", required)
    for authorization in ("Bearer forged", "Bearer ", "Basic abc", "", "Bearer a b"):
        with pytest.raises(HTTPException) as error:
            auth_service.get_optional_user_id(request(authorization))
        assert error.value.status_code == 401


def test_missing_credentials_follow_require_auth(jwks, monkeypatch):
    with pytest.raises(HTTPException) as error:
        auth_service.get_optional_user_id(request())
    assert error.value.status_code == 401
    monkeypatch.setenv("REQUIRE_AUTH", "false")
    assert auth_service.get_optional_user_id(request()) is None


@pytest.mark.parametrize("algorithm", ["ES256", "HS256"])
@pytest.mark.parametrize("change", [
    {"iss": "https://attacker.example/auth/v1"}, {"iss": None}, {"iss": 123},
    {"aud": "service_role"}, {"aud": ["authenticated", "other"]},
    {"exp": int(time.time()) - 60}, {"exp": "9999999999"}, {"exp": True},
    {"exp": {}}, {"nbf": None}, {"iat": []},
    {"exp": float("inf")}, {"iat": float("inf")}, {"nbf": float("inf")},
    {"sub": ""}, {"sub": " "}, {"sub": 123}, {"sub": None},
    {"role": "service_role"}, {"role": "anon"},
    {"nbf": int(time.time()) + 600}, {"iat": int(time.time()) + 600},
])
def test_invalid_claims_rejected_for_both_algorithms(jwks, monkeypatch, algorithm, change):
    private, public = key_pair()
    jwks["keys"] = [public]
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    encoded = (token(private, payload=claims(**change)) if algorithm == "ES256"
               else jwt.api_jws.encode(json.dumps(claims(**change)).encode(), SECRET, algorithm="HS256"))
    reject(encoded)


@pytest.mark.parametrize("missing", ["iss", "aud", "exp", "sub", "role"])
def test_required_claims(jwks, missing):
    private, public = key_pair()
    jwks["keys"] = [public]
    payload = claims()
    del payload[missing]
    reject(token(private, payload=payload))


def test_forged_signature_and_modified_payload(jwks):
    private, public = key_pair()
    attacker, _ = key_pair()
    jwks["keys"] = [public]
    reject(token(attacker))
    encoded = token(private).split(".")
    encoded[1] = jwt.utils.base64url_encode(json.dumps(claims(sub="victim")).encode()).decode()
    reject(".".join(encoded))


@pytest.mark.parametrize("kid", [None, "", 12, "a" * 129, "unknown"])
def test_missing_invalid_unknown_kid(jwks, kid):
    private, public = key_pair()
    jwks["keys"] = [public]
    # Sign the malformed header, bypassing PyJWT's encoder validation, so this
    # test would catch a verifier that ignored kid and simply chose the first key.
    header = jwt.utils.base64url_encode(json.dumps({"alg": "ES256", "kid": kid}).encode())
    payload = jwt.utils.base64url_encode(json.dumps(claims()).encode())
    signing_input = header + b"." + payload
    signature = jwt.algorithms.ECAlgorithm(jwt.algorithms.ECAlgorithm.SHA256).sign(signing_input, private)
    reject((signing_input + b"." + jwt.utils.base64url_encode(signature)).decode())


def test_legacy_hs256_is_explicit_and_independent(jwks, monkeypatch):
    encoded = jwt.encode(claims(), SECRET, algorithm="HS256")
    reject(encoded)
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    assert verify(encoded) == USER_ID
    reject(jwt.encode(claims(), "attacker-secret-that-is-at-least-32-bytes", algorithm="HS256"))
    assert jwks["requests"] == []


def test_no_fallback_after_es256_failure(jwks, monkeypatch):
    private, public = key_pair()
    jwks["keys"] = [public]
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    forged = jwt.encode(claims(), SECRET, algorithm="HS256").split(".")
    forged[0] = jwt.utils.base64url_encode(b'{"alg":"ES256","kid":"current"}').decode()
    reject(".".join(forged))
    reject(token(private, kid="unknown"))


def test_public_key_cannot_be_used_as_hmac_secret(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    assert verify(token(private)) == USER_ID
    der = private.public_key().public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)
    # Construct the malicious input independently of PyJWT's encoder: newer
    # versions correctly refuse asymmetric key material for HS256 signing.
    encode = jwt.utils.base64url_encode
    header = encode(b'{"alg":"HS256","kid":"current","typ":"JWT"}')
    payload = encode(json.dumps(claims()).encode())
    unsigned = header + b"." + payload
    signature = encode(hmac.new(der, unsigned, hashlib.sha256).digest())
    reject((unsigned + b"." + signature).decode())


@pytest.mark.parametrize("algorithm", ["none", "HS384", "ES384", "RS256"])
def test_unapproved_algorithms_never_fetch_keys(jwks, algorithm):
    encoded = jwt.encode(claims(), "", algorithm="none").split(".")
    encoded[0] = jwt.utils.base64url_encode(json.dumps({"alg": algorithm, "kid": "current"}).encode()).decode()
    reject(".".join(encoded))
    assert jwks["requests"] == []


def test_header_and_claim_urls_do_not_control_discovery(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    headers = {"jku": "https://attacker.example/jwks", "x5u": "http://169.254.169.254/",
               "jwk": key_pair("attacker")[1]}
    assert verify(token(private, headers=headers)) == USER_ID
    reject(token(private, payload=claims(iss="https://attacker.example/auth/v1"), headers=headers))
    assert jwks["requests"] == [JWKS_URL]


def test_unknown_key_refreshes_on_rotation_and_is_rate_bounded(jwks):
    old_private, old_public = key_pair("old")
    new_private, new_public = key_pair("new")
    jwks["keys"] = [old_public]
    assert verify(token(old_private, "old")) == USER_ID
    jwks["keys"] = [old_public, new_public]
    jwks["time"] += 31
    assert verify(token(new_private, "new")) == USER_ID
    assert verify(token(old_private, "old")) == USER_ID
    for index in range(20):
        reject(token(new_private, "unknown-" + str(index)))
    assert len(jwks["requests"]) == 2


def test_expiry_discards_revoked_keys(jwks):
    old_private, old_public = key_pair("old")
    new_private, new_public = key_pair("new")
    jwks["keys"] = [old_public]
    assert verify(token(old_private, "old")) == USER_ID
    jwks["time"] += 301
    jwks["keys"] = [new_public]
    reject(token(old_private, "old"))
    assert verify(token(new_private, "new")) == USER_ID
    assert len(jwks["requests"]) == 2


def test_outage_never_uses_expired_keys_and_retries_are_bounded(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    assert verify(token(private)) == USER_ID
    jwks["time"] += 301
    jwks["error"] = True
    for _ in range(10):
        reject(token(private), status=503)
    assert len(jwks["requests"]) == 2
    jwks["time"] += 31
    jwks["error"] = False
    assert verify(token(private)) == USER_ID


def test_failed_unknown_key_refresh_keeps_only_unexpired_known_keys(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    assert verify(token(private)) == USER_ID
    jwks["time"] += 31
    jwks["error"] = True
    reject(token(private, "unknown"), status=503)
    assert verify(token(private)) == USER_ID


def test_concurrent_verification_shares_one_fetch(jwks):
    private, public = key_pair()
    jwks["keys"] = [public]
    encoded = token(private)
    with ThreadPoolExecutor(max_workers=8) as executor:
        assert list(executor.map(verify, [encoded] * 24)) == [USER_ID] * 24
    assert jwks["requests"] == [JWKS_URL]


@pytest.mark.parametrize("mutation", [
    {"alg": "HS256"}, {"kty": "oct"}, {"crv": "P-384"},
    {"use": "enc"}, {"key_ops": ["sign"]}, {"x": "invalid"}, {"d": "private"},
])
def test_incompatible_or_malformed_jwk_is_rejected(jwks, mutation):
    private, public = key_pair()
    jwks["keys"] = [{**public, **mutation}]
    reject(token(private))


def test_duplicate_kids_fail_closed(jwks):
    private, public = key_pair()
    jwks["keys"] = [public, key_pair()[1]]
    reject(token(private), status=503)


@pytest.mark.parametrize("body", [b"not json", b'{}', b'{"keys":{}}', b"x" * 65537],
                         ids=["invalid-json", "missing-keys", "invalid-keys", "oversized"])
def test_malformed_or_oversized_jwks_fails_closed(jwks, body):
    private, _ = key_pair()
    jwks["body"] = body
    reject(token(private), status=503)


def test_jwks_redirect_is_not_followed(jwks):
    private, _ = key_pair()
    jwks.update(status=302, headers={"location": "https://attacker.example/jwks"})
    reject(token(private), status=503)
    assert jwks["requests"] == [JWKS_URL]


def test_project_change_never_reuses_previous_project_keys(jwks, monkeypatch):
    private, public = key_pair()
    jwks["keys"] = [public]
    assert verify(token(private)) == USER_ID
    monkeypatch.setenv("SUPABASE_URL", "https://other.supabase.co")
    jwks["url"] = "https://other.supabase.co/auth/v1/.well-known/jwks.json"
    jwks["keys"] = []
    reject(token(private, payload=claims(iss="https://other.supabase.co/auth/v1")))
    assert jwks["requests"] == [JWKS_URL, jwks["url"]]


@pytest.mark.parametrize("url", ["", "http://project.supabase.co", "https://user:pass@project.supabase.co",
                                PROJECT_URL + "/path", PROJECT_URL + "?q=x", PROJECT_URL + "#x"])
def test_invalid_trusted_configuration_fails_without_network(jwks, monkeypatch, url):
    private, _ = key_pair()
    monkeypatch.setenv("SUPABASE_URL", url)
    reject(token(private), status=500)
    assert jwks["requests"] == []


def test_deeply_nested_jwks_is_rejected(jwks):
    private, _ = key_pair()
    jwks["body"] = b'{"keys":' + b'[' * 1100 + b']' * 1100 + b'}'
    reject(token(private), status=503)


def test_deeply_nested_token_is_rejected(jwks):
    encoded = jwt.utils.base64url_encode(b'{"alg":"HS256","padding":' + b'[' * 1100
                                        + b']' * 1100 + b'}').decode()
    reject(encoded + ".e30.signature")


def test_duplicate_authorization_and_oversized_token_are_rejected(jwks):
    duplicated = Request({"type": "http", "headers": [
        (b"authorization", b"Bearer first"), (b"authorization", b"Bearer second")]})
    with pytest.raises(HTTPException) as error:
        auth_service.get_optional_user_id(duplicated)
    assert error.value.status_code == 401
    reject("x" * 16385)
    assert jwks["requests"] == []


@pytest.mark.parametrize("headers", [{"crit": ["extension"]}, {"b64": False}])
def test_unsupported_critical_headers_are_rejected(jwks, headers):
    encoded = jwt.encode(claims(), "", algorithm="none").split(".")
    encoded[0] = jwt.utils.base64url_encode(json.dumps({"alg": "ES256", "kid": "current",
                                                     **headers}).encode()).decode()
    reject(".".join(encoded))
    assert jwks["requests"] == []
