"""High-resolution hints survive ingestion/extraction without allowing unsafe URLs."""

import asyncio
from contextlib import closing
from html import escape
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_image_dimensions import Images, article_html, source_feed
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions.full_text import Params, run
from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.image_sources import IMAGE_SRCSET_ATTRIBUTES, IMAGE_URL_ATTRIBUTES
from rss_pipeline.items import Item, clean_html, parse_feed
from rss_pipeline.store import Database, Store

BASE = "https://example.org/news/post"
IMAGE = (
    '<img src="/small.jpg" width="1200" height="800" '
    'srcset="/medium.jpg 600w, /large.jpg 2400w" '
    'data-original="../full.jpg?size=original&amp;v=2">'
)


@pytest.mark.parametrize("attribute", sorted(IMAGE_URL_ATTRIBUTES))
def test_high_resolution_url_attributes_are_safe_absolute_and_idempotent(attribute):
    cleaned = clean_html(f'<img {attribute}="../full.jpg?x=1&amp;y=2">', BASE)
    assert Images(cleaned).images == [{attribute: "https://example.org/full.jpg?x=1&y=2"}]
    assert clean_html(cleaned, BASE) == cleaned
    for unsafe in (
        "javascript:alert(1)", "java\tscript:alert(1)", "data:image/png;base64,AA==",
        "vbscript:alert(1)", "file:///tmp/photo", "blob:https://example.org/photo",
        "mailto:image@example.org", "http://[invalid", "", "https://example.org/has space.jpg",
    ):
        assert Images(clean_html(
            f'<img {attribute}="{escape(unsafe, quote=True)}">', BASE,
        )).images == [{}]


@pytest.mark.parametrize("attribute", sorted(IMAGE_SRCSET_ATTRIBUTES))
@pytest.mark.parametrize("value,expected", [
    ("/small.jpg 600w, ../full.jpg 2400w",
     "https://example.org/small.jpg 600w, https://example.org/full.jpg 2400w"),
    ("/one.jpg 1x, //cdn.example.org/three.jpg 3x",
     "https://example.org/one.jpg 1x, https://cdn.example.org/three.jpg 3x"),
    ("/image,quality.jpg?crop=1,2 1600w", "https://example.org/image,quality.jpg?crop=1,2 1600w"),
    ("javascript:alert(1) 9000w, /safe.jpg 2x, data:image/png;base64,AA== 4x",
     "https://example.org/safe.jpg 2x"),
    ("/invalid.jpg 2w 3x, /zero.jpg 0w, /negative.jpg -1x, /valid.jpg .5x",
     "https://example.org/valid.jpg .5x"),
    ("/default.jpg, /other.jpg 2x", "https://example.org/default.jpg, https://example.org/other.jpg 2x"),
    ("/nope.jpg NaNx, /nope.jpg 1e9w", None),
])
def test_srcset_sanitizes_each_candidate_without_splitting_url_commas(attribute, value, expected):
    cleaned = clean_html(f'<img {attribute}="{value}">', BASE)
    assert Images(cleaned).images == ([{attribute: expected}] if expected else [{}])
    assert clean_html(cleaned, BASE) == cleaned


def test_high_resolution_allowlist_keeps_other_html_attributes_filtered():
    cleaned = clean_html(
        IMAGE + '<img src="/safe.jpg" data-reader-full-src="https://untrusted.example.org/a" '
        'data-arbitrary="x" onerror="alert(1)" style="position:fixed">'
        '<p data-original="https://example.org/photo.jpg">Text</p>', BASE,
    )
    assert Images(cleaned).images[1] == {"src": "https://example.org/safe.jpg"}
    assert "data-arbitrary" not in cleaned and "onerror" not in cleaned and "style=" not in cleaned
    assert '<p>Text</p>' in cleaned


@pytest.mark.parametrize("atom", [False, True])
def test_ingestion_sanitizes_feed_html_before_storing_high_resolution_hints(atom):
    source = config(TECH).workflows[0].sources[0]
    markup = (
        '<script>alert(1)</script><svg onload="alert(1)"></svg>'
        '<a href="javascript:alert(1)">unsafe link</a>'
        '<img src="javascript:alert(1)" srcset="data:image/svg+xml,unsafe 9000w, /safe.jpg 2x" '
        'data-original="javascript:alert(1)" onerror="alert(1)" style="position:fixed">'
    )
    (item,) = parse_feed(source_feed(markup, link=BASE, atom=atom), source, TECH)
    for body in (item.content, item.summary):
        assert Images(body).images == [{"srcset": "https://example.org/safe.jpg 2x"}]
        assert not any(value in body for value in (
            "javascript:", "data:image", "<script", "<svg", "onerror", "onload", "style=",
        ))


@pytest.mark.parametrize("atom", [False, True])
def test_high_resolution_hints_survive_source_storage_and_published_feed(tmp_path, atom):
    settings = config(TECH)
    workflow = settings.workflows[0]
    workflow.token_env = None
    (item,) = parse_feed(source_feed(IMAGE, link=BASE, atom=atom), workflow.sources[0], TECH)
    expected = Images(clean_html(IMAGE, BASE)).images
    assert Images(item.content).images == expected
    assert Images(item.summary).images == expected
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [item], {}, [])
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0
    with TestClient(create_app(settings, tmp_path, fetcher=SourceResponses(**{TECH: []}))) as client:
        response = client.get("/feeds/tech.xml")
    encoded = ET.fromstring(response.content).findtext(f"channel/item/{{{CONTENT_NS}}}encoded")
    assert Images(encoded).images == expected
    (reparsed,) = parse_feed(response.content, workflow.sources[0], TECH)
    assert Images(reparsed.content).images == expected
    assert Images(Store(Database(store.database.path), workflow.id).latest(1)[0].content).images == expected


def test_real_full_text_extraction_restores_safe_high_resolution_hints():
    item = Item(guid="photo", title="Photos", link=BASE, published=None,
                content="Excerpt", summary="", source="Fixture")
    fetcher = SourceResponses(**{
        BASE: [(200, {"content-type": "text/html"}, article_html(
            IMAGE.replace('data-original="', 'data-zoom-image="')
            + '<img src="/unsafe.jpg" data-original="javascript:alert(1)">',
        ))],
    })
    result = asyncio.run(run(item, Params(), ActionContext(fetcher, None, True)))
    images = Images(result.item.content).images
    expected = Images(clean_html(IMAGE, BASE)).images[0]
    expected["data-zoom-image"] = expected.pop("data-original")
    assert images[0] == expected
    assert "javascript:" not in result.item.content
