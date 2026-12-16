"""Counts follow public windows and personal read identity, without article payloads."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from rss_pipeline import auth
from rss_pipeline.app import create_app
from rss_pipeline.config import Config, SourceView
from rss_pipeline.items import Item
from rss_pipeline.read_state import Envelope
from rss_pipeline.users import Identity


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "counts-fixture")
    monkeypatch.delenv("AUTH_BOOTSTRAP_ADMINS", raising=False)
    workflows = [{"id": view.value, "view": view.value, "enabled": False, "interval": "1h",
                  "keep_latest": 2, "sources": [{"url": f"https://fixture.test/{view.value}"}]}
                 for view in SourceView]
    workflows += [{"id": key, "enabled": False, "interval": "1h",
                   "token_env": "PRIVATE_FEED" if private else None,
                   "sources": [{"url": f"https://fixture.test/{key}"}]}
                  for key, private in [("unsubscribed", False), ("private", True)]]
    config = Config.model_validate({
        "workflows": workflows,
        "subscriptions": [{"id": view.value, "workflow_id": view.value, "title": view.value,
                           "view": view.value, "kind": "aggregation"} for view in SourceView]
        + [{"id": "private", "workflow_id": "private", "title": "private"}],
    })
    with TestClient(create_app(config, tmp_path), base_url="https://testserver") as c:
        now = datetime.now(UTC)
        for workflow in config.workflows:
            store = c.app.state.pollers[workflow.id].store
            items = [Item(
                guid=f"{workflow.id}-{i}", title="Fixture title", source="fixture", summary="",
                link=f"https://fixture.test/{workflow.id}/{i}", content="BODY_SENTINEL" * 100,
                published=now - timedelta(minutes=i),
                video={"kind": "file", "provider": "file", "src": "https://fixture.test/v.mp4"}
                if workflow.id == "video" and i == 0 else None,
                audio=[{"url": "https://fixture.test/p.mp3", "mime_type": "audio/mpeg"}]
                if workflow.id == "podcast" else [],
            ) for i in range(3)]
            store.ingest(workflow.sources[0].key, items, {}, [], fetched_at=now)
        yield c


def login(client, name):
    token, session = client.app.state.user_store.login(
        Identity("google", name, name), ["google:" + name], [], "counts-fixture",
    )
    client.cookies.set(auth.COOKIE_NAME, token)
    return {"X-Reader-Subject": session["user_id"]}


def read(client, headers, feed, guid):
    value = Envelope.model_validate({"device_id": str(uuid4()), "operations": [{
        "op_id": str(uuid4()), "feed_id": feed, "guid": guid, "reason": "open",
    }]})
    client.app.state.read_state_store.apply(headers["X-Reader-Subject"], value, {feed: True})


def test_six_counts_match_rss_windows_and_video_fallback_without_bodies(client, monkeypatch):
    response = client.get("/reader/api/view-counts")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == "Cookie, Authorization"
    data = response.json()
    assert data["subject"] is None
    expected = {view.value: [] for view in SourceView}
    for subscription in client.app.state.subscriptions:
        if subscription.workflow_id == "private":
            continue
        root = ET.fromstring(client.get(f"/feeds/{subscription.workflow_id}.xml").content)
        for item in root.findall("./channel/item"):
            view = subscription.view.value
            if view == "video" and not item.findall("{http://search.yahoo.com/mrss/}content"):
                view = "article"
            expected[view].append((subscription.workflow_id, item.findtext("guid")))
    assert {view: row["total"] for view, row in data["views"].items()} == {
        view: len(entries) for view, entries in expected.items()
    } == {"article": 3, "social": 2, "picture": 2, "video": 1,
          "notification": 2, "podcast": 2}
    for view, result in data["views"].items():
        assert result["unread"] == result["total"]
        assert {(r["feed_id"], r["guid"]) for r in result["entries"]} == set(expected[view])
        assert set(result) == {"total", "unread", "entries"}
        assert all({"feed_id", "guid", "read", "published"} <= set(r) for r in result["entries"])
        assert all(r["published"] is None or isinstance(r["published"], str) for r in result["entries"])
    assert "BODY_SENTINEL" not in response.text and "Fixture title" not in response.text

    def body_read_forbidden(*args, **kwargs):
        raise AssertionError("Counts must not load full Item payloads or render XML")

    monkeypatch.setattr("rss_pipeline.app._read_feed", body_read_forbidden)
    monkeypatch.setattr("rss_pipeline.store.Store.latest_entries", body_read_forbidden)
    assert client.get("/reader/api/view-counts").json() == data


def test_server_read_counts_are_scoped_to_user_feed_and_current_window(client):
    alice = login(client, "alice")
    read(client, alice, "article", "article-0")
    read(client, alice, "article", "article-2")  # Outside the RSS window.
    read(client, alice, "social", "article-1")  # Same GUID, different feed.
    result = client.get("/reader/api/view-counts", headers=alice).json()
    assert result["subject"] == alice["X-Reader-Subject"]
    assert result["views"]["article"]["unread"] == 2
    assert result["views"]["social"]["unread"] == 2
    assert client.get("/reader/api/view-counts").status_code == 409
    bob = login(client, "bob")
    assert client.get("/reader/api/view-counts", headers=alice).status_code == 409
    assert client.get("/reader/api/view-counts", headers=bob).json()["views"]["article"]["unread"] == 3
    client.cookies.clear()
    assert client.get("/reader/api/view-counts").json()["views"]["article"]["unread"] == 3
    assert client.get("/reader/api/view-counts", headers=alice).status_code == 409


def test_membership_filter_precedes_limit_and_keeps_legacy_null(client):
    store = client.app.state.pollers["article"].store
    with closing(store.database.connect()) as db, db:
        # The newest item is removed; an older visible item fills its slot.
        db.execute("UPDATE entries SET source_key='removed' WHERE guid='article-0'")
        db.execute("UPDATE entries SET source_key=NULL WHERE guid='article-2'")
    result = client.get("/reader/api/view-counts").json()["views"]["article"]
    assert {r["guid"] for r in result["entries"]} == {"article-1", "article-2", "video-1"}


def test_unavailable_store_fails_instead_of_claiming_zero(client):
    client.app.state.pollers = {}
    response = client.get("/reader/api/view-counts")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


def test_native_article_audio_is_counted_without_catalog_registration(client):
    store = client.app.state.pollers["article"].store
    with closing(store.database.connect()) as db, db:
        db.execute("UPDATE entries SET item=json_set(item,'$.audio',json(?)) "
                   "WHERE workflow_id='article' AND guid='article-0'",
                   ('[{"url":"https://fixture.test/article.mp3","mime_type":"audio/mpeg"}]',))
    result = client.get("/reader/api/view-counts").json()["views"]["podcast"]
    assert result["total"] == result["unread"] == 3
    assert ("article", "article-0") in {(r["feed_id"], r["guid"]) for r in result["entries"]}
