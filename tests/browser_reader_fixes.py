"""Regress reader links, media, precise dates and narrow lists in real Chromium.

Run: .venv/bin/python tests/browser_reader_fixes.py --artifacts /path/outside/repo
Use --base-url against this fixture server in an isolated staging process.
All data and destinations are synthetic; no upstream feeds or AI are called.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from browser_reader_controls import BrowserErrors, close_reader, refresh
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
VERSION = "20261216.003"
# Ingestion happens after every sample so future dates reach the browser unchanged.
FIRST_FETCH = NOW + timedelta(days=366)
LONG_TITLE = "标题开头：长标题应完整换行 " + "NoSpacesInThisLongToken" * 16
LONG_URL = "https://outside.example.org/" + "longpath" * 48
SIGNED_URL = "https://outside.example.org/story?signature=" + "fixture" * 60 + "#section"
SIGNED_ANCHOR = "https://outside.example.org/linked?signature=" + "fixture" * 60
DATES = [
    ("now", NOW - timedelta(seconds=20), "刚刚", "2026年12月6日 19:59:40"),
    ("minute", NOW - timedelta(minutes=1), "1分钟前", "2026年12月6日 19:59:00"),
    ("minutes", NOW - timedelta(minutes=59, seconds=59), "59分钟前", "2026年12月6日 19:00:01"),
    ("hour", NOW - timedelta(hours=1), "1小时前", "2026年12月6日 19:00:00"),
    ("hours", NOW - timedelta(hours=24, seconds=-1), "23小时前", "2026年12月5日 20:00:01"),
    ("day", NOW - timedelta(days=1), "1天前", "2026年12月5日 20:00:00"),
    ("27-hours", NOW - timedelta(hours=27), "1天前", "2026年12月5日 17:00:00"),
    ("days", NOW - timedelta(days=7, seconds=-1), "6天前", "2026年11月29日 20:00:01"),
    ("week", NOW - timedelta(days=7), "11月29日 20:00", "2026年11月29日 20:00:00"),
    ("month", NOW - timedelta(days=30), "11月6日 20:00", "2026年11月6日 20:00:00"),
    ("year", NOW - timedelta(days=365), "2025年12月6日", "2025年12月6日 20:00:00"),
    ("year-boundary", datetime(2025, 12, 31, 18, 5, tzinfo=UTC),
     "1月1日 02:05", "2026年1月1日 02:05:00"),
    ("previous-year", datetime(2025, 12, 31, 12, 34, 56, tzinfo=UTC),
     "2025年12月31日", "2025年12月31日 20:34:56"),
    ("future", NOW + timedelta(hours=1), "1小时后", "2026年12月6日 21:00:00"),
    ("future-seconds", NOW + timedelta(seconds=20), "刚刚", "2026年12月6日 20:00:20"),
    ("future-minute", NOW + timedelta(minutes=1), "1分钟后", "2026年12月6日 20:01:00"),
    ("future-day", NOW + timedelta(hours=27), "1天后", "2026年12月7日 23:00:00"),
    ("future-week", NOW + timedelta(days=7), "12月13日 20:00", "2026年12月13日 20:00:00"),
    ("future-month", NOW + timedelta(days=30), "2027年1月5日", "2027年1月5日 20:00:00"),
    ("future-year", NOW + timedelta(days=365), "2027年12月6日", "2027年12月6日 20:00:00"),
    ("unknown", None, "2027年12月7日", "2027年12月7日 20:00:00"),
]
# Shift the clock around a real published RSS timestamp, retaining millisecond
# precision at each boundary even though RSS pubDate itself has whole seconds.
TIME_BOUNDARIES = [
    (0, "刚刚"), (1, "刚刚"), (1000, "刚刚"), (59_999, "刚刚"),
    (60_000, "1分钟{suffix}"), (60_001, "1分钟{suffix}"),
    (119_999, "1分钟{suffix}"), (120_000, "2分钟{suffix}"),
    (3_599_999, "59分钟{suffix}"),
    (3_600_000, "1小时{suffix}"), (3_600_001, "1小时{suffix}"),
    (86_399_999, "23小时{suffix}"),
    (86_400_000, "1天{suffix}"), (86_400_001, "1天{suffix}"),
    (604_799_999, "6天{suffix}"),
    (604_800_000, "12月6日 20:00"), (604_800_001, "12月6日 20:00"),
]
INACTIVE_ANCHORS = """
<p><a href="javascript:window.readerUnsafeRan=1">危险脚本</a>
<a href="jav&#x09;ascript:window.readerUnsafeRan=1">混淆脚本</a>
<a href="data:text/html,unsafe">数据协议</a>
<a href="vbscript:msgbox(1)">VB 协议</a>
<a href="file:///etc/passwd">本地文件</a>
<a href="blob:https://source.example.org/fixture">Blob 协议</a>
<a href="">空链接</a><a>缺少链接</a>
<a href="javascript:alert(1)">https://outside.example.org/unsafe-label</a></p>
"""
BODY = """
<p>正文：<a href="https://t.co/fixture">X 帖链接</a>，
<a href="https://outside.example.org/guide?q=1&amp;x=2" target="_self" rel="opener">
普通外链</a>，<a href="/relative">根相对链接</a>，
<a href="../sibling">目录相对链接</a>，<a href="?topic=reader">查询链接</a>，
<a href="#section">片段链接</a>，<a href="//cdn.example.org/info">无协议链接</a>。</p>
<p>直接写在正文里的 URL：https://t.co/plain。
https://outside.example.org/plain?q=1&amp;x=2，
(https://outside.example.org/guide_(intro)).
</p>
""" + INACTIVE_ANCHORS + """
<script>window.readerUnsafeRan=1</script>
<svg onload="window.readerUnsafeRan=1"><a href="javascript:alert(1)">SVG</a></svg>
<p onclick="window.readerUnsafeRan=1" style="position:fixed">安全正文</p>
<pre><code>https://outside.example.org/code</code></pre>
"""
BODY += (
    f'<p>签名链接：{SIGNED_URL}</p>'
    f'<p><a href="{SIGNED_ANCHOR}">{SIGNED_ANCHOR}</a></p>'
    f'<pre><code>{SIGNED_URL}</code></pre>'
    '<video src="https://media.example.org/clip.mp4" width="640" height="360" '
    'autoplay loop muted onplay="window.readerUnsafeRan=1"></video>'
)


def serve(state, host, port):
    import uvicorn

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Artifact, Item, parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    PriceSync.start = lambda self: None

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({"workflows": [{
        "id": "reader-fixes", "title": "阅读回归", "interval": "1d", "keep_latest": 50,
        "sources": [{"url": "https://source.example.org/feeds/source.xml"}],
    }]})
    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "reader-fixes-fixture-only"
    workflow = settings.workflows[0]
    article = Item(
        guid=fixture_guid("links"), title="正文链接与发布时间", published=NOW,
        link="https://source.example.org/news/post", content=BODY,
        summary="", source="Fixture",
        artifacts=[
            Artifact(kind="translation", position="lead", format="html",
                     body='<p>译文：<a href="../translation">译文链接</a> '
                          '<a href="javascript:alert(1)">译文危险链接</a></p>',
                     action="ai_translate", action_index=0),
            Artifact(kind="summary", position="trail", format="text",
                     body="摘要 https://artifact.example.org/summary。",
                     action="ai_summary", action_index=1),
        ],
    )
    # Exercise source ingestion and nh3 as well as legacy stored HTML and artifacts.
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    item = ET.SubElement(channel, "item")
    for tag, value in (
        ("guid", "ingested"), ("title", "从 RSS 抓取的链接"),
        ("link", article.link), ("description", BODY),
    ):
        ET.SubElement(item, tag).text = value
    ingested = parse_feed(
        ET.tostring(rss), workflow.sources[0], str(workflow.sources[0].url),
    )[0].model_copy(update={"guid": fixture_guid("ingested")})
    entries = [
        article, ingested,
        article.model_copy(update={
            "guid": fixture_guid("long"), "title": LONG_TITLE, "artifacts": [],
            "content": "<p>摘要开头：" + LONG_URL + "</p>",
        }),
        article.model_copy(update={
            "guid": fixture_guid("source-fallback"), "title": "没有原文地址时使用来源地址",
            "link": "", "artifacts": [],
            "content": '<p><a href="../fallback">来源兜底链接</a></p>',
        }),
        *[article.model_copy(update={
            "guid": fixture_guid(guid), "title": "时间样本 " + guid,
            "published": published, "content": "<p>固定时钟样本</p>", "artifacts": [],
        }) for guid, published, _, _ in DATES],
    ]
    Store(Database(state / "_pipeline.sqlite3"), workflow.id).ingest(
        workflow.sources[0].key, entries, {}, [], feed_title="链接与布局实验室", fetched_at=FIRST_FETCH,
    )
    uvicorn.run(
        create_app(settings, state, fetcher=FixtureFetcher()),
        host=host, port=port, log_level="warning", proxy_headers=True,
    )


def row(page, guid):
    key = json.dumps(["reader-fixes", fixture_guid(guid)], separators=(",", ":"))
    return page.locator(f".entry[data-entry={json.dumps(key)}]")


def assert_layout(page):
    geometry = page.locator(".entry").evaluate_all("""entries => {
        const rect = el => {
            const r = el.getBoundingClientRect();
            return {left:r.left, right:r.right, width:r.width};
        };
        return entries.map(el => {
            const title = el.querySelector('.entry-title');
            const start = document.createRange();
            start.setStart(title.firstChild, 0);
            start.setEnd(title.firstChild, 1);
            return {row:rect(el), title:rect(title), start:rect(start),
                titleWidth:title.clientWidth, titleScroll:title.scrollWidth,
                excerptWidth:el.querySelector('.entry-excerpt').clientWidth,
                excerptScroll:el.querySelector('.entry-excerpt').scrollWidth};
        });
    }""")
    dimensions = page.evaluate("""() => ({
        width:innerWidth, document:document.documentElement.scrollWidth,
        list:document.querySelector('#timeline-scroll').clientWidth,
        listScroll:document.querySelector('#timeline-scroll').scrollWidth
    })""")
    assert dimensions["document"] <= dimensions["width"], dimensions
    assert dimensions["listScroll"] <= dimensions["list"], dimensions
    for entry in geometry:
        assert 0 <= entry["row"]["left"] < entry["row"]["right"] <= dimensions["width"], entry
        assert entry["row"]["left"] <= entry["start"]["left"], entry
        assert entry["start"]["right"] <= entry["row"]["right"], entry
        assert entry["titleScroll"] <= entry["titleWidth"] + 1, entry
        assert entry["excerptScroll"] <= entry["excerptWidth"] + 1, entry
    return dimensions


def assert_dates(page):
    from playwright.sync_api import expect

    for guid, published, expected, exact in DATES:
        entry = row(page, guid)
        date = entry.locator("time")
        expect(date).to_have_text(expected)
        # Dateless stored items use their first fetch time; malformed browser
        # response dates are still covered independently below.
        shown = published or FIRST_FETCH
        expect(date).to_have_attribute("title", exact)
        expect(date).to_have_attribute(
            "datetime", shown.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )
        entry.click()
        # Continuity shows a short date; the tooltip retains second precision.
        local = shown + timedelta(hours=8)
        short = f"{local.month}/{local.day} {local:%H:%M}"
        expect(page.locator("#article-date")).to_have_text(short)
        expect(page.locator("#article-date")).to_have_attribute("title", exact)
        expect(page.locator("#article-date")).to_have_attribute(
            "datetime", date.get_attribute("datetime"),
        )
        close_reader(page)
        expect(page.locator("#timeline-view")).to_be_visible()


def assert_time_boundaries(page):
    from playwright.sync_api import expect

    date = row(page, "links").locator("time")
    results = []
    for direction, suffix in ((1, "前"), (-1, "后")):
        for age_ms, label in TIME_BOUNDARIES:
            page.clock.set_fixed_time(NOW + timedelta(milliseconds=direction * age_ms))
            refresh(page)
            expected = label.format(suffix=suffix)
            expect(date).to_have_text(expected)
            expect(date).to_have_attribute("title", "2026年12月6日 20:00:00")
            expect(date).to_have_attribute("datetime", "2026-12-06T12:00:00.000Z")
            results.append({"age_ms": direction * age_ms, "label": expected})
    page.clock.set_fixed_time(NOW)
    refresh(page)
    return results


def assert_invalid_date(page):
    from playwright.sync_api import expect

    def malformed_date(route):
        response = route.fetch()
        feed = ET.fromstring(response.body())
        for item in feed.findall("channel/item"):
            if item.findtext("guid") == fixture_guid("links"):
                item.find("pubDate").text = "not-a-date"
        route.fulfill(response=response, body=ET.tostring(feed))

    # Corrupt only this browser response: stored dates and other entries stay valid.
    pattern = "**/feeds/reader-fixes.xml"
    page.route(pattern, malformed_date)
    try:
        refresh(page)
        entry = row(page, "links")
        expect(entry.locator("time")).to_have_text("时间未知")
        expect(entry.locator("time")).to_have_attribute("title", "时间未知")
        expect(entry.locator("time")).to_have_attribute("datetime", "")
        entry.click()
        expect(page.locator("#article-date")).to_have_text("时间未知")
        expect(page.locator("#article-date")).to_have_attribute("title", "时间未知")
        expect(page.locator("#article-date")).to_have_attribute("datetime", "")
        close_reader(page)
        expect(page.locator("#timeline-view")).to_be_visible()
    finally:
        page.unroute(pattern, malformed_date)
        refresh(page)


def inactive_link_styles(content):
    """No-href anchors are ordinary prose; tabIndex alone is not focus evidence."""
    return content.locator("a:not([href])").evaluate_all("""els => els.map(a => ({
        text: a.textContent, color: getComputedStyle(a).color,
        parent_color: getComputedStyle(a.parentElement).color,
        decoration: getComputedStyle(a).textDecorationLine,
        cursor: getComputedStyle(a).cursor,
        parent_cursor: getComputedStyle(a.parentElement).cursor,
        tab_index: a.tabIndex, tabindex_attribute: a.getAttribute('tabindex'),
        role: a.getAttribute('role'), target: a.getAttribute('target'), rel: a.getAttribute('rel'),
    }))""")


def assert_inactive_links(page, context, content):
    styles = inactive_link_styles(content)
    for anchor in styles:
        assert anchor["color"] == anchor["parent_color"], anchor
        assert anchor["decoration"] == "none", anchor
        assert anchor["cursor"] == anchor["parent_cursor"], anchor
        assert anchor["tabindex_attribute"] is None, anchor
        assert anchor["role"] is None, anchor
        assert anchor["target"] is None and anchor["rel"] is None, anchor
    # Record trusted input and inspect both browsing contexts: script/data/blob
    # URLs must neither run nor open a new page, even when clicked directly.
    content.evaluate("""e => {
        window.inactiveLinkClicks = [];
        window.inactiveLinkRecorder = new AbortController();
        e.addEventListener('click', event => {
            const a = event.target.closest('a:not([href])');
            if (a) window.inactiveLinkClicks.push({text:a.textContent, trusted:event.isTrusted});
        }, {capture:true, signal:window.inactiveLinkRecorder.signal});
    }""")
    before = page.url
    pages = len(context.pages)
    dialogs = []

    def dismiss(dialog):
        dialogs.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", dismiss)
    try:
        for anchor in content.locator("a:not([href])").all():
            anchor.click()
            assert page.url == before
            assert len(context.pages) == pages
            assert page.evaluate("window.readerUnsafeRan === undefined")
        clicks = page.evaluate("window.inactiveLinkClicks")
        assert len(clicks) == len(styles), clicks
        assert all(click["trusted"] for click in clicks), clicks
        assert not dialogs, dialogs
    finally:
        page.evaluate("window.inactiveLinkRecorder.abort()")
        page.remove_listener("dialog", dismiss)
    return {"anchors": styles, "clicks": clicks}


def assert_article_link_focus(page):
    # Chromium reports tabIndex=0 for a bare <a> without making it focusable.
    # Walk the real dialog sequence to verify semantics, including mobile's trap.
    page.locator("#back-to-list").focus()
    sequence = []
    for _ in range(80):
        page.keyboard.press("Tab")
        focused = page.evaluate("""() => ({
            id:document.activeElement.id, text:document.activeElement.textContent.trim().slice(0, 90),
            href:document.activeElement.getAttribute('href'),
            inactive:document.activeElement.matches('#article-content a:not([href])'),
            outline:getComputedStyle(document.activeElement).outlineStyle,
        })""")
        sequence.append(focused)
        assert not focused["inactive"], sequence
        if focused["id"] == "back-to-list":
            break
    else:
        raise AssertionError(sequence)
    links = [step for step in sequence if step["href"]]
    assert any(step["text"] == "X 帖链接" for step in links), sequence
    assert all(step["outline"] != "none" for step in links), links
    return sequence


def open_social_link_fixture(page, base, width):
    from playwright.sync_api import expect

    # Reuse the exact dangerous-protocol fixture in social bodies and quotes.
    # Valid links on either side make an accidental inert Tab stop observable.
    controls = ('<a href="https://t.co/fixture">X 帖链接</a> '
                '<a href="javascript:window.readerUnsafeRan=1">无效首链接</a> '
                '<a href="https://outside.example.org/guide">普通外链</a>')
    body = ('<p>' + controls + '</p>' + INACTIVE_ANCHORS
            + '<div class="rsshub-quote"><p>' + controls + '</p>' + INACTIVE_ANCHORS + '</div>'
            + '<p>' + '截断范围以外的正文。' * 80
            + '<a href="https://outside.example.org/hidden">截断后链接</a></p>')
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    item = ET.SubElement(channel, "item")
    for tag, value in (("guid", fixture_guid("social-inactive")), ("title", "安全社交正文"),
                       ("link", "https://x.com/fixture/status/1"), ("description", body)):
        ET.SubElement(item, tag).text = value
    subscription = {"id": "social-inactive", "workflow_id": "social-inactive",
                    "title": "安全社交正文", "view": "social", "status": "ready",
                    "url": base + "/fixtures/social-inactive.xml"}
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": [subscription]}))
    page.route("**/fixtures/social-inactive.xml", lambda route: route.fulfill(
        body=ET.tostring(rss), content_type="application/rss+xml"))
    page.goto(base + "/reader")
    if width < 768:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if width < 768 else "#view-rail"
    page.locator(nav + ' [data-view="social"]').click()
    social_row = page.locator(".social-entry")
    expect(social_row).to_have_count(1)
    page.evaluate("document.fonts.ready")
    return social_row


def assert_social_links(page, context, base, artifacts, width, color):
    from playwright.sync_api import expect

    social_row = open_social_link_fixture(page, base, width)
    expect(social_row.get_by_text("截断后链接", exact=True)).to_have_attribute("tabindex", "-1")
    styles = inactive_link_styles(social_row)
    for anchor in styles:
        assert anchor["color"] == anchor["parent_color"], anchor
        assert anchor["decoration"] == "none", anchor
        assert anchor["tabindex_attribute"] is None, anchor
    first = social_row.locator(".social-body").first.get_by_role("link", name="X 帖链接")
    second = social_row.locator(".social-body").first.get_by_role("link", name="普通外链")
    first.focus()
    page.keyboard.press("Tab")
    expect(second).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(first).to_be_focused()
    with context.expect_page() as opened:
        page.keyboard.press("Enter")
    popup = opened.value
    popup.wait_for_url("https://t.co/fixture", wait_until="domcontentloaded")
    assert popup.evaluate("window.opener === null")
    popup.close()
    social_row.scroll_into_view_if_needed()
    page.screenshot(path=str(artifacts / f"reader-{width}-{color}-social.png"))
    social_row.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-layer")).to_be_visible()
    content = page.locator("#article-content")
    inactive = assert_inactive_links(page, context, content)
    tab_sequence = assert_article_link_focus(page)
    content.get_by_text("无效首链接", exact=True).first.scroll_into_view_if_needed()
    page.screenshot(path=str(artifacts / f"reader-{width}-{color}-social-article.png"))
    return {"preview_anchors": styles, "reader": inactive, "tab_sequence": tab_sequence,
            "valid_keyboard_activation": "passed", "clipped_link_skipped": True}


def assert_translation_links(browser, base, artifacts, width, color):
    from browser_reader_ai import authenticated_context, event, set_mock
    from playwright.sync_api import expect

    # Preprocessed artifacts now appear on demand through the AI translation UI.
    # Use its existing contract-shaped SSE mock; no model or account is contacted.
    context = authenticated_context(browser, width, 1000 if width == 1440 else 900, color)

    def route_request(route):
        if route.request.url.startswith(base + "/"):
            route.fallback()
        else:
            route.fulfill(content_type="text/html", body="Fixture destination")

    context.route("**/*", route_request)
    errors = BrowserErrors(context)
    page = context.new_page()
    page.goto(base + "/reader")
    row(page, "links").click()
    markup = ('<p>译文：<a href="../translation">译文链接</a> '
              '<a href="javascript:alert(1)">译文危险链接</a> '
              '<a href="https://artifact.example.org/summary">摘要链接</a></p>'
              + INACTIVE_ANCHORS + '<script>window.readerUnsafeRan=1</script>')
    set_mock(page, {"parts": [
        event("meta", {"request_id": "fixture-inactive", "cache": "preprocess", "kind": "translation"}),
        event("delta", {"text": markup}),
        event("done", {"artifact_id": "fixture-inactive", "kind": "translation", "language": "zh",
                       "origin": "preprocess", "usage": {"estimated": False}}),
    ]})
    page.locator("#reader-ai").click()
    page.locator("#reader-ai-translation-action").click()
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译完成 · 原文未被改写")
    if width < 768:
        page.locator('button[data-translation-focus="translated"]').click()
    content = page.locator("#reader-ai-result-content")
    expect(content.locator("script")).to_have_count(0)
    inactive = assert_inactive_links(page, context, content)
    first = content.get_by_role("link", name="译文链接", exact=True)
    second = content.get_by_role("link", name="摘要链接", exact=True)
    expect(first).to_have_attribute("href", "https://source.example.org/translation")
    expect(first).to_have_attribute("target", "_blank")
    expect(first).to_have_attribute("rel", "noopener noreferrer")
    first.focus()
    page.keyboard.press("Tab")
    expect(second).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(first).to_be_focused()
    with context.expect_page() as opened:
        page.keyboard.press("Enter")
    popup = opened.value
    popup.wait_for_url("https://source.example.org/translation", wait_until="domcontentloaded")
    assert popup.evaluate("window.opener === null")
    popup.close()
    content.locator("a:not([href])").first.scroll_into_view_if_needed()
    page.screenshot(path=str(artifacts / f"reader-{width}-{color}-translation.png"))
    result = {"inactive_links": inactive, "valid_keyboard_activation": "passed", **errors.result()}
    context.close()
    return result


def assert_links(page, context, ingested=False):
    from playwright.sync_api import expect

    expected_urls = {
        "X 帖链接": "https://t.co/fixture",
        "普通外链": "https://outside.example.org/guide?q=1&x=2",
        "根相对链接": "https://source.example.org/relative",
        "目录相对链接": "https://source.example.org/sibling",
        "查询链接": "https://source.example.org/news/post?topic=reader",
        "片段链接": "https://source.example.org/news/post#section",
        "无协议链接": "https://cdn.example.org/info",
        "https://t.co/plain": "https://t.co/plain",
        "https://outside.example.org/plain?q=1&x=2":
            "https://outside.example.org/plain?q=1&x=2",
        "https://outside.example.org/guide_(intro)":
            "https://outside.example.org/guide_(intro)",
        "https://outside.example.org/story?…#section": SIGNED_URL,
        "https://outside.example.org/linked?…": SIGNED_ANCHOR,
    }
    if ingested:
        # Feedparser already resolves these against the source feed at ingestion.
        # The reader must preserve absolute stored URLs, not rewrite them again.
        expected_urls["查询链接"] = "https://source.example.org/feeds/source.xml?topic=reader"
        expected_urls["片段链接"] = "https://source.example.org/feeds/source.xml#section"
    if page.locator("#article-content strong").count():
        expected_urls.update({
            "译文链接": "https://source.example.org/translation",
            "https://artifact.example.org/summary": "https://artifact.example.org/summary",
        })
    before = page.url
    for label, url in expected_urls.items():
        anchor = page.locator("#article-content").get_by_role("link", name=label, exact=True)
        expect(anchor).to_have_attribute("href", url)
        expect(anchor).to_have_attribute("target", "_blank")
        expect(anchor).to_have_attribute("rel", "noopener noreferrer")
        with context.expect_page() as opened:
            anchor.click()
        popup = opened.value
        popup.wait_for_url(url, wait_until="domcontentloaded")
        expect(popup.locator("body")).to_have_text("Fixture destination")
        assert popup.evaluate("window.opener === null")
        popup.close()
        assert page.url == before
    # Check each raw attribute: href="" would still navigate to the reader itself.
    invalid = page.locator("#article-content a").evaluate_all(
        "els => els.filter(el => !el.hasAttribute('href')).map(el => el.textContent)",
    )
    if not ingested:
        for label in (
            "危险脚本", "混淆脚本", "数据协议", "VB 协议", "本地文件",
            "Blob 协议", "空链接", "缺少链接", "https://outside.example.org/unsafe-label",
        ):
            assert label in invalid, (label, invalid)
    # Both ingested and stored HTML stay harmless after the reader's cleanup.
    assert page.locator("#article-content a[href]").evaluate_all(
        "els => els.every(el => ['http:', 'https:'].includes(new URL(el.href).protocol))",
    )
    content = page.locator("#article-content")
    inactive_links = assert_inactive_links(page, context, content)
    tab_sequence = assert_article_link_focus(page)
    expect(content.locator("script, style, svg, base, iframe, [onclick], [onload]")).to_have_count(0)
    expect(content.locator("pre a, code a, a a")).to_have_count(0)
    expect(content.locator("pre code").last).to_have_text(SIGNED_URL)
    for url in (SIGNED_URL, SIGNED_ANCHOR):
        anchor = content.locator(f'a[href={json.dumps(url)}]')
        expect(anchor).to_have_attribute("title", url)
        assert len(anchor.inner_text()) < 60
    # Ingestion extracts the supported file into a media descriptor. This probe
    # serves synthetic HTML for the external media URL, so verify honest failure
    # and the original link, leaving actual playback to the video fixture suite.
    expect(content.locator(":scope > video, iframe")).to_have_count(0)
    player = content.locator(".reader-video")
    expect(player).to_have_attribute("data-kind", "file")
    expect(player).to_have_attribute("data-provider", "file")
    expect(player.locator(".video-status")).to_contain_text("加载失败")
    expect(player.locator("video")).to_have_count(0)
    expect(player.get_by_role("button", name="重新加载播放器")).to_be_enabled()
    fallback = player.get_by_role("link", name="阅读原文")
    expect(fallback).to_have_attribute("href", "https://source.example.org/news/post")
    expect(fallback).to_have_attribute("target", "_blank")
    expect(fallback).to_have_attribute("rel", "noopener noreferrer")
    assert page.evaluate("window.readerUnsafeRan === undefined")
    assert page.url == before
    return {"urls": expected_urls, "inactive_links": inactive_links, "tab_sequence": tab_sequence}


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (390, 450, 1440):
            for color in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": 1000 if width == 1440 else 900},
                    color_scheme=color, has_touch=width < 1024,
                    timezone_id="Asia/Shanghai", reduced_motion="reduce",
                )
                # Fulfill every external request locally, including new-tab navigations.
                def route_request(route):
                    if route.request.url.startswith(base + "/"):
                        route.continue_()
                    else:
                        route.fulfill(
                            status=200, content_type="text/html",
                            body="<html><body>Fixture destination</body></html>",
                        )

                context.route("**/*", route_request)
                page = context.new_page()
                page.clock.set_fixed_time(NOW)
                errors = BrowserErrors(context)
                page.goto(base + "/healthz")
                page.evaluate("caches.open('rss-reader-shell-20261206.7')")
                page.goto(base + "/reader")
                expect(page.locator(".entry")).to_have_count(len(DATES) + 4)
                layout = assert_layout(page)
                assert_dates(page)
                boundaries = assert_time_boundaries(page)
                assert_invalid_date(page)
                # Date checks may leave the sidebar scrolled; restore it for evidence.
                page.locator("#timeline-scroll").evaluate("el => el.scrollTop = 0")
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifacts / f"reader-{width}-{color}-list.png"))
                row(page, "links").click()
                expect(page.locator("#article-date")).to_have_text("12/6 20:00")
                expect(page.locator("#article-date")).to_have_attribute("title", "2026年12月6日 20:00:00")
                links = assert_links(page, context)
                page.locator("#article-content a:not([href])").first.scroll_into_view_if_needed()
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifacts / f"reader-{width}-{color}-article.png"))
                close_reader(page)
                row(page, "ingested").click()
                ingested_links = assert_links(page, context, ingested=True)
                close_reader(page)
                row(page, "source-fallback").click()
                expect(page.get_by_role("link", name="来源兜底链接")).to_have_attribute(
                    "href", "https://source.example.org/fallback",
                )
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                # Confirm SW activation and that it evicts the previous two-pane cache.
                pwa = page.evaluate("""async () => {
                    const registration = await navigator.serviceWorker.ready;
                    return {worker:registration.active.scriptURL, caches:await caches.keys()};
                }""")
                assert pwa["worker"].endswith("/reader/sw.js?v=" + VERSION), pwa
                assert pwa["caches"] == ["rss-reader-shell-" + VERSION], pwa
                close_reader(page)
                social_links = assert_social_links(page, context, base, artifacts, width, color)
                browser_errors = errors.result()
                translation_links = assert_translation_links(browser, base, artifacts, width, color)
                results.append({
                    "width": width, "color": color, "layout": layout,
                    "date_samples": len(DATES), "links": links, "pwa": pwa,
                    "time_boundaries": boundaries, "invalid_date": "passed",
                    "ingested_links": ingested_links,
                    "social_links": social_links,
                    "translation_links": translation_links,
                    **browser_errors,
                })
                context.close()
        results.append({"chromium": browser.version})
        browser.close()
    (artifacts / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/T-11/local")
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reader-fixes-fixture-") as temporary:
            serve(Path(temporary), args.host, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (args.artifacts / "server.log").open("w") as log:
        process = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), __file__, "--serve", "--port", str(port)],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError((args.artifacts / "server.log").read_text())
                try:
                    with urlopen(base + "/healthz", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("Reader fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
