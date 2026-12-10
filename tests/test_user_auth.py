"""Account security and configuration integration with synthetic identities only."""

import json
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from rss_pipeline import auth
from rss_pipeline import users as users_module
from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.store import Database
from rss_pipeline.users import AccountError, Identity, UserStore, token_hash

ORIGIN = {"Origin": "https://testserver"}
ROOT = {"Authorization": "Bearer fixture-admin"}
ALICE = Identity(
    "google", "alice-sub", "Alice", "alice@example.com", True,
    picture="https://images.example.test/alice.png",
)
BOB = Identity("github", "200", "Bob", username="bob")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-admin")
    monkeypatch.delenv("AUTH_BOOTSTRAP_ADMINS", raising=False)
    monkeypatch.setenv("FIXTURE_OAUTH_ID", "fixture-client")
    monkeypatch.setenv("FIXTURE_OAUTH_SECRET", "fixture-secret")
    config = Config(
        auth={
            "allowlist": ["google_email:alice@example.com", "github:200"],
            "providers": {
                key: {
                    "client_id_env": "FIXTURE_OAUTH_ID",
                    "client_secret_env": "FIXTURE_OAUTH_SECRET",
                }
                for key in ("google", "github", "linuxdo")
            },
        }
    )
    app = create_app(config, tmp_path)

    @app.get("/fixture/personal")
    def personal(user=Depends(auth.require_reader_subject)):
        return {"subject": user["user_id"]}

    @app.put("/fixture/personal")
    def personal_write(user=Depends(auth.require_reader_subject)):
        return {"subject": user["user_id"]}

    with TestClient(app, base_url="https://testserver") as c:

        async def exchange(flow, code, *args):
            if code == "alice":
                return ALICE
            if code == "bob":
                return BOB
            if code == "unverified":
                return Identity("google", "unverified", email="alice@example.com")
            if code == "second":
                return Identity("github", "100", "Alice on GitHub")
            return Identity(flow.provider, "999", "Stranger")

        app.state.oauth.exchange = exchange
        yield c


def start(client, provider="google", intent="login", return_to="/reader/account"):
    result = client.post(
        f"/reader/api/auth/oauth/{provider}/start",
        headers=ORIGIN,
        json={"intent": intent, "return_to": return_to},
    )
    assert result.status_code == 200, result.text
    query = parse_qs(urlsplit(result.json()["authorization_url"]).query)
    return query["state"][0], query


def callback(client, state, code="alice", provider="google"):
    return client.get(
        f"/reader/api/auth/oauth/{provider}/callback",
        params={"state": state, "code": code},
        follow_redirects=False,
    )


def log_in(client, code="alice", provider="google"):
    state, _ = start(client, provider)
    response = callback(client, state, code, provider)
    assert "auth_result=success" in response.headers["location"], response.headers
    return client.get("/reader/api/auth/session").json()["user"]


def test_anonymous_probe_public_reader_and_private_admin(client):
    assert client.get("/reader/api/auth/session").json() == {
        "authenticated": False,
        "kind": "anonymous",
    }
    for path in (
        "/reader",
        "/reader/account",
        "/reader/login",
        "/reader/api/feeds",
        "/reader/api/subscriptions",
    ):
        assert client.get(path).status_code == 200
    assert client.get("/admin/api/config").status_code == 401
    assert client.get("/reader/api/auth/identities").status_code == 401
    assert client.get("/reader/api/auth/providers").json()["providers"] == [
        {"id": "google", "name": "Google", "available": True}
    ]


@pytest.mark.parametrize("provider", ["github", "linuxdo", "unknown"])
def test_unreleased_providers_cannot_start_oauth_even_when_configured(client, provider):
    response = client.post(
        f"/reader/api/auth/oauth/{provider}/start", headers=ORIGIN, json={}
    )
    assert response.status_code == 503
    assert response.json()["code"] == "provider_unavailable"
    assert client.cookies.get(auth.FLOW_COOKIE) is None
    assert not client.app.state.oauth.flows


def test_google_provider_without_credentials_is_visible_but_unavailable(client, monkeypatch):
    monkeypatch.delenv("FIXTURE_OAUTH_SECRET")
    response = client.get("/reader/api/auth/providers")
    assert response.json()["providers"] == [
        {"id": "google", "name": "Google", "available": False}
    ]
    assert response.headers["cache-control"] == "no-store"
    response = client.post("/reader/api/auth/oauth/google/start", headers=ORIGIN, json={})
    assert response.status_code == 503
    assert not client.app.state.oauth.flows


@pytest.mark.parametrize("code,expected_role", [("alice", "admin"), ("unverified", None)])
def test_bootstrap_admin_matches_only_verified_google_email(client, monkeypatch, code, expected_role):
    monkeypatch.setenv("AUTH_BOOTSTRAP_ADMINS", "google_email:alice@example.com")
    client.app.state.auth_config.allowlist.clear()
    response = callback(client, start(client)[0], code)
    session = client.get("/reader/api/auth/session").json()
    if expected_role:
        assert "auth_result=success" in response.headers["location"]
        assert session["user"]["role"] == expected_role
        assert client.get("/admin/api/config").status_code == 200
    else:
        assert "result=not_allowlisted" in response.headers["location"]
        assert session == {"authenticated": False, "kind": "anonymous"}
        assert not client.app.state.user_store.users()


@pytest.mark.parametrize("code", ["stranger", "unverified"])
def test_allowlist_denial_has_zero_identity_rows_and_no_login_cookie(client, code):
    state, query = start(client)
    assert query["scope"] == ["openid email profile"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["nonce"]
    response = callback(client, state, code)
    assert "result=not_allowlisted" in response.headers["location"]
    assert client.cookies.get(auth.COOKIE_NAME) is None
    assert client.cookies.get(auth.FLOW_COOKIE) is None
    assert not client.app.state.user_store.users()
    with closing(client.app.state.user_store.database.connect()) as db:
        assert db.execute("SELECT count(*) FROM user_identities").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM user_sessions").fetchone()[0] == 0
    assert "alice@example.com" not in response.text


def test_session_cookie_revocation_owner_and_bad_bearer(client, monkeypatch):
    monkeypatch.delenv(
        "RSS_PIPELINE_ADMIN_TOKEN"
    )  # User identity is independent of root credentials.
    user = log_in(client)
    assert user["picture"] == ALICE.picture
    assert user["email"] == ALICE.email
    value = client.cookies.get(auth.COOKIE_NAME)
    assert value.startswith("s2.") and len(value) >= 46
    with closing(client.app.state.user_store.database.connect()) as db:
        stored = dict(db.execute("SELECT * FROM user_sessions").fetchone())
        assert stored["token_hash"] == token_hash(value)
        assert value not in json.dumps(stored)
    headers = {**ORIGIN, "X-Reader-Subject": user["id"]}
    assert client.put("/fixture/personal", headers=headers).status_code == 200
    assert (
        client.put("/fixture/personal", headers={"X-Reader-Subject": user["id"]}).status_code == 403
    )
    assert (
        client.get("/fixture/personal", headers={"X-Reader-Subject": "another"}).json()["code"]
        == "identity_context_changed"
    )
    assert client.get("/admin/api/config").status_code == 403
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-admin")
    assert (
        client.get(
            "/fixture/personal", headers={**headers, "Authorization": "Bearer bad"}
        ).status_code
        == 401
    )
    assert client.get("/fixture/personal", headers={**headers, **ROOT}).status_code == 401
    sessions = client.get("/reader/api/auth/sessions")
    assert "token_hash" not in sessions.text and value not in sessions.text
    assert (
        client.delete("/reader/api/auth/sessions/another-owner", headers=ORIGIN).status_code == 404
    )
    response = client.post("/reader/api/auth/logout", headers=ORIGIN)
    assert response.status_code == 200
    replay = client.get(
        "/reader/api/auth/identities", headers={"Cookie": f"{auth.COOKIE_NAME}={value}"}
    )
    assert replay.status_code == 401


def test_secure_cookie_and_absolute_expiry(client):
    state, _ = start(client)
    response = callback(client, state)
    cookie = next(
        c
        for c in response.headers.get_list("set-cookie")
        if c.startswith(auth.COOKIE_NAME + "=s2.")
    )
    for attribute in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=2592000"):
        assert attribute in cookie
    assert "Domain=" not in cookie
    value = client.cookies.get(auth.COOKIE_NAME)
    store = client.app.state.user_store
    with closing(store.database.connect()) as db, db:
        db.execute("UPDATE user_sessions SET expires_at=?", (int(time.time()) - 1,))
    assert client.get("/reader/api/auth/session").json()["authenticated"] is False
    assert client.get("/reader/api/auth/identities").status_code == 401
    assert client.cookies.get(auth.COOKIE_NAME) == value  # Probe doesn't silently renew.


def test_oauth_csrf_state_browser_binding_consumption_and_cancel(client):
    assert client.post("/reader/api/auth/oauth/google/start", json={}).status_code == 403
    assert (
        client.post(
            "/reader/api/auth/oauth/google/start", headers={"Origin": "null"}, json={}
        ).status_code
        == 403
    )
    state, _ = start(client)
    binding = client.cookies.get(auth.FLOW_COOKIE)
    client.cookies.delete(auth.FLOW_COOKIE)
    assert "state_invalid" in callback(client, state).headers["location"]
    client.cookies.set(auth.FLOW_COOKIE, binding, domain="testserver.local", path=auth.FLOW_PATH)
    response = client.get(
        "/reader/api/auth/oauth/google/callback",
        params={"state": state, "error": "access_denied"},
        follow_redirects=False,
    )
    assert "cancelled" in response.headers["location"]
    assert "state_invalid" in callback(client, state).headers["location"]
    assert not client.app.state.user_store.users()


@pytest.mark.parametrize(
    "target",
    [
        "https://attacker.example",
        "//evil",
        "/reader?token=secret",
        "/reader/%5c%5cevil",
        "/reader/api/auth/oauth/google/callback",
        "/reader/../admin",
        "/reader%0aLocation:evil",
    ],
)
def test_return_to_rejects_untrusted_or_secret_urls(client, target):
    state, _ = start(client, return_to=target)
    assert client.app.state.oauth.flows[state].return_to == "/reader"


def test_link_unlink_reauth_and_original_session_binding(client, monkeypatch):
    # Exercise dormant multi-identity invariants without enabling them in the release.
    monkeypatch.setattr(auth, "LOGIN_PROVIDERS", ("google", "github"))
    user = log_in(client)
    assert (
        client.delete("/reader/api/auth/identities/google", headers=ORIGIN).json()["code"]
        == "last_identity"
    )
    state, _ = start(client, "github", "link")
    result = callback(client, state, "second", "github")
    assert "linked" in result.headers["location"]
    assert len(client.get("/reader/api/auth/identities").json()["identities"]) == 2
    assert client.delete("/reader/api/auth/identities/github", headers=ORIGIN).status_code == 200
    store = client.app.state.user_store
    with closing(store.database.connect()) as db, db:
        db.execute("UPDATE user_sessions SET authenticated_at=?", (int(time.time()) - 1000,))
    assert (
        client.post("/reader/api/auth/logout-all", headers=ORIGIN).json()["code"]
        == "reauth_required"
    )
    state, _ = start(client, "google", "reauth")
    assert "reauthenticated" in callback(client, state).headers["location"]
    assert client.post("/reader/api/auth/logout-all", headers=ORIGIN).status_code == 200
    assert client.get("/reader/api/auth/session").json()["authenticated"] is False
    assert user["id"]


def test_link_callback_cannot_become_login_after_session_revocation(client, monkeypatch):
    monkeypatch.setattr(auth, "LOGIN_PROVIDERS", ("google", "github"))
    log_in(client)
    state, _ = start(client, "github", "link")
    assert client.post("/reader/api/auth/logout", headers=ORIGIN).status_code == 200
    response = callback(client, state, "second", "github")
    assert "auth_result=success" not in response.headers["location"]
    assert len(client.app.state.user_store.users()) == 1
    assert (
        len(client.app.state.user_store.identities(client.app.state.user_store.users()[0]["id"]))
        == 1
    )


def test_removing_allowlist_does_not_disable_existing_identity_and_disable_is_immediate(client):
    user = log_in(client)
    config = client.get("/reader/api/settings/access", headers=ROOT)
    response = client.put(
        "/reader/api/settings/access",
        json={"allowlist": []},
        headers={**ROOT, "If-Match": "W/" + config.headers["etag"]},
    )
    assert response.status_code == 200, response.text
    assert client.app.state.auth_config.allowlist == []
    client.post("/reader/api/auth/logout", headers=ORIGIN)
    assert log_in(client)["id"] == user["id"]
    assert (
        client.patch(
            f"/reader/api/settings/users/{user['id']}",
            json={"status": "disabled"},
            headers={**ROOT, "If-Match": '"1"'},
        ).status_code
        == 200
    )
    assert client.get("/reader/api/auth/identities").status_code == 401
    assert "account_disabled" in callback(client, start(client)[0]).headers["location"]


def test_access_conflicts_auth_preservation_and_no_role_escalation(client):
    assert (
        client.put("/reader/api/settings/access", json={"allowlist": []}, headers=ROOT).status_code
        == 428
    )
    config = client.get("/admin/api/config", headers=ROOT)
    draft = {key: config.json()[key] for key in ("ai", "workflows", "subscriptions")}
    response = client.put(
        "/admin/api/config", json=draft, headers={**ROOT, "If-Match": config.headers["etag"]}
    )
    assert response.status_code == 422 and "auth_config_missing" in response.text
    assert (
        client.put(
            "/reader/api/settings/access",
            json={"allowlist": ["github:username"]},
            headers={**ROOT, "If-Match": config.headers["etag"]},
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/reader/api/settings/access",
            json={"allowlist": [], "role": "admin"},
            headers={**ROOT, "If-Match": config.headers["etag"]},
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/reader/api/settings/access",
            json={"allowlist": []},
            headers={**ROOT, "If-Match": '"stale"'},
        ).status_code
        == 412
    )


def test_bootstrap_requires_explicit_fresh_emergency_confirmation(client):
    assert (
        client.post(
            "/reader/api/auth/login", headers=ORIGIN, json={"token": "fixture-admin"}
        ).status_code
        == 200
    )
    assert client.cookies.get(auth.EMERGENCY_COOKIE).startswith("e2.")
    assert client.get("/reader/api/auth/identities").status_code == 401
    state, _ = start(client, "google", "bootstrap")
    response = callback(client, state)
    confirmation = parse_qs(urlsplit(response.headers["location"]).query)["bootstrap"][0]
    assert not client.app.state.user_store.users()
    assert (
        client.post(
            "/reader/api/auth/bootstrap/confirm", json={"confirmation": confirmation}
        ).status_code
        == 403
    )
    response = client.post(
        "/reader/api/auth/bootstrap/confirm", headers=ORIGIN, json={"confirmation": confirmation}
    )
    assert response.status_code == 200
    assert client.cookies.get(auth.EMERGENCY_COOKIE) is None
    user = client.get("/reader/api/auth/session").json()["user"]
    assert user["role"] == "admin"
    assert client.get("/admin/api/config").status_code == 200
    assert (
        client.patch(
            f"/reader/api/settings/users/{user['id']}",
            json={"status": "disabled"},
            headers={**ORIGIN, "If-Match": '"1"'},
        ).json()["code"]
        == "cannot_disable_self"
    )
    assert (
        client.patch(
            f"/reader/api/settings/users/{user['id']}",
            json={"status": "disabled"},
            headers={**ROOT, "If-Match": '"1"'},
        ).json()["code"]
        == "last_admin"
    )
    assert (
        client.post(
            "/reader/api/auth/login", headers=ORIGIN, json={"token": "fixture-admin"}
        ).status_code
        == 409
    )


def test_user_store_backup_uniqueness_and_concurrent_last_identity(client):
    store = client.app.state.user_store
    backup = store.database.path.with_name(store.database.path.name + ".pre-users.bak")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    original = backup.read_bytes()
    UserStore(store.database)
    assert backup.read_bytes() == original
    value, session = store.login(ALICE, ["google_email:alice@example.com"], [], "fixture")
    store.link(Identity("github", "100", "Alias"), token_hash(value), session["user_id"])

    def unlink(provider):
        try:
            store.unlink(session["user_id"], provider, token_hash(value))
            return "ok"
        except AccountError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(unlink, ["google", "github"]))
    assert outcomes.count("ok") == 1
    assert len(store.identities(session["user_id"])) == 1
    _, bob = store.login(BOB, ["github:200"], [], "fixture")
    remaining = store.identities(session["user_id"])[0]["provider"]
    survivor = ALICE if remaining == "google" else Identity("github", "100", "Alias")
    fresh, _ = store.login(survivor, [], [], "fixture")
    with pytest.raises(AccountError, match="identity_in_use"):
        store.link(BOB, token_hash(fresh), session["user_id"])
    assert bob["user_id"] != session["user_id"]


def test_user_store_adds_picture_to_existing_user_database_with_private_backup(tmp_path):
    database = Database(tmp_path / "legacy.sqlite3")
    with closing(database.connect()) as db, db:
        db.execute("""CREATE TABLE users (
            id TEXT PRIMARY KEY, role TEXT NOT NULL, status TEXT NOT NULL,
            display_name TEXT NOT NULL, created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL, last_login_at INTEGER,
            version INTEGER NOT NULL DEFAULT 1
        )""")
        db.execute("""INSERT INTO users (id,role,status,display_name,created_at,updated_at)
                      VALUES ('legacy','reader','active','Existing reader',1,1)""")
    UserStore(database)
    with closing(database.connect()) as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
        legacy = db.execute("SELECT * FROM users WHERE id='legacy'").fetchone()
    assert "picture_url" in columns
    assert legacy["display_name"] == "Existing reader"
    assert legacy["picture_url"] is None
    backup = database.path.with_name(database.path.name + ".pre-user-pictures.bak")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    original = backup.read_bytes()
    UserStore(database)
    assert backup.read_bytes() == original


def test_profile_picture_refreshes_existing_sessions_and_survives_other_provider_login(client):
    store = client.app.state.user_store
    token, session = store.login(replace(ALICE, picture=None), ["google:alice-sub"], [], "fixture")
    assert store.session(token)["picture_url"] is None
    store.login(ALICE, [], [], "fixture")
    assert store.session(token)["picture_url"] == ALICE.picture
    assert store.session(token)["email"] == ALICE.email
    updated = replace(ALICE, picture="https://images.example.test/alice-new.png")
    store.reauthenticate(updated, token_hash(token), session["user_id"])
    store.link(BOB, token_hash(token), session["user_id"])
    _, linked = store.login(BOB, [], [], "fixture")
    assert linked["picture_url"] == updated.picture
    assert linked["email"] == ALICE.email
    store.login(replace(ALICE, picture=None), [], [], "fixture")
    assert store.session(token)["picture_url"] == updated.picture


def test_session_touch_uses_five_minute_throttle(client, monkeypatch):
    now = [2_000_000]
    monkeypatch.setattr(users_module.time, "time", lambda: now[0])
    store = client.app.state.user_store
    token, session = store.login(ALICE, ["google_email:alice@example.com"], [], "fixture")
    with closing(store.database.connect()) as db, db:
        db.execute(
            "UPDATE user_sessions SET last_seen_at=? WHERE id=?",
            (now[0] - 301, session["id"]),
        )
    store.session(token)
    with closing(store.database.connect()) as db:
        assert db.execute(
            "SELECT last_seen_at FROM user_sessions WHERE id=?", (session["id"],)
        ).fetchone()[0] == now[0]

    now[0] += 300
    store.session(token)
    with closing(store.database.connect()) as db:
        assert db.execute(
            "SELECT last_seen_at FROM user_sessions WHERE id=?", (session["id"],)
        ).fetchone()[0] == now[0] - 300

    now[0] += 1
    store.session(token)
    with closing(store.database.connect()) as db:
        assert db.execute(
            "SELECT last_seen_at FROM user_sessions WHERE id=?", (session["id"],)
        ).fetchone()[0] == now[0]


def test_sessions_are_ordered_by_last_seen_then_id(client, monkeypatch):
    now = [2_100_000]
    monkeypatch.setattr(users_module.time, "time", lambda: now[0])
    store = client.app.state.user_store
    first_token, first = store.login(ALICE, ["google_email:alice@example.com"], [], "first")
    second_token, second = store.login(ALICE, [], [], "second")
    third_token, third = store.login(ALICE, [], [], "third")
    assert first_token and second_token and third_token
    values = {first["id"]: now[0] - 100, second["id"]: now[0] - 500, third["id"]: now[0] - 100}
    with closing(store.database.connect()) as db, db:
        for session_id, last_seen in values.items():
            db.execute("UPDATE user_sessions SET last_seen_at=? WHERE id=?", (last_seen, session_id))
    rows = store.sessions(first["user_id"])
    expected = sorted(values, key=lambda session_id: (-values[session_id], session_id))
    assert [row["id"] for row in rows] == expected
