"""Controlled acceptance login: real auth, persistent quotas and synthetic model I/O."""

import asyncio
import json
import secrets
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_ai_usage import rows
from test_ai_usage import sdk as sdk
from test_reader_ai import URL, payload, reference, save_defaults
from test_reader_ai import client as client
from test_reader_ai_service import database
from test_reader_ai_streaming import Connection, chat_stream

from rss_pipeline import auth
from rss_pipeline.ai_runtime.usage import ModelCall, usage_scope
from rss_pipeline.test_access import (
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    TEST_USER_ID,
    ReaderTestAccess,
)
from rss_pipeline.test_access import (
    TestAccessError as AccessError,
)
from rss_pipeline.test_access import (
    TestAccessSettings as AccessSettings,
)
from rss_pipeline.users import Identity, UserStore

ORIGIN = {"Origin": "https://testserver"}
LOGIN = "/reader/api/auth/test-login"


@pytest.fixture
def credential(monkeypatch):
    token = secrets.token_hex(32)
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_ENABLED", "1")
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_TOKEN", token)
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT", str(int(time.time()) + 1800))
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "20")
    return token


def login_test_identity(client, credential):
    response = client.post(LOGIN, data={"token": credential}, headers=ORIGIN,
                           follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/reader"
    session = client.get("/reader/api/auth/session").json()
    assert session["user"] == {"id": TEST_USER_ID, "display_name": "AI 验收账户",
                               "email": None, "picture": None, "role": "reader"}
    assert not session["admin_authenticated"]
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    assert 0 < session["expires_at"] - time.time() <= 1800
    return {**ORIGIN, "X-Reader-Subject": TEST_USER_ID}


def test_default_off_and_invalid_configuration_fail_closed(client, credential, monkeypatch):
    for key, value in (("RSS_PIPELINE_TEST_LOGIN_ENABLED", "0"),
                       ("RSS_PIPELINE_TEST_LOGIN_TOKEN", "weak-password"),
                       ("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "0"),
                       ("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "101"),
                       ("RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT", str(int(time.time()) + 90000)),
                       ("RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT", "invalid"),
                       ("RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT", str(int(time.time()) - 1))):
        with monkeypatch.context() as change:
            change.setenv(key, value)
            assert client.get("/reader/test-login").status_code == 404
            assert client.post(LOGIN, data={"token": credential}, headers=ORIGIN).status_code == 404
            response = client.post(URL, json=payload(), headers=ORIGIN)
            assert response.status_code == 401
            assert response.json()["code"] == "authentication_required"
    assert client.get("/reader/test-login").status_code == 200


def test_credentials_csrf_and_login_rate_limit(client, credential, monkeypatch):
    monkeypatch.setattr(auth, "FAILURE_DELAY", 0)
    # test_access imports the delay as a local constant.
    monkeypatch.setattr("rss_pipeline.test_access.FAILURE_DELAY", 0)
    for body in ({}, {"token": ""}, {"token": "wrong"}, {"token": [credential, credential]},
                 {"token": credential, "return_to": "https://evil.invalid"}):
        response = client.post(LOGIN, data=body, headers=ORIGIN)
        assert response.status_code == 401
        assert credential not in response.text and not response.headers.get("set-cookie")
    assert client.post(LOGIN, data={"token": credential}, headers=ORIGIN).status_code == 429
    assert client.post(LOGIN, data={"token": credential}).status_code == 403
    assert client.post(LOGIN, data={"token": credential},
                       headers={"Origin": "https://evil.invalid"}).status_code == 403
    assert client.get(LOGIN, params={"token": credential}).status_code == 405
    assert not client.get("/reader/api/auth/session").json()["authenticated"]


def test_identity_has_no_admin_or_other_user_access(client, credential):
    other_token, other = client.app.state.user_store.login(
        Identity("google", "other-reader"), ["google:other-reader"], [], "fixture",
    )
    headers = login_test_identity(client, credential)
    for method, path in (("GET", "/admin/api/config"), ("PUT", "/admin/api/config"),
                         ("GET", "/admin/api/secrets"),
                         ("GET", "/reader/api/settings/users"),
                         ("PUT", "/reader/api/settings/access"),
                         ("POST", "/reader/api/audio/jobs")):
        reply = client.request(method, path, json={}, headers=headers)
        assert reply.status_code == 403, (path, reply.text)
    # A different subject cannot be supplied through client-controlled headers.
    wrong = {**headers, "X-Reader-Subject": other["user_id"]}
    assert client.post(URL, json=payload(), headers=wrong).status_code == 409
    assert client.get("/reader/api/read-state", headers=wrong).status_code == 409
    reply = client.delete("/reader/api/auth/sessions/" + other["id"], headers=headers)
    assert reply.status_code == 404
    assert client.app.state.user_store.session(other_token)["user_id"] == other["user_id"]
    assert client.get("/reader/api/auth/identities").json() == {"identities": []}
    with closing(database(client).connect()) as db:
        assert not db.execute("SELECT * FROM user_identities WHERE user_id=?",
                              (TEST_USER_ID,)).fetchall()
        assert db.execute("SELECT event FROM reader_test_audit WHERE event='admin_denied'").fetchone()


@pytest.mark.parametrize("visibility", ["private", "unsubscribed"])
def test_test_identity_cannot_generate_from_invisible_articles(client, credential, visibility):
    headers = login_test_identity(client, credential)
    if visibility == "private":
        client.app.state.workflows["fixture-feed"] = client.app.state.workflows[
            "fixture-feed"
        ].model_copy(update={"token_env": "PRIVATE_FIXTURE_TOKEN"})
    else:
        client.app.state.subscriptions = []
    reply = client.post(URL, json=payload(), headers=headers)
    assert reply.status_code == 404 and reply.json()["code"] == "article_not_found"


@pytest.mark.parametrize("change", ["disabled", "rotated", "expired", "user_disabled", "logout"])
def test_live_sessions_are_revoked(client, credential, monkeypatch, change):
    headers = login_test_identity(client, credential)
    if change == "disabled":
        monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_ENABLED", "0")
    elif change == "rotated":
        monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_TOKEN", secrets.token_hex(32))
    elif change == "expired":
        monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT", str(int(time.time()) - 1))
    elif change == "logout":
        assert client.post("/reader/api/auth/logout", headers=headers).status_code == 200
    else:
        client.app.state.user_store.disable(TEST_USER_ID, "maintainer", 1)
    response = client.post(URL, json=payload(), headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] in {"authentication_required", "session_expired"}


def test_one_short_session_and_login_does_not_replace_real_account(client, credential):
    headers = login_test_identity(client, credential)
    old = client.cookies.get(auth.COOKIE_NAME)
    assert client.post(LOGIN, data={"token": credential}, headers=ORIGIN).status_code == 409
    client.cookies.clear()
    login_test_identity(client, credential)
    with pytest.raises(Exception, match="session_expired"):
        client.app.state.user_store.session(old)
    user = client.app.state.user_store.session(client.cookies.get(auth.COOKIE_NAME))
    assert user["expires_at"] <= int(time.time()) + 3600
    assert client.post(URL, json=payload(), headers=headers).status_code == 503


def test_oauth_link_and_reauth_are_forbidden(client, credential, monkeypatch):
    headers = login_test_identity(client, credential)
    monkeypatch.setattr(auth, "provider_credentials", lambda *args: ("id", "secret"))
    for intent in ("link", "reauth"):
        reply = client.post("/reader/api/auth/oauth/google/start", json={"intent": intent},
                            headers=headers)
        assert reply.status_code == 403 and reply.json()["code"] == "test_identity_restricted"


def test_real_generation_is_metered_bounded_and_caches_are_free(client, credential, sdk, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "2")
    assert save_defaults(client, {"summary": reference(),
                                  "translation": reference("translation-v1")}).json()["applied"]
    headers = login_test_identity(client, credential)
    async def call(**kwargs):
        if kwargs.get("stream"):
            source = kwargs["messages"][-1]["content"]
            if source.startswith("<p>"):
                async def translated():
                    yield {"choices": [{"delta": {"content": "<p>原文夹具正文。</p>"},
                                        "finish_reason": None}]}
                    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                    yield {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 9}}
                return translated()
            return chat_stream()
        return {
        "choices": [{"message": {"content": "<p>原文夹具正文。</p>"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 9},
        }
    sdk.acompletion.side_effect = call
    for kind in ("summary", "translation"):
        reply = client.post(URL, json=payload(kind), headers=headers)
        assert reply.status_code == 200 and "event: done" in reply.text, reply.text
    assert len(rows(database(client))) == 2
    assert all(row["user_id"] == TEST_USER_ID for row in rows(database(client)))
    assert all(call.kwargs["max_tokens"] == MAX_OUTPUT_TOKENS
               for call in sdk.acompletion.await_args_list)
    for kind in ("summary", "translation"):
        assert "event: done" in client.post(URL, json=payload(kind), headers=headers).text
    assert sdk.acompletion.await_count == 2
    denied = client.post(URL, json=payload(language="fr"), headers=headers)
    assert denied.status_code == 429 and denied.json()["code"] == "test_ai_quota_exceeded"
    # Credential rotation and process-style service recreation keep the lifetime cap.
    client.cookies.clear()
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_TOKEN", credential := secrets.token_hex(32))
    client.app.state.reader_test_access = ReaderTestAccess(database(client))
    headers = login_test_identity(client, credential)
    assert client.post(URL, json=payload(language="fr"), headers=headers).status_code == 429


def test_atomic_reservations_enforce_quota_under_parallel_requests(client, credential, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "2")
    login_test_identity(client, credential)
    service = client.app.state.reader_test_access
    user = client.app.state.user_store.session(client.cookies.get(auth.COOKIE_NAME))
    model = SimpleNamespace(provider=SimpleNamespace(effective_protocol="openai-responses"))

    def reserve(index):
        call = SimpleNamespace(scope=SimpleNamespace(request_id=f"concurrent-{index}"),
                               call_index=0, input_estimate=20, config=model)
        try:
            return service._reserve(user, call)
        except AccessError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, range(8)))
    assert results.count("test_ai_quota_exceeded") == 6
    assert all(r["max_output_tokens"] == MAX_OUTPUT_TOKENS for r in results if isinstance(r, dict))
    with closing(database(client).connect()) as db:
        assert db.execute("SELECT count(*) FROM reader_test_calls").fetchone()[0] == 2


def test_failed_and_aborted_calls_still_consume_quota(client, credential, sdk, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "2")
    assert save_defaults(client, {"summary": reference()}).json()["applied"]
    headers = login_test_identity(client, credential)
    sdk.acompletion.side_effect = RuntimeError("private upstream error")
    reply = client.post(URL, json=payload(), headers=headers)
    assert "event: error" in reply.text and "private upstream" not in reply.text

    async def abort():
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream(asyncio.Event())
        stream = Connection(client, headers).start()
        await stream.wait_event("delta")
        await stream.disconnect()

    client.portal.call(abort)
    assert {r["status"] for r in rows(database(client))} == {"failed", "aborted"}
    assert client.post(URL, json=payload(), headers=headers).status_code == 429


def test_each_translation_chunk_is_guarded_no_partial_artifact(client, credential, sdk, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "1")
    assert save_defaults(client, {"translation": reference("translation-v1")}).json()["applied"]
    # Three fragments require separate provider calls; the second must be denied.
    with closing(database(client).connect()) as db, db:
        item = json.loads(db.execute("SELECT item FROM entries WHERE guid='fixture-guid'").fetchone()[0])
        item["content"] = "<p>Read the guide.</p>" * 500
        db.execute("UPDATE entries SET item=? WHERE guid='fixture-guid'", (json.dumps(item),))
    async def echo_translation(**kw):
        async def stream():
            yield {"choices": [{"delta": {"content": kw["messages"][-1]["content"]},
                                "finish_reason": None}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
            yield {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
        return stream()

    sdk.acompletion.side_effect = echo_translation
    reply = client.post(URL, json=payload("translation"), headers=login_test_identity(client, credential))
    assert '"code": "test_ai_quota_exceeded"' in reply.text and "event: done" not in reply.text
    assert sdk.acompletion.await_count == 1 and len(rows(database(client))) == 1
    with closing(database(client).connect()) as db:
        assert not db.execute("SELECT * FROM entry_ai_artifacts WHERE origin='realtime'").fetchall()


def test_call_guard_blocks_oversize_input_before_provider(client, credential, sdk):
    login_test_identity(client, credential)
    service = client.app.state.reader_test_access
    user = client.app.state.user_store.session(client.cookies.get(auth.COOKIE_NAME))
    from test_ai_usage import model

    async def run():
        with usage_scope(client.app.state.ai_usage_store, actor_kind="user", user_id=TEST_USER_ID,
                         call_guard=service.call_guard(user)):
            with pytest.raises(AccessError, match="test_ai_input_too_large"):
                async with ModelCall(model(), "summary", ("中" * (MAX_INPUT_TOKENS + 1),), None):
                    await sdk.acompletion()

    client.portal.call(run)
    sdk.acompletion.assert_not_awaited()
    assert rows(database(client)) == []


def test_rotation_during_translation_blocks_next_call(client, credential, sdk, monkeypatch):
    assert save_defaults(client, {"translation": reference("translation-v1")}).json()["applied"]
    with closing(database(client).connect()) as db, db:
        item = json.loads(db.execute("SELECT item FROM entries WHERE guid='fixture-guid'").fetchone()[0])
        item["content"] = "<p>Read the guide.</p>" * 500
        db.execute("UPDATE entries SET item=? WHERE guid='fixture-guid'", (json.dumps(item),))

    async def first_call(**kw):
        monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_TOKEN", secrets.token_hex(32))

        async def stream():
            yield {"choices": [{"delta": {"content": kw["messages"][-1]["content"]},
                                "finish_reason": None}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

        return stream()

    sdk.acompletion.side_effect = first_call
    reply = client.post(URL, json=payload("translation"), headers=login_test_identity(client, credential))
    assert '"code": "test_session_revoked"' in reply.text and "event: done" not in reply.text
    assert sdk.acompletion.await_count == 1 and len(rows(database(client))) == 1


def test_misconfiguration_logs_failure_without_credential(client, credential, monkeypatch, caplog):
    monkeypatch.setenv("RSS_PIPELINE_TEST_LOGIN_MAX_CALLS", "invalid")
    access = ReaderTestAccess(database(client))
    assert access.settings() is None
    assert "configuration invalid; access DISABLED" in caplog.text
    assert credential not in caplog.text


def test_startup_audit_no_secret_persistence_and_idempotent_backup(client, credential, caplog):
    service = ReaderTestAccess(database(client))
    backup = database(client).path.with_name(database(client).path.name + ".pre-reader-test-access.bak")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    original = backup.read_bytes()
    headers = login_test_identity(client, credential)
    service = ReaderTestAccess(database(client))
    assert backup.read_bytes() == original
    assert "READER TEST ACCESS ENABLED" in caplog.text and credential not in caplog.text
    with closing(database(client).connect()) as db:
        assert credential not in "\n".join(db.iterdump())
        assert {r[0] for r in db.execute("SELECT event FROM reader_test_audit")} >= {
            "enabled", "login_succeeded",
        }
    # Existing session, reserved account role, and expiry survive store recreation.
    assert service.valid_session(UserStore(database(client)).session(client.cookies.get(auth.COOKIE_NAME)))
    assert headers["X-Reader-Subject"] == TEST_USER_ID


def test_settings_hide_credential_repr(credential):
    settings = AccessSettings.from_env()
    assert credential not in repr(settings)
