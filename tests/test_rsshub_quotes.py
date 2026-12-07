import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from fixture_rsshub_quote import FIXTURE, sample, translate_fixture
from lxml.html import fragment_fromstring
from test_ai_translate import action_records, chat_response, step
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.ai import AIClients
from rss_pipeline.app import CONTENT_NS, _merge_content, _render_feed
from rss_pipeline.config import SourceConfig
from rss_pipeline.items import Artifact, clean_html, parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.rsshub_html import normalize_rsshub_quotes
from rss_pipeline.store import Database, FeedEntry, Store

PERMALINK = "https://x.com/JustinBleuel/status/2129819359799345514"


def quotes(value):
    return fragment_fromstring(value, create_parent="div").findall(
        ".//blockquote[@class='rsshub-quote']",
    )


@pytest.mark.parametrize("atom", [False, True])
def test_ingestion_preserves_quote_semantics_author_and_media(atom):
    data = FIXTURE.read_bytes()
    if atom:
        body = ET.fromstring(data).findtext("channel/item/description")
        root = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
        entry = ET.SubElement(root, "entry")
        ET.SubElement(entry, "id").text = "sample"
        ET.SubElement(entry, "title").text = "Sample"
        ET.SubElement(entry, "link", href="https://x.com/wongmjane/status/2129829758095753410")
        ET.SubElement(entry, "content", type="html").text = body
        data = ET.tostring(root)
    (item,) = parse_feed(data, SourceConfig(url=TECH), TECH)
    (quote,) = quotes(item.content)
    author = quote.find("p[@class='rsshub-quote-author']")
    assert author.text_content() == "Justin"
    assert author.find("a").get("href") == PERMALINK
    assert "We removed" in author.tail
    assert "9000 taps" in item.content.split("<blockquote", 1)[0]
    assert "Link:" not in item.content and not quote.findall("small")
    assert quote.find("video").get("width") == "1080"
    assert quote.find("video").get("height") == "1350"
    assert quote.find("video").get("poster").startswith("https://pbs.twimg.com/")
    assert normalize_rsshub_quotes(item.content) == item.content
    assert len(quotes(clean_html(item.content, item.link))) == 1


def test_quote_fix_does_not_change_guid_for_sources_without_ids_or_links():
    source = SourceConfig(url=TECH)
    root = ET.Element("rss", version="2.0")
    entry = ET.SubElement(ET.SubElement(root, "channel"), "item")
    ET.SubElement(entry, "title").text = "A quotation"
    ET.SubElement(entry, "description").text = '<div class="rsshub-quote">Justin:&ensp;Body</div>'
    (item,) = parse_feed(ET.tostring(root), source, TECH)
    legacy_summary = "<div>Justin:\u2002Body</div>"
    identity = f"A quotation\0None\0{legacy_summary}"
    expected = hashlib.sha256(f"{source.key}\0{identity}".encode()).hexdigest()
    assert item.guid == f"urn:rss-pipeline:{expected}"
    assert len(quotes(item.content)) == 1


@pytest.mark.parametrize("readable,bold,avatar", [
    (False, False, False), (False, True, True), (True, False, False), (True, True, True),
])
def test_rsshub_layout_options_do_not_duplicate_quotes_or_lose_author(readable, bold, avatar):
    author = "Justin &amp; team"
    if bold:
        author = "<strong>" + author + "</strong>"
    if avatar:
        author = '<img src="https://example.org/avatar.jpg" width="24" height="24">' + author
    if readable:
        author = '<a href="https://x.com/JustinBleuel">' + author + "</a>"
    body = author + ':&ensp;Quoted body.<br><small>Link: <a href="' + PERMALINK + '">'
    body += PERMALINK + "</a></small>"
    if readable:
        body = "<br><div></div><blockquote>" + body + "</blockquote>"
    html = clean_html('<p>Comment.</p><hr><div class="rsshub-quote">' + body + "</div>", TECH)
    (quote,) = quotes(html)
    assert quote.find("blockquote") is None
    header = quote.find("p[@class='rsshub-quote-author']")
    assert header.text_content() == "Justin & team"
    assert header.find("a").get("href") == PERMALINK
    assert len(header.findall(".//img")) == int(avatar)
    assert "Quoted body." in header.tail
    assert "Link:" not in html and "<hr>" not in html


def test_audited_classes_are_bounded_and_other_quote_layouts_keep_attribution():
    value = clean_html(
        '<div class="rsshub-quote reading-active" style="position:fixed" onclick="bad()">'
        '<p><b>Telegram author</b>:</p><p>A reply.</p></div>'
        '<div class="quote arbitrary"><a href="https://example.org/post">Forum author</a>'
        ':Quoted forum text.</div>'
        '<div class="quoted focus-mode"><a href="https://example.org/post">Weibo author</a></div>'
        '<div class="rsshub-reply-context site-header"><blockquote><a href="https://x.com/a">A</a>'
        '<p>First line\nSecond line</p></blockquote></div>'
        '<p class="image-caption brand">Photo caption</p>'
        '<span class="rsshub-quote image-caption">Unrelated inline text</span>'
        '<script>bad()</script>', TECH,
    )
    tree = fragment_fromstring(value, create_parent="div")
    assert len(quotes(value)) == 2
    assert quotes(value)[0].find("p/b").text == "Telegram author"
    assert quotes(value)[1].find("p/a").text == "Forum author"
    assert tree.find("div[@class='quoted']/a").text == "Weibo author"
    assert tree.find("div[@class='rsshub-reply-context']/blockquote/p").text.count("\n") == 1
    assert tree.find("p[@class='image-caption']").text == "Photo caption"
    assert tree.find("span").attrib == {}
    for forbidden in ("reading-active", "position:", "onclick", "focus-mode", "site-header", "bad()"):
        assert forbidden not in value


def test_gallery_and_attachment_semantics_survive_without_presentation_classes():
    value = clean_html(
        '<div class="image-container"><figure class="wp-block-image size-full">'
        '<img src="https://example.org/photo.jpg" width="1200" height="800">'
        '<figcaption>Original caption</figcaption></figure></div>'
        '<video class="full-image" src="https://example.org/video.webm"></video>'
        '<ul class="rsshub-attachments"><li>'
        '<a href="https://example.org/download.pdf">Download attachment</a></li></ul>', TECH,
    )
    tree = fragment_fromstring(value, create_parent="div")
    assert tree.find("div/figure/img").get("width") == "1200"
    assert tree.find("div/figure/figcaption").text == "Original caption"
    assert tree.find("video").get("src") == "https://example.org/video.webm"
    assert tree.find("ul/li/a").get("href") == "https://example.org/download.pdf"
    assert not any(element.get("class", "").split() for element in tree.iter())


@pytest.mark.parametrize("footer", [
    '<small>A note about this quotation.</small>',
    '<small>Link: <a href="https://example.org/article">https://example.org/article</a></small>',
    '<small>Link: <a href="https://x.com/user/status/123">a useful label</a></small>',
])
def test_cleanup_keeps_non_rsshub_footnotes_and_links(footer):
    html = clean_html('<div class="rsshub-quote">Justin:&ensp;Body.' + footer + "</div>", TECH)
    assert fragment_fromstring(html).find("small") is not None


def test_nested_quotes_keep_each_author_and_reference():
    html = clean_html(
        '<div class="rsshub-quote">Outer:&ensp;Outer body.'
        '<div class="rsshub-quote">Inner:&ensp;Inner body.</div></div>', TECH,
    )
    assert [q.find("p").text for q in quotes(html)] == ["Outer", "Inner"]


def test_quote_wrapper_cleanup_does_not_drop_image_only_siblings():
    html = clean_html(
        '<div class="rsshub-quote"><div><img src="https://example.org/image.jpg"></div>'
        '<blockquote>Real nested quote.</blockquote></div>', TECH,
    )
    (quote,) = quotes(html)
    assert quote.find("div/img").get("src") == "https://example.org/image.jpg"
    assert quote.find("blockquote").text == "Real nested quote."


@pytest.mark.parametrize("bilingual", [False, True])
def test_legacy_original_and_translation_recover_without_mutating_stored_items(bilingual):
    raw = ET.fromstring(FIXTURE.read_bytes()).findtext("channel/item/description")
    raw = raw.replace(' class="rsshub-quote"', "")
    translation = translate_fixture(raw).replace("Link:", "链接：")
    artifact = Artifact(
        kind="translation", position="lead", format="html", body=translation,
        action="ai_translate", action_index=0,
    )
    item = sample().model_copy(update={
        "content": raw, "artifacts": [artifact] if bilingual else [],
    })
    merged = _merge_content(item)
    expected = 2 if bilingual else 1
    assert len(quotes(merged)) == expected
    assert "Link:" not in merged and "链接：" not in merged
    if bilingual:
        assert "移动端" in quotes(merged)[0].text_content()
        assert item.artifacts[0].body == translation
    assert "We removed" in quotes(merged)[-1].text_content()
    assert item.content == raw
    feed = ET.fromstring(_render_feed(
        config(TECH).workflows[0], "https://example.org/feed.xml", [FeedEntry(item, None, None)],
    ))
    assert len(quotes(feed.findtext(f"channel/item/{{{CONTENT_NS}}}encoded"))) == expected
    unrelated = '<div>Ordinary article.<small>Link: <a href="' + PERMALINK + '">'
    unrelated += PERMALINK + "</a></small></div>"
    assert normalize_rsshub_quotes(unrelated) == unrelated


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
def test_quote_survives_ingestion_actions_storage_and_feed(tmp_path, monkeypatch, mode, protocol):
    sdk = SimpleNamespace(acompletion=AsyncMock(), aresponses=AsyncMock())
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: sdk)
    settings = config(TECH, actions=[step(mode=mode)])
    provider = settings.ai.providers[1]
    provider.protocol = protocol
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "quotes.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    fetcher = SourceResponses(**{TECH: [(200, {}, FIXTURE.read_bytes())]})
    sdk.acompletion.side_effect = lambda **kw: chat_response(
        translate_fixture(kw["messages"][-1]["content"]),
    )
    sdk.aresponses.side_effect = lambda **kw: {
        "status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": translate_fixture(kw["input"])},
        ]}],
    }
    poller = Poller(workflow, store, fetcher, AIClients({"CHAT_API_KEY": "fixture-key"}),
                    {provider.id: provider})
    asyncio.run(poller.run_once())
    (item,) = store.latest(10)
    method = sdk.acompletion if protocol == "openai-chat" else sdk.aresponses
    kwargs = method.call_args.kwargs
    sent = kwargs["messages"][-1]["content"] if protocol == "openai-chat" else kwargs["input"]
    assert len(quotes(sent)) == 1 and "Link:" not in sent
    assert "Justin" in sent
    assert len(quotes(item.content)) == 1
    assert action_records(store)[0][0] == "completed"
    if mode == "bilingual":
        assert "We removed" in item.content
        assert len(quotes(item.artifacts[0].body)) == 1
        assert "移动端" in item.artifacts[0].body
    else:
        assert "移动端" in item.content and not item.artifacts
    assert len(quotes(_merge_content(item))) == (2 if mode == "bilingual" else 1)


def test_model_dropping_quote_class_fails_atomically_and_preserves_original(tmp_path, monkeypatch):
    sdk = SimpleNamespace(acompletion=AsyncMock())
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: sdk)
    settings = config(TECH, actions=[step(mode="bilingual")])
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "quotes.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    sdk.acompletion.side_effect = lambda **kw: chat_response(
        translate_fixture(kw["messages"][-1]["content"]).replace(' class="rsshub-quote"', ""),
    )
    asyncio.run(Poller(
        workflow, store, SourceResponses(**{TECH: [(200, {}, FIXTURE.read_bytes())]}),
        AIClients({"CHAT_API_KEY": "fixture-key"}), {p.id: p for p in settings.ai.providers},
    ).run_once())
    (item,) = store.latest(10)
    assert len(quotes(item.content)) == 1 and not item.artifacts
    assert action_records(store)[0][0] == "failed"


def test_first_fetch_keeps_quote_without_running_the_action_chain(tmp_path):
    settings = config(TECH, actions=[step(mode="bilingual")])
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "quotes.sqlite3"), workflow.id)
    ai = SimpleNamespace(translate=AsyncMock())
    asyncio.run(Poller(
        workflow, store, SourceResponses(**{TECH: [(200, {}, FIXTURE.read_bytes())]}), ai,
        {p.id: p for p in settings.ai.providers},
    ).run_once())
    (item,) = store.latest(10)
    assert len(quotes(item.content)) == 1
    assert "We removed" in item.content and not item.artifacts
    ai.translate.assert_not_called()
    assert action_records(store) == []


def test_reader_has_quote_reply_and_caption_style_hooks():
    root = Path(__file__).parents[1] / "rss_pipeline/reader_assets"
    css = (root / "reader.css").read_text()
    assert ".prose .rsshub-quote" in css
    assert ".prose .rsshub-quote-author" in css
    assert ".prose .rsshub-reply-context > blockquote" in css
    assert ".prose p.image-caption" in css
