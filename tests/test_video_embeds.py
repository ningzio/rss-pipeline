import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_ai_translate import step as translate_step
from test_artifacts import fixture_ai, queue, rendered_item, summary_step
from test_pipeline import TECH, config

from rss_pipeline.app import CONTENT_NS, MEDIA_NS, _read_feed, create_app
from rss_pipeline.items import Item, clean_html, parse_feed
from rss_pipeline.store import Database, Store
from rss_pipeline.video_embeds import extract_player_url, trusted_player_url

PLAYER = "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&aid=170001&autoplay=0"
MARKUP = (
    '<iframe src="//player.bilibili.com/player.html?aid=170001&amp;bvid=BV1xx411c7mD" '
    'srcdoc="bad" onload="bad()" allow="camera; microphone"></iframe>'
    '<br><img src="https://images.example.org/cover.jpg"><p>Weekly video.</p>'
)


def rss(markup=MARKUP, *, content=None, player=None, link=True):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Weekly"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = "A video"
    if link:
        ET.SubElement(item, "link").text = "https://www.bilibili.com/video/BV1xx411c7mD"
    ET.SubElement(item, "description").text = markup
    if content is not None:
        ET.SubElement(item, f"{{{CONTENT_NS}}}encoded").text = content
    if player is not None:
        ET.SubElement(item, f"{{{MEDIA_NS}}}player", url=player)
    return ET.tostring(root)


def parse(body):
    source = config(TECH).workflows[0].sources[0]
    return parse_feed(body, source, TECH)[0]


@pytest.mark.parametrize("url", [
    "https://evil.example.org/player.html?aid=170001",
    "https://player.bilibili.com.evil.example.org/player.html?aid=170001",
    "https://player.bilibili.com@evil.example.org/player.html?aid=170001",
    "https://evil.example.org@player.bilibili.com/player.html?aid=170001",
    "https://player.bilibili.com:444/player.html?aid=170001",
    "https://player.bilibili.com./player.html?aid=170001",
    "https://player.bilibili.com/other.html?aid=170001",
    "https://player.bilibili.com/player.html?bvid=bad",
    "https://player.bilibili.com/player.html?aid=170001&aid=170002",
    "https://player.bilibili.com/player.html?aid=0",
    "https://player.bilibili.com/player.html?cid=123",
    "https://player.bilibili.com/player.html?" + "&".join("x=1" for _ in range(33)),
    "https://player.bilibili.com\\@evil.example.org/player.html?aid=170001",
    "https://player.bili\nbili.com/player.html?aid=170001",
    "javascript:alert(1)", "data:text/html,bad", "file:///player.html?aid=170001",
    "/player.html?aid=170001", "", None,
])
def test_only_exact_trusted_player_urls_are_accepted(url):
    assert trusted_player_url(url) is None
    assert extract_player_url(f'<iframe src="{url or ""}"></iframe>') is None
    assert parse(rss(player=url or "")).embed_url == PLAYER  # Valid body wins.
    assert parse(rss("<p>Body.</p>", player=url or "")).embed_url is None


def test_player_url_is_https_and_only_video_identifiers_survive():
    assert trusted_player_url(
        "http://PLAYER.BILIBILI.COM/player.html?aid=170001&bvid=BV1xx411c7mD"
        "&cid=123&page=2&autoplay=1&muted=1&redirect=https://evil.example.org#ignored"
    ) == PLAYER.replace("&autoplay=0", "&cid=123&page=2&autoplay=0")
    assert trusted_player_url(PLAYER) == PLAYER
    assert extract_player_url('<iframe src="https://evil.example.org"></iframe>' + MARKUP) == PLAYER


@pytest.mark.parametrize("content", [None, "<p>Full body without a player.</p>", MARKUP])
def test_player_extracted_before_cleaning_with_separate_content_and_summary(content):
    item = parse(rss(content=content))
    assert item.embed_url == PLAYER
    assert "iframe" not in item.content + item.summary
    assert "srcdoc" not in item.content + item.summary
    assert "<img " in item.summary and "Weekly video." in item.summary
    assert item.content == clean_html(content or MARKUP, item.link)
    assert Item.model_validate_json(item.model_dump_json()).embed_url == PLAYER
    serialized = rendered_item(item)
    assert serialized.find(f"{{{MEDIA_NS}}}player").attrib == {"url": PLAYER}
    assert "iframe" not in serialized.findtext(f"{{{CONTENT_NS}}}encoded")


def test_atom_extracts_player_before_sanitizing():
    root = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    entry = ET.SubElement(root, "entry")
    ET.SubElement(entry, "id").text = "weekly"
    ET.SubElement(entry, "title").text = "A video"
    ET.SubElement(entry, "content", type="html").text = MARKUP
    item = parse(ET.tostring(root))
    assert item.embed_url == PLAYER and "iframe" not in item.body


def test_structured_player_roundtrip_and_old_items_without_embed():
    item = parse(rss("<p>Body.</p>", player=PLAYER))
    assert item.embed_url == PLAYER
    assert parse(rss("<p>Body.</p>")).embed_url is None
    raw = item.model_dump()
    raw.pop("embed_url")
    assert Item.model_validate(raw).embed_url is None
    assert Item.model_validate({**raw, "embed_url": "https://evil.example.org"}).embed_url is None
    unsafe = item.model_copy(update={"embed_url": "https://evil.example.org"})
    assert rendered_item(unsafe).find(f"{{{MEDIA_NS}}}player") is None


def test_html_sanitizer_still_strips_all_iframes_including_trusted_players():
    raw = MARKUP + '<iframe src="https://evil.example.org" onload="bad()"></iframe>'
    cleaned = clean_html(raw, TECH)
    assert "iframe" not in cleaned and "player.bilibili.com" not in cleaned
    assert "evil.example.org" not in cleaned and "onload" not in cleaned
    assert "<img " in cleaned and "Weekly video." in cleaned


@pytest.mark.parametrize("date_source", ["published", "fetched_at", "sort_date"])
def test_player_backfill_preserves_publication_date_and_processed_body(tmp_path, date_source):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    fetched = datetime(2026, 12, 5, 10, 15, 30, tzinfo=UTC)
    published = fetched - timedelta(days=1) if date_source == "published" else None
    item = parse(rss()).model_copy(update={"published": published})
    old = item.model_copy(update={"embed_url": None, "content": "<p>Processed body.</p>"})
    store = Store(Database(tmp_path / "videos.sqlite3"), workflow.id)
    store.ingest(source.key, [old], {}, [], fetched_at=fetched)
    if date_source == "sort_date":
        with closing(store.database.connect()) as db, db:
            db.execute("UPDATE entries SET fetched_at=NULL")
    before_body, _ = _read_feed(workflow, store, TECH)
    expected_date = format_datetime(published or fetched, usegmt=True)
    assert ET.fromstring(before_body).findtext("channel/item/pubDate") == expected_date

    # Ordinary refetches hydrate the player without replaying the action chain
    # or changing the publication fallback, even for historical undated rows.
    assert store.ingest(
        source.key, [item], {}, workflow.actions, fetched_at=fetched + timedelta(days=2),
    ) == 0
    body, etag = _read_feed(workflow, store, TECH)
    output = ET.fromstring(body).find("channel/item")
    assert output.findtext("pubDate") == expected_date
    assert output.find(f"{{{MEDIA_NS}}}player").attrib == {"url": PLAYER}
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == old.content
    assert store.latest(1)[0] == old.model_copy(update={"embed_url": PLAYER})
    assert store.pending() == []
    assert _read_feed(workflow, store, TECH) == (body, etag)


def test_reader_csp_only_allows_the_trusted_player_document(tmp_path):
    client = TestClient(create_app(config(TECH), tmp_path))
    for path in ("/reader", "/reader/feeds/tech/entries/0123456789ab"):
        policy = client.get(path).headers["Content-Security-Policy"]
        assert "frame-src https://player.bilibili.com/player.html;" in policy
        assert "frame-ancestors 'none'" in policy
        assert "default-src 'none'" in policy
    assert "frame-src" not in client.get("/reader/settings").headers["Content-Security-Policy"]


def test_extraction_does_not_change_no_link_entry_identity():
    assert parse(rss(MARKUP, link=False)).guid == parse(
        rss(clean_html(MARKUP, TECH), link=False),
    ).guid


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_embed_survives_actions_restart_and_feed_output(tmp_path, mode):
    poller = queue(tmp_path, [summary_step(), translate_step(mode=mode)], fixture_ai(), parse(rss()))
    asyncio.run(poller.run_once())
    item = Store(Database(poller.store.database.path), poller.workflow.id).latest(1)[0]
    assert item.embed_url == PLAYER
    assert len(item.artifacts) == (2 if mode == "bilingual" else 1)
    assert rendered_item(item).find(f"{{{MEDIA_NS}}}player").get("url") == PLAYER


def test_refetch_hydrates_existing_metadata_without_republishing_or_reprocessing(tmp_path):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    store = Store(Database(tmp_path / "videos.sqlite3"), workflow.id)
    item = parse(rss())
    old = item.model_copy(update={"embed_url": None, "content": "<p>Processed body.</p>"})
    assert store.ingest(source.key, [old], {}, [], feed_title="Weekly") == 1
    with closing(store.database.connect()) as db, db:
        # Model the pre-feature persisted shape, with no embed key at all.
        raw = old.model_dump(mode="json")
        raw.pop("embed_url")
        db.execute("UPDATE entries SET item=?", (json.dumps(raw),))
        before = dict(db.execute("SELECT * FROM entries").fetchone())
    assert store.ingest(source.key, [item], {}, workflow.actions) == 0
    assert store.ingest(source.key, [item], {}, workflow.actions) == 0
    after = Store(Database(store.database.path), workflow.id).latest(1)[0]
    assert after == old.model_copy(update={"embed_url": PLAYER})
    assert store.pending() == []
    with closing(store.database.connect()) as db:
        row = dict(db.execute("SELECT * FROM entries").fetchone())
        assert {k: v for k, v in row.items() if k != "item"} == {
            k: v for k, v in before.items() if k != "item"
        }
        assert db.execute("SELECT count(*) FROM action_runs").fetchone()[0] == 0
