"""Exercise the responsive reader in Chromium against isolated, published RSS fixtures.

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
    navigation = page.locator("#workflow-navigation")
    filters = page.locator("#feed-filters")
    all_filter = page.locator('[data-feed="*"]')
    expect(all_filter).to_have_attribute("aria-label", "全部，27 篇文章，27 篇未读")
    expect(all_filter.locator(".filter-total")).to_have_text("27")
    expect(all_filter.locator(".filter-count")).to_have_text("27")
    assert filters.evaluate("e => getComputedStyle(e).flexDirection") == "column"
    filter_boxes = [tab.bounding_box() for tab in filters.locator("button").all()]
    assert all(box["height"] >= 44 for box in filter_boxes), filter_boxes
    assert all(a["y"] + a["height"] <= b["y"] for a, b in
               zip(filter_boxes, filter_boxes[1:])), filter_boxes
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
    nav_box = navigation.bounding_box()
    assert nav_box["x"] == 0 and nav_box["width"] == 190, nav_box
    assert left["width"] == 330 and left["x"] == 190, left
    assert right["x"] == left["x"] + left["width"], (left, right)
    prose = page.locator("#article-content").bounding_box()
    assert 640 <= prose["width"] <= 660, prose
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
    expect(all_filter.locator(".filter-total")).to_have_text("27")
    expect(page.locator('[data-feed="reader-fixture"] .filter-total')).to_have_text("24")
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
    visible_row = rows.nth(3)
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
    expect(page.locator('[data-feed="reader-other"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('[data-feed="*"]')).to_have_attribute("aria-pressed", "false")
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
    # Keep the same selection while moving between three and two columns.
    article_key = selected.get_attribute("data-entry")
    for width in (1200, 1199, 1024, 768, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        expect(timeline).to_be_visible()
        expect(article).to_be_visible()
        expect(selected).to_have_attribute("data-entry", article_key)
        nav_box = navigation.bounding_box()
        list_box = timeline.bounding_box()
        article_box = article.bounding_box()
        if width >= 1200:
            assert nav_box["width"] == 190 and list_box["x"] == 190
            assert article_box["x"] == 520
        else:
            assert nav_box["width"] == width and list_box["x"] == 0
            assert nav_box["y"] + nav_box["height"] <= article_box["y"]
            assert article_box["x"] == list_box["width"]
            assert article_box["width"] >= 450
            assert filters.evaluate("e => getComputedStyle(e).flexDirection") == "row"
            page.keyboard.press("j")
            expect(page.locator("#previous-article")).to_be_enabled()
            page.keyboard.press("k")
            expect(selected).to_have_attribute("data-entry", article_key)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width in (1200, 1199, 768):
            page.screenshot(path=str(artifacts / f"reader-{width}-{color_scheme}-article.png"))
    page.set_viewport_size({"width": 767, "height": 900})
    expect(timeline).to_be_hidden()
    expect(article).to_be_visible()
    expect(navigation).to_be_hidden()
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
            "total_and_unread_counts": True, "vertical_workflow_navigation": True,
            "keyboard_and_editable_guard": True, "responsive_breakpoints": [767, 768, 1199, 1200]}


def check_mobile(page, artifacts, color_scheme):
    from playwright.sync_api import expect

    rows = page.locator(".entry")
    timeline = page.locator("#timeline-view")
    article = page.locator("#article-view")
    expect(timeline).to_be_visible()
    expect(article).to_be_hidden()
    expect(page.locator("#detail-empty")).to_be_hidden()
    page.screenshot(path=str(artifacts / f"reader-390-{color_scheme}-list.png"), full_page=True)
    page.locator("#toggle-workflows").click()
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


def check_sidebar_scroll(browser, base, artifacts):
    from playwright.sync_api import expect

    context = browser.new_context(viewport={"width": 1440, "height": 900},
                                  service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def directory(route):
        feeds = route.fetch().json()
        route.fulfill(json=feeds + [
            {"id": f"overflow-{index}", "title": f"延伸阅读 {index + 1}：城市、建筑与公共空间研究札记"}
            for index in range(30)
        ])

    page.route("**/reader/api/feeds", directory)
    page.route("**/feeds/overflow-*.xml", lambda route: route.fulfill(
        body="<rss><channel><title>空白测试工作流</title></channel></rss>",
        content_type="application/rss+xml",
    ))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".filter-tab")).to_have_count(35)
    expect(page.locator(".entry")).to_have_count(ENTRY_COUNT)
    page.locator(".entry").first.click()
    rail = page.locator("#feed-filters")
    timeline = page.locator("#timeline-scroll")
    article = page.locator("#article-view")
    timeline.evaluate("e => e.scrollTop = 250")
    article.evaluate("e => e.scrollTop = 400")
    rail.hover()
    page.mouse.wheel(0, 900)
    page.wait_for_function("() => document.querySelector('#feed-filters').scrollTop > 100")
    assert timeline.evaluate("e => e.scrollTop") == 250
    assert article.evaluate("e => e.scrollTop") == 400
    assert page.evaluate("scrollY") == 0
    assert rail.evaluate("e => e.scrollWidth <= e.clientWidth")
    sidebar_position = rail.evaluate("e => e.scrollTop")
    page.locator("#next-article").click()
    assert rail.evaluate("e => e.scrollTop") == sidebar_position
    page.screenshot(path=str(artifacts / "reader-1440-scrollable-workflows.png"))
    # Refresh changes totals as well as unread counts, retaining the sidebar's place.
    refreshed = "<rss><channel><title>刷新测试</title>" + "".join(
        f"<item><guid>refreshed-{index}</guid><title>刷新文章 {index + 1}</title></item>"
        for index in range(4)
    ) + "</channel></rss>"
    page.route("**/feeds/reader-other.xml", lambda route: route.fulfill(
        body=refreshed, content_type="application/rss+xml",
    ))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator('[data-feed="*"] .filter-total')).to_have_text("28")
    other = page.locator('[data-feed="reader-other"]')
    expect(other.locator(".filter-total")).to_have_text("4")
    expect(other.locator(".filter-count")).to_have_text("4")
    assert rail.evaluate("e => e.scrollTop") == sidebar_position
    other.click()
    expect(page.locator(".entry")).to_have_count(4)
    page.locator("#mark-workflow-read").click()
    expect(other.locator(".filter-count")).to_have_text("0")
    expect(other.locator(".filter-total")).to_have_text("4")
    page.locator('[data-feed="overflow-29"]').click()
    expect(page.locator("#empty-state")).to_be_visible()
    expect(page.locator("#detail-empty")).to_be_visible()
    expect(page.locator('[data-feed="overflow-29"]')).to_have_attribute("aria-pressed", "true")
    assert not errors, errors
    context.close()
    return {"many_workflows": 34, "long_names_wrap": True,
            "independent_mouse_wheel_scroll": True, "counts_preserve_sidebar_scroll": True,
            "refresh_updates_totals": True, "bulk_read_preserves_totals": True,
            "last_workflow_reachable": True, "page_errors": errors}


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
    share_errors = []
    share_page.on("pageerror", lambda error: share_errors.append(str(error)))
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
    share_button = share_page.get_by_role("button", name="分享", exact=True)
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
    share_button.evaluate("button => button.click()")
    assert share_page.evaluate("window.readerShareCalls.length") == 3
    share_page.locator("#next-article").click()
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
    assert not share_errors, share_errors
    # An item without a usable original URL must never share the reader URL.
    share_page.route("**/feeds/reader-fixture.xml", lambda route: replace_original_link(
        route, "javascript:alert(1)",
    ))
    share_page.reload()
    share_page.locator("#previous-article").click()
    expect(share_page.locator("#share-article")).to_be_hidden()
    expect(share_page.locator("#original-link")).to_be_hidden()
    results.append({"mode": "web-share", "url": share_data["url"]})
    share_context.close()

    fallback_context = browser.new_context(
        viewport={"width": 1440, "height": 1000}, service_workers="block",
        permissions=["clipboard-read", "clipboard-write"],
    )
    fallback_page = fallback_context.new_page()
    fallback_page.route("**/feeds/reader-fixture.xml", lambda route: replace_original_link(
        route, signed_url,
    ))
    fallback_errors = []
    fallback_page.on("pageerror", lambda error: fallback_errors.append(str(error)))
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
    fallback_button = fallback_page.get_by_role("button", name="分享", exact=True)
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
    expect(fallback_page.locator("#share-toast")).to_have_text("复制失败，请从「看原文」复制链接")
    expect(fallback_button).to_be_enabled()
    assert fallback_page.locator(".clipboard-copy").count() == 0
    assert not fallback_errors, fallback_errors
    results.append({"mode": "all-copy-denied", "explicit_error": True,
                    "page_errors": fallback_errors})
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
                expect(page.locator("#sync-status")).to_have_text("部分订阅未能读取，可点击刷新重试")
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
                    const cache = await caches.open('rss-reader-shell-20261208.109');
                    return {worker: registration.active.scriptURL,
                            keys: await caches.keys(),
                            urls: (await cache.keys()).map(request => request.url)};
                }""")
                assert pwa["worker"].endswith("/reader/sw.js?v=20261208.109"), pwa
                assert pwa["keys"] == ["rss-reader-shell-20261208.109"], pwa
                assert any("manifest.webmanifest?v=20261208.109" in url for url in pwa["urls"])
                results.append({"viewport": [width, height], "color_scheme": color_scheme,
                                "console_errors": errors, "pwa": pwa, **result})
                context.close()
        results.append({"sidebar_scroll": check_sidebar_scroll(browser, base, artifacts),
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
