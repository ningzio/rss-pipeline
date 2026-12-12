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
VERSION = "20261212.002"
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
<p><a href="javascript:window.readerUnsafeRan=1">危险脚本</a>
<a href="jav&#x09;ascript:window.readerUnsafeRan=1">混淆脚本</a>
<a href="data:text/html,unsafe">数据协议</a>
<a href="vbscript:msgbox(1)">VB 协议</a>
<a href="file:///etc/passwd">本地文件</a>
<a href="blob:https://source.example.org/fixture">Blob 协议</a>
<a href="">空链接</a><a>缺少链接</a>
<a href="javascript:alert(1)">https://outside.example.org/unsafe-label</a></p>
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
    # The current theme colors all anchors. Preserve the safety assertion by
    # exercising an inert unsafe link and checking the document and URL directly.
    content = page.locator("#article-content")
    unsafe = content.locator("a:not([href])").filter(has_text="危险脚本").first
    if unsafe.count():
        unsafe.click()
        assert page.url == before
        assert page.evaluate("window.readerUnsafeRan === undefined")
    content = page.locator("#article-content")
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
    return expected_urls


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
                inert_links = page.locator("#article-content").evaluate("""e => ({
                  issue: 'T-448', body_color: getComputedStyle(e).color,
                  anchors: [...e.querySelectorAll('a:not([href])')].map(a => ({
                    color: getComputedStyle(a).color, tab_index: a.tabIndex
                  }))
                })""")
                page.locator("#article-view").evaluate("el => el.scrollTop = 0")
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifacts / f"reader-{width}-{color}-article.png"))
                close_reader(page)
                row(page, "ingested").click()
                assert_links(page, context, ingested=True)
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
                browser_errors = errors.result()
                results.append({
                    "width": width, "color": color, "layout": layout,
                    "date_samples": len(DATES), "links": links, "pwa": pwa,
                    "time_boundaries": boundaries, "invalid_date": "passed",
                    "known_issue_measurements": [inert_links],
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
