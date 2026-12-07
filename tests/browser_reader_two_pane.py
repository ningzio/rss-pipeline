"""Exercise the reader in real Chromium against isolated, published RSS fixtures.

Run: ~/agent/browser-venv/bin/python tests/browser_reader_two_pane.py
Use --base-url with an instance of this fixture server in staging.
No production configuration, data, feed requests or AI credentials are used.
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

ROOT = Path(__file__).resolve().parents[1]
ENTRY_COUNT = 27


def serve(state, host, port):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Artifact, Item
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({"workflows": [
        {
            "id": workflow_id, "title": title, "interval": "1d", "keep_latest": 50,
            "sources": [{"url": f"https://fixtures.example.org/{workflow_id}.xml"}],
            **({"token_env": "READER_FIXTURE_FEED_TOKEN"} if protected else {}),
        }
        for workflow_id, title, protected in (
            ("reader-fixture", "技术观察", False),
            ("reader-other", "周末阅读", False),
            ("reader-private", "受保护订阅", True),
            ("reader-empty", "空白工作流", False),
        )
    ]})
    os.environ["RSS_PIPELINE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "reader-fixture-admin-only"
    os.environ["READER_FIXTURE_FEED_TOKEN"] = "reader-fixture-feed-only"
    database = Database(state / "_pipeline.sqlite3")
    published = datetime(2026, 12, 6, 12, tzinfo=UTC)
    for workflow in settings.workflows:
        count = 24 if workflow.id == "reader-fixture" else 3
        if workflow.id == "reader-empty":
            count = 0
        offset = 0 if workflow.id == "reader-fixture" else 24
        entries = [Item(
            guid=f"article-{offset + index}",
            title=("让阅读保持连贯：列表与文章之间" if index == 0 else
                   f"阅读札记 {offset + index + 1:02d}：在信息流中找到值得停留的内容"),
            link=f"https://fixtures.example.org/article-{offset + index}",
            published=published - timedelta(hours=offset + index),
            content=(f"<p>正文 {offset + index + 1:02d}：文章的阅读从这里开始。</p>"
                     + "<p>左侧保留文章列表，右侧阅读正文。切换文章时，继续保持原来的阅读节奏。</p>"
                     * 35),
            summary="", source="Fixture",
            artifacts=[
                Artifact(kind="translation", position="lead", format="html",
                         body="<p>这是双语翻译内容。</p>", action="ai_translate", action_index=0),
                Artifact(kind="summary", position="trail", format="text",
                         body="这是文章的摘要。", action="ai_summary", action_index=1),
            ],
        ) for index in range(count)]
        Store(database, workflow.id).ingest(
            workflow.sources[0].key, entries, {}, [], feed_title="阅读实验室",
        )
    uvicorn.run(
        create_app(settings, state, fetcher=FixtureFetcher()),
        host=host, port=port, log_level="warning", proxy_headers=True,
    )


def assert_artifacts(page):
    from playwright.sync_api import expect

    content = page.locator("#article-content")
    expect(content.locator("strong")).to_have_text(["AI 翻译", "原文", "AI 摘要"])
    text = content.inner_text()
    assert text.index("AI 翻译") < text.index("正文") < text.index("AI 摘要"), text


def check_desktop(page, artifacts, color_scheme):
    from playwright.sync_api import expect

    timeline = page.locator("#timeline-view")
    article = page.locator("#article-view")
    rows = page.locator(".entry")
    selected = page.locator('.entry[aria-current="true"]')
    scroll = page.locator("#timeline-scroll")
    expect(timeline).to_be_visible()
    expect(page.locator("#detail-empty")).to_be_visible()
    expect(article).to_be_hidden()
    expect(page.locator("#unread-summary")).to_have_text("27 篇未读")
    expect(rows.first.locator(".source-workflow")).to_have_text("技术观察")
    expect(rows.first.locator(".source-name")).to_have_text("阅读实验室")
    page.screenshot(path=str(artifacts / f"reader-1440-{color_scheme}-overview.png"))
    # A document-scoped marker and document requests catch accidental page loads,
    # even if Chromium returns to the very same URL.
    page.evaluate("window.readerDocumentMarker = 'same-document'")
    document_requests = []
    page.on("request", lambda request: document_requests.append(request.url)
            if request.is_navigation_request() and request.frame == page.main_frame else None)
    first_title = rows.nth(0).locator(".entry-title").inner_text()
    second_title = rows.nth(1).locator(".entry-title").inner_text()
    third_title = rows.nth(2).locator(".entry-title").inner_text()
    first_key = rows.nth(0).get_attribute("data-entry")
    rows.nth(0).click()
    expect(timeline).to_be_visible()
    expect(article).to_be_visible()
    expect(page.locator("#back-to-list")).to_be_hidden()
    expect(page.locator("#previous-article")).to_be_disabled()
    expect(page.locator("#next-article")).to_be_enabled()
    expect(page.locator("#article-title")).to_have_text(first_title)
    expect(selected).to_have_attribute("data-entry", first_key)
    expect(selected).to_have_class("entry read")
    expect(page.locator("#unread-summary")).to_have_text("26 篇未读")
    assert_artifacts(page)
    left = timeline.bounding_box()
    right = article.bounding_box()
    assert left["width"] == 400 and left["x"] == 0, left
    assert right["x"] == left["x"] + left["width"], (left, right)
    prose = page.locator("#article-content").bounding_box()
    assert 700 <= prose["width"] <= 780, prose
    paper = page.locator(".reading-paper").bounding_box()
    assert abs((paper["x"] + paper["width"] / 2)
               - (right["x"] + right["width"] / 2)) < 10, (paper, right)
    # Changing the second item must retain the actual sidebar DOM nodes, too.
    rows.nth(1).evaluate("node => window.secondReaderRow = node")
    before_url = page.url.split("#")[0]
    rows.nth(1).click()
    expect(page.locator("#article-title")).to_have_text(second_title)
    expect(selected).to_have_attribute("data-entry", rows.nth(1).get_attribute("data-entry"))
    expect(rows.nth(0)).not_to_have_attribute("aria-current", "true")
    expect(rows.nth(1)).to_have_class("entry read")
    expect(page.locator("#unread-summary")).to_have_text("25 篇未读")
    expect(page.locator('[data-feed="*"] .filter-count')).to_have_text("25")
    expect(page.locator('[data-feed="reader-fixture"] .filter-count')).to_have_text("22")
    assert page.evaluate("window.secondReaderRow === document.querySelectorAll('.entry')[1]")
    assert page.evaluate("window.readerDocumentMarker") == "same-document"
    assert page.url.split("#")[0] == before_url
    assert document_requests == [], document_requests
    page.screenshot(path=str(artifacts / f"reader-1440-{color_scheme}-article.png"))
    # Scroll each pane independently; button/keyboard navigation must preserve
    # the sidebar while returning the new article body to its top.
    scroll.evaluate("node => node.scrollTop = 410")
    sidebar_top = scroll.evaluate("node => node.scrollTop")
    assert sidebar_top == 410
    article.evaluate("node => node.scrollTop = 500")
    assert article.evaluate("node => node.scrollTop") == 500
    assert scroll.evaluate("node => node.scrollTop") == sidebar_top
    # The sticky toolbar and filters remain outside the sidebar scroller.
    expect(page.locator("#feed-filters")).to_be_in_viewport()
    expect(page.locator("#unread-summary")).to_be_in_viewport()
    article.evaluate("node => node.scrollTop = 0")
    page.locator("#next-article").click()
    expect(page.locator("#article-title")).to_have_text(third_title)
    assert scroll.evaluate("node => node.scrollTop") == sidebar_top
    assert article.evaluate("node => node.scrollTop") == 0
    # Button focus must not swallow j/k; editable fields must not trigger them.
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_have_text(second_title)
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(third_title)
    assert scroll.evaluate("node => node.scrollTop") == sidebar_top
    page.evaluate("""() => {
        const input = document.createElement('input');
        input.id = 'shortcut-fixture'; document.body.append(input); input.focus();
    }""")
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_have_text(third_title)
    page.locator("#shortcut-fixture").evaluate("node => node.remove()")
    page.locator("#previous-article").click()
    expect(page.locator("#article-title")).to_have_text(second_title)
    assert scroll.evaluate("node => node.scrollTop") == sidebar_top
    # Selecting another visible row also preserves its current list position.
    visible_row = rows.nth(5)
    visible_row.click()
    assert scroll.evaluate("node => node.scrollTop") == sidebar_top
    # Reload follows the deep link and keeps previously read entries in storage.
    selected_key = selected.get_attribute("data-entry")
    page.reload()
    expect(rows).to_have_count(ENTRY_COUNT)
    expect(selected).to_have_attribute("data-entry", selected_key)
    expect(rows.nth(0)).to_have_class("entry read")
    expect(rows.nth(1)).to_have_class("entry read")
    expect(rows.nth(2)).to_have_class("entry read")
    expect(page.locator("#unread-summary")).to_have_text("23 篇未读")
    # Filtered navigation follows the left-hand order and stops at both ends.
    page.locator('[data-feed="reader-other"]').click()
    expect(rows).to_have_count(3)
    expect(page.locator("#detail-empty")).to_be_visible()
    expect(article).to_be_hidden()
    rows.nth(0).click()
    expect(page.locator("#previous-article")).to_be_disabled()
    for index in (1, 2):
        expected = rows.nth(index).locator(".entry-title").inner_text()
        page.locator("#next-article").click()
        expect(page.locator("#article-title")).to_have_text(expected)
    expect(page.locator("#next-article")).to_be_disabled()
    page.keyboard.press("j")
    expect(selected).to_have_attribute("data-entry", rows.last.get_attribute("data-entry"))
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    page.locator('[data-feed="reader-fixture"]').click()
    expect(rows).to_have_count(24)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator(".entry.unread")).to_have_count(0)
    expect(page.locator("#mark-workflow-read")).to_be_hidden()
    page.locator('[data-feed="reader-empty"]').click()
    expect(rows).to_have_count(0)
    expect(page.locator("#empty-state")).to_be_visible()
    expect(page.locator("#detail-empty")).to_be_visible()
    page.locator('[data-feed="reader-private"]').click()
    expect(rows).to_have_count(0)
    expect(page.locator("#empty-state")).to_be_visible()
    page.locator('[data-feed="*"]').click()
    expect(rows).to_have_count(ENTRY_COUNT)
    rows.nth(0).click()
    title = page.locator("#article-title").inner_text()
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_have_attribute("aria-busy", "false")
    expect(page.locator("#article-title")).to_have_text(title)
    expect(selected).to_have_attribute("data-entry", first_key)
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    # Cross the exact breakpoint with an article open, without a reload.
    page.set_viewport_size({"width": 1024, "height": 900})
    expect(timeline).to_be_visible()
    expect(article).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1023, "height": 900})
    expect(timeline).to_be_hidden()
    expect(article).to_be_visible()
    page.locator("#back-to-list").click()
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    page.set_viewport_size({"width": 1440, "height": 1000})
    expect(page.locator("#detail-empty")).to_be_visible()
    page.goto(page.url.split("#")[0] + "#entry=%E0%A4%A")
    expect(rows).to_have_count(ENTRY_COUNT)
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    return {"same_document_switch": True, "independent_scroll": True,
            "persistent_read_state": True, "filtered_navigation": True,
            "bulk_read": True, "empty_and_protected_feeds": True,
            "keyboard_and_editable_guard": True, "responsive_breakpoint": [1023, 1024]}


def check_mobile(page, artifacts, color_scheme):
    from playwright.sync_api import expect

    rows = page.locator(".entry")
    timeline = page.locator("#timeline-view")
    article = page.locator("#article-view")
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    expect(page.locator("#detail-empty")).to_be_hidden()
    page.screenshot(path=str(artifacts / f"reader-390-{color_scheme}-list.png"), full_page=True)
    page.locator('[data-feed="reader-other"]').click()
    expect(rows).to_have_count(3)
    title = rows.nth(1).locator(".entry-title").inner_text()
    rows.nth(1).click()
    expect(timeline).to_be_hidden()
    expect(article).to_be_visible()
    expect(page.locator(".article-switcher")).to_be_visible()
    expect(page.locator("#article-title")).to_have_text(title)
    assert_artifacts(page)
    back = page.locator("#back-to-list")
    expect(back).to_be_visible()
    # Preserve the previous fix using rendered coordinates, including transforms.
    points = back.locator("svg path").evaluate("""path => {
        const matrix = path.getScreenCTM();
        const point = at => path.getPointAtLength(at).matrixTransform(matrix);
        return [point(0).x, point(Math.hypot(5.5, 5.5)).x, point(path.getTotalLength()).x];
    }""")
    assert points[1] < points[0] and points[1] < points[2], points
    page.screenshot(path=str(artifacts / f"reader-390-{color_scheme}-article.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    article_url = page.url
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(title)
    back.click()
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    expect(rows).to_have_count(3)
    expect(rows.nth(1)).to_have_class("entry read")
    expect(page.locator("#unread-summary")).to_have_text("2 篇未读")
    rows.nth(0).click()
    page.go_back()
    expect(timeline).to_be_visible()
    page.go_forward()
    expect(article).to_be_visible()
    back.click()
    expect(timeline).to_be_visible()
    # A new document at the article URL has no in-app history state.
    page.goto(article_url)
    expect(article).to_be_visible()
    expect(page.locator("#article-title")).to_have_text(title)
    back.click()
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    assert "#entry=" not in page.url
    expect(page.locator(".entry.read")).to_have_count(2)
    return {"single_pane": True, "back_arrow_left": True, "back_and_direct_link": True,
            "browser_history": True, "filter_and_read_state": True}


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for color_scheme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=color_scheme,
                    has_touch=width == 390, reduced_motion="reduce",
                )
                page = context.new_page()
                errors = []
                requests = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                def on_console(message):
                    if message.type != "error":
                        return
                    # The intentionally protected subscription returns 404 and
                    # is skipped; every other console error is a failure.
                    if (message.location.get("url") == base + "/feeds/reader-private.xml"
                            and "404" in message.text):
                        return
                    errors.append(message.text)

                page.on("console", on_console)
                page.on("request", lambda request: requests.append(request.url))
                response = page.goto(base + "/reader")
                assert "reader-fixture-admin-only" not in response.text()
                assert "reader-fixture-feed-only" not in response.text()
                expect(page.locator(".entry")).to_have_count(ENTRY_COUNT)
                expect(page.locator("#sync-status")).to_have_text("部分订阅未能读取")
                result = (check_desktop if width == 1440 else check_mobile)(
                    page, artifacts, color_scheme,
                )
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors, errors
                assert all("token=" not in url and "/admin" not in url for url in requests)
                assert all(url.startswith(base + "/") for url in requests), requests
                # Actual PWA activation and shell resources use the new version.
                pwa = page.evaluate("""async () => {
                    const registration = await navigator.serviceWorker.ready;
                    const cache = await caches.open('rss-reader-shell-20261207.3');
                    return {worker: registration.active.scriptURL,
                            keys: await caches.keys(),
                            urls: (await cache.keys()).map(request => request.url)};
                }""")
                assert pwa["worker"].endswith("/reader/sw.js?v=20261207.3"), pwa
                assert pwa["keys"] == ["rss-reader-shell-20261207.3"], pwa
                assert any("manifest.webmanifest?v=20261207.3" in url for url in pwa["urls"])
                results.append({"viewport": [width, height], "color_scheme": color_scheme,
                                "console_errors": errors, "pwa": pwa, **result})
                context.close()
        results.append({"chromium": browser.version})
        browser.close()
    output = json.dumps(results, ensure_ascii=False, indent=2)
    (artifacts / "results.json").write_text(output)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/reader-two-pane")
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reader-two-pane-fixture-") as temporary:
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
