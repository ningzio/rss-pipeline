"""Only audited inline image semantics survive ingestion and publication."""

import asyncio
import hashlib
from contextlib import closing
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from lxml.html import fragment_fromstring
from test_image_dimensions import article_html, source_feed
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions.full_text import Params, run
from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.items import Item, clean_html, parse_feed
from rss_pipeline.store import Database, Store


@pytest.mark.parametrize("marker", ["emoji", "wp-smiley"])
def test_only_audited_img_classes_survive_without_source_styles(marker):
    value = clean_html(
        f'<p class="{marker}" style="position:fixed">Before '
        f'<img class="{marker} image-preview arbitrary site-header" src="/emoji.png" '
        'alt="😂" width="72" height="72" style="height:100vh" onerror="bad()" '
        'role="button" tabindex="0" aria-label="查看大图"> after</p>'
        '<img src="/small.jpg" alt="😂" width="72" height="72" class="arbitrary">',
        "https://example.org/article",
    )
    tree = fragment_fromstring(value, create_parent="div")
    assert not tree.find("p").get("class")
    assert set(tree.find("p").attrib) <= {"class"}
    emoji, photo = tree.findall(".//img")
    assert emoji.attrib == {"class": marker, "src": "https://example.org/emoji.png",
                            "alt": "😂", "width": "72", "height": "72"}
    assert not photo.get("class")
    assert {key: value for key, value in photo.attrib.items() if key != "class"} == {
        "src": "https://example.org/small.jpg", "alt": "😂", "width": "72", "height": "72",
    }
    for forbidden in ("style=", "onerror", "role=", "tabindex", "aria-label", "arbitrary",
                      "image-preview", "site-header", "bad()"):
        assert forbidden not in value
    assert clean_html(value, "https://example.org/article") == value


@pytest.mark.parametrize("atom", [False, True])
def test_emoji_markers_survive_feed_store_restart_and_publishing(tmp_path, atom):
    settings = config(TECH)
    workflow = settings.workflows[0]
    workflow.token_env = None
    body = ('<p>Before <img class="emoji other" src="/custom-emoji.png" alt="😂"> '
            '<img class="wp-smiley" src="/smile.gif" alt=":)"> after.</p>'
            '<figure><img src="/small.jpg" width="72" height="72" alt="😂">'
            '<figcaption>Small photo</figcaption></figure>')
    (item,) = parse_feed(source_feed(body, atom=atom), workflow.sources[0], TECH)
    for value in (item.content, item.summary):
        images = fragment_fromstring(value, create_parent="div").findall(".//img")
        assert [image.get("class") for image in images] == ["emoji", "wp-smiley", None]
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [item], {}, [], feed_title="Emoji")
    restarted = Store(Database(store.database.path), workflow.id)
    assert restarted.latest(10) == [item]
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    with TestClient(create_app(settings, tmp_path, fetcher=fetcher)) as client:
        response = client.get("/feeds/tech.xml")
    assert response.status_code == 200
    content = ET.fromstring(response.content).findtext(f"channel/item/{{{CONTENT_NS}}}encoded")
    assert content == item.content
    (reparsed,) = parse_feed(response.content, workflow.sources[0], TECH)
    assert fragment_fromstring(reparsed.content, create_parent="div").find(".//img").get(
        "class",
    ) == "emoji"


def test_emoji_marker_preservation_does_not_change_fallback_guid():
    body = '<p>Before <img class="emoji" src="/emoji.png" alt="😂"> after</p>'
    settings = config(TECH)
    feed = ET.fromstring(source_feed(body, link=""))
    entry = feed.find("channel/item")
    entry.remove(entry.find("guid"))
    (item,) = parse_feed(ET.tostring(feed), settings.workflows[0].sources[0], TECH)
    legacy_summary = '<p>Before <img alt="😂" src="https://example.org/emoji.png"> after</p>'
    identity = f"Image dimensions\0None\0{legacy_summary}"
    expected = hashlib.sha256(f"{settings.workflows[0].sources[0].key}\0{identity}".encode()).hexdigest()
    assert item.guid == f"urn:rss-pipeline:{expected}"
    assert 'class="emoji"' in item.content


@pytest.mark.parametrize("marker", ["emoji", "wp-smiley"])
def test_full_text_restores_audited_image_semantics_after_extraction(marker):
    link = "https://example.org/article"
    source = f'<img class="arbitrary {marker}" src="/custom.png" alt="😂">'
    fetcher = SourceResponses(**{
        link: [(200, {"content-type": "text/html"}, article_html(source))],
    })
    item = Item(guid="emoji", title="Emoji", link=link, published=None,
                content="Excerpt", summary="Excerpt", source="Fixture")
    result = asyncio.run(run(item, Params(), ActionContext(fetcher, None, True)))
    image = fragment_fromstring(result.item.content, create_parent="div").find(".//img")
    assert image.get("class") == marker
    assert "arbitrary" not in result.item.content


@pytest.mark.parametrize("other_classes,expected", [("emoji other", "emoji"), ("photo", None)])
def test_full_text_requires_unambiguous_emoji_marker_for_duplicate_image_url(other_classes, expected):
    from rss_pipeline.actions.full_text import _extract_html

    source = ('<img class="emoji" src="/same.png">'
              f'<img class="{other_classes}" src="/same.png">')
    extracted = _extract_html(article_html(source), "https://example.org/article")
    value = clean_html(extracted, "https://example.org/article")
    images = fragment_fromstring(value, create_parent="div").findall(".//img")
    assert images
    assert all(image.get("class") == expected for image in images)


def test_legacy_unmarked_published_content_is_not_rewritten(tmp_path):
    settings = config(TECH)
    workflow = settings.workflows[0]
    workflow.token_env = None
    body = ('<p>Legacy <img src="https://s.w.org/images/core/emoji/17.0.2/72x72/1f602.png" '
            'alt="😂"> unchanged</p>')
    item = Item(guid="legacy", title="Legacy", link="https://example.org/post", published=None,
                content=body, summary="", source="Fixture")
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [item], {}, [], feed_title="Legacy")
    with closing(store.database.connect()) as db:
        stored_before = db.execute("SELECT item FROM entries").fetchone()[0]
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    with TestClient(create_app(settings, tmp_path, fetcher=fetcher)) as client:
        response = client.get("/feeds/tech.xml")
    assert response.status_code == 200
    content = ET.fromstring(response.content).findtext(f"channel/item/{{{CONTENT_NS}}}encoded")
    assert content == body
    assert store.latest(10)[0].content == body
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT item FROM entries").fetchone()[0] == stored_before
