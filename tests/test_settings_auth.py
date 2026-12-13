import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from rss_pipeline import auth

TOKEN = "settings-test-token"
ORIGIN = {"Origin": "https://testserver"}


@pytest.mark.parametrize("target", [
    "/reader/settings?tab=account",
    "/reader/settings?tab=account&section=sessions",
    "/reader/settings?tab=account&section=reading-info",
    "/reader/settings?tab=account&section=reading-info&panel=records",
    "/reader/settings?tab=access",
    "/reader/settings?tab=subscriptions",
    "/reader/settings?tab=workflows",
    "/reader/settings?tab=workflows&workflow=Article_01",
    "/reader/settings?tab=workflows&workflow=articles-zh&panel=runs",
    "/reader/settings?tab=workflows&panel=advanced",
    "/reader/settings?tab=ai",
    "/reader/settings?tab=ai&provider=fixture-openai",
    "/reader/settings?tab=ai&panel=advanced",
    "/reader/settings?workflow=articles-zh&tab=workflows",
    "/reader/settings?tab=workflows&workflow=" + "A" * 64,
    "/reader/settings?tab=ai&provider=" + "a" * 64,
])
def test_safe_return_allows_settings_tab_deep_links(target):
    assert auth.safe_return(target) == target


@pytest.mark.parametrize("target", [
    "/reader/settings?tab=account&next=https://attacker.example",
    "/reader/settings?tab=account#sessions",
    "https://attacker.example/reader/settings?tab=account",
    "//attacker.example/reader/settings?tab=account",
    "/reader/settings?tab=account&token=credential",
    "/reader/settings?tab=account&emergency=1",
    "/reader/settings?tab=account&tab=ai",
    "/reader/settings?tab=account&section=sessions&section=reading-info",
    "/reader/settings?tab=account&section=sessions%26next=https://attacker.example",
    "/reader/settings?tab=account%23sessions",
    "/reader/settings?tab=account%0d%0aLocation:https://attacker.example",
    "/reader/settings?tab=account%5cattacker",
    "/reader/settings?tab=account%2523sessions",
    "/reader/settings?tab=account&",
    "/reader/settings?tab=account&section",
    "/reader/settings?tab=account&section=sessions=extra",
    "/reader/settings?tab=account&section=",
    "/reader/settings?tab=unknown",
    "/reader/settings?tab=access&panel=advanced",
    "/reader/settings?tab=subscriptions&workflow=articles-zh",
    "/reader/settings?tab=workflows&provider=fixture-openai",
    "/reader/settings?tab=ai&workflow=articles-zh",
    "/reader/settings?tab=ai&provider=Uppercase",
    "/reader/settings?tab=ai&provider=" + "a" * 65,
    "/reader/settings?tab=workflows&workflow=" + "A" * 65,
    "/reader/settings?tab=workflows&workflow=-invalid",
    "/reader/settings?tab=workflows&workflow=../other",
    "/reader/settings?tab=workflows&workflow=https://attacker.example",
    "/reader/settings?tab=workflows&workflow=credentials@example.test",
    "/reader/settings?tab=workflows&workflow=%2561rticles-zh",
    "/reader/settings?tab=workflows&panel=runs",
    "/reader/settings?tab=workflows&panel=records",
    "/reader/settings?tab=ai&provider=fixture-openai&panel=advanced",
    "/reader/settings?tab=ai&provider=fixture-openai&panel=runs",
    "/reader/settings?tab=account&panel=records",
    "/reader/settings?tab=account&section=sessions&panel=records",
    "/reader/settings?tab=account&section=unknown",
    "/reader/settings?tab=account&section=" + "x" * 512,
])
def test_safe_return_rejects_unsafe_or_invalid_settings_queries(target):
    assert auth.safe_return(target) == "/reader"


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(auth, "FAILURE_DELAY", 0)
    app = FastAPI()
    app.include_router(auth.router)

    @app.api_route("/protected", methods=["GET", "PUT", "POST", "DELETE"])
    def protected(_=Depends(auth.require_admin)):
        return {"ok": True}

    return TestClient(app, base_url="https://testserver")


def login(client, token=TOKEN, headers=ORIGIN):
    return client.post("/reader/api/auth/login", json={"token": token}, headers=headers)


def test_session_has_absolute_lifetime_and_secure_cookie(auth_client, monkeypatch):
    now = [1_800_000_000]
    monkeypatch.setattr(auth.time, "time", lambda: now[0])
    response = login(auth_client)
    assert response.status_code == 200
    assert TOKEN not in response.text
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie
    assert "Path=/" in cookie
    expiry = response.json()["expires_at"]
    assert expiry == now[0] + auth.SESSION_SECONDS
    assert response.headers["cache-control"] == "no-store"
    now[0] += auth.SESSION_SECONDS - 1
    response = auth_client.get("/reader/api/auth/session")
    assert response.json() == {"authenticated": True, "kind": "admin_emergency", "user": None, "admin_authenticated": True, "expires_at": expiry}
    assert "set-cookie" not in response.headers
    now[0] += 1
    assert auth_client.get("/reader/api/auth/session").json() == {"authenticated": False, "kind": "anonymous"}
    assert auth_client.get("/protected").status_code == 401


def test_cookie_tampering_and_token_rotation_revoke_access(auth_client, monkeypatch):
    assert login(auth_client).status_code == 200
    original = auth_client.cookies.get(auth.EMERGENCY_COOKIE)
    tampered = original[:-1] + ("0" if original[-1] != "0" else "1")
    assert auth_client.get("/protected", headers={"Cookie": f"{auth.EMERGENCY_COOKIE}={tampered}"}).status_code == 401
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "rotated-test-token")
    assert auth_client.get("/protected").status_code == 401


@pytest.mark.parametrize("value", ["", "garbage", "1.2.a.b", "9" * 9000])
def test_malformed_cookies_are_rejected(auth_client, value):
    assert auth_client.get("/protected", headers={"Cookie": f"{auth.COOKIE_NAME}={value}"}).status_code == 401


def test_cookie_writes_require_origin_and_reject_cross_origin(auth_client):
    assert login(auth_client).status_code == 200
    assert auth_client.get("/protected").status_code == 200
    for method in ("put", "post", "delete"):
        call = getattr(auth_client, method)
        for headers in (
            {}, {"Origin": "https://attacker.example"}, {"Origin": "http://testserver"},
            {"Origin": "https://testserver.attacker.example"},
            {"Origin": "https://testserver", "Sec-Fetch-Site": "cross-site"},
        ):
            assert call("/protected", headers=headers).status_code == 403
        assert call("/protected", headers=ORIGIN).status_code == 200


def test_login_and_logout_reject_csrf_and_logout_clears_cookie(auth_client):
    for headers in ({}, {"Origin": "https://attacker.example"}, {"Origin": "null"}):
        assert login(auth_client, headers=headers).status_code == 403
    assert login(auth_client).status_code == 200
    assert auth_client.post("/reader/api/auth/logout").status_code == 403
    response = auth_client.post("/reader/api/auth/logout", headers=ORIGIN)
    assert response.status_code == 200
    assert response.json() == {"authenticated": False}
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert auth_client.get("/protected").status_code == 401
    assert auth_client.post("/reader/api/auth/logout", headers=ORIGIN).status_code == 401


def test_bearer_clients_remain_supported_and_bad_bearer_cannot_use_cookie(auth_client):
    assert auth_client.put("/protected", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert login(auth_client).status_code == 200
    assert auth_client.get("/protected", headers={"Authorization": "Bearer incorrect"}).status_code == 401
    assert auth_client.get("/protected", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401


def test_absent_admin_token_disables_settings(auth_client, monkeypatch):
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
    assert login(auth_client).status_code == 503
    assert auth_client.get("/protected").status_code == 503


def test_invalid_login_is_delayed_limited_and_never_echoed(auth_client, monkeypatch):
    delays = []

    async def record_delay(seconds):
        delays.append(seconds)

    monkeypatch.setattr(auth, "FAILURE_DELAY", 0.2)
    monkeypatch.setattr(auth.asyncio, "sleep", record_delay)
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    for index in range(auth.FAILURE_LIMIT):
        response = login(auth_client, token="incorrect-private-value")
        assert response.status_code == 401
        assert "incorrect-private-value" not in response.text
        assert "set-cookie" not in response.headers
        assert delays[-1] == pytest.approx(0.2 * (index + 1))
    response = login(auth_client)
    assert response.status_code == 429
    assert response.headers["retry-after"] == str(auth.FAILURE_WINDOW)
    now[0] += auth.FAILURE_WINDOW
    assert login(auth_client).status_code == 200


def test_parallel_logins_reserve_attempts_before_body_read(auth_client, monkeypatch):
    original = auth._login_value

    async def slow_body(request):
        await asyncio.sleep(0.03)
        return await original(request)

    monkeypatch.setattr(auth, "_login_value", slow_body)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: login(auth_client, token="wrong").status_code, range(12)))
    assert results.count(401) == auth.FAILURE_LIMIT
    assert results.count(429) == 12 - auth.FAILURE_LIMIT


def test_login_body_is_bounded_and_bad_json_never_exposes_input(auth_client):
    response = auth_client.post(
        "/reader/api/auth/login", content=b"sensitive-invalid-json", headers=ORIGIN
    )
    assert response.status_code == 401
    assert "sensitive-invalid-json" not in response.text
    assert login(auth_client, token="x" * (auth.MAX_LOGIN_BYTES + 1)).status_code == 401
    assert auth_client.post(
        "/reader/api/auth/login", content=b'{"token":"\\ud800"}', headers=ORIGIN,
    ).status_code == 401
    assert auth_client.get("/protected").status_code == 401


def test_limit_memory_is_bounded_and_global_limit_cannot_be_evicted():
    limits = auth.LoginLimits()
    for index in range(auth.MAX_CLIENTS + 10):
        limits.check(str(index), 1.0)
    assert len(limits.clients) == auth.MAX_CLIENTS
    limits.global_failures.extend([2.0] * auth.GLOBAL_FAILURE_LIMIT)
    with pytest.raises(HTTPException) as exception:
        limits.check("new-client", 2.0)
    assert exception.value.status_code == 429


def test_every_legacy_admin_endpoint_requires_authentication(monkeypatch):
    from rss_pipeline.admin import router as admin_router

    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", TOKEN)
    app = FastAPI()
    app.include_router(admin_router)
    client = TestClient(app, base_url="https://testserver")
    checked = []
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/admin/api/"):
            continue
        path = re.sub(r"\{[^}]+\}", "fixture", path)
        for method in operations:
            response = client.request(method, path, json={})
            assert response.status_code == 401, (method, path, response.text)
            assert response.headers["cache-control"] == "no-store"
            checked.append((method, path))
    assert len(checked) >= 14


def test_cookie_csrf_guards_every_legacy_admin_write(monkeypatch):
    from rss_pipeline.admin import router as admin_router

    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", TOKEN)
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(admin_router)
    client = TestClient(app, base_url="https://testserver")
    assert login(client).status_code == 200
    checked = []
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/admin/api/"):
            continue
        path = re.sub(r"\{[^}]+\}", "fixture", path)
        for method in {method.upper() for method in operations} - auth.SAFE_METHODS:
            response = client.request(method, path, json={}, headers={"Origin": "https://evil.example"})
            assert response.status_code == 403, (method, path, response.text)
            checked.append((method, path))
    assert len(checked) >= 7


def test_subscription_settings_require_auth_and_cookie_csrf(monkeypatch):
    from rss_pipeline.subscriptions import router as subscriptions_router

    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", TOKEN)
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(subscriptions_router)
    client = TestClient(app, base_url="https://testserver")
    operations = []
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith("/reader/api/settings/"):
            continue
        for method in methods:
            target = re.sub(r"\{[^}]+\}", "fixture", path)
            response = client.request(method, target, json={})
            assert response.status_code == 401, (method, path, response.text)
            operations.append((method, target))
    assert len(operations) >= 5
    assert login(client).status_code == 200
    for method, target in operations:
        if method.upper() not in auth.SAFE_METHODS:
            response = client.request(method, target, json={}, headers={"Origin": "https://evil.example"})
            assert response.status_code == 403, (method, target, response.text)
