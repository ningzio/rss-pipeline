import asyncio
import json
import threading
from contextlib import closing

import httpx
import pytest
from test_admin import admin_client
from test_admin import config_files as config_files
from test_ai_pricing import activate, alias_model, payload, versions
from test_ai_usage import rows
from test_ai_usage import sdk as sdk
from test_config_db import source as source
from test_reader_ai import client as client
from test_reader_ai import login, reference, save_defaults
from test_reader_ai import payload as request_payload

from rss_pipeline.ai import AIClients
from rss_pipeline.ai_runtime.pricing import ModelsDevAdapter, PriceStore, PriceSync, price_status
from rss_pipeline.ai_runtime.usage import UsageStore
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import ConfigDocument, dump_yaml, parse_config
from rss_pipeline.export_config import export_config
from rss_pipeline.store import Database


@pytest.mark.parametrize("backend", ["file", "db"])
def test_alias_persists_across_save_reload_and_export(source, backend):
    file, raw = source
    raw["ai"]["providers"][0]["models"][0]["source_model_id"] = "openai/model"
    file.seed.write_text(dump_yaml(raw))
    database = Database(file.seed.parent / "state.sqlite3")
    repo = file if backend == "file" else ConfigDB(database)
    if backend == "db":
        repo.initialize(file)
    original, _ = repo.load()
    raw["workflows"][0]["title"] = "Unrelated edit"
    repo.save(ConfigDocument(dump_yaml(raw)), original.etag)
    document, settings = repo.load()
    assert settings.ai.providers[0].models[0].source_model_id == "openai/model"
    assert parse_config(document.text).ai.providers[0].models[0].source_model_id == "openai/model"
    if backend == "db":
        output = file.seed.parent / "export.yaml"
        export_config(database.path, output)
        assert parse_config(output.read_text()).ai.providers[0].models[0].source_model_id == "openai/model"


def test_alias_hot_apply_uses_new_rate_and_preserves_prior_usage(client, sdk):
    headers = login(client)
    database = client.app.state.ai_usage_store.database
    data = json.loads(payload())
    data["openai"]["models"]["other"] = {
        "id": "other", "cost": {"input": 1, "output": 3, "cache_read": 0.25},
    }
    activate(PriceStore(database), json.dumps(data).encode())

    def assign(source):
        def change(draft):
            draft["ai"]["providers"][0]["models"][0]["source_model_id"] = source
        return change

    assert save_defaults(client, {"summary": reference()}, assign("openai/model")).status_code == 200
    captured = client.app.state.reader_ai_models.resolve("summary")
    assert client.post("/fixture/ai-call", json=request_payload(), headers=headers).status_code == 200
    first, = rows(database)
    assert first["cost_usd"] == "0.00001135"
    assert save_defaults(client, {"summary": reference()}, assign("openai/other")).status_code == 200
    assert client.post("/fixture/ai-call", json=request_payload(), headers=headers).status_code == 200
    current = rows(database)
    assert current[0] == first and current[1]["cost_usd"] == "0.0001135"
    assert all(r["user_id"] == headers["X-Reader-Subject"] for r in current)
    # Previously captured model configurations retain their explicit alias.
    assert PriceStore(database).snapshot(captured).input_usd_per_million == "0.1"


def test_all_client_entry_points_price_each_invocation(tmp_path, sdk):
    database = Database(tmp_path / "state.sqlite3")
    version = activate(PriceStore(database))
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=UsageStore(database))

    async def run():
        await clients.summarize(alias_model(), "source", "zh")
        await clients.translate(alias_model(), "source", "zh")
        await clients.optimize_prompt(alias_model(), "prompt")
        await clients.decide(alias_model(), {"text": "source"}, "criteria")
        await clients.synthesize(alias_model(), "source")
    asyncio.run(run())
    records = rows(database)
    assert len(records) == 5
    assert {r["price_version_id"] for r in records} == {version}
    assert {r["cost_usd"] for r in records} == {"0.00001135"}


@pytest.mark.parametrize("failure", ["failed", "aborted"])
def test_failure_and_disconnect_keep_captured_usage_and_prices(tmp_path, sdk, failure):
    database = Database(tmp_path / "state.sqlite3")
    activate(PriceStore(database), payload(cache_write=True))

    class ProviderFailure(TimeoutError):
        usage = {"prompt_tokens": 100, "completion_tokens": 12,
                 "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10}}

    class Disconnect(asyncio.CancelledError):
        usage = ProviderFailure.usage

    sdk.acompletion.side_effect = ProviderFailure() if failure == "failed" else Disconnect()
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=UsageStore(database))
    with pytest.raises(TimeoutError if failure == "failed" else asyncio.CancelledError):
        asyncio.run(clients.summarize(alias_model(), "source", "zh"))
    record, = rows(database)
    assert record["status"] == failure
    assert (record["input_tokens"], record["cache_read_tokens"], record["cache_write_tokens"]) == (
        60, 30, 10,
    )
    assert record["cost_usd"] == "0.0000116" and price_status(record) == "priced"


def test_real_app_starts_price_sync_and_cancels_it_on_shutdown(config_files, monkeypatch):
    started = threading.Event()
    tasks = []

    def respond(_):
        started.set()
        return httpx.Response(200, content=payload(), headers={"ETag": '"app-fixture"'})

    def start(sync):
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
                sync.adapter = ModelsDevAdapter(http)
                await sync.run()
        task = asyncio.create_task(run())
        tasks.append(task)
        return task

    monkeypatch.setattr(PriceSync, "start", start)
    with admin_client(config_files) as app:
        assert app.get("/healthz").status_code == 200
        assert started.wait(3)
        sync = app.app.state.ai_price_sync
        result = app.portal.call(sync.sync)  # Wait for the background transaction, too.
        assert result["status"] == "unchanged"
        database = app.app.state.ai_usage_store.database
        assert len(versions(database)) == 1
        with closing(database.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM ai_usage").fetchone()[0] == 0
    assert len(tasks) == 1 and tasks[0].cancelled()
