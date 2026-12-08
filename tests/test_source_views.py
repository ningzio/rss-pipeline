import asyncio
from contextlib import closing
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_pipeline import SourceResponses, UnusedAI, rss

from rss_pipeline.admin import schema_data
from rss_pipeline.app import _render_feed, create_app
from rss_pipeline.config import Config, SourceConfig, SourceView, WorkflowConfig, public_source_id
from rss_pipeline.items import Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, FeedEntry, Store


@pytest.mark.parametrize("view", list(SourceView))
def test_source_view_is_a_single_validated_backend_enum(view):
    source = SourceConfig(url="https://fixture.example/feed", view=view.value)
    assert source.view is view
    assert source.model_dump(mode="json")["view"] == view.value
    assert SourceConfig(url=source.url).view is SourceView.ARTICLE


@pytest.mark.parametrize("invalid", ["unknown", "Article", "", None, ["article", "social"]])
def test_invalid_source_view_is_rejected(invalid):
    with pytest.raises(ValidationError):
        SourceConfig(url="https://fixture.example/feed", view=invalid)


def test_admin_source_choices_come_from_the_validated_schema():
    data = schema_data()
    assert data["source_views"] == [{"id": view.value, "name": view.label} for view in SourceView]
    assert data["source"]["$defs"]["SourceView"]["enum"] == [view.value for view in SourceView]
    assert data["source"]["properties"]["view"]["default"] == "article"


@pytest.mark.parametrize("view", [*SourceView, "future-view", None])
def test_feed_source_has_current_view_and_stable_opaque_identity(view):
    workflow = WorkflowConfig(
        id="mixed", interval="1d", sources=[{
            "id": "same-name", "label": "Same name", "url": "https://fixture.example/rss?key=fixture",
        }],
    )
    source = workflow.sources[0]
    # Defensive rendering of an older/foreign in-memory value still defaults.
    source.view = view
    entry = FeedEntry(Item(guid="original", title="An article", link="", published=None, content="", summary="", source="fixture"), source.key, "Upstream")
    body = _render_feed(workflow, "https://reader.example/feeds/mixed.xml", [entry])
    node = ET.fromstring(body).find("channel/item/source")
    assert node.text == "Same name"
    assert node.attrib == {
        "url": "https://fixture.example/rss", "id": public_source_id("mixed", source.key),
        "view": view if view in SourceView else "article",
    }
    assert b"?key=" not in body
    assert ET.fromstring(body).findtext("channel/item/guid") == "original"


def test_directory_includes_empty_sources_without_urls_and_matches_feed(tmp_path):
    class NotModified:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config(workflows=[WorkflowConfig(
        id="mixed", interval="1d", sources=[
            {"id": "blog", "url": "https://fixture.example/blog?access=fixture", "view": "article"},
            {"id": "account", "url": "https://fixture.example/account", "view": "social"},
            {"id": "empty", "url": "https://fixture.example/empty", "view": "picture"},
        ],
    )])
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [Item(guid="a", title="Blog", link="", published=None, content="", summary="", source="fixture")], {}, [], feed_title="Same name")
    store.ingest(workflow.sources[1].key, [Item(guid="b", title="Post", link="", published=None, content="", summary="", source="fixture")], {}, [], feed_title="Same name")
    store.ingest(workflow.sources[2].key, [], {}, [], feed_title="Empty source")
    with TestClient(create_app(settings, tmp_path, fetcher=NotModified())) as client:
        response = client.get("/reader/api/feeds")
        assert response.headers["Cache-Control"] == "no-store"
        sources = response.json()[0]["sources"]
        assert [s["title"] for s in sources] == ["Same name", "Same name", "Empty source"]
        assert [s["view"] for s in sources] == ["article", "social", "picture"]
        assert len({s["id"] for s in sources}) == 3
        for source in sources:
            assert set(source) == {"id", "title", "view"}
            assert len(source["id"]) == 64
        assert "fixture.example" not in response.text
        assert "access" not in response.text
        assert "source_key" not in response.text
        xml = ET.fromstring(client.get("/feeds/mixed.xml").content)
        for item in xml.findall("channel/item"):
            source = item.find("source")
            assert source.attrib["id"] in {s["id"] for s in sources}
            assert source.attrib["view"] == next(s["view"] for s in sources if s["id"] == source.attrib["id"])


def test_view_change_reclassifies_cached_items_and_etag_without_reprocessing(tmp_path):
    workflow = WorkflowConfig(id="mixed", interval="1d", sources=[{"url": "https://fixture.example/feed"}])
    source = workflow.sources[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{str(source.url): [(200, {}, rss(("a", "Article")))]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    entries = store.latest_entries(10)
    before = _render_feed(workflow, "https://reader.example/feeds/mixed.xml", entries)
    with closing(store.database.connect()) as db:
        snapshot = [tuple(row) for row in db.execute("SELECT * FROM entries")]
    source.view = SourceView.NOTIFICATION
    after = _render_feed(workflow, "https://reader.example/feeds/mixed.xml", entries)
    assert after != before
    assert ET.fromstring(after).find("channel/item/source").attrib["view"] == "notification"
    assert ET.fromstring(before).findtext("channel/item/guid") == ET.fromstring(after).findtext("channel/item/guid")
    with closing(store.database.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM entries")] == snapshot
        assert not db.execute("SELECT * FROM action_runs").fetchall()
    assert len(fetcher.requests) == 1
    assert public_source_id("mixed", source.key) != public_source_id("another", source.key)
