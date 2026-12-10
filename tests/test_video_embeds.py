import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_ai_translate import step as translate_step
from test_artifacts import fixture_ai, queue, rendered_item, summary_step
from test_pipeline import TECH, config

from rss_pipeline.app import CONTENT_NS, MEDIA_NS, _read_feed, _render_feed, create_app
from rss_pipeline.items import Item, clean_html, parse_feed
from rss_pipeline.store import Database, FeedEntry, Store
from rss_pipeline.video_embeds import (
    VideoDescriptor,
    extract_player_url,
    extract_video,
    trusted_player_url,
    video_file_url,
)

PLAYER = "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&aid=170001&autoplay=0"
YOUTUBE = "https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&playsinline=1"
COVER = "https://images.example.org/cover.jpg"
FILE = "https://video.twimg.com/ext_tw_video/123/pu/vid/1280x720/clip.mp4?tag=12"
MARKUP = (
    '<iframe src="//player.bilibili.com/player.html?bvid=BV1xx411c7mD&amp;aid=170001" '
    'srcdoc="bad" onload="bad()" allow="camera; microphone"></iframe>'
    f'<img src="{COVER}"><p>Weekly video.</p>'
)


def rss(markup=MARKUP, *, content=None, player=None, link="https://example.org/post", enclosures=()):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Video fixtures"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = "A video"
    if link:
        ET.SubElement(item, "link").text = link
    ET.SubElement(item, "description").text = markup
    if content is not None:
        ET.SubElement(item, f"{{{CONTENT_NS}}}encoded").text = content
    if player:
        ET.SubElement(item, f"{{{MEDIA_NS}}}player", url=player)
    for attributes in enclosures:
        ET.SubElement(item, "enclosure", attributes)
    return ET.tostring(root)


def parse(body):
    return parse_feed(body, config(TECH).workflows[0].sources[0], TECH)[0]


def rendered_media_item(item, *, media_public):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    source.media_public = media_public
    return ET.fromstring(_render_feed(
        workflow, "https://fixtures.example.net/feeds/tech.xml",
        [FeedEntry(item, source.key, None)],
    )).find("channel/item")


@pytest.mark.parametrize("url", [
    "https://evil.example.org/player.html?aid=170001",
    "https://player.bilibili.com.evil.example.org/player.html?aid=170001",
    "https://player.bilibili.com@evil.example.org/player.html?aid=170001",
    "https://evil.example.org@player.bilibili.com/player.html?aid=170001",
    "https://player.bilibili.com:443/player.html?aid=170001",
    "https://player.bilibili.com:444/player.html?aid=170001",
    "https://player.bilibili.com./player.html?aid=170001",
    "https://player.bilibili.com/other.html?aid=170001",
    "https://player.bilibili.com/player.html?bvid=bad",
    "https://player.bilibili.com/player.html?aid=170001&aid=170002",
    "https://player.bilibili.com/player.html?aid=0",
    "https://player.bilibili.com/player.html?cid=123",
    "https://player.bilibili.com/player.html?" + "&".join("x=1" for _ in range(33)),
    "https://player.bilibili.com/player.html?aid=%0A170001",
    "https://player.bilibili.com\\@evil.example.org/player.html?aid=170001",
    "https://player.bilibili.com/player.html?aid=170001\n",
    "https://player.bili\nbili.com/player.html?aid=170001",
    "javascript:alert(1)", "data:text/html,bad", "/player.html?aid=170001",
    "file:///player.html?aid=170001", "", None,
    "https://www.youtube.com.evil.example.org/watch?v=aqz-KE-bpKQ",
    "https://evil.example.org@www.youtube.com/watch?v=aqz-KE-bpKQ",
    "https://www.youtube.com:443/watch?v=aqz-KE-bpKQ",
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ&v=aqz-KE-bpKQ",
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ&v=",
    "https://www.youtube.com/embed/aqz-KE-bpKQ/other",
    "https://youtu.be/aqz-KE-bpKQ/other",
    "https://www.youtube.com/watch?v=bad",
    "https://www.youtube.com/redirect?v=aqz-KE-bpKQ",
    "https://vimeo.com/1234", "https://x.com/example/status/123",
])
def test_rejects_untrusted_or_unsupported_players(url):
    assert trusted_player_url(url) is None
    assert extract_player_url(f'<iframe src="{url or ""}"></iframe>') is None
    assert parse(rss(player=url or "")).embed_url == PLAYER
    assert parse(rss("<p>Body.</p>", player=url or "")).video is None


def test_bilibili_only_keeps_valid_identifiers_and_disables_autoplay():
    assert trusted_player_url(
        "http://PLAYER.BILIBILI.COM/player.html?bvid=BV1xx411c7mD&aid=170001"
        "&cid=123&page=2&autoplay=1&redirect=https://evil.example.org#ignored"
    ) == PLAYER.replace("&autoplay=0", "&cid=123&page=2&autoplay=0")


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ&feature=share",
    "https://youtube.com/watch?v=aqz-KE-bpKQ",
    "https://m.youtube.com/watch?v=aqz-KE-bpKQ",
    "https://youtu.be/aqz-KE-bpKQ?t=30", YOUTUBE,
])
def test_youtube_watch_and_short_links_use_the_same_descriptor(url):
    item = parse(rss("<p>A video.</p>", link=url))
    assert item.video == VideoDescriptor(
        kind="embed", provider="youtube", src=YOUTUBE,
        poster="https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg",
    )


@pytest.mark.parametrize("content", [None, "<p>Processed body.</p>", MARKUP])
def test_extracts_player_before_cleaning_and_preserves_body(content):
    item = parse(rss(content=content))
    assert item.embed_url == PLAYER
    assert item.video.poster == COVER
    assert "iframe" not in item.content + item.summary
    assert "srcdoc" not in item.content + item.summary
    assert item.content == clean_html(content or MARKUP, item.link)
    assert Item.model_validate_json(item.model_dump_json()) == item
    output = rendered_item(item)
    assert output.find(f"{{{MEDIA_NS}}}player").get("url") == PLAYER
    assert "iframe" not in output.findtext(f"{{{CONTENT_NS}}}encoded")


def test_atom_extracts_player_before_sanitizing():
    root = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    entry = ET.SubElement(root, "entry")
    ET.SubElement(entry, "id").text = "weekly"
    ET.SubElement(entry, "title").text = "A video"
    ET.SubElement(entry, "content", type="html").text = MARKUP
    item = parse(ET.tostring(root))
    assert item.embed_url == PLAYER and "iframe" not in item.body


@pytest.mark.parametrize("markup", [
    f'<video poster="{COVER}" src="{FILE}"></video>',
    f'<video poster="{COVER}"><source src="{FILE}" type="video/mp4"></video>',
    f'<img src="{COVER}"><a href="{FILE}">video</a>',
    f'<img src="{COVER}"><p>{FILE}</p>',
])
def test_x_direct_video_in_body_is_a_file_descriptor(markup):
    video = parse(rss(markup, link="https://x.com/fixture/status/123")).video
    assert video == VideoDescriptor(kind="file", provider="file", src=FILE, poster=COVER)


@pytest.mark.parametrize("value", [
    "https://example.org/video.m3u8", "https://video.twimg.com/video.m3u8?tag=1",
    "https://video.twimg.com/clip.jpg", "https://video.twimg.com/clip.mp3",
    "https://video.twimg.com.evil.example.org/clip", "https://example.org/unknown",
    "javascript:clip.mp4", "https://user:pass@example.org/clip.mp4",
    "https://example.org/clip.mp4\n", "https://example.org:bad/clip.mp4",
])
def test_rejects_hls_nonvideo_urls_and_unsafe_file_schemes(value):
    assert video_file_url(value) is None
    if not value.endswith("\n"):
        assert parse(rss(f'<video src="{value}"></video>')).video is None


@pytest.mark.parametrize("src", [
    "https://example.org/clip.mp4?signature=fixture",
    "https://example.org/CLIP.WEBM", "https://video.twimg.com/ext_tw_video/clip",
])
def test_file_channel_requires_extension_or_known_video_cdn(src):
    assert extract_video(f'<video src="{src}"></video>').src == src


def test_mixed_audio_and_video_enclosures_roundtrip_without_changing_body():
    item = parse(rss("<p>Body.</p>", enclosures=[
        {"url": "https://example.org/show.mp3", "type": "audio/mpeg", "length": "1200"},
        {"url": FILE, "type": "video/mp4", "length": "4500"},
    ]))
    assert item.content == "<p>Body.</p>"
    assert item.video.src == FILE
    assert [(entry.mime_type, entry.byte_length) for entry in item.enclosures] == [
        ("audio/mpeg", 1200), ("video/mp4", 4500),
    ]
    output = rendered_media_item(item, media_public=True)
    assert len(output.findall("enclosure")) == 2
    assert output.find(f"{{{MEDIA_NS}}}content").get("url") == FILE
    root = ET.Element("rss", version="2.0")
    ET.SubElement(root, "channel").append(output)
    reparsed = parse(ET.tostring(root))
    assert reparsed.video == item.video
    assert sorted((entry.url, entry.mime_type, entry.byte_length) for entry in reparsed.enclosures) == sorted(
        (entry.url, entry.mime_type, entry.byte_length) for entry in item.enclosures
    )
    private_output = rendered_media_item(item, media_public=False)
    assert [entry.get("url") for entry in private_output.findall("enclosure")] == [FILE]
    assert private_output.find(f"{{{MEDIA_NS}}}content").get("url") == FILE
    assert item.audio[0].url.encode() not in ET.tostring(private_output)


def test_audio_enclosure_alone_is_preserved_without_becoming_video():
    item = parse(rss("<p>Audio.</p>", enclosures=[
        {"url": "https://example.org/show.mp3", "type": "audio/mpeg", "length": "0"},
    ]))
    assert item.video is None
    assert item.enclosures[0].byte_length == 0
    assert rendered_media_item(item, media_public=True).find("enclosure").get("type") == "audio/mpeg"
    assert rendered_media_item(item, media_public=False).find("enclosure") is None


def test_atom_relative_enclosures_and_mrss_namespace_variation():
    atom = f'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:m="{MEDIA_NS}">
      <title>Fixtures</title><entry><id>clip</id><title>Clip</title>
      <link href="https://example.org/posts/one"/>
      <link rel="enclosure" href="../clip.webm" type="video/webm" length="42"/>
      <m:thumbnail url="{COVER}"/><content type="html">&lt;p&gt;Body&lt;/p&gt;</content>
      </entry></feed>'''.encode()
    item = parse(atom)
    assert item.video.src == "https://example.org/clip.webm"
    assert item.video.poster == COVER
    assert item.enclosures[0].byte_length == 42


def test_legacy_embed_url_recovers_normalized_video_and_missing_video_is_valid():
    item = parse(rss())
    raw = item.model_dump()
    raw.pop("video")
    raw["content"] = raw["summary"] = "<p>Processed body.</p>"
    assert Item.model_validate(raw).video is None
    assert Item.model_validate({**raw, "embed_url": PLAYER}).video == item.video.model_copy(update={"poster": None})
    assert Item.model_validate({**raw, "embed_url": "https://evil.example.org"}).video is None


def test_no_video_entries_and_unsupported_iframes_stay_without_a_descriptor():
    for markup in ["<p>No video.</p>", '<iframe src="https://evil.example.org"></iframe>']:
        item = parse(rss(markup))
        assert item.video is None
        assert "iframe" not in item.body


def test_descriptor_cannot_bypass_url_or_provider_validation():
    for kind, provider, src in [("embed", "youtube", PLAYER), ("embed", "evil", "https://evil.example.org"),
                                ("file", "file", "https://video.twimg.com/clip.m3u8")]:
        with pytest.raises(ValidationError):
            VideoDescriptor(kind=kind, provider=provider, src=src)


def test_all_iframes_and_event_handlers_are_still_stripped_from_body():
    cleaned = clean_html(MARKUP + '<iframe src="https://evil.example.org"></iframe>', TECH)
    assert "iframe" not in cleaned and "player.bilibili.com" not in cleaned
    assert "evil.example.org" not in cleaned and "onload" not in cleaned
    assert "<img " in cleaned


def test_reader_csp_limits_embeds_to_official_player_paths(tmp_path):
    with TestClient(create_app(config(TECH), tmp_path)) as client:
        for path in ("/reader", "/reader/feeds/tech/entries/0123456789ab"):
            policy = client.get(path).headers["Content-Security-Policy"]
            assert "frame-src https://player.bilibili.com/player.html https://www.youtube.com/embed/;" in policy
            assert "default-src 'none'" in policy
            assert "frame-ancestors 'none'" in policy
        assert "frame-src" not in client.get("/reader/settings").headers["Content-Security-Policy"]


@pytest.mark.parametrize("date_source", ["published", "fetched_at", "sort_date"])
@pytest.mark.parametrize("kind", ["embed", "file"])
def test_media_backfill_preserves_publication_date_and_processed_body(tmp_path, date_source, kind):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    fetched = datetime(2026, 12, 5, 10, 15, 30, tzinfo=UTC)
    published = fetched - timedelta(days=1) if date_source == "published" else None
    body = rss() if kind == "embed" else rss("<p>Video.</p>", enclosures=[
        {"url": FILE, "type": "video/mp4", "length": "42"},
    ])
    item = parse(body).model_copy(update={"published": published})
    old = item.model_copy(update={
        "video": None, "enclosures": [], "content": "<p>Processed body.</p>", "summary": "",
    })
    store = Store(Database(tmp_path / "videos.sqlite3"), workflow.id)
    store.ingest(source.key, [old], {}, [], fetched_at=fetched)
    if date_source == "sort_date":
        with closing(store.database.connect()) as db, db:
            db.execute("UPDATE entries SET fetched_at=NULL")
    before_body, _ = _read_feed(workflow, store, TECH)
    expected_date = format_datetime(published or fetched, usegmt=True)
    assert ET.fromstring(before_body).findtext("channel/item/pubDate") == expected_date
    assert store.ingest(
        source.key, [item], {}, workflow.actions, fetched_at=fetched + timedelta(days=2),
    ) == 0
    body, etag = _read_feed(workflow, store, TECH)
    output = ET.fromstring(body).find("channel/item")
    assert output.findtext("pubDate") == expected_date
    media_tag = "player" if kind == "embed" else "content"
    assert output.find(f"{{{MEDIA_NS}}}{media_tag}").get("url") == item.video.src
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == old.content
    assert store.latest(1)[0] == old.model_copy(update={
        "video": item.video, "enclosures": item.enclosures,
    })
    assert store.pending() == []
    assert _read_feed(workflow, store, TECH) == (body, etag)


def test_video_metadata_does_not_change_no_link_entry_identity():
    assert parse(rss(MARKUP, link="")).guid == parse(rss(clean_html(MARKUP, TECH), link="")).guid


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_video_and_enclosures_survive_actions_restart_and_publication(tmp_path, mode):
    item = parse(rss(enclosures=[{"url": FILE, "type": "video/mp4", "length": "42"}]))
    poller = queue(tmp_path, [summary_step(), translate_step(mode=mode)], fixture_ai(), item)
    asyncio.run(poller.run_once())
    after = Store(Database(poller.store.database.path), poller.workflow.id).latest(1)[0]
    assert after.video == item.video
    assert after.enclosures == item.enclosures
    assert len(after.artifacts) == 2
    assert after.content == item.content and after.title == item.title
    assert rendered_item(after).find(f"{{{MEDIA_NS}}}player").get("url") == PLAYER


def test_refetch_backfills_metadata_without_republishing_or_replaying_actions(tmp_path):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    store = Store(Database(tmp_path / "videos.sqlite3"), workflow.id)
    item = parse(rss(enclosures=[{"url": FILE, "type": "video/mp4", "length": "42"}]))
    old = item.model_copy(update={"video": None, "enclosures": [], "content": "<p>Processed body.</p>", "summary": ""})
    store.ingest(source.key, [old], {}, [], feed_title="Weekly")
    with closing(store.database.connect()) as db, db:
        raw = old.model_dump(mode="json")
        raw.pop("video")
        raw.pop("enclosures")
        db.execute("UPDATE entries SET item=?", (json.dumps(raw),))
        before = dict(db.execute("SELECT * FROM entries").fetchone())
    assert store.ingest(source.key, [item], {}, workflow.actions) == 0
    assert store.ingest(source.key, [item], {}, workflow.actions) == 0
    after = Store(Database(store.database.path), workflow.id).latest(1)[0]
    assert after == old.model_copy(update={"video": item.video, "enclosures": item.enclosures})
    assert store.pending() == []
    with closing(store.database.connect()) as db:
        row = dict(db.execute("SELECT * FROM entries").fetchone())
        assert {key: value for key, value in row.items() if key != "item"} == {
            key: value for key, value in before.items() if key != "item"
        }
        assert db.execute("SELECT count(*) FROM action_runs").fetchone()[0] == 0
