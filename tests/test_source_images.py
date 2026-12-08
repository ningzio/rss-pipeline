"""Channel images are current source metadata, independent of published items."""

import asyncio
import sqlite3
from contextlib import closing
from html import escape

import pytest
from fastapi.testclient import TestClient
from test_pipeline import TECH, SourceResponses, UnusedAI, rss

from rss_pipeline.app import create_app
from rss_pipeline.config import Config, SourceConfig, WorkflowConfig, public_source_id
from rss_pipeline.items import parse_source_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

IMAGE = "https://images.example.org/avatar.jpg"


def channel_feed(image=None, *entries):
    header = f"<image><url>{escape(image)}</url></image>" if image is not None else ""
    return rss(*entries).replace(b"</channel>", header.encode() + b"</channel>")


@pytest.mark.parametrize(("image", "expected"), [
    (IMAGE, IMAGE),
    ("//images.example.org/profile.jpg", "https://images.example.org/profile.jpg"),
    ("/profile.jpg", "https://example.org/profile.jpg"),
    (None, None),
    ("", None),
    ("javascript:alert(1)", None),
    ("data:image/png;base64,AAAA", None),
    ("file:///etc/passwd", None),
    ("https://[invalid/avatar.jpg", None),
])
def test_rss_channel_image_is_a_safe_source_url_even_without_items(image, expected):
    parsed = parse_source_feed(channel_feed(image), SourceConfig(url=TECH), TECH)
    assert parsed.image_url == expected
    assert parsed.items == []


@pytest.mark.parametrize(("metadata", "expected"), [
    ("<logo>/logo.png</logo><icon>/icon.png</icon>", "https://example.org/logo.png"),
    ("<icon>/icon.png</icon>", "https://example.org/icon.png"),
    ("<logo>javascript:alert(1)</logo>", None),
])
def test_atom_channel_images(metadata, expected):
    body = ('<feed xmlns="http://www.w3.org/2005/Atom"><title>Example</title>'
            + metadata + '</feed>').encode()
    parsed = parse_source_feed(body, SourceConfig(url=TECH), TECH)
    assert parsed.image_url == expected


def test_channel_image_refreshes_without_new_items_and_survives_restart_and_errors(tmp_path):
    workflow = WorkflowConfig(id="social", sources=[{"url": TECH}], interval="1d")
    source = workflow.sources[0]
    changed = IMAGE + "?version=2"
    fetcher = SourceResponses(**{TECH: [
        (200, {"etag": "v1"}, channel_feed(IMAGE, ("one", "Original"))),
        (200, {"etag": "v2"}, channel_feed(changed)),
        (304, {}, b""),
        (503, {}, b"unavailable"),
        (200, {"etag": "bad"}, b"<html>bad feed</html>"),
        OSError("offline"),
        (200, {"etag": "v3"}, channel_feed(None)),
        (200, {"etag": "v4"}, channel_feed(IMAGE, ("one", "Upstream edit"))),
        (200, {"etag": "v5"}, channel_feed("javascript:alert(1)")),
    ]})
    path = tmp_path / "fixture.sqlite3"
    for expected in (IMAGE, changed, changed, changed, changed, changed, None, IMAGE, None):
        store = Store(Database(path), workflow.id)
        asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
        assert store.source_images() == ({source.key: expected} if expected else {})
        assert [item.title for item in store.latest(10)] == ["Original"]
        assert store.pending() == []
    assert fetcher.requests[2:7] == [(TECH, {"If-None-Match": "v2"})] * 5
    assert store.validators(source.key) == {"If-None-Match": "v5"}


@pytest.mark.parametrize("legacy_audio", [False, True])
def test_source_image_migration_backs_up_wal_once_and_preserves_existing_state(tmp_path, legacy_audio):
    path = tmp_path / "fixture.sqlite3"
    database = Database(path)
    store = Store(database, "social")
    store.ingest("account", [], {"etag": "v1"}, [], feed_title="Account")
    assert not list(tmp_path.glob("*.pre-source-images.bak"))
    with closing(database.connect()) as db:
        db.execute("ALTER TABLE source_state DROP COLUMN feed_image_url")
        if legacy_audio:
            db.execute("ALTER TABLE source_state DROP COLUMN audio_version")
        db.commit()
        Database(path)
        backup = path.with_name(path.name + ".pre-source-images.bak")
        assert backup.stat().st_mode & 0o777 == 0o600
        original = backup.read_bytes()
        with closing(sqlite3.connect(backup)) as saved:
            assert "feed_image_url" not in {
                row[1] for row in saved.execute("PRAGMA table_info(source_state)")
            }
            assert saved.execute("SELECT feed_title, etag FROM source_state").fetchall() == [
                ("Account", "v1"),
            ]
        assert store.source_images() == {}
        assert store.source_titles() == {"account": "Account"}
        assert store.validators("account") == {"If-None-Match": "v1"}
        assert store.needs_audio_refresh("account") == legacy_audio
        if legacy_audio:
            audio_backup = path.with_name(path.name + ".pre-audio-metadata.bak")
            assert audio_backup.stat().st_mode & 0o777 == 0o600
            with closing(sqlite3.connect(audio_backup)) as saved:
                assert {"feed_image_url", "audio_version"}.isdisjoint(
                    row[1] for row in saved.execute("PRAGMA table_info(source_state)")
                )
            audio_original = audio_backup.read_bytes()
        store.ingest("account", [], {}, [], feed_image_url=IMAGE)
        Database(path)
        assert backup.read_bytes() == original
        if legacy_audio:
            assert audio_backup.read_bytes() == audio_original
        assert store.source_images() == {"account": IMAGE}
        assert not store.needs_audio_refresh("account")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_subscription_directory_exposes_images_by_public_source_id_for_both_kinds(tmp_path):
    settings = Config.model_validate({
        "workflows": [
            {"id": "aggregate", "interval": "1d", "view": "social", "sources": [
                {"id": "account", "url": TECH},
                {"id": "no-image", "url": "https://example.org/no-image.xml"},
            ]},
            {"id": "direct", "kind": "direct", "interval": "1d", "view": "social",
             "sources": [{"id": "account", "url": "https://example.org/direct.xml"}]},
        ],
        "subscriptions": [
            {"id": "aggregate-sub", "workflow_id": "aggregate", "title": "Accounts",
             "kind": "aggregation", "view": "social"},
            {"id": "direct-sub", "workflow_id": "direct", "title": "Community",
             "kind": "direct", "view": "social"},
        ],
    })
    database = Database(tmp_path / "_pipeline.sqlite3")
    responses = {}
    for workflow in settings.workflows:
        store = Store(database, workflow.id)
        for source in workflow.sources:
            store.ingest(source.key, [], {}, [], feed_image_url=(
                IMAGE + "?" + workflow.id if source.id == "account" else None
            ))
            responses[str(source.url)] = [(304, {}, b"")]
        # Removed sources must not leak back into a subscription's current map.
        store.ingest("removed", [], {}, [], feed_image_url=IMAGE + "?removed")
    app = create_app(settings, tmp_path, fetcher=SourceResponses(**responses), ai=UnusedAI())
    with TestClient(app) as client:
        response = client.get("/reader/api/subscriptions")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        subscriptions = response.json()["subscriptions"]
        for subscription in subscriptions:
            identifier = subscription["workflow_id"]
            assert subscription["source_images"] == {
                public_source_id(identifier, "account"): IMAGE + "?" + identifier,
            }
            assert "source_url" not in subscription
        assert "example.org/tech.xml" not in response.text
        assert "removed" not in response.text
        # Directory metadata changes independently of the published feed/items.
        store = Store(database, "aggregate")
        store.ingest("account", [], {}, [], feed_image_url=IMAGE + "?new")
        updated = client.get("/reader/api/subscriptions").json()["subscriptions"][0]
        assert updated["source_images"] == {public_source_id("aggregate", "account"): IMAGE + "?new"}
        store.ingest("account", [], {}, [])
        assert client.get("/reader/api/subscriptions").json()["subscriptions"][0]["source_images"] == {}
