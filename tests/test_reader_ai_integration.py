"""Phase-one contracts across the real app, migrations, actions, ledger and XML."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_ai_pricing import activate
from test_ai_pricing import payload as price_payload
from test_ai_schema_migration import artifact as legacy_artifact
from test_ai_schema_migration import audit, entry, legacy_database
from test_ai_usage import rows
from test_ai_usage import sdk as sdk
from test_reader_ai import PROVIDERS, URL, assert_error, login, payload, reference, save_defaults
from test_reader_ai import client as client
from test_reader_ai_service import database, events, snapshot
from test_reader_ai_streaming import Connection, chat_stream

from rss_pipeline.ai_runtime.pricing import PriceStore, PricingError, price_status
from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.auth import COOKIE_NAME
from rss_pipeline.config import ActionStep, Config
from rss_pipeline.items import Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.users import Identity


def assert_source_xml(client, feed, guid, original):
    response = client.get(f"/feeds/{feed}.xml")
    assert response.status_code == 200
    item = next(node for node in ET.fromstring(response.content).findall("channel/item")
                if node.findtext("guid") == guid)
    assert item.findtext("title") == original.title
    assert item.findtext("description") == original.summary
    assert item.findtext(f"{{{CONTENT_NS}}}encoded") == original.content


@pytest.mark.parametrize("legacy", [False, True])
def test_restart_migration_cache_runtime_prices_and_xml_share_one_database(
    tmp_path, monkeypatch, sdk, legacy,
):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "file")
    monkeypatch.setenv("READER_FIXTURE_API_KEY", "synthetic-integration-key")
    providers = deepcopy(PROVIDERS)
    providers[0]["models"][0]["source_model_id"] = "openai/model"
    settings = Config(ai={"providers": providers, "reader_defaults": {"summary": reference()}},
                      workflows=[{"id": "fixture-feed", "enabled": False, "interval": "1d",
                                  "sources": [{"id": "current",
                                               "url": "https://fixture.example/current.xml"}]}])
    path = tmp_path / "_pipeline.sqlite3"
    keeper = None
    original = Item(guid="fixture-guid", title="Original title",
                    link="https://fixture.example/article", published=None, source="fixture",
                    content="<p>Source body</p>", summary="Source excerpt")
    if legacy:
        old = legacy_database(path)
        keeper = old.connect()
        keeper.execute("PRAGMA wal_autocheckpoint=0")
        summary = legacy_artifact(body="Legacy AI summary sentinel")
        translation = legacy_artifact("translation", 1, "<p>历史译文 sentinel</p>", format="html")
        row_id = entry(keeper, guid=original.guid, workflow="fixture-feed",
                       artifacts=[summary, translation])
        keeper.execute("UPDATE entries SET source_key='current'")
        audit(keeper, row_id, 0, "ai_summary", {"lang": "zh"}, artifacts=[summary])
        audit(keeper, row_id, 1, "ai_translate", {"target_language": "zh"},
              artifacts=[translation])
        keeper.commit()
        assert path.with_name(path.name + "-wal").stat().st_size > 0
    backup_state = None
    saved = None
    try:
        for restart in range(2):
            with TestClient(create_app(settings, tmp_path), base_url="https://testserver") as app:
                store = app.app.state.pollers["fixture-feed"].store
                db = store.database
                if not legacy and restart == 0:
                    store.ingest("current", [original], {}, [])
                assert app.get("/reader").status_code == 200
                # Public generation still validates the strict client request schema.
                assert_error(app.post(URL, json=payload(model="override"), headers={
                    "Origin": "https://testserver",
                }), 422, "invalid_request")
                headers = login(app)
                if legacy:
                    for kind, body in (("summary", summary["body"]),
                                       ("translation", translation["body"])):
                        meta, delta, done = events(app.post(URL, json=payload(kind), headers=headers))
                        assert meta["cache"] == "preprocess" and delta["text"] == body
                        assert done["origin"] == "preprocess"
                if restart == 0:
                    prices = PriceStore(db)
                    version = activate(prices)
                    sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
                    result = app.portal.call(
                        lambda: Connection(app, headers, payload(language="en")).start().finish(),
                    )
                    assert result[-1][0] == "done"
                    record, = rows(db)
                    assert record["price_version_id"] == version
                    assert record["cost_usd"] == "0.0000047"
                    saved = snapshot(app)
                else:
                    assert snapshot(app) == saved
                    before = rows(db)
                    meta, _, done = events(app.post(URL, json=payload(language="en"), headers=headers))
                    assert meta["cache"] == "runtime" and done["origin"] == "realtime"
                    assert rows(db) == before
                assert sdk.acompletion.await_count == 1
                assert_source_xml(app, "fixture-feed", original.guid, original)
                with closing(db.connect()) as connection:
                    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    assert not connection.execute("PRAGMA foreign_key_check").fetchall()
                backup = path.with_name(path.name + ".pre-ai-schema.bak")
                if legacy:
                    state = (backup.read_bytes(), backup.stat().st_mtime_ns, backup.stat().st_ino)
                    if backup_state is None:
                        backup_state = state
                        assert backup.stat().st_mode & 0o777 == 0o600
                        with closing(sqlite3.connect(backup)) as preserved:
                            assert preserved.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 2
                            assert json.loads(preserved.execute("SELECT item FROM entries").fetchone()[0])[
                                "artifacts"] == [summary, translation]
                    assert state == backup_state
                else:
                    assert not backup.exists()
    finally:
        if keeper is not None:
            keeper.close()


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_preprocess_usage_reader_hits_and_realtime_missing_price_never_change_source(client, sdk, mode):
    headers = login(client)

    def aliases(draft):
        for model in draft["ai"]["providers"][0]["models"]:
            model["source_model_id"] = "openai/model"

    assert save_defaults(client, {"summary": reference(), "translation": reference()}, aliases).json()[
        "applied"]
    prices = PriceStore(database(client))
    first_version = activate(prices)
    steps = [ActionStep.model_validate(step) for step in (
        {"type": "ai_summary", "ai_config": reference(), "params": {"lang": "zh"}},
        {"type": "ai_translate", "ai_config": reference(),
         "params": {"target_language": "zh", "mode": mode}},
    )]
    store = client.app.state.pollers["fixture-feed"].store
    original = store.published_item("fixture-guid").model_copy(update={
        "guid": "preprocess-integrated", "content": "<p>Original sentinel body.</p>",
        "summary": "Original sentinel excerpt",
    })
    store.ingest("current", [original], {}, steps)

    class NotModified:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    async def complete(**kwargs):
        content = ("Generated summary sentinel" if "Summarize" in kwargs["messages"][0]["content"]
                   else "<p>译文 sentinel</p>")
        # Both outputs use identical provider counters, including cached input.
        return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 12,
                          "prompt_tokens_details": {"cached_tokens": 30}}}

    sdk.acompletion.side_effect = complete
    workflow = client.app.state.workflows["fixture-feed"].model_copy(update={"actions": steps})
    models = client.app.state.reader_ai_models
    providers = client.app.state.config_store.load()[1].ai.providers
    poller = Poller(workflow, store, NotModified(), models.clients, {p.id: p for p in providers})
    client.portal.call(poller.run_once)
    source = store.published_item(original.guid)
    assert (source.title, source.content, source.summary) == (original.title, original.content,
                                                          original.summary)
    assert [a.kind for a in source.artifacts] == ["summary", "translation"]
    historical = rows(database(client))
    assert len(historical) == sdk.acompletion.await_count == 2
    assert {r["actor_kind"] for r in historical} == {"workflow"}
    assert {r["cost_usd"] for r in historical} == {"0.00001135"}
    assert {r["price_version_id"] for r in historical} == {first_version}
    for kind in ("summary", "translation"):
        meta, _, _ = events(client.post(URL, json=payload(kind, guid=original.guid), headers=headers))
        assert meta["cache"] == "preprocess"
    assert rows(database(client)) == historical and sdk.acompletion.await_count == 2

    # New rates and an invalid import cannot rewrite the workflow's old bill.
    second_version = activate(prices, price_payload(0.2), etag='"v2"')
    assert second_version != first_version
    with pytest.raises(PricingError, match="schema_invalid"):
        prices.stage(b'{"openai":{"id":"openai","models":[]}}', etag='"bad"')
    assert prices.active()["price_version_id"] == second_version
    assert rows(database(client)) == historical

    # A genuinely missing rate remains distinguishable from a zero cost.
    sdk.acompletion.side_effect = None

    async def translation_stream():
        yield {"choices": [{"delta": {"content": "<p>实时译文 sentinel</p>"},
                            "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {
            "prompt_tokens": 100, "completion_tokens": 12,
            "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10},
        }}

    sdk.acompletion.return_value = translation_stream()
    request = payload("translation", guid=original.guid, language="en")
    result = client.portal.call(lambda: Connection(client, headers, request).start().finish())
    assert result[-1][0] == "done"
    current = rows(database(client))
    record, = [r for r in current if r["actor_kind"] == "user"]
    assert len(current) == sdk.acompletion.await_count == 3
    assert record["user_id"] == headers["X-Reader-Subject"]
    assert record["price_version_id"] == second_version and record["cache_write_tokens"] == 10
    assert record["cost_usd"] is None and price_status(record) == "missing_rate"
    assert record["usage_quality"] == "provider"
    token, user = client.app.state.user_store.login(
        Identity("google", "integration-bob", "Bob"), ["google:integration-bob"], [], "fixture",
    )
    client.cookies.set(COOKIE_NAME, token)
    meta, _, _ = events(client.post(URL, json=request, headers={
        "Origin": "https://testserver", "X-Reader-Subject": user["user_id"],
    }))
    assert meta["cache"] == "runtime"
    assert rows(database(client)) == current and sdk.acompletion.await_count == 3
    encoded = json.dumps(current, ensure_ascii=False)
    for forbidden in (original.content, original.summary, "Generated summary sentinel",
                      "实时译文 sentinel", "synthetic-integration-key", "Summarize"):
        assert forbidden not in encoded
    assert_source_xml(client, "fixture-feed", original.guid, original)
