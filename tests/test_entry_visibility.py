"""Reader membership regressions on synthetic data only; never load production."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_pipeline import UnusedAI

from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.audio import native_id
from rss_pipeline.config import Config, SourceConfig, SourceView
from rss_pipeline.items import AudioEnclosure, Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, Store

AUTH = {"Authorization": "Bearer visibility-fixture-only"}
NOW = datetime(2026, 12, 1, tzinfo=UTC)


class NotModified:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


def item(guid, *, link="", audio=False, days=0):
    return Item(
        guid=guid, title=guid, link=link, published=NOW - timedelta(days=days),
        content="<p>Original fixture body.</p>", summary="Fixture summary", source="fixture",
        audio=[AudioEnclosure(url=f"https://media.fixture.example/{guid}.mp3",
                              mime_type="audio/mpeg")] if audio else [],
    )


def snapshot(database):
    with closing(database.connect()) as db:
        return [tuple(row) for row in db.execute("SELECT * FROM entries ORDER BY id")]


def guid_nodes(response):
    assert response.status_code == 200, response.text
    return {node.findtext("guid"): node for node in ET.fromstring(response.content)
            .findall("channel/item")}


def save(client, draft):
    etag = client.get("/admin/api/config", headers=AUTH).headers["etag"]
    response = client.put("/admin/api/config", headers={**AUTH, "If-Match": "W/" + etag},
                          json=draft)
    assert response.status_code == 200, response.text
    assert response.json()["applied"] is True


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "visibility-fixture-only")


@pytest.mark.parametrize("view", list(SourceView))
def test_source_removal_disable_and_restore_hot_apply_to_every_reader_feed(tmp_path, view):
    settings = Config.model_validate({"workflows": [{
        "id": "mixed", "view": view, "enabled": False, "interval": "1d",
        "source_title_prefix": True,
        "sources": [{"id": key, "url": f"https://fixture.example/{key}.xml", "label": key,
                     "view": view, "media_public": True}
                    for key in ("current", "removed", "disabled")],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "mixed")
    for source in settings.workflows[0].sources:
        store.ingest(source.key, [item(source.key, audio=True)], {}, [])
    store.ingest("legacy", [item("legacy", audio=True)], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE guid='legacy'")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        directory = client.get("/reader/api/subscriptions").json()["subscriptions"]
        assert len(directory) == 1 and directory[0]["view"] == view
        url = directory[0]["url"]
        original = client.get(url)
        original_nodes = guid_nodes(original)
        assert set(original_nodes) == {"current", "removed", "disabled", "legacy"}
        # Register audio before removal, so a stale cached asset could bypass RSS.
        original_assets = client.get("/reader/api/audio").json()["assets"]
        assert {a["guid"] for a in original_assets} == set(original_nodes)
        draft = settings.model_dump(mode="json")
        draft["workflows"][0]["sources"] = [
            s for s in draft["workflows"][0]["sources"] if s["id"] != "removed"
        ]
        draft["workflows"][0]["sources"][1]["enabled"] = False
        save(client, draft)
        filtered = client.get(url, headers={"If-None-Match": original.headers["etag"]})
        nodes = guid_nodes(filtered)
        assert set(nodes) == {"current", "legacy"}
        for guid, node in nodes.items():
            assert ET.tostring(node) == ET.tostring(original_nodes[guid])
            assert node.findtext(f"{{{CONTENT_NS}}}encoded") == "<p>Original fixture body.</p>"
        assert filtered.headers["etag"] != original.headers["etag"]
        assert client.get(url, headers={"If-None-Match": "W/" + filtered.headers["etag"]}) \
            .status_code == 304
        assert {a["guid"] for a in client.get("/reader/api/audio").json()["assets"]} == set(nodes)
        assert snapshot(database) == before
        save(client, settings.model_dump(mode="json"))
        restored = client.get(url)
        assert restored.content == original.content
        assert restored.headers["etag"] == original.headers["etag"]
        assert {a["id"] for a in client.get("/reader/api/audio").json()["assets"]} == {
            a["id"] for a in original_assets
        }
    assert snapshot(database) == before


def test_removed_x_accounts_hide_73_entries_and_keep_116_unidentified_null_rows(tmp_path):
    removed = {"lookonchain": 33, "wublockchain": 16, "op7418": 8,
               "dotey": 6, "zachxbt": 5, "mingchikuo": 5}
    settings = Config.model_validate({"workflows": [{
        "id": "x-subscriptions", "view": "social", "enabled": False,
        "interval": "1d", "keep_latest": 300,
        "sources": [{"id": "current", "url": "https://fixture.example/twitter/user/current"}],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "x-subscriptions")
    store.ingest("current", [item("current")], {}, [])
    for account, count in removed.items():
        store.ingest(account, [item(
            "Arthur Hayes $ENA" if account == "lookonchain" and i == 0 else f"{account}-{i}",
            link=f"https://x.com/{account}/status/{1000 + i}",
        ) for i in range(count)], {}, [])
    store.ingest("legacy", [item(f"legacy-{i}", link=f"https://x.com/unknown/status/{2000+i}")
                            for i in range(116)], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE source_key='legacy'")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        nodes = guid_nodes(client.get("/feeds/x-subscriptions.xml"))
        assert set(nodes) == {"current", *(f"legacy-{i}" for i in range(116))}
        assert "Arthur Hayes $ENA" not in nodes
    assert len(before) == 190
    assert snapshot(database) == before


@pytest.mark.parametrize("enabled", [True, False])
def test_direct_subscription_identity_without_config_source_and_pause_keeps_history(
    tmp_path, enabled,
):
    settings = Config.model_validate({
        "workflows": [{
            "id": "direct-" + name, "kind": "direct", "enabled": False,
            "interval": "1d", "view": "video",
            "sources": [{"url": f"https://fixture.example/{name}.xml"}],
        } for name in ("bilibili-weekly", "playno1")],
        "subscriptions": [{
            "id": name, "workflow_id": "direct-" + name, "title": name,
            "kind": "direct", "view": "video", "enabled": enabled,
        } for name in ("bilibili-weekly", "playno1")],
    })
    database = Database(tmp_path / "_pipeline.sqlite3")
    for workflow, subscription in zip(settings.workflows, settings.subscriptions, strict=True):
        store = Store(database, workflow.id)
        for key in (subscription.id, workflow.id, workflow.sources[0].key):
            store.ingest(key, [item(key, audio=True)], {}, [])
        other = "playno1" if subscription.id == "bilibili-weekly" else "bilibili-weekly"
        store.ingest(other, [item("wrong-workflow")], {}, [])
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        with closing(database.connect()) as db:
            assert not db.execute(
                "SELECT 1 FROM config_sources WHERE source_key IN ('bilibili-weekly','playno1')"
            ).fetchone()
            assert db.execute("SELECT COUNT(*) FROM config_subscriptions WHERE kind='direct'") \
                .fetchone()[0] == 2
        for workflow, subscription in zip(settings.workflows, settings.subscriptions, strict=True):
            nodes = guid_nodes(client.get(f"/feeds/{workflow.id}.xml"))
            assert set(nodes) == {subscription.id, workflow.id, workflow.sources[0].key}
        assets = client.get("/reader/api/audio").json()["assets"]
        assert len(assets) == 6
        assert "wrong-workflow" not in {asset["guid"] for asset in assets}
    assert snapshot(database) == before


@pytest.mark.parametrize("link, visible", [
    ("", True), ("https://unidentified.fixture.example/old", True),
    ("https://x.com/current/status/123", True),
    ("https://x.com/disabled/status/123", False),
    ("https://x.com/removed/status/123", True),
    ("https://github.com/fixture/repo/releases/tag/v1", False),
])
def test_null_provenance_is_kept_unless_exactly_recovered_to_disabled_source(
    tmp_path, link,
    visible,
):
    settings = Config.model_validate({"workflows": [{
        "id": "legacy", "enabled": False, "interval": "1d",
        "sources": [
            {"id": "current", "url": "https://fixture.example/twitter/user/current"},
            {"id": "disabled", "url": "https://fixture.example/twitter/user/disabled",
             "enabled": False},
            {"id": "repo", "url": "https://github.com/fixture/repo/releases.atom",
             "enabled": False},
        ],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    Store(database, "legacy").ingest("legacy", [item("legacy", link=link)], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        expected = {"legacy"} if visible else set()
        assert set(guid_nodes(client.get("/feeds/legacy.xml"))) == expected
    assert snapshot(database) == before


def test_audio_catalog_filters_cached_native_and_tts_parents_outside_feed_window(tmp_path):
    settings = Config.model_validate({"workflows": [{
        "id": "show", "enabled": False, "interval": "1d", "view": "podcast", "keep_latest": 1,
        "sources": [{"id": "current", "url": "https://fixture.example/current.xml"}],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "show")
    store.ingest("current", [item("current", audio=True)], {}, [])
    store.ingest("removed", [item("old-native", audio=True, days=1), item("old-tts", days=1)], {}, [])
    store.ingest("legacy", [item("legacy", audio=True, days=1)], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE guid='legacy'")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        audio = client.app.state.audio
        for guid, kind in (("old-native", "native"), ("old-tts", "tts"), ("legacy", "native")):
            audio._register("show", item(guid, audio=kind == "native"), kind, native_id("show", guid))
        assert {a["guid"] for a in client.get("/reader/api/audio").json()["assets"]} == {
            "current", "legacy",
        }
        assert len(audio.store.assets()) == 4
    assert snapshot(database) == before


def test_url_hash_source_keys_filter_by_identity_not_display_name(tmp_path):
    current = SourceConfig(url="https://fixture.example/current.xml", label="Same name")
    removed = SourceConfig(url="https://fixture.example/removed.xml", label="Same name")
    settings = Config.model_validate({"workflows": [{
        "id": "articles", "enabled": False, "interval": "1d", "sources": [current],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "articles")
    store.ingest(current.key, [item("current")], {}, [], feed_title="Same name")
    store.ingest(removed.key, [item("removed")], {}, [], feed_title="Same name")
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/articles.xml"))) == {"current"}


def test_inactive_entries_do_not_consume_feed_window_and_no_enabled_sources_keep_null(tmp_path):
    settings = Config.model_validate({"workflows": [{
        "id": "window", "enabled": False, "interval": "1d", "keep_latest": 2,
        "sources": [{"id": "current", "url": "https://fixture.example/current.xml"}],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "window")
    store.ingest("current", [item("current", days=3)], {}, [])
    store.ingest("legacy", [item("legacy", days=2)], {}, [])
    store.ingest("removed", [item("removed-1"), item("removed-2")], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE guid='legacy'")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/window.xml"))) == {"current", "legacy"}
        # Internal unfiltered consumers still see the original stored window.
        assert {entry.item.guid for entry in store.latest_entries(2)} == {"removed-1", "removed-2"}
        draft = settings.model_dump(mode="json")
        draft["workflows"][0]["sources"][0]["enabled"] = False
        save(client, draft)
        assert set(guid_nodes(client.get("/feeds/window.xml"))) == {"legacy"}
    assert snapshot(database) == before


def test_private_podcast_feed_filters_cached_parents_and_restores_same_audio_assets(tmp_path):
    settings = Config.model_validate({"workflows": [{
        "id": "show", "enabled": False, "interval": "1d", "view": "podcast",
        "sources": [{"id": key, "url": f"https://fixture.example/{key}.xml"}
                    for key in ("current", "removed")],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "show")
    for key in ("current", "removed", "legacy"):
        store.ingest(key, [item(key, audio=True)], {}, [])
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE guid='legacy'")
    before = snapshot(database)
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        audio = client.app.state.audio
        assets = client.get("/reader/api/audio").json()["assets"]
        for asset in assets:
            folder = audio.root / asset["id"]
            folder.mkdir()
            path = folder / "fixture.mp3"
            path.write_bytes(b"synthetic fixture bytes")
            audio.store.update_asset(asset["id"], storage_key=str(path.relative_to(audio.root)),
                                     state="cached", duration=10)
            audio.store.set_library(asset["id"], True)
        token = audio.store.rotate_token()
        url = f"/podcast/p/{token}/feed.xml"
        original = client.get(url)
        assert len(guid_nodes(original)) == 3
        draft = settings.model_dump(mode="json")
        draft["workflows"][0]["sources"].pop()
        save(client, draft)
        response = client.get(url, headers={"If-None-Match": original.headers["etag"]})
        assert set(guid_nodes(response)) == {
            "urn:rss-audio:" + native_id("show", guid) for guid in ("current", "legacy")
        }
        assert response.headers["etag"] != original.headers["etag"]
        assert client.head(url).headers["etag"] == response.headers["etag"]
        assert len(audio.store.assets()) == len(audio.store.library()["entries"]) == 3
        save(client, settings.model_dump(mode="json"))
        restored = client.get(url)
        assert restored.content == original.content
        assert restored.headers["etag"] == original.headers["etag"]
    assert snapshot(database) == before
