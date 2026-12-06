import asyncio
import hashlib
from html import escape
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from test_ai_translate import step
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.app import CONTENT_NS, _render_feed
from rss_pipeline.items import clean_html, normalize_title, parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

POST = (
    "阅读信息流时，标题应该帮助我们找到值得停留的内容。"
    "今天试着把一条长推文完整地放进阅读器，观察手机上的标题、摘要、翻译和原文如何衔接。"
    "正文应保留每一个字，链接、段落和图片也应该保持完整。"
)
ENGLISH = (
    "Reading long posts should be comfortable on a phone. "
    "A concise title helps readers find the beginning of the complete original post."
)


def feed(title, body, *, guid=True, content=False):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    item = ET.SubElement(channel, "item")
    if guid:
        ET.SubElement(item, "guid").text = "post"
    ET.SubElement(item, "title").text = title
    ET.SubElement(item, f"{{{CONTENT_NS}}}encoded" if content else "description").text = body
    return ET.tostring(rss)


@pytest.mark.parametrize("title,expected", [
    (POST, "阅读信息流时，标题应该帮助我们找到值得停留的内容。…"),
    (ENGLISH, "Reading long posts should be comfortable on a phone.…"),
    ("Long posts " * 15, "Long posts Long posts Long posts Long posts Long posts Long posts Long posts…"),
    ("长推文内容" * 25, ("长推文内容" * 25)[:79] + "…"),
])
@pytest.mark.parametrize("content", [False, True])
def test_body_as_title_is_shortened_at_sentence_or_word_boundary_without_losing_body(
    title, expected, content,
):
    source = config(TECH).workflows[0].sources[0]
    body = f"<p>{escape(title)}</p><p>Complete ending.</p>"
    (item,) = parse_feed(feed(title, body, content=content), source, TECH)
    assert item.title == expected
    assert len(item.title) <= 80
    assert item.content == clean_html(body, TECH)
    # Feedparser also synthesizes a summary when only content:encoded is present.
    assert item.summary == item.content
    assert normalize_title(item.title, item.body) == item.title


@pytest.mark.parametrize("title,body", [
    (POST, "<p>An independent article introduction.</p>"),
    (ENGLISH, "<p>Different introduction.</p>" + ENGLISH),
    (POST, ""),
    ("短推文。", "<p>短推文。</p>"),
    ("短" * 80, "<p>" + "短" * 80 + "</p>"),
    (POST, "<p>" + POST[:70] + "</p>"),
])
def test_independent_long_titles_short_titles_and_missing_bodies_are_unchanged(title, body):
    source = config(TECH).workflows[0].sources[0]
    (item,) = parse_feed(feed(title, body), source, TECH)
    assert item.title == title


def test_title_match_ignores_html_entities_and_layout_whitespace():
    title = "A & B share a short update. " + "The full post contains more information. " * 3
    body = '<p>A &amp; <a href="https://example.org">B</a> share a short update.</p>'
    body += "<p>" + "The full post contains more information.<br>" * 3 + "</p>"
    assert normalize_title(title, body) == "A & B share a short update.…"


def test_normalization_preserves_fallback_guid_and_does_not_rewrite_stored_titles(tmp_path):
    workflow = config(TECH).workflows[0]
    source = workflow.sources[0]
    raw = feed(POST, f"<p>{POST}</p>", guid=False)
    (normalized,) = parse_feed(raw, source, TECH)
    identity = f"{POST}\0None\0<p>{POST}</p>"
    expected = hashlib.sha256(f"{source.key}\0{identity}".encode()).hexdigest()
    assert normalized.guid == f"urn:rss-pipeline:{expected}"
    legacy = normalized.model_copy(update={"title": POST})
    store = Store(Database(tmp_path / "titles.sqlite3"), workflow.id)
    store.ingest(source.key, [legacy], {}, [])
    store.ingest(source.key, [normalized], {}, [])
    reopened = Store(Database(store.database.path), workflow.id)
    assert reopened.latest(10) == [legacy]


@pytest.mark.parametrize("mode", ["bilingual", "replace"])
def test_ingestion_shortens_title_before_translation_and_publishes_it_to_feed(tmp_path, mode):
    settings = config(TECH, actions=[step(mode=mode)])
    workflow = settings.workflows[0]
    body = f"<p>{ENGLISH}</p>"
    raw = feed(ENGLISH, body)
    short = "Reading long posts should be comfortable on a phone.…"
    translated_title = "手机上的长推文也应便于阅读。…"
    translated_body = "<p>全文译文，完整保留原意。</p>"
    ai = SimpleNamespace(translate=AsyncMock(side_effect=[translated_title, translated_body]))
    store = Store(Database(tmp_path / "titles.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    fetcher = SourceResponses(**{TECH: [(200, {}, raw), (304, {}, b"")]})
    poller = Poller(workflow, store, fetcher, ai,
                    {provider.id: provider for provider in settings.ai.providers})
    asyncio.run(poller.run_once())
    (item,) = store.latest(1)
    assert [call.args[1] for call in ai.translate.await_args_list] == [short, body]
    assert item.title == translated_title
    assert item.content == (body if mode == "bilingual" else translated_body)
    if mode == "bilingual":
        assert item.summary == body
        assert item.artifacts[0].body == translated_body
    output = ET.fromstring(_render_feed(workflow, TECH, store.latest_entries(10)))
    entry = output.find("channel/item")
    assert entry.findtext("title") == translated_title
    assert item.content in entry.findtext(f"{{{CONTENT_NS}}}encoded")
    asyncio.run(poller.run_once())
    assert store.latest(1) == [item]
    assert ai.translate.await_count == 2
