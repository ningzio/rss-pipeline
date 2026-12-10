import asyncio
import json
import sqlite3
import threading
from contextlib import closing

import pytest
from fastapi import Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from test_admin import AUTH, admin_client
from test_admin import config_files as config_files
from test_ai_translate import action_records, queued, translated
from test_ai_usage import model, rows
from test_ai_usage import sdk as sdk
from test_audio import AUTH as AUDIO_AUTH
from test_audio import article, wait_for
from test_audio import audio_app as audio_app
from test_pipeline import TECH, SourceResponses, config, rss
from test_prompt_assist import PAYLOAD, URL
from test_reader_ai import client as client
from test_reader_ai import login, payload, reference, save_defaults

from rss_pipeline import auth
from rss_pipeline.ai import AIClients
from rss_pipeline.ai_runtime.policy import AIRequestContext
from rss_pipeline.ai_runtime.routes import authorize_generation
from rss_pipeline.ai_runtime.usage import UsageStore, usage_scope
from rss_pipeline.audio_store import SCHEMA, AudioStore
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store
from rss_pipeline.users import Identity


@pytest.mark.parametrize("fail_filter", [False, True])
def test_pipeline_records_calls_and_filter_errors_still_pass_items(tmp_path, sdk, fail_filter):
    settings = config(TECH, actions=[
        {"type": "ai_filter", "ai_config": {"provider": "decision", "model": "gemini-decision-1"}},
        {"type": "ai_summary", "ai_config": {"provider": "chat", "model": "gpt-6.1-sol"}},
    ])
    workflow = settings.workflows[0]
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("old", "Existing"))),
                                       (200, {}, rss(("new", "New"))), (304, {}, b"")]})
    database = Database(tmp_path / "pipeline.sqlite3")
    store = Store(database, workflow.id)
    if fail_filter:
        sdk.adecisions.side_effect = ValueError("private source and prompt")
    poller = Poller(workflow, store, fetcher, AIClients({
        "GEMINI_API_KEY": "fixture", "CHAT_API_KEY": "fixture",
    }), {p.id: p for p in settings.ai.providers})

    async def run():
        await poller.run_once()
        assert rows(database) == []  # First source fetch intentionally bypasses actions.
        await poller.run_once()
        await poller.run_once()  # Published checkpoints do not replay model calls.
    asyncio.run(run())
    records = rows(database)
    published = next(item for item in store.latest(10) if item.title == "New")
    assert len(records) == sdk.adecisions.await_count + sdk.acompletion.await_count == 2
    assert {r["kind"] for r in records} == {"ai_filter", "ai_summary"}
    assert all((r["actor_kind"], r["user_id"], r["workflow_id"], r["feed_id"], r["guid"]) ==
               ("workflow", None, "tech", "tech", published.guid) for r in records)
    assert {r["kind"]: r["status"] for r in records} == {
        "ai_filter": "failed" if fail_filter else "completed", "ai_summary": "completed",
    }
    assert published.artifacts[0].body == "generated output"
    assert len(action_records(store)) == 2


@pytest.mark.parametrize("fail_third", [False, True])
def test_translation_chunks_have_distinct_call_indexes_even_on_failure(tmp_path, sdk, fail_third):
    body = "<section>" + "<p>Read the guide.</p>" * 700 + "</section>"
    poller, original = queued(tmp_path, sdk, content=body)
    calls = 0

    async def generate(**kwargs):
        nonlocal calls
        calls += 1
        if fail_third and calls == 3:
            raise TimeoutError("private source")
        return {"choices": [{"message": {"content": translated(kwargs["messages"][-1]["content"])},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 17, "completion_tokens": 21}}
    sdk.acompletion.side_effect = generate
    asyncio.run(poller.run_once())
    records = rows(poller.store.database)
    assert calls >= 3 and len(records) == calls
    assert [r["call_index"] for r in records] == list(range(calls))
    assert len({r["request_id"] for r in records}) == 1
    assert all(r["kind"] == "ai_translate" and r["guid"] == original.guid for r in records)
    if fail_third:
        assert [r["status"] for r in records] == ["completed", "completed", "failed"]
        assert poller.store.published_item(original.guid) == original
        assert action_records(poller.store)[0][0] == "failed"
    asyncio.run(poller.run_once())
    assert rows(poller.store.database) == records


@pytest.mark.parametrize("as_user", [False, True])
def test_prompt_assist_records_authenticated_actor(config_files, sdk, as_user):
    with admin_client(config_files) as client:
        headers = AUTH
        if as_user:
            token, user = client.app.state.user_store.login(
                Identity("google", "usage-admin", "Admin"), [], ["google:usage-admin"], "fixture",
            )
            client.cookies.set(auth.COOKIE_NAME, token)
            headers = {"Origin": "http://testserver"}
        database = client.app.state.ai_usage_store.database
        assert client.post(URL, json=PAYLOAD, headers=headers).status_code == 200
        record, = rows(database)
        assert record["kind"] == "prompt_assist"
        assert (record["actor_kind"], record["user_id"]) == (
            ("user", user["user_id"]) if as_user else ("system", None)
        )
        assert PAYLOAD["text"] not in json.dumps(record)


def test_outer_prompt_deadline_is_failed_timeout(config_files, sdk, monkeypatch):
    async def hang(**kwargs):
        await asyncio.Event().wait()
    sdk.acompletion.side_effect = hang
    monkeypatch.setattr("rss_pipeline.admin.PROMPT_OPTIMIZE_TIMEOUT", 0.01)
    with admin_client(config_files) as client:
        database = client.app.state.ai_usage_store.database
        assert client.post(URL, json=PAYLOAD, headers=AUTH).status_code == 504
    record, = rows(database)
    assert (record["status"], record["error_code"]) == ("failed", "provider_timeout")


def test_reader_boundary_binds_initiator_across_model_hot_reload(client, sdk):
    headers = login(client)
    for target in ("summary-v1", "summary-v2"):
        assert save_defaults(client, {"summary": reference(target)}).status_code == 200
        # This fixture route reuses the real authenticated dependency and clients.
        assert client.post("/fixture/ai-call", json=payload(), headers=headers).status_code == 200
    records = rows(client.app.state.ai_usage_store.database)
    assert len(records) == 2 and {r["model_id"] for r in records} == {"summary-v1", "summary-v2"}
    assert all((r["actor_kind"], r["user_id"], r["feed_id"], r["guid"], r["kind"]) == (
        "user", headers["X-Reader-Subject"], "fixture-feed", "fixture-guid", "summary",
    ) for r in records)


def test_actual_asgi_disconnect_waits_for_aborted_usage(client, sdk):
    headers = login(client)
    assert save_defaults(client, {"summary": reference()}).status_code == 200
    started = None

    async def hang(**kwargs):
        started.set()
        await asyncio.Event().wait()
    sdk.acompletion.side_effect = hang

    @client.app.post("/fixture/disconnect")
    async def stream(request: Request, context: AIRequestContext = Depends(authorize_generation)):
        async def body():
            yield b"event: meta\ndata: {}\n\n"
            models = request.app.state.reader_ai_models
            await models.clients.summarize(models.resolve(context.kind), "private article", "zh")
        return StreamingResponse(body(), media_type="text/event-stream")

    async def disconnect():
        nonlocal started
        started = asyncio.Event()
        sent_request = False
        messages = []

        async def receive():
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": json.dumps(payload()).encode()}
            await started.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.0"},
                 "http_version": "1.1", "method": "POST", "scheme": "https",
                 "path": "/fixture/disconnect", "raw_path": b"/fixture/disconnect",
                 "query_string": b"", "root_path": "", "server": ("testserver", 443),
                 "client": ("127.0.0.1", 1234), "headers": [
                     (b"host", b"testserver"), (b"origin", b"https://testserver"),
                     (b"cookie", f"{auth.COOKIE_NAME}={client.cookies.get(auth.COOKIE_NAME)}".encode()),
                     (b"x-reader-subject", headers["X-Reader-Subject"].encode()),
                 ]}
        await asyncio.wait_for(client.app(scope, receive, send), 5)
        assert any(m["type"] == "http.response.start" and m["status"] == 200 for m in messages)
    client.portal.call(disconnect)
    record, = rows(client.app.state.ai_usage_store.database)
    assert (record["status"], record["usage_quality"], record["user_id"]) == (
        "aborted", "partial_estimated", headers["X-Reader-Subject"],
    )


def test_repeated_cancellation_cannot_interrupt_the_only_finalizer(tmp_path, sdk):
    database = Database(tmp_path / "ledger.sqlite3")
    store = UsageStore(database)
    entered = threading.Event()
    release = threading.Event()
    write = store.write

    def delayed(record):
        entered.set()
        assert release.wait(2)
        write(record)
    store.write = delayed

    async def run():
        provider_started = asyncio.Event()

        async def hang(**kwargs):
            provider_started.set()
            await asyncio.Event().wait()
        sdk.acompletion.side_effect = hang
        task = asyncio.create_task(AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=store)
                                   .summarize(model(), "private", "zh"))
        await provider_started.wait()
        task.cancel()
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    record, = rows(database)
    assert record["status"] == "aborted"


def test_sqlite_busy_retry_and_finalizer_replay_are_idempotent(tmp_path, sdk):
    database = Database(tmp_path / "ledger.sqlite3")
    store = UsageStore(database)
    asyncio.run(AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=store)
                .summarize(model(), "private", "zh"))
    record, = rows(database)
    with closing(database.connect()) as locked:
        locked.execute("BEGIN IMMEDIATE")

        async def retry():
            task = asyncio.create_task(store.persist(record))
            await asyncio.sleep(0.25)
            locked.rollback()
            await task
        asyncio.run(retry())
    assert rows(database) == [record]


def test_ledger_write_error_is_not_reported_as_model_success(tmp_path, sdk):
    database = Database(tmp_path / "ledger.sqlite3")
    with closing(database.connect()) as db:
        db.execute("CREATE TRIGGER refuse_usage BEFORE INSERT ON ai_usage BEGIN "
                   "SELECT RAISE(ABORT, 'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        asyncio.run(AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=UsageStore(database))
                    .summarize(model(), "private", "zh"))
    assert sdk.acompletion.await_count == 1 and rows(database) == []


def test_audio_initiator_migration_has_private_idempotent_backup(tmp_path):
    database = Database(tmp_path / "audio.sqlite3")
    with closing(database.connect()) as db:
        db.executescript(SCHEMA.replace(",\n    user_id TEXT", ""))
    AudioStore(database)
    backup = database.path.with_name(database.path.name + ".pre-audio-usage.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert "user_id" not in {row[1] for row in db.execute("PRAGMA table_info(audio_jobs)")}
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    before = backup.stat().st_mtime_ns, backup.read_bytes()
    AudioStore(database)
    assert (backup.stat().st_mtime_ns, backup.read_bytes()) == before


@pytest.mark.parametrize("as_user", [False, True])
def test_tts_retry_and_cancel_each_record_one_actual_call(audio_app, sdk, monkeypatch, as_user):
    app, _, _, database = audio_app
    calls = 0

    class Limited(Exception):
        status_code = 429

    async def speech(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise Limited("private provider message")
        await asyncio.Event().wait()
    sdk.aspeech.side_effect = speech
    monkeypatch.setattr("rss_pipeline.audio._retry_delay", lambda *_: 0)
    with TestClient(app, base_url="http://testserver") as client:
        headers, user_id = AUDIO_AUTH, None
        if as_user:
            token, user = app.state.user_store.login(
                Identity("google", "tts-admin", "Admin"), [], ["google:tts-admin"], "fixture",
            )
            client.cookies.set(auth.COOKIE_NAME, token)
            headers, user_id = {"Origin": "http://testserver"}, user["user_id"]
        app.state.audio_ai = AIClients({"FIXTURE_API_KEY": "fixture"})
        response = client.post("/reader/api/audio/jobs", json={
            "workflow_id": "articles", "guid": article().guid,
        }, headers=headers)
        assert response.status_code == 202
        asset_id = response.json()["id"]

        async def wait_for_provider():
            async with asyncio.timeout(3):
                while calls < 2:
                    await asyncio.sleep(0.01)
        client.portal.call(wait_for_provider)
        assert client.post(f"/reader/api/audio/assets/{asset_id}/cancel",
                           headers=headers).status_code == 200
        wait_for(client, asset_id, "cancelled")
        assert app.state.audio.store.job(asset_id)["user_id"] == user_id
    records = rows(database)
    assert len(records) == calls == 2
    assert [r["call_index"] for r in records] == [0, 1]
    assert [r["status"] for r in records] == ["failed", "aborted"]
    assert all((r["kind"], r["actor_kind"], r["user_id"], r["feed_id"], r["guid"]) == (
        "tts", "user" if as_user else "system", user_id, "articles", article().guid,
    ) for r in records)


def test_background_producer_keeps_initiator_and_parallel_scopes_are_isolated(tmp_path, sdk):
    database = Database(tmp_path / "ledger.sqlite3")
    store = UsageStore(database)
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=store)

    async def run():
        # Inherit Alice's context when starting a producer, then leave the HTTP
        # scope. A different user's wait on that task must not change its owner.
        with usage_scope(store, actor_kind="user", user_id="alice", request_id="alice"):
            producer = asyncio.create_task(clients.summarize(model(), "private Alice", "zh"))
        with usage_scope(store, actor_kind="user", user_id="bob", request_id="bob"):
            await asyncio.gather(
                asyncio.shield(producer), clients.summarize(model(), "private Bob", "zh"),
            )
    asyncio.run(run())
    assert {(r["request_id"], r["user_id"], r["call_index"]) for r in rows(database)} == {
        ("alice", "alice", 0), ("bob", "bob", 0),
    }
