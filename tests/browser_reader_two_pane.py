"""Exercise the responsive reader in Chromium against isolated, published RSS fixtures.

Run: ~/agent/browser-venv/bin/python tests/browser_reader_two_pane.py
Use --base-url with an instance of this fixture server in staging.
No production configuration, data, feed requests or AI credentials are used.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from browser_reader_controls import (
    BrowserErrors,
    choose_source,
    close_reader,
    open_sources,
    refresh,
)
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
ENTRY_COUNT = 27
WORKFLOWS = (
    ("reader-fixture", "技术观察", False),
    ("reader-other", "周末阅读", False),
    ("reader-private", "受保护订阅", True),
    ("reader-empty", "空白工作流", False),
)


def serve(state, host, port):
    import uvicorn

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Artifact, Item
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    PriceSync.start = lambda self: None

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({"workflows": [
        {
            "id": workflow_id, "title": title, "interval": "1d", "keep_latest": 50,
            "sources": [{"url": f"https://fixtures.example.org/{workflow_id}.xml"}],
            **({"token_env": "READER_FIXTURE_FEED_TOKEN"} if protected else {}),
        }
        for workflow_id, title, protected in WORKFLOWS
    ], "subscriptions": [
        {"id": workflow_id, "workflow_id": workflow_id, "title": title,
         "view": "article", "kind": "aggregation"}
        for workflow_id, title, _ in WORKFLOWS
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
            guid=fixture_guid(f"article-{offset + index}"),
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
    # Publishing now keeps the original body and supplemental artifacts separate.
    expect(content.locator(".content-label")).to_have_count(0)
    expect(content).to_contain_text("正文")
    expect(content).not_to_contain_text("这是双语翻译内容")
    expect(content).not_to_contain_text("这是文章的摘要")


def source_filter(page, title):
    return page.locator("#feed-filters .source-row").filter(
        has=page.get_by_text(title, exact=True),
    )


def expect_list(page):
    from playwright.sync_api import expect

    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator("#timeline-view")).to_be_visible()
    expect(page.locator("#timeline-view")).to_have_js_property("inert", False)
    expect(page.locator("#shell-root")).to_have_js_property("inert", False)


def expect_reader(page):
    from playwright.sync_api import expect

    layer = page.locator("#reader-layer")
    expect(layer).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#article-view")).to_be_visible()
    expect(layer).to_have_attribute("aria-modal", "true")
    assert layer.evaluate("e => e.matches(':modal')")
    expect(page.locator("#timeline-view")).to_have_js_property("inert", True)
    expect(page.locator("#shell-root")).to_have_js_property("inert", True)
    expect(page.locator("#previous-article, #next-article, .article-switcher")).to_have_count(0)


def settle_list(page):
    # Continuity keeps list metadata present; scrolling changes the outer header.
    page.wait_for_function("""() => new Promise(resolve => {
      const s = document.querySelector('#timeline-scroll'), top = s.scrollTop;
      requestAnimationFrame(() => resolve(s.scrollTop === top));
    })""")


def collect_errors(page, base):
    return BrowserErrors(page.context, http=(("/feeds/reader-private.xml", 404),))


def check_desktop(page, artifacts, color_scheme):
    from playwright.sync_api import expect

    layer = page.locator("#reader-layer")
    article = page.locator("#article-view")
    rows = page.locator(".entry")
    selected = page.locator('.entry[aria-current="true"]')
    scroll = page.locator("#timeline-scroll")
    navigation = page.locator("#workflow-navigation")
    all_filter = source_filter(page, "全部")
    base_url = page.url
    expect_list(page)
    expect(page.locator("#unread-summary")).to_have_text("27 篇未读")
    expect(all_filter).to_have_attribute("aria-label", "全部，27 篇未读")
    expect(all_filter.locator(".filter-count")).to_have_text("27")
    # Source controls now live in a real inline index, not a persistent sidebar.
    panel = open_sources(page)
    buttons = panel.locator(".continuity-source-row")
    expect(buttons).to_have_count(5)
    filter_boxes = [tab.bounding_box() for tab in buttons.all()]
    assert all(box["height"] >= 44 for box in filter_boxes), filter_boxes
    assert all(a["y"] + a["height"] <= b["y"] for a, b in
               zip(filter_boxes, filter_boxes[1:])), filter_boxes
    panel.get_by_role("button").filter(has_text="全部来源").click()
    expect(rows.first.locator(".entry-source-label")).to_have_text("阅读实验室")
    page.screenshot(path=str(artifacts / f"reader-1440-{color_scheme}-overview.png"))
    # A document marker and main-frame requests catch accidental page loads even
    # as the current reader updates the canonical article path.
    page.evaluate("window.readerDocumentMarker = 'same-document'")
    document_requests = []
    page.on("request", lambda request: document_requests.append(request.url)
            if request.is_navigation_request() and request.frame == page.main_frame else None)
    titles = rows.locator(".entry-title").all_inner_texts()
    first_key = rows.first.get_attribute("data-entry")
    rows.first.click()
    expect_reader(page)
    expect(page.locator("#back-to-list")).to_be_visible()
    expect(page.locator("#reader-tools")).to_be_visible()
    expect(page.locator("#article-title")).to_have_text(titles[0])
    expect(selected).to_have_attribute("data-entry", first_key)
    expect(selected).to_have_class(re.compile(r"\bread\b"))
    expect(page.locator("#unread-summary")).to_have_text("26 篇未读")
    assert_artifacts(page)
    # Continuity uses a full viewport modal on desktop as well as mobile.
    panel = layer.bounding_box()
    assert panel == {"x": 0, "y": 0, "width": 1440, "height": 1000}, panel
    paper = page.locator(".reader-article").bounding_box()
    assert paper["width"] == 720, paper
    assert abs(paper["x"] + paper["width"] / 2 - 720) < 1, paper
    expect(navigation).to_be_hidden()
    expect(page.locator("#shell-root")).to_have_js_property("inert", True)
    # Background list rows are inert. j/k switches articles without replacing
    # those nodes or losing their unread state.
    rows.nth(1).evaluate("node => window.secondReaderRow = node")
    first_url = page.url
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(titles[1])
    expect(selected).to_have_attribute("data-entry", rows.nth(1).get_attribute("data-entry"))
    expect(rows.first).not_to_have_attribute("aria-current", "true")
    expect(rows.nth(1)).to_have_class(re.compile(r"\bread\b"))
    expect(page.locator("#unread-summary")).to_have_text("25 篇未读")
    expect(all_filter.locator(".filter-count")).to_have_text("25")
    expect(source_filter(page, "技术观察").locator(".filter-count")).to_have_text("22")
    assert page.evaluate("window.secondReaderRow === document.querySelectorAll('.entry')[1]")
    assert page.evaluate("window.readerDocumentMarker") == "same-document"
    assert page.url != first_url and "/reader/feeds/reader-fixture/entries/" in page.url
    assert document_requests == [], document_requests
    page.screenshot(path=str(artifacts / f"reader-1440-{color_scheme}-article.png"))
    close_reader(page)
    expect_list(page)
    expect(scroll).to_have_js_property("scrollTop", 0)
    expect(rows.first).to_be_focused()

    # Capture an actual list position before opening its covering reader panel.
    scroll.evaluate("node => node.scrollTop = 410")
    settle_list(page)
    target = rows.nth(3)
    target.scroll_into_view_if_needed()
    list_top = scroll.evaluate("node => node.scrollTop")
    row_top = target.bounding_box()["y"]
    target_key = target.get_attribute("data-entry")
    assert list_top > 0
    target.click()
    expect_reader(page)
    assert page.evaluate("history.state.list.listTop") == list_top
    article.evaluate("node => node.scrollTop = 500")
    expect(article).to_have_js_property("scrollTop", 500)
    expect(scroll).to_have_js_property("scrollTop", list_top)
    # Current reading tools still allow keyboard navigation; editable controls
    # must never trigger it. A new article starts at the top of its own scroller.
    page.locator("#share-article").focus()
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_have_text(titles[2])
    expect(article).to_have_js_property("scrollTop", 0)
    expect(scroll).to_have_js_property("scrollTop", list_top)
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(titles[3])
    page.evaluate("""() => {
        const input = document.createElement('input');
        input.id = 'shortcut-fixture'; document.getElementById('reader-layer').append(input);
        input.focus();
    }""")
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_have_text(titles[3])
    page.locator("#shortcut-fixture").evaluate("node => node.remove()")
    assert_artifacts(page)
    expect(page.locator("#article-content")).to_contain_text("正文 04")
    article.evaluate("node => node.scrollTop = 500")
    page.wait_for_function("() => history.state.readTop === 500")
    # The fully loaded list must restore its exact position and focus.
    close_reader(page)
    expect(scroll).to_have_js_property("scrollTop", list_top)
    assert abs(target.bounding_box()["y"] - row_top) < 1
    expect(target).to_be_focused()
    target.click()
    article.evaluate("node => node.scrollTop = 500")
    page.wait_for_function("() => history.state.readTop === 500")
    # Reload restores the canonical deep link, body position and read state.
    article_url = page.url
    page.reload()
    # A cold canonical route fetches its target feed; other feeds load on return.
    expect(rows).to_have_count(24)
    expect_reader(page)
    assert page.url == article_url
    expect(selected).to_have_attribute("data-entry", target_key)
    expect(article).to_have_js_property("scrollTop", 500)
    for row in rows.all()[:4]:
        expect(row).to_have_class(re.compile(r"\bread\b"))
    expect(page.locator("#unread-summary")).to_have_text("23 篇未读")
    close_reader(page)
    expect_list(page)
    expect(rows).to_have_count(ENTRY_COUNT)
    expect(page.locator("#refresh")).to_be_enabled()
    settle_list(page)
    # Cold return restores the saved visible row after independent sources and
    # the protected-source warning arrive, just like a fully loaded list.
    cold_return = {"expected_scroll": list_top,
                   "actual_scroll": scroll.evaluate("e => e.scrollTop"),
                   "expected_row_y": row_top, "actual_row_y": target.bounding_box()["y"]}
    assert cold_return["actual_scroll"] == list_top, cold_return
    assert abs(cold_return["actual_row_y"] - row_top) < 1, cold_return
    assert page.evaluate("history.state.list.listTop") == list_top
    assert page.evaluate("history.state.list.focusKey") == target_key
    expect(target).to_be_in_viewport()
    expect(target).to_be_focused()
    expect(target).to_have_class(re.compile(r"\bread\b"))
    list_top = scroll.evaluate("e => e.scrollTop")
    row_top = target.bounding_box()["y"]
    target.click()
    expect_reader(page)
    for method in ("close", "escape", "back"):
        if method == "close":
            close_reader(page)
        elif method == "escape":
            page.keyboard.press("Escape")
        else:
            page.go_back()
        expect_list(page)
        assert page.url == base_url
        expect(rows).to_have_count(ENTRY_COUNT)
        expect(scroll).to_have_js_property("scrollTop", list_top)
        assert abs(target.bounding_box()["y"] - row_top) < 1, method
        expect(target).to_be_focused()
        expect(target).to_have_class(re.compile(r"\bread\b"))
        if method != "back":
            target.click()
            expect_reader(page)
    page.go_forward()
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(titles[3])
    expect(scroll).to_have_js_property("scrollTop", list_top)

    # Source selection is available after returning from the modal reader.
    close_reader(page)
    other = source_filter(page, "周末阅读")
    choose_source(page, "周末阅读")
    expect_list(page)
    expect(other).to_have_attribute("aria-pressed", "true")
    expect(all_filter).to_have_attribute("aria-pressed", "false")
    expect(rows).to_have_count(3)
    rows.first.click()
    first_other_key = rows.first.get_attribute("data-entry")
    page.keyboard.press("k")
    expect(selected).to_have_attribute("data-entry", first_other_key)
    for index in (1, 2):
        title = rows.nth(index).locator(".entry-title").inner_text()
        page.keyboard.press("j")
        expect(page.locator("#article-title")).to_have_text(title)
    page.keyboard.press("j")
    expect(selected).to_have_attribute("data-entry", rows.last.get_attribute("data-entry"))
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    if page.locator("#reader-layer").is_visible():
        close_reader(page)
    choose_source(page, "技术观察")
    expect_list(page)
    expect(rows).to_have_count(24)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator(".entry.unread")).to_have_count(0)
    expect(page.locator("#mark-workflow-read")).to_be_hidden()
    for title in ("空白工作流", "受保护订阅"):
        choose_source(page, title)
        expect(rows).to_have_count(0)
        expect(page.locator("#empty-state")).to_be_visible()
        expect_list(page)
    choose_source(page, "全部来源")
    expect(rows).to_have_count(ENTRY_COUNT)
    # Refresh is a list action; it remains inaccessible under the reader panel.
    refresh(page)
    expect(rows).to_have_count(ENTRY_COUNT)
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    rows.first.click()
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(titles[0])
    expect(selected).to_have_attribute("data-entry", first_key)
    article.evaluate("node => node.scrollTop = 500")
    page.wait_for_function("() => history.state.readTop === 500")
    article_url = page.url
    # Resizing preserves the same full viewport modal and reading position.
    for width in (1200, 1199, 1024, 768, 767, 390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        expect_reader(page)
        expect(selected).to_have_attribute("data-entry", first_key)
        expect(article).to_have_js_property("scrollTop", 500)
        assert page.url == article_url
        panel = layer.bounding_box()
        assert panel["x"] == 0 and panel["width"] == width, panel
        assert panel["y"] == 0 and panel["height"] == 900, panel
        expect(navigation).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width in (1200, 1199, 768, 767):
            page.screenshot(path=str(artifacts / f"reader-{width}-{color_scheme}-article.png"))
    page.set_viewport_size({"width": 767, "height": 900})
    page.locator("#back-to-list").click()
    expect_list(page)
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.goto(base_url + "#entry=%E0%A4%A")
    expect(rows).to_have_count(ENTRY_COUNT)
    expect_list(page)
    expect(page.locator("#reader-notice")).to_be_visible()
    assert page.url == base_url
    return {"same_document_switch": True, "independent_scroll": True,
            "persistent_read_state": True, "filtered_keyboard_navigation": True,
            "bulk_read": True, "empty_and_protected_feeds": True,
            "total_and_unread_counts": True, "vertical_source_navigation": True,
            "keyboard_and_editable_guard": True, "full_viewport_modal": True,
            "stable_list_close_escape_and_back_restore_scroll_and_focus": True,
            "cold_reload_return_restoration": cold_return, "reload_and_forward": True,
            "responsive_breakpoints": [390, 767, 768, 1024, 1199, 1200, 1440]}


def check_mobile(page, artifacts, color_scheme):
    from playwright.sync_api import expect

    rows = page.locator(".entry")
    article = page.locator("#article-view")
    scroll = page.locator("#timeline-scroll")
    base_url = page.url
    expect_list(page)
    page.screenshot(path=str(artifacts / f"reader-390-{color_scheme}-list.png"), full_page=True)
    if page.locator("#reader-layer").is_visible():
        close_reader(page)
    choose_source(page, "技术观察")
    expect(rows).to_have_count(24)
    target = rows.nth(8)
    target.scroll_into_view_if_needed()
    settle_list(page)
    list_top = scroll.evaluate("e => e.scrollTop")
    assert list_top > 0
    title = target.locator(".entry-title").inner_text()
    key = target.get_attribute("data-entry")
    target.click()
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(title)
    assert_artifacts(page)
    expect(page.locator("#article-content")).to_contain_text("正文 09")
    back = page.locator("#back-to-list")
    expect(back).to_be_visible()
    # Check the return arrow in rendered coordinates, including transforms.
    points = back.locator("svg path").evaluate("""path => {
        const matrix = path.getScreenCTM();
        const point = at => path.getPointAtLength(at).matrixTransform(matrix);
        return [point(0).x, point(Math.hypot(6, 6)).x, point(path.getTotalLength()).x];
    }""")
    assert points[1] < points[0] and points[1] < points[2], points
    page.screenshot(path=str(artifacts / f"reader-390-{color_scheme}-article.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(title)
    article.evaluate("e => e.scrollTop = 500")
    page.wait_for_function("() => history.state.readTop === 500")
    page.reload()
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(title)
    expect(article).to_have_js_property("scrollTop", 500)
    close_reader(page)
    expect_list(page)
    expect(scroll).to_have_js_property("scrollTop", list_top)
    expect(rows).to_have_count(24)
    expect(target).to_have_attribute("data-entry", key)
    expect(target).to_be_focused()
    expect(target).to_have_class(re.compile(r"\bread\b"))
    expect(page.locator("#unread-summary")).to_have_text("23 篇未读")
    target.click()
    article.evaluate("e => e.scrollTop = 500")
    page.wait_for_function("() => history.state.readTop === 500")
    page.go_back()
    expect_list(page)
    expect(scroll).to_have_js_property("scrollTop", list_top)
    page.go_forward()
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(title)
    expect(article).to_have_js_property("scrollTop", 500)
    close_reader(page)
    expect_list(page)
    expect(scroll).to_have_js_property("scrollTop", list_top)

    scroll.evaluate("e => e.scrollTop = 0")
    choose_source(page, "周末阅读")
    expect(rows).to_have_count(3)
    title = rows.nth(1).locator(".entry-title").inner_text()
    rows.nth(1).click()
    expect_reader(page)
    article_url = page.url
    close_reader(page)
    expect_list(page)
    expect(rows).to_have_count(3)
    expect(page.locator("#unread-summary")).to_have_text("2 篇未读")
    # A cold canonical link starts in the article's view with all sources; its
    # return path is the directory rather than the previous document's filter.
    page.goto(article_url)
    expect_reader(page)
    expect(page.locator("#article-title")).to_have_text(title)
    assert_artifacts(page)
    expect(page.locator("#article-content")).to_contain_text("正文 26")
    close_reader(page)
    expect_list(page)
    assert page.url == base_url
    expect(rows).to_have_count(ENTRY_COUNT)
    expect(source_filter(page, "全部")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry.read")).to_have_count(2)
    return {"modal_reader": True, "back_arrow_left": True, "back_and_direct_link": True,
            "browser_history": True, "body_and_list_scroll_restored": True,
            "filter_and_read_state": True}


def check_sidebar_scroll(browser, base, artifacts):
    from playwright.sync_api import expect

    context = browser.new_context(viewport={"width": 1440, "height": 900},
                                  service_workers="block", reduced_motion="reduce")
    page = context.new_page()
    errors = collect_errors(page, base)

    def directory(route):
        directory = route.fetch().json()
        directory["subscriptions"].extend([
            {"id": f"overflow-{index}", "workflow_id": f"overflow-{index}",
             "title": f"延伸阅读 {index + 1}：城市、建筑与公共空间研究札记",
             "view": "article", "kind": "aggregation", "status": "ready",
             "url": f"{base}/feeds/overflow-{index}.xml"}
            for index in range(30)
        ])
        route.fulfill(json=directory)

    page.route("**/reader/api/subscriptions", directory)
    page.route("**/feeds/overflow-*.xml", lambda route: route.fulfill(
        body="<rss><channel><title>空白测试工作流</title></channel></rss>",
        content_type="application/rss+xml",
    ))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".source-row")).to_have_count(35)
    expect(page.locator(".entry")).to_have_count(ENTRY_COUNT)
    timeline = page.locator("#timeline-scroll")
    panel = open_sources(page)
    sources = panel.locator(".continuity-source-row")
    expect(sources).to_have_count(35)
    panel.get_by_role("button").filter(has_text="全部来源").click()
    target = page.locator(".entry").nth(3)
    target.scroll_into_view_if_needed()
    list_top = timeline.evaluate("e => e.scrollTop")
    target.click()
    expect_reader(page)
    page.locator("#article-view").evaluate("e => e.scrollTop = 400")
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(
        page.locator(".entry").nth(4).locator(".entry-title").inner_text(),
    )
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", 0)
    expect(timeline).to_have_js_property("scrollTop", list_top)
    close_reader(page)
    panel = open_sources(page)
    timeline.hover()
    page.mouse.wheel(0, 900)
    page.wait_for_function("() => document.querySelector('#timeline-scroll').scrollTop > 100")
    assert page.evaluate("scrollY") == 0
    assert timeline.evaluate("e => e.scrollWidth <= e.clientWidth")
    page.screenshot(path=str(artifacts / "reader-1440-scrollable-source-index.png"))
    last = sources.filter(has_text="延伸阅读 30：")
    last.click()
    expect(page.locator("#empty-state")).to_be_visible()
    expect_list(page)
    expect(page.locator("#source-picker-name")).to_contain_text("延伸阅读 30")
    choose_source(page, "全部来源")
    refreshed = "<rss><channel><title>刷新测试</title>" + "".join(
        f"<item><guid>{fixture_guid(f'refreshed-{index}')}</guid>"
        f"<title>刷新文章 {index + 1}</title></item>"
        for index in range(4)
    ) + "</channel></rss>"
    page.route("**/feeds/reader-other.xml", lambda route: route.fulfill(
        body=refreshed, content_type="application/rss+xml",
    ))

    def refreshed_counts(route):
        # Source totals come from the count API, independently of the XML list.
        response = route.fetch()
        data = response.json()
        entries = [item for item in data["views"]["article"]["entries"]
                   if item["feed_id"] != "reader-other"]
        entries.extend({"feed_id": "reader-other", "guid": fixture_guid(f"refreshed-{index}"),
                        "read": False} for index in range(4))
        data["views"]["article"] = {
            "entries": entries, "total": len(entries),
            "unread": sum(not item["read"] for item in entries),
        }
        route.fulfill(response=response, json=data)

    page.route("**/reader/api/view-counts", refreshed_counts)
    refresh(page)
    expect(page.locator(".entry")).to_have_count(28)
    panel = open_sources(page)
    other = sources.filter(has_text="周末阅读")
    expect(other.locator(".source-index-detail")).to_have_text("4 篇文章")
    expect(other.locator(".source-index-count b")).to_have_text("4")
    other.click()
    expect(page.locator(".entry")).to_have_count(4)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry.unread")).to_have_count(0)
    panel = open_sources(page)
    expect(sources.filter(has_text="周末阅读").locator(".source-index-count b")).to_have_text("0")
    expect(sources.filter(has_text="周末阅读").locator(".source-index-detail")).to_have_text("4 篇文章")
    result = {"many_subscriptions": 34, "long_names_fit": True,
              "source_index_mouse_wheel_scroll": True, "reader_preserves_list_scroll": True,
              "refresh_updates_totals": True, "bulk_read_preserves_totals": True,
              "last_source_reachable": True, **errors.result()}
    context.close()
    return result


def check_article_sharing(browser, base, artifacts):
    from playwright.sync_api import expect

    results = []

    def replace_original_link(route, url):
        response = route.fetch()
        route.fulfill(response=response, body=response.text().replace(
            "https://fixtures.example.org/article-0", url.replace("&", "&amp;"),
        ))

    share_context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True,
        service_workers="block",
    )
    share_page = share_context.new_page()
    signed_url = "https://fixtures.example.org/article-0?signature=fixture%2Bvalue&source=rss#part"
    share_page.route("**/feeds/reader-fixture.xml", lambda route: replace_original_link(
        route, signed_url,
    ))
    share_errors = collect_errors(share_page, base)
    share_page.add_init_script("""
        window.readerShareCalls = [];
        Object.defineProperty(Navigator.prototype, "share", {
            configurable: true,
            writable: true,
            value: async data => {
                window.readerShareActivation = navigator.userActivation.isActive;
                window.readerShareCalls.push(data);
            },
        });
    """)
    share_page.goto(base + "/reader")
    expect(share_page.locator(".entry").first).to_be_visible()
    share_page.locator(".entry").first.click()
    share_button = share_page.locator("#share-article")
    expect(share_button).to_be_visible()
    original_url = share_page.locator("#original-link").get_attribute("href")
    assert original_url == signed_url
    reader_url = share_page.url
    unread_before_share = share_page.locator("#unread-summary").inner_text()
    share_button.click()
    expect(share_page.locator("#share-toast")).to_be_hidden()
    share_data = share_page.evaluate("window.readerShareCalls[0]")
    assert share_data == {
        "title": share_page.locator("#article-title").inner_text(),
        "url": original_url,
    }, share_data
    assert "#entry=" not in share_data["url"]
    assert share_page.evaluate("window.readerShareActivation") is True
    assert share_page.url == reader_url
    expect(share_page.locator("#unread-summary")).to_have_text(unread_before_share)
    assert share_button.bounding_box()["height"] >= 44
    share_page.screenshot(path=str(artifacts / "reader-share-web-share.png"))
    share_page.set_viewport_size({"width": 1440, "height": 1000})
    share_button.click()
    expect(share_button).to_be_enabled()
    assert share_page.evaluate("window.readerShareCalls[1]") == share_data
    share_page.screenshot(path=str(artifacts / "reader-share-desktop.png"))
    # A pending share must keep its initial article and ignore duplicate clicks.
    share_page.evaluate("""() => {
        Navigator.prototype.share = data => {
            window.readerShareCalls.push(data);
            return new Promise(resolve => { window.readerResolveShare = resolve; });
        };
    }""")
    share_button.click()
    expect(share_button).to_be_disabled()
    box = share_button.bounding_box()
    share_page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert share_page.evaluate("window.readerShareCalls.length") == 3
    share_page.keyboard.press("j")
    share_page.evaluate("window.readerResolveShare()")
    expect(share_button).to_be_enabled()
    assert share_page.evaluate("window.readerShareCalls[2]") == share_data
    share_page.evaluate("""() => {
        Navigator.prototype.share = async data => { window.readerShareCalls.push(data); };
    }""")
    share_button.click()
    assert share_page.evaluate("window.readerShareCalls[3]") == {
        "title": share_page.locator("#article-title").inner_text(),
        "url": share_page.locator("#original-link").get_attribute("href"),
    }
    assert share_page.evaluate("window.readerShareCalls[3].url") != signed_url
    share_errors.result()
    # An item without a usable original URL must never share the reader URL.
    share_page.route("**/feeds/reader-fixture.xml", lambda route: replace_original_link(
        route, "javascript:alert(1)",
    ))
    share_page.reload()
    # Reload returns before asynchronous feeds restore the current article.
    # The previous-item shortcut needs that restored selection to exist.
    expect(share_page.locator("#refresh")).to_be_enabled()
    expect_reader(share_page)
    share_page.keyboard.press("k")
    expect(share_page.locator("#share-article")).to_be_disabled()
    expect(share_page.locator("#original-link")).to_have_attribute("aria-disabled", "true")
    assert share_page.locator("#original-link").get_attribute("href") is None
    # Let active fixture callbacks finish before disposing their request context.
    share_page.unroute_all(behavior="wait")
    share_errors.result()
    results.append({"mode": "web-share", "url": share_data["url"],
                    **share_errors.result()})
    share_context.close()

    fallback_context = browser.new_context(
        viewport={"width": 1440, "height": 1000}, service_workers="block",
        permissions=["clipboard-read", "clipboard-write"],
    )
    fallback_page = fallback_context.new_page()
    fallback_page.route("**/feeds/reader-fixture.xml", lambda route: replace_original_link(
        route, signed_url,
    ))
    fallback_errors = collect_errors(fallback_page, base)
    fallback_page.add_init_script("""
        window.readerNativeClipboard = navigator.clipboard;
        Object.defineProperty(Navigator.prototype, "share", {
            configurable: true,
            writable: true,
            value: undefined,
        });
        window.readerClipboard = "";
        Object.defineProperty(Navigator.prototype, "clipboard", {
            configurable: true,
            writable: true,
            value: {writeText: async value => { window.readerClipboard = value; }},
        });
    """)
    fallback_page.goto(base + "/reader")
    fallback_page.locator(".entry").first.click()
    fallback_button = fallback_page.locator("#share-article")
    original_url = fallback_page.locator("#original-link").get_attribute("href")
    assert original_url == signed_url
    fallback_button.click()
    expect(fallback_page.locator("#share-toast")).to_have_text("链接已复制，可粘贴到 Karakeep")
    assert fallback_page.evaluate("window.readerClipboard") == original_url
    fallback_page.screenshot(path=str(artifacts / "reader-share-copy.png"), full_page=True)
    results.append({"mode": "clipboard-fallback", "url": original_url,
                    "toast": "链接已复制，可粘贴到 Karakeep"})
    # Rejection and user cancellation both follow the requested copy fallback.
    for error_name in ("NotAllowedError", "AbortError"):
        fallback_page.evaluate("""name => {
            window.readerClipboard = "";
            Navigator.prototype.share = async () => { throw new DOMException("Fixture", name); };
        }""", error_name)
        fallback_button.click()
        expect(fallback_page.locator("#share-toast")).to_be_visible()
        expect(fallback_button).to_be_enabled()
        assert fallback_page.evaluate("window.readerClipboard") == original_url
        results.append({"mode": error_name, "copied": True})
    # Exercise the real browser clipboard, not only the API recorder above.
    fallback_page.evaluate("""() => {
        Navigator.prototype.share = undefined;
        Navigator.prototype.clipboard = window.readerNativeClipboard;
    }""")
    fallback_button.click()
    expect(fallback_page.locator("#share-toast")).to_have_text("链接已复制，可粘贴到 Karakeep")
    assert fallback_page.evaluate("navigator.clipboard.readText()") == original_url
    fallback_page.set_viewport_size({"width": 390, "height": 844})
    fallback_button.click()
    expect(fallback_page.locator("#share-toast")).to_have_text("链接已复制，可粘贴到 Karakeep")
    assert fallback_page.evaluate("navigator.clipboard.readText()") == original_url
    fallback_page.screenshot(path=str(artifacts / "reader-share-mobile-copy.png"))
    for clipboard in ("missing", "rejected"):
        fallback_page.evaluate("""mode => {
            Navigator.prototype.clipboard = mode === "missing" ? undefined : {
                writeText: async () => { throw new DOMException("Fixture", "NotAllowedError"); },
            };
        }""", clipboard)
        fallback_button.click()
        expect(fallback_page.locator("#share-toast")).to_have_text("链接已复制，可粘贴到 Karakeep")
        expect(fallback_button).to_be_focused()
        assert fallback_page.evaluate("window.readerNativeClipboard.readText()") == original_url
        assert fallback_page.locator(".clipboard-copy").count() == 0
        results.append({"mode": "legacy-copy-" + clipboard, "copied": True})
    fallback_page.evaluate("document.execCommand = () => false")
    fallback_button.click()
    expect(fallback_page.locator("#share-toast")).to_have_text("复制失败，请从「阅读原文」复制链接")
    expect(fallback_button).to_be_enabled()
    assert fallback_page.locator(".clipboard-copy").count() == 0
    fallback_page.unroute_all(behavior="wait")
    fallback_errors.result()
    results.append({"mode": "all-copy-denied", "explicit_error": True,
                    **fallback_errors.result()})
    fallback_context.close()
    return results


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
                errors = collect_errors(page, base)
                requests = []
                page.on("request", lambda request: requests.append(request.url))
                response = page.goto(base + "/reader")
                assert "reader-fixture-admin-only" not in response.text()
                assert "reader-fixture-feed-only" not in response.text()
                expect(page.locator(".entry")).to_have_count(ENTRY_COUNT)
                expect(page.locator("#sync-status")).to_have_text("部分订阅未能读取，可点击刷新重试")
                result = (check_desktop if width == 1440 else check_mobile)(
                    page, artifacts, color_scheme,
                )
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                browser_errors = errors.result()
                assert all("token=" not in url and ("/admin" not in url or "/admin/assets/" in url)
                           for url in requests), requests
                assert all(url.startswith(base + "/") for url in requests), requests
                # Actual PWA activation and shell resources use the new version.
                pwa = page.evaluate("""async () => {
                    const registration = await navigator.serviceWorker.ready;
                    const cache = await caches.open('rss-reader-shell-20261214.001');
                    return {worker: registration.active.scriptURL,
                            keys: await caches.keys(),
                            urls: (await cache.keys()).map(request => request.url)};
                }""")
                assert pwa["worker"].endswith("/reader/sw.js?v=20261214.001"), pwa
                assert pwa["keys"] == ["rss-reader-shell-20261214.001"], pwa
                assert any("manifest.webmanifest?v=20261214.001" in url for url in pwa["urls"])
                results.append({"viewport": [width, height], "color_scheme": color_scheme,
                                **browser_errors, "pwa": pwa, **result})
                context.close()
        results.append({"source_index_scroll": check_sidebar_scroll(browser, base, artifacts),
                        "article_sharing": check_article_sharing(browser, base, artifacts),
                        "chromium": browser.version})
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
