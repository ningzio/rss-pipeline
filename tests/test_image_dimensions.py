"""Image layout hints must survive sanitizing, extraction, storage and publishing."""

import asyncio
from contextlib import closing
from html import escape
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_pipeline import TECH, SourceResponses, config, rss

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions.full_text import Params, run
from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.items import Item, clean_html, parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


class Images(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.images = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.images.append(dict(attrs))


def source_feed(html, link="https://example.org/article", *, atom=False, metadata=""):
    if atom:
        return (
            '<feed xmlns="http://www.w3.org/2005/Atom"><title>Photos</title>'
            '<id>photos</id><entry><id>photo</id><title>Image dimensions</title>'
            f'<link href="{escape(link, quote=True)}"/>'
            f'<summary type="html">{escape(html)}</summary>'
            f'<content type="html">{escape(html)}</content></entry></feed>'
        ).encode()
    return (
        f'<rss version="2.0" xmlns:content="{CONTENT_NS}" '
        'xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Photos</title>'
        '<item><guid isPermaLink="false">photo</guid><title>Image dimensions</title>'
        f'<link>{escape(link)}</link><description>{escape(html)}</description>'
        f'<content:encoded>{escape(html)}</content:encoded>{metadata}</item></channel></rss>'
    ).encode()


def article_html(images):
    return (
        '<html><body><main><article><h1>Image dimensions</h1><p>Read the guide.</p>'
        f'{images}<p>After the photo.</p><p>'
        + 'Mountain photography rewards careful observation of the light and landscape. ' * 8
        + '</p></article></main></body></html>'
    ).encode()


@pytest.mark.parametrize("value", ["1", "64", "1200", "32768", "000001200"])
def test_clean_html_preserves_positive_pixel_dimensions(value):
    html = f'<img src="/photo.jpg" alt="Mountain" width="{value}" height="{value}">'
    cleaned = clean_html(html, "https://example.org/article")
    assert Images(cleaned).images == [{
        "src": "https://example.org/photo.jpg", "alt": "Mountain",
        "width": str(int(value)), "height": str(int(value)),
    }]
    assert clean_html(cleaned, "https://example.org/article") == cleaned


@pytest.mark.parametrize("attribute", ["width", "height"])
@pytest.mark.parametrize("value", [
    "", "0", "00000", "-1", "+1", "1.5", "1e3", "80%", "800px", "auto",
    " 800", "800 ", "800\n", "8\t00", "８００", "٨٠٠", "32769", "99999", "9" * 5000,
])
def test_clean_html_drops_invalid_dimensions_independently(attribute, value):
    other = "height" if attribute == "width" else "width"
    html = f'<img src="/photo.jpg" {attribute}="{value}" {other}="800">'
    (image,) = Images(clean_html(html, "https://example.org/article")).images
    assert attribute not in image
    assert image[other] == "800"


@pytest.mark.parametrize("attributes,expected", [
    ("", {}), ('width="1200"', {"width": "1200"}), ('height="800"', {"height": "800"}),
    ('width="&#49;200" height="&#56;00"', {"width": "1200", "height": "800"}),
])
def test_clean_html_does_not_invent_missing_dimensions(attributes, expected):
    assert Images(clean_html(f"<img {attributes}>", "https://example.org")).images == [expected]


def test_dimension_allowlist_keeps_existing_html_safety():
    cleaned = clean_html(
        '<p width="1200" height="800">Text</p>'
        '<a href="javascript:alert(1)" width="1200">link</a>'
        '<img src="javascript:alert(1)" width="1200" height="800" '
        'style="width:100vw" onload="alert(1)" onerror="alert(1)">'
        '<script>alert(1)</script>',
        "https://example.org/article",
    )
    assert Images(cleaned).images == [{"width": "1200", "height": "800"}]
    assert '<p>Text</p>' in cleaned
    assert "javascript:" not in cleaned and "alert(1)" not in cleaned
    assert "style=" not in cleaned and "onload=" not in cleaned
    assert cleaned.count('width="1200"') == 1


@pytest.mark.parametrize("atom", [False, True])
def test_source_content_and_summary_keep_image_dimensions(atom):
    source = config(TECH).workflows[0].sources[0]
    html = '<img src="/photo.jpg" width="1200" height="800">'
    (item,) = parse_feed(source_feed(html, atom=atom), source, TECH)
    for body in (item.content, item.summary):
        assert Images(body).images == [{
            "src": "https://example.org/photo.jpg", "width": "1200", "height": "800",
        }]


@pytest.mark.parametrize("kind", ["content", "thumbnail", "enclosure"])
def test_matching_feed_image_metadata_supplies_missing_dimensions(kind):
    source = config(TECH).workflows[0].sources[0]
    tag = "enclosure" if kind == "enclosure" else "media:" + kind
    metadata = f'<{tag} url="/photo.jpg" type="image/jpeg" width="1200" height="800"/>'
    (entry,) = parse_feed(source_feed('<img src="/photo.jpg">', metadata=metadata), source, TECH)
    for body in (entry.content, entry.summary):
        assert Images(body).images == [{
            "src": "https://example.org/photo.jpg", "width": "1200", "height": "800",
        }]


@pytest.mark.parametrize("html,metadata,expected", [
    ('width="600" height="400"', 'width="1200" height="800"',
     {"width": "600", "height": "400"}),
    ('width="1200"', 'width="1200" height="800"', {"width": "1200", "height": "800"}),
    ('width="600"', 'width="1200" height="800"', {"width": "600"}),
    ("", 'width="1200"', {}),
    ("", 'width="1200" height="80%"', {}),
    ("", 'width="99999" height="800"', {}),
    ("", 'width="0" height="800"', {}),
    ("", 'width="1200" height="800"/><media:thumbnail url="/photo.jpg" '
     'width="600" height="400"', {}),
])
def test_feed_image_dimensions_never_mix_partial_or_conflicting_hints(html, metadata, expected):
    source = config(TECH).workflows[0].sources[0]
    (entry,) = parse_feed(source_feed(
        f'<img src="/photo.jpg" {html}><img src="/other.jpg">',
        metadata=f'<media:content url="/photo.jpg" type="image/jpeg" {metadata}/>',
    ), source, TECH)
    for body in (entry.content, entry.summary):
        first, other = Images(body).images
        assert {key: first[key] for key in ("width", "height") if key in first} == expected
        assert other == {"src": "https://example.org/other.jpg"}


def test_image_enclosure_keeps_available_dimensions_without_adding_a_duplicate():
    source = config(TECH).workflows[0].sources[0]
    metadata = '<enclosure url="/photo.jpg" type="image/jpeg" width="1200" height="800"/>'
    (entry,) = parse_feed(source_feed("<p>Photo.</p>", metadata=metadata), source, TECH)
    assert Images(entry.content).images == [{
        "src": "https://example.org/photo.jpg", "alt": "", "width": "1200", "height": "800",
    }]


@pytest.mark.parametrize("images,expected", [
    ('<img src="/photo.jpg" width="1200" height="800">', {"width": "1200", "height": "800"}),
    ('<img src="/photo.jpg" width="64">', {"width": "64"}),
    ('<img src="/photo.jpg" width="80%" height="800">', {"height": "800"}),
    ('<img src="/photo.jpg" width="99999" height="0">', {}),
    ('<img src="/photo.jpg">', {}),
    (
        '<img src="/photo.jpg" width="1200" height="800">'
        '<img src="https://example.org/photo.jpg" width="600" height="400">', {},
    ),
    (
        '<img src="/photo.jpg" width="1200" height="800">'
        '<img src="https://example.org/photo.jpg" width="1200" height="800">',
        {"width": "1200", "height": "800"},
    ),
])
def test_real_full_text_extractor_restores_only_unambiguous_dimensions(images, expected):
    link = "https://example.org/article"
    fetcher = SourceResponses(**{link: [(200, {"content-type": "text/html"}, article_html(images))]})
    item = Item(
        guid="photo", title="Image dimensions", link=link, published=None,
        content="Excerpt", summary="Excerpt", source="Photos",
    )
    result = asyncio.run(run(item, Params(), ActionContext(fetcher, None, True)))
    assert "Mountain photography" in result.item.content
    extracted = Images(result.item.content).images
    assert extracted
    for image in extracted:
        assert image["src"] == "https://example.org/photo.jpg"
        assert {key: image[key] for key in ("width", "height") if key in image} == expected


@pytest.mark.parametrize("mode,metadata", [
    (None, ""), ("replace", ""), ("bilingual", ""),
    (None, '<media:content url="/photo.jpg" type="image/jpeg" width="1200" height="800"/>'),
    (None, '<enclosure url="/photo.jpg" type="image/jpeg" width="1200" height="800"/>'),
])
def test_dimensions_survive_pipeline_restart_and_rss_output(tmp_path, mode, metadata):
    steps = [] if mode is None else [
        {"type": "full_text"},
        {"type": "ai_translate", "ai_config": {"provider": "chat", "model": "gpt-6.1-sol"},
         "params": {"mode": mode}},
    ]
    settings = config(TECH, actions=steps)
    workflow = settings.workflows[0]
    workflow.token_env = None
    workflow.sources[0].full_text = "on"
    image = '<img src="/photo.jpg" width="1200" height="800" alt="Mountain">'
    if metadata:
        image = '<img src="/photo.jpg" alt="Mountain">'
    html = "<p>Read the guide.</p>" + image
    fetcher = SourceResponses(**{
        TECH: [(200, {}, rss()), (200, {}, source_feed(html, metadata=metadata)),
               (304, {}, b""), (304, {}, b"")],
        "https://example.org/article": [(200, {"content-type": "text/html"}, article_html(image))],
    })
    ai = SimpleNamespace(translate=AsyncMock(
        side_effect=lambda _, source, language: source.replace("Read the guide", "阅读指南")
    ))
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetcher, ai, {p.id: p for p in settings.ai.providers})
    asyncio.run(poller.run_once())
    asyncio.run(poller.run_once())
    (published,) = store.latest(10)
    assert Images(published.content).images[0]["width"] == "1200"
    assert Images(published.content).images[0]["height"] == "800"
    if mode:
        assert "Mountain photography" in published.content
        translated = published.artifacts[0].body
        assert "阅读指南" in translated
        assert "Read the guide" in published.content and "阅读指南" not in published.content
        assert Images(translated).images == Images(published.content).images
        assert ai.translate.await_count == 1
    else:
        ai.translate.assert_not_called()
    restarted = Store(Database(store.database.path), workflow.id)
    assert restarted.latest(10) == [published]
    with closing(restarted.database.connect()) as db:
        outcomes = [row[0] for row in db.execute("SELECT outcome FROM action_runs")]
    assert outcomes == (["completed", "completed"] if mode else [])

    with TestClient(create_app(settings, tmp_path, fetcher=fetcher, ai=ai)) as client:
        response = client.get("/feeds/tech.xml")
    assert response.status_code == 200
    entry = ET.fromstring(response.content).find("channel/item")
    content = entry.findtext(f"{{{CONTENT_NS}}}encoded")
    images = Images(content).images
    assert len(images) == 1
    assert all(image["width"] == "1200" and image["height"] == "800" for image in images)
    assert content == published.content
    assert "阅读指南" not in content and "阅读指南" not in entry.findtext("description")
    (reparsed,) = parse_feed(response.content, workflow.sources[0], TECH)
    assert Images(reparsed.content).images == images
    assert ai.translate.await_count == (1 if mode else 0)


def test_first_success_retains_dimensions_and_bypasses_actions(tmp_path):
    settings = config(TECH, actions=[{"type": "full_text"}])
    workflow = settings.workflows[0]
    workflow.sources[0].full_text = "on"
    html = '<img src="/photo.jpg" width="1200" height="800">'
    fetcher = SourceResponses(**{TECH: [(200, {}, source_feed(html))]})
    store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
    asyncio.run(Poller(workflow, store, fetcher, None).run_once())
    assert Images(store.latest(10)[0].content).images[0]["height"] == "800"
    assert fetcher.requests == [(TECH, {})]
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0
