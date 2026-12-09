"""Upgrade the deployed T-69 schema using a synthetic production-shaped copy.

Workflow IDs/titles and source names come from the approved public design
snapshot. Endpoints, credentials, models, parameters and entries are fixtures;
this suite never reads a production config or database.
"""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_pipeline import UnusedAI

from rss_pipeline.app import _read_feed, create_app
from rss_pipeline.config import Config, FullTextMode
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import ConfigFile, read_yaml
from rss_pipeline.export_config import export_config
from rss_pipeline.items import Artifact, Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, Store

FIXTURES = Path(__file__).parent / "fixtures"
AUTH = {"Authorization": "Bearer fixture-reader-db"}
VIEWS = ["social", "picture", "article", "article", "social", "notification"]


def legacy_database(tmp_path):
    raw = json.loads((FIXTURES / "reader-production-shape.json").read_text())
    settings = Config.model_validate(raw)
    database = Database(tmp_path / "_pipeline.sqlite3")
    def encode(value):
        return json.dumps(value, ensure_ascii=False)
    with closing(database.connect()) as db, db:
        db.executescript((FIXTURES / "config-t69.sql").read_text())
        db.execute("INSERT INTO config_state VALUES(1,7)")
        for position, provider in enumerate(settings.ai.providers):
            value = raw["ai"]["providers"][position]
            db.execute("INSERT INTO config_ai_providers VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                provider.id, position, provider.name, provider.source, provider.builtin_id,
                str(provider.api_base) if provider.api_base else None, provider.protocol,
                encode(value["models"]), provider.secret_name, provider.legacy_api_key_env,
                provider.legacy_id, 7, encode(list(value)),
            ))
        for position, workflow in enumerate(settings.workflows):
            value = raw["workflows"][position]
            db.execute("INSERT INTO config_workflows VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                workflow.id, position, workflow.title, workflow.interval, workflow.keep_latest,
                encode(value["actions"]), int(workflow.source_title_prefix), workflow.token_env,
                int(workflow.enabled), 7, encode(list(value)),
            ))
            for source_position, source in enumerate(workflow.sources):
                value = raw["workflows"][position]["sources"][source_position]
                db.execute("INSERT INTO config_sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                    workflow.id, source.key, source_position, source.id, str(source.url),
                    source.label, source.view, "on" if source.full_text == FullTextMode.ON else "off",
                    source.pubdate_offset_hours, int(source.enabled), 7, encode(list(value)),
                ))
    for workflow in settings.workflows:
        store = Store(database, workflow.id)
        for source in workflow.sources:
            # The existing first-fetch invariant publishes these with no actions.
            items = [Item(
                guid=f"{workflow.id}:{source.key}:{index}",
                title=f"{source.label} · 合成条目 {index}",
                link=f"https://articles.fixture.example/{workflow.id}/{source.key}/{index}",
                published=datetime(2026, 12, 1, index, tzinfo=UTC),
                content=f"<p>合成正文 {index} &amp; 内容</p>", summary="合成摘要",
                source=source.label,
                artifacts=[Artifact(kind="summary", position="lead", format="text",
                                    body="合成历史摘要", action="ai_summary", action_index=2)],
            ) for index in range(2)]
            store.ingest(source.key, items, {"etag": '"existing-fixture"'}, workflow.actions,
                         feed_title=source.label)
    return database, raw, settings


class ExistingFeeds:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


def test_deployed_db_upgrade_is_private_idempotent_and_preserves_each_feed(tmp_path, monkeypatch):
    database, raw, original = legacy_database(tmp_path)
    before = {workflow.id: _read_feed(workflow, Store(database, workflow.id),
              f"http://testserver/feeds/{workflow.id}.xml") for workflow in original.workflows}
    with closing(database.connect()) as db:
        entries = [tuple(row) for row in db.execute("SELECT * FROM entries ORDER BY id")]
        sources = [tuple(row) for row in db.execute("SELECT * FROM source_state ORDER BY workflow_id, source_key")]
    cold = tmp_path / "cold.yaml"
    cold.write_text("invalid: [")
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(cold))
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-reader-db")
    repository = ConfigDB(database)
    migrated, settings = repository.initialize(ConfigFile(cold, cold))
    assert migrated.revision == 8
    assert [subscription.view for subscription in settings.subscriptions] == VIEWS
    assert [workflow.view for workflow in settings.workflows] == VIEWS
    assert [w.id for w in settings.workflows] == [w["id"] for w in raw["workflows"]]
    assert all(w.kind == "aggregation" for w in settings.workflows)
    for workflow, old in zip(settings.workflows, original.workflows, strict=True):
        assert workflow.sources == old.sources
        assert workflow.actions == old.actions
        assert _read_feed(workflow, Store(database, workflow.id),
                          f"http://testserver/feeds/{workflow.id}.xml") == before[workflow.id]
    backup = database.path.with_name(database.path.name + ".pre-reader-config.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("SELECT revision FROM config_state").fetchone()[0] == 7
        assert "reader_version" not in {row[1] for row in db.execute("PRAGMA table_info(config_state)")}
        assert list(db.execute("SELECT * FROM entries ORDER BY id")) == entries
    backup_bytes = backup.read_bytes()
    assert ConfigDB(database).load() == (migrated, settings)
    assert repository.save(migrated, migrated.etag) == migrated
    assert backup.read_bytes() == backup_bytes
    with TestClient(create_app(state_dir=tmp_path, fetcher=ExistingFeeds(), ai=UnusedAI())) as client:
        assert client.app.state.active_config_revision == 8
        for identifier, (xml, etag) in before.items():
            response = client.get(f"/feeds/{identifier}.xml")
            assert response.status_code == 200
            assert response.content == xml
            assert response.headers["etag"] == etag
            assert len(ET.fromstring(xml).findall("channel/item")) > 0
        assert len(client.get("/reader/api/subscriptions").json()["subscriptions"]) == 6
    with closing(database.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM entries ORDER BY id")] == entries
        assert [tuple(row) for row in db.execute("SELECT * FROM source_state ORDER BY workflow_id, source_key")] == sources
    assert cold.read_text() == "invalid: ["


def test_subscription_writes_and_modes_roundtrip_in_authoritative_db(tmp_path, monkeypatch):
    database, _, _ = legacy_database(tmp_path)
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-reader-db")
    with TestClient(create_app(state_dir=tmp_path, fetcher=ExistingFeeds(), ai=UnusedAI())) as client:
        response = client.get("/reader/api/settings/subscriptions", headers=AUTH)
        changed = client.patch("/reader/api/settings/subscriptions/photography", headers={
            **AUTH, "If-Match": "W/" + response.headers["etag"],
        }, json={"title": "摄影改名", "view": "video", "enabled": False})
        assert changed.status_code == 200
        assert changed.headers["etag"] == client.get("/admin/api/config", headers=AUTH).headers["etag"]
        document, settings = ConfigDB(database).load()
        assert document.etag == changed.headers["etag"]
        assert settings.subscriptions[1].view == "video"
        assert settings.subscriptions[1].enabled is False
        assert settings.workflows[1].title == "摄影改名"
        assert "photography" in client.app.state.tasks
        raw = read_yaml(document.text)
        source = raw["workflows"][2]["sources"][0]
        source.update(full_text=True, full_text_mode="auto", full_text_evidence={
            "status": "enabled", "samples": 3, "decision": True,
        })
        saved = client.put("/admin/api/config", headers={**AUTH, "If-Match": document.etag}, json=raw)
        assert saved.status_code == 200
        restored = ConfigDB(database).load()[1].workflows[2].sources[0]
        assert restored.extract_full_text is True
        assert restored.full_text_mode == "auto"
        assert restored.full_text_evidence["samples"] == 3
        with closing(database.connect()) as db:
            assert tuple(db.execute("SELECT title, view, enabled FROM config_subscriptions "
                                    "WHERE workflow_id='photography'").fetchone()) == ("摄影改名", "video", 0)
        # An explicit removal stays removed on restart; the producer and XML survive.
        deleted = client.delete("/reader/api/settings/subscriptions/photography", headers={
            **AUTH, "If-Match": saved.headers["etag"],
        })
        assert deleted.status_code == 200
        assert client.get("/feeds/photography.xml").status_code == 200
    assert all(s.workflow_id != "photography" for s in ConfigDB(database).load()[1].subscriptions)


def test_software_blog_split_keeps_history_and_filters_disabled_source(tmp_path, monkeypatch):
    database, _, _ = legacy_database(tmp_path)
    with closing(database.connect()) as db:
        entries = [tuple(row) for row in db.execute("SELECT * FROM entries ORDER BY id")]
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-reader-db")
    with TestClient(create_app(state_dir=tmp_path, fetcher=ExistingFeeds(), ai=UnusedAI())) as client:
        previous = client.get("/admin/api/config", headers=AUTH)
        draft = {key: previous.json()[key] for key in ("ai", "workflows", "subscriptions")}
        before = {w["id"]: client.get(f'/feeds/{w["id"]}.xml').content for w in draft["workflows"]}
        software = next(w for w in draft["workflows"] if w["id"] == "software-updates")
        blog = next(s for s in software["sources"] if s["label"] == "Antigravity")
        # Keep the stored history/provenance, hiding it in the old producer.
        blog["enabled"] = False
        new = deepcopy(software)
        new_blog = {**blog, "enabled": True}
        new.update(id="antigravity-blog", title="Antigravity 博客", view="article", sources=[new_blog])
        draft["workflows"].append(new)
        saved = client.put("/admin/api/config", headers={
            **AUTH, "If-Match": previous.headers["etag"], "X-Saved-Aggregation": "antigravity-blog",
        }, json=draft)
        assert saved.status_code == 200, saved.text
        values = saved.json()["workflows"]
        assert any(s["label"] == "Antigravity" for w in values if w["id"] == "x-subscriptions" for s in w["sources"])
        assert [s["label"] for w in values if w["id"] == "software-updates"
                for s in w["sources"] if s.get("enabled", True)] == [
            "RSSHub", "Karakeep", "CPA", "Claude Code",
        ]
        assert len(saved.json()["subscriptions"]) == 7
        assert saved.json()["subscriptions"][-1]["view"] == "article"
        for identifier, xml in before.items():
            response = client.get(f"/feeds/{identifier}.xml")
            assert response.status_code == 200
            if identifier == "software-updates":
                original = ET.fromstring(xml).findall("channel/item")
                visible = ET.fromstring(response.content).findall("channel/item")
                expected = [item for item in original
                            if not item.findtext("title").startswith("[Antigravity]")]
                assert len(visible) == len(original) - 2
                assert [ET.tostring(item) for item in visible] == [
                    ET.tostring(item) for item in expected
                ]
            else:
                assert response.content == xml
        assert client.get("/feeds/antigravity-blog.xml").status_code == 200
    with closing(database.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM entries ORDER BY id")] == entries


def test_reader_upgrade_backup_failure_leaves_deployed_schema_and_revision(tmp_path, monkeypatch):
    database, _, _ = legacy_database(tmp_path)
    def fail(*args):
        raise OSError("fixture backup failure")
    monkeypatch.setattr(Database, "_backup", fail)
    with pytest.raises(OSError, match="fixture backup failure"):
        ConfigDB(database)
    with closing(database.connect()) as db:
        assert db.execute("SELECT revision FROM config_state").fetchone()[0] == 7
        assert "reader_version" not in {row["name"] for row in db.execute("PRAGMA table_info(config_state)")}


def test_cold_export_can_read_deployed_db_without_running_migration(tmp_path):
    database, _, original = legacy_database(tmp_path)
    output = tmp_path / "private-export.yaml"
    with closing(database.connect()) as db:
        schema = list(db.execute("SELECT sql FROM sqlite_master ORDER BY name"))
    export_config(database.path, output)
    assert Config.model_validate(read_yaml(output.read_text())) == original
    assert output.stat().st_mode & 0o777 == 0o600
    with closing(database.connect()) as db:
        assert list(db.execute("SELECT sql FROM sqlite_master ORDER BY name")) == schema
        assert db.execute("SELECT revision FROM config_state").fetchone()[0] == 7
    assert not list(tmp_path.glob("*.pre-reader-config.bak"))
