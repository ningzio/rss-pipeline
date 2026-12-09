"""Cryptographic and protocol checks with local RS256 keys and mock HTTP transport."""

import asyncio
import json
import time
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from rss_pipeline.oauth import FLOW_SECONDS, MAX_FLOWS, PROVIDERS, OAuthService


@pytest.fixture
def signing_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="fixture-key", alg="RS256", use="sig")
    return key, jwk


def exchange(
    signing_key,
    *,
    provider="google",
    override=None,
    nonce="match",
    profile=None,
    token_override=None,
):
    key, jwk = signing_key
    calls = []

    async def run():
        def respond(request):
            calls.append(request)
            if str(request.url) == PROVIDERS[provider]["jwks"]:
                return httpx.Response(200, json={"keys": [jwk]})
            if str(request.url) == PROVIDERS[provider]["token"]:
                claims = {
                    "sub": "123",
                    "iss": PROVIDERS[provider]["issuers"][0],
                    "aud": "fixture-client",
                    "exp": int(time.time()) + 60,
                    "iat": int(time.time()),
                    "nonce": nonce,
                    "email": "reader@example.test",
                    "email_verified": True,
                    "name": "Fixture",
                }
                claims.update(override or {})
                encoded = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "fixture-key"})
                return httpx.Response(
                    200,
                    json=token_override or {"id_token": encoded, "access_token": "only-in-memory"},
                )
            return httpx.Response(200, json=profile or {"sub": "123", "active": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            service = OAuthService(http)
            state, flow, _ = service.begin(
                provider, "fixture-client", "https://test/callback", "login", "/reader"
            )
            flow.nonce = "match"
            identity = await service.exchange(
                flow, "fixture-code", "fixture-client", "fixture-secret"
            )
            assert flow.verifier in calls[0].content.decode()
            assert "code_verifier" in parse_qs(calls[0].content.decode())
            assert identity.subject == "123"
            assert "only-in-memory" not in repr(identity)
            assert "only-in-memory" not in repr(service.flows)
            assert state in service.flows
            if provider == "google":
                assert calls[-1].url == PROVIDERS["google"]["userinfo"]
                assert calls[-1].headers["Authorization"] == "Bearer only-in-memory"
            return identity

    return asyncio.run(run())


def test_oidc_signature_claims_pkce_and_fixed_endpoints(signing_key):
    identity = exchange(signing_key)
    assert identity.email_verified
    assert identity.provider == "google"


def test_google_profile_picture_comes_from_subject_checked_userinfo(signing_key):
    identity = exchange(
        signing_key,
        profile={"sub": "123", "picture": "https://lh3.googleusercontent.com/avatar"},
    )
    assert identity.picture == "https://lh3.googleusercontent.com/avatar"


@pytest.mark.parametrize("picture", [
    None, "", "javascript:alert(1)", "http://example.test/avatar",
    "https://user:password@example.test/avatar", "https://[invalid",
])
def test_google_userinfo_picture_falls_back_without_a_valid_https_url(signing_key, picture):
    identity = exchange(signing_key, profile={"sub": "123", "picture": picture})
    assert identity.picture is None


def test_google_userinfo_rejects_subject_mismatch(signing_key):
    with pytest.raises(ValueError, match="subject_mismatch"):
        exchange(signing_key, profile={"sub": "different", "picture": "https://example.test/a"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "https://attacker.example"},
        {"aud": "another-client"},
        {"exp": 1},
        {"sub": ""},
        {"sub": 123},
        {"azp": "another-client"},
        {"aud": ["fixture-client", "other"]},
    ],
)
def test_oidc_rejects_invalid_claims(signing_key, overrides):
    with pytest.raises((ValueError, jwt.PyJWTError)):
        exchange(signing_key, override=overrides)


def test_oidc_rejects_nonce_and_missing_token(signing_key):
    with pytest.raises(ValueError, match="nonce_invalid"):
        exchange(signing_key, nonce="attacker")
    with pytest.raises(jwt.PyJWTError):
        exchange(signing_key, token_override={"access_token": "no-id-token"})


def test_linuxdo_cross_checks_subject_active_and_silenced(signing_key):
    assert exchange(signing_key, provider="linuxdo").subject == "123"
    for profile in (
        {"sub": "different", "active": True},
        {"sub": "123", "active": False},
        {"sub": "123", "active": True, "silenced": True},
    ):
        with pytest.raises(ValueError):
            exchange(signing_key, provider="linuxdo", profile=profile)


def test_oidc_rejects_unknown_key_and_algorithm(signing_key):
    async def run():
        key, jwk = signing_key
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"keys": [jwk]}))
        ) as http:
            service = OAuthService(http)
            hs = jwt.encode(
                {"sub": "123"}, "fixture-" * 8, algorithm="HS256", headers={"kid": "fixture-key"}
            )
            with pytest.raises(ValueError):
                await service._claims("google", hs, "fixture", "nonce")
            wrong = jwt.encode({"sub": "123"}, key, algorithm="RS256", headers={"kid": "unknown"})
            with pytest.raises(ValueError):
                await service._claims("google", wrong, "fixture", "nonce")

    asyncio.run(run())


def test_github_always_fetches_user_and_never_uses_login_as_key():
    async def run():
        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(
                200,
                json={"access_token": "fixture-transient"}
                if len(calls) == 1
                else {"id": 123, "login": "mutable-name", "email": None},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            service = OAuthService(http)
            _, flow, _ = service.begin(
                "github", "client", "https://test/callback", "login", "/reader"
            )
            result = await service.exchange(flow, "code", "client", "secret")
            assert result.subject == "123" and result.username == "mutable-name"
            assert len(calls) == 2
            assert calls[1].url == PROVIDERS["github"]["userinfo"]
            assert calls[1].headers["Authorization"] == "Bearer fixture-transient"

    asyncio.run(run())


def test_flows_single_use_browser_binding_expiry_and_capacity(monkeypatch):
    async def run():
        async with httpx.AsyncClient() as http:
            service = OAuthService(http)
            state, flow, _ = service.begin(
                "google",
                "fixture",
                "https://test/cb",
                "link",
                "/reader",
                expected_user="user",
                expected_session="session",
            )
            with pytest.raises(ValueError):
                service.consume(state, "wrong-browser", "google")
            with pytest.raises(ValueError):
                service.consume(state, flow.binding, "github")
            assert service.consume(state, flow.binding, "google") is flow
            with pytest.raises(ValueError):
                service.consume(state, flow.binding, "google")
            state, flow, _ = service.begin(
                "google", "fixture", "https://test/cb", "login", "/reader"
            )
            expired_time = flow.expires_at + 1
            monkeypatch.setattr("rss_pipeline.oauth.time.time", lambda: expired_time)
            with pytest.raises(ValueError):
                service.consume(state, flow.binding, "google")
            assert not service.flows
            service.flows = {str(i): flow for i in range(MAX_FLOWS)}
            flow.expires_at += FLOW_SECONDS
            with pytest.raises(ValueError, match="flow_capacity"):
                service.begin("google", "fixture", "https://test/cb", "login", "/reader")

    asyncio.run(run())
