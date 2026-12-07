import asyncio
import json
import sqlite3
import stat
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from test_admin import AUTH, admin_client, read_model
from test_admin import config_files as config_files  # noqa: F401
from test_pipeline import TECH, SourceResponses, UnusedAI, config, rss

from rss_pipeline.config import FullTextMode, SourceConfig
from rss_pipeline.config_file import ConfigFile, InvalidConfig, dump_yaml
from rss_pipeline.full_text_detection import (
    FEED_FULL_TEXT_RATIO,
    RECHECK_SECONDS,
    RETRY_SECONDS,
    current_status,
    needs_check,
    sample_source,
)
from rss_pipeline.items import Item
from rss_pipeline.migration import migrate_full_text
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


def article(number, content, *, published=None):
    return Item(
        guid=str(number), title=f"Article {number}", link=f"https://example.org/{number}",
        content=content, summary="", published=published, source="Fixture",
    )


@pytest.mark.parametrize("feed_length,enabled", [(1000, False), (850, False), (100, True), (0, True)])
def test_full_feed_and_summary_fixtures(monkeypatch, feed_length, enabled):
    probe = AsyncMock(return_value='<article><p>' + '文' * 1000 + '</p></article>')
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    source = SourceConfig(url=TECH)
    feed = '<p><span data-any="long markup">' + '文' * feed_length + '</span></p>'
    status = asyncio.run(sample_source(source, [article(1, feed)], None, now=100))
    assert status["enabled"] is enabled
    assert status["sample_count"] == 1
    assert status["samples"] == [{"feed_length": feed_length, "extracted_length": 1000,
                                   "ratio": feed_length / 1000,
                                   "raw_feed_length": feed_length, "raw_extracted_length": 1000}]
    assert status["threshold"] == FEED_FULL_TEXT_RATIO
    assert status["checked_at"] == 100
    assert status["next_check_at"] == 100 + RECHECK_SECONDS


def test_sampling_uses_summary_when_content_is_empty(monkeypatch):
    probe = AsyncMock(return_value='<p>' + '文' * 1000 + '</p>')
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    item = article(1, "").model_copy(update={"summary": '<p>' + '文' * 1000 + '</p>'})
    status = asyncio.run(sample_source(SourceConfig(url=TECH), [item], None, now=100))
    assert status["enabled"] is False
    assert status["samples"][0]["feed_length"] == 1000
    assert status["samples"][0]["raw_feed_length"] == 1000
    assert status["ratios"] == [1]


def test_example_config_starts_in_auto_without_legacy_migration(tmp_path):
    path = tmp_path / "config.yaml"
    original = (Path(__file__).resolve().parents[1] / "config.example.yaml").read_bytes()
    path.write_bytes(original)
    mtime = path.stat().st_mtime_ns
    document, settings = ConfigFile(path, path).load()
    assert all(source.full_text == "auto" for workflow in settings.workflows
               for source in workflow.sources)
    assert document.text.encode() == path.read_bytes() == original
    assert path.stat().st_mtime_ns == mtime
    assert not list(tmp_path.glob("*.bak"))


def test_latest_three_median_ignores_one_outlier(monkeypatch):
    probe = AsyncMock(return_value='<p>' + '文' * 1000 + '</p>')
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    items = [article(n, '文' * length, published=datetime(2026, 1, n, tzinfo=UTC))
             for n, length in [(1, 1), (2, 1), (3, 1000), (4, 1000)]]
    status = asyncio.run(sample_source(SourceConfig(url=TECH), items, None, now=100))
    assert status["enabled"] is False
    assert status["sample_count"] == status["attempted_count"] == 3
    assert status["ratios"] == [1, 1, .001]
    assert [call.args[1] for call in probe.await_args_list] == [items[n].link for n in (3, 2, 1)]


@pytest.mark.parametrize("mode,enabled", [("on", True), ("off", False)])
def test_manual_override_wins_and_never_probes(monkeypatch, mode, enabled):
    probe = AsyncMock()
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    source = SourceConfig(url=TECH, full_text=mode)
    status = asyncio.run(sample_source(source, [article(1, "摘要")], None,
                                      {"enabled": not enabled, "checked_at": 1}, now=10**9))
    assert status["enabled"] is enabled
    assert not needs_check(source, status, 10**10)
    probe.assert_not_called()


def test_failed_probe_retains_last_success_and_retries_without_secret_messages(monkeypatch):
    probe = AsyncMock(return_value='<p>' + '文' * 1000 + '</p>')
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    source = SourceConfig(url=TECH)
    previous = asyncio.run(sample_source(source, [article(1, "摘要")], None, now=100))
    probe.side_effect = TimeoutError("must-never-persist-private-url")
    retried = asyncio.run(sample_source(source, [article(1, "摘要")], None, previous, now=1000))
    assert retried["enabled"] is True
    assert retried["checked_at"] == 100
    assert retried["samples"] == previous["samples"]
    assert retried["last_attempt"]["failures"] == ["TimeoutError"]
    assert retried["next_check_at"] == 1000 + RETRY_SECONDS
    assert "private-url" not in json.dumps(retried)
    initial = asyncio.run(sample_source(source, [article(1, "摘要")], None, now=1000))
    assert initial["enabled"] is False and initial["checked_at"] is None
    assert not needs_check(source, initial, 1001)
    assert needs_check(source, initial, 1000 + RETRY_SECONDS)
    changed = source.model_copy(update={"url": "https://example.org/changed.xml"})
    assert current_status(changed, previous)["checked_at"] is None


def test_empty_samples_and_missing_links_do_not_classify(monkeypatch):
    probe = AsyncMock(return_value=None)
    monkeypatch.setattr("rss_pipeline.full_text_detection.extract_article", probe)
    source = SourceConfig(url=TECH)
    no_link = article(1, "body").model_copy(update={"link": ""})
    status = asyncio.run(sample_source(source, [no_link, article(2, "body")], None, now=1))
    assert status["sample_count"] == 0 and status["enabled"] is False
    assert status["last_attempt"]["failures"] == ["missing_link", "extraction_too_short"]


def test_sampling_persists_without_processing_initial_items_and_rechecks_after_restart(tmp_path):
    workflow = config(TECH, actions=[{"type": "full_text"}]).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    body = b'<html><body><main><article><p>' + b'Long article text. ' * 30 + b'</p></article></main></body></html>'
    fetch = SourceResponses(**{
        TECH: [(200, {"etag": "v1"}, rss(("old", "Existing"))),
               (200, {"etag": "v2"}, rss(("new", "New"))),
               (200, {"etag": "v3"}, rss(("new", "New")))],
        "https://example.org/old": [(200, {"content-type": "text/html"}, body)],
        "https://example.org/new": [(200, {"content-type": "text/html"}, body)] * 2,
    })
    poller = Poller(workflow, store, fetch, UnusedAI())
    asyncio.run(poller.run_once())
    assert store.latest(1)[0].content == "Feed body"
    assert store.run_detail(store.runs()["runs"][0]["run_id"])["items"][0]["actions"] == []
    saved = store.full_text_status(workflow.sources[0].key)
    assert saved["enabled"] is True and saved["sample_count"] == 1
    assert store.runs()["runs"][0]["sources"][0]["full_text_status"] == saved
    # Restarts use the durable decision; this fetch uses the saved feed validator.
    restarted = Poller(workflow, Store(Database(store.database.path), workflow.id), fetch, UnusedAI())
    asyncio.run(restarted.run_once())
    assert fetch.requests[2] == (TECH, {"If-None-Match": "v1"})
    assert any("Long article text" in item.content for item in store.latest(5))
    saved["next_check_at"] = 0
    store.save_full_text_status(workflow.sources[0].key, saved)
    asyncio.run(restarted.run_once())
    assert fetch.requests[-2] == (TECH, {})
    assert fetch.requests[-1][0] == "https://example.org/new"


@pytest.mark.parametrize("mode,queued,expected_fetch", [("off", True, False), ("on", False, True)])
def test_manual_override_applies_to_durable_pending_items(tmp_path, mode, queued, expected_fetch):
    workflow = config(TECH, actions=[{"type": "full_text"}]).workflows[0]
    source = workflow.sources[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    store.ingest(source.key, [], {}, workflow.actions)
    store.ingest(source.key, [article(1, "feed")], {}, workflow.actions, full_text=queued)
    source.full_text = mode
    body = b'<html><body><main><article><p>' + b'Actual body text. ' * 30 + b'</p></article></main></body></html>'
    fetch = SourceResponses(**{TECH: [(304, {}, b"")],
                               "https://example.org/1": [(200, {"content-type": "text/html"}, body)]})
    asyncio.run(Poller(workflow, store, fetch, UnusedAI()).run_once())
    assert (len(fetch.requests) == 2) is expected_fetch
    assert ("Actual body" in store.latest(1)[0].content) is expected_fetch


def test_full_text_string_enum_and_boolean_migration_is_idempotent():
    raw = {"workflows": [{"sources": [{"full_text": True}, {"full_text": False},
                                      {"full_text": "on"}, {"full_text": "off"},
                                      {"full_text": "auto"}, {"url": TECH}]}]}
    original = deepcopy(raw)
    migrated = migrate_full_text(raw)
    assert raw == original
    assert [s.get("full_text") for s in migrated["workflows"][0]["sources"]] == [
        "auto", "off", "on", "off", "auto", "off"]
    assert migrate_full_text(migrated) is None
    assert SourceConfig(url=TECH).full_text is FullTextMode.AUTO
    assert SourceConfig(url=TECH).model_dump(mode="json")["full_text"] == "auto"
    assert SourceConfig.model_json_schema()["$defs"]["FullTextMode"]["enum"] == ["auto", "on", "off"]


def test_stored_boolean_config_backup_precedes_migration_and_is_idempotent(tmp_path):
    path = tmp_path / "config.yaml"
    raw = config(TECH).model_dump(mode="json")
    raw["workflows"][0]["sources"][0]["full_text"] = True
    raw["workflows"][0]["sources"].append({"url": "https://example.org/off.xml", "full_text": False})
    original = dump_yaml(raw)
    path.write_text(original)
    loader = ConfigFile(path, path)
    document, settings = loader.load()
    assert [s.full_text for s in settings.workflows[0].sources] == ["auto", "off"]
    (backup,) = tmp_path.glob("config.yaml.*.full-text.bak")
    assert backup.read_text() == original
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    mtime = path.stat().st_mtime_ns
    assert loader.load()[0] == document
    assert path.stat().st_mtime_ns == mtime
    assert len(list(tmp_path.glob("*.bak"))) == 1


@pytest.mark.parametrize("with_boolean_source", [False, True])
def test_stored_missing_full_text_stays_off_and_migrates_once(tmp_path, with_boolean_source):
    path = tmp_path / "config.yaml"
    raw = config(TECH).model_dump(mode="json")
    sources = raw["workflows"][0]["sources"]
    sources[0].pop("full_text")
    sources.extend({"url": f"https://example.org/implicit-{i}.xml"} for i in range(2))
    expected = ["off"] * 3
    if with_boolean_source:
        sources.append({"url": "https://example.org/explicit.xml", "full_text": True})
        expected.append("auto")
    # New sources still serialize their default as auto, even beside legacy omissions.
    sources.append(SourceConfig(url="https://example.org/new.xml").model_dump(mode="json"))
    expected.append("auto")
    original = dump_yaml(raw)
    path.write_text(original)
    loader = ConfigFile(path, path)

    document, settings = loader.load()

    assert [s.full_text for s in settings.workflows[0].sources] == expected
    assert [s["full_text"] for s in yaml.safe_load(document.text)["workflows"][0]["sources"]] == expected
    (backup,) = tmp_path.glob("config.yaml.*.full-text.bak")
    assert backup.read_text() == original
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    mtimes = (path.stat().st_mtime_ns, backup.stat().st_mtime_ns)
    assert loader.load() == (document, settings)
    assert (path.stat().st_mtime_ns, backup.stat().st_mtime_ns) == mtimes
    assert list(tmp_path.glob("*.bak")) == [backup]


def test_invalid_migration_does_not_rewrite_or_backup(tmp_path):
    path = tmp_path / "config.yaml"
    raw = config(TECH).model_dump(mode="json")
    raw["workflows"][0]["sources"][0]["full_text"] = True
    raw["workflows"][0]["interval"] = "invalid"
    original = dump_yaml(raw)
    path.write_text(original)
    with pytest.raises(InvalidConfig):
        ConfigFile(path, path).load()
    assert path.read_text() == original and not list(tmp_path.glob("*.bak"))


def test_source_state_schema_migration_backs_up_original_once(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE source_state(workflow_id TEXT, source_key TEXT, etag TEXT, "
                   "last_modified TEXT, feed_title TEXT, PRIMARY KEY(workflow_id,source_key))")
        db.execute("INSERT INTO source_state VALUES('w','s','original',NULL,'Fixture')")
    database = Database(path)
    backup = tmp_path / "fixture.sqlite3.pre-full-text-status.bak"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert "full_text_status" not in {r[1] for r in db.execute("PRAGMA table_info(source_state)")}
    assert Store(database, "w").validators("s") == {"If-None-Match": "original"}
    Store(database, "w").save_full_text_status("s", {"enabled": True})
    assert Store(Database(path), "w").full_text_status("s") == {"enabled": True}


def test_admin_status_and_mode_save_hot_apply(config_files):
    with admin_client(config_files) as client:
        endpoint = "/admin/api/workflows/tech/sources"
        assert client.get(endpoint).status_code == 401
        reply = client.get(endpoint, headers=AUTH)
        assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
        source = reply.json()["sources"][0]
        assert source["full_text"] == "off"  # The stored fixture omits the legacy switch.
        assert source["full_text_status"]["enabled"] is False
        model, etag = read_model(client)
        model["workflows"][0]["sources"][0]["full_text"] = "auto"
        saved = client.put("/admin/api/config", json=model, headers={**AUTH, "If-Match": etag})
        assert saved.status_code == 200 and saved.json()["applied"] is True
        poller = client.app.state.pollers["tech"]
        configured = poller.workflow.sources[0]
        status = asyncio.run(sample_source(configured, [], None, now=10))
        poller.store.ingest(configured.key, [], {}, [])
        poller.store.save_full_text_status(configured.key, status)
        assert client.get(endpoint, headers=AUTH).json()["sources"][0]["full_text_status"] == status
        for mode, enabled in (("on", True), ("off", False), ("auto", False)):
            model, etag = read_model(client)
            model["workflows"][0]["sources"][0]["full_text"] = mode
            saved = client.put("/admin/api/config", json=model, headers={**AUTH, "If-Match": etag})
            assert saved.status_code == 200 and saved.json()["applied"] is True
            source = client.get(endpoint, headers=AUTH).json()["sources"][0]
            assert source["full_text"] == mode and source["full_text_status"]["enabled"] is enabled
        assert client.get("/admin/api/workflows/missing/sources", headers=AUTH).status_code == 404
