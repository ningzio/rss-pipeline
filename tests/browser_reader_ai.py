"""Reader AI controls against a synthetic feed and contract-shaped SSE mocks.

Run with the Playwright Python environment and --artifacts outside the repo.
The fixture SQLite database, account session, and generation stream are local
test data; this does not contact any model or production endpoint.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
APPROVED_DRAWER_BOUNDS = {
    1440: {"x": 1010, "y": 0, "width": 430, "height": 900},
    390: {"x": 0, "y": 448.266, "width": 390, "height": 395.734},
}


def authenticated_context(browser, width, height, theme, *, signed_in=True):
    context = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme=theme,
        has_touch=width < 768,
        service_workers="block",
    )
    context.add_init_script(
        """(() => {
          window.__readerAIMocks = [];
          window.__readerAIRequests = [];
          window.__readerAIAborts = [];
          const realFetch = window.fetch.bind(window);
          window.fetch = async (input, init = {}) => {
            const url = new URL(typeof input === 'string' ? input : input.url, location.href);
            if (url.pathname !== '/reader/api/ai/generate') return realFetch(input, init);
            const headers = new Headers(init.headers);
            window.__readerAIRequests.push({
              url: url.pathname,
              method: init.method,
              credentials: init.credentials,
              cache: init.cache,
              headers: Object.fromEntries(headers.entries()),
              body: JSON.parse(init.body),
            });
            const index = window.__readerAIRequests.length - 1;
            init.signal.addEventListener('abort', () => window.__readerAIAborts.push(index), {once:true});
            const mock = window.__readerAIMocks.shift();
            if (!mock) return new Response(JSON.stringify({code:'ai_provider_unavailable'}), {
              status:503, headers:{'Content-Type':'application/json'}
            });
            if (mock.status) return new Response(JSON.stringify(mock.body || {}), {
              status:mock.status, headers:{'Content-Type':'application/json'}
            });
            const encoder = new TextEncoder();
            let finished = false;
            const body = new ReadableStream({
              async start(controller) {
                init.signal.addEventListener('abort', () => {
                  if (!finished) {
                    finished = true;
                    controller.error(new DOMException('Aborted', 'AbortError'));
                  }
                }, {once:true});
                for (const part of mock.parts) {
                  if (part.delay) await new Promise(resolve => setTimeout(resolve, part.delay));
                  if (finished) return;
                  const bytes = encoder.encode(part.frame);
                  for (let offset=0; offset<bytes.length; offset+=13) {
                    controller.enqueue(bytes.slice(offset, Math.min(offset+13, bytes.length)));
                    await Promise.resolve();
                  }
                }
                finished = true;
                controller.close();
              },
              cancel() { finished = true; }
            });
            return new Response(body, {headers:{'Content-Type':'text/event-stream; charset=utf-8'}});
          };
        })();"""
    )
    mock_reader_session(context, signed_in)
    return context


def mock_reader_session(context, signed_in=True):
    if signed_in:
        context.route(
            "**/reader/api/auth/session",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"kind": "user", "authenticated": True,
                                 "user": {"id": "fixture-user", "display_name": "测试读者"}}),
            ),
        )
    def read_state(route):
        request = route.request
        data = ({"results": [{"op_id": op["op_id"], "status": "inserted"}
                             for op in request.post_data_json["operations"]], "server_watermark": 1}
                if request.method == "POST" else
                {"reads": [], "next_cursor": "fixture-cursor", "has_more": False})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

    context.route("**/reader/api/read-state**", read_state)
    context.route(
        "**/reader/api/view-counts",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "subject": "fixture-user" if signed_in else None,
                "views": {view: {"total": 0, "unread": 0, "entries": []} for view in (
                    "article", "social", "notification", "picture", "video", "podcast",
                )},
            }),
        ),
    )


def event(name, data, delay=0):
    return {"frame": f"event: {name}\r\ndata: {json.dumps(data, ensure_ascii=False)}\r\n\r\n", "delay": delay}


def cached_summary():
    return {
        "parts": [
            event("meta", {"request_id": "fixture-summary-1", "cache": "preprocess", "kind": "summary"}),
            event("delta", {"text": "正文保持原样，AI 总结只在读者点击后出现。\n适中的行长让长文更容易阅读。"}),
            event("done", {
                "artifact_id": "fixture-artifact-1", "kind": "summary", "language": "zh",
                "origin": "preprocess", "usage": {"estimated": False},
            }),
        ]
    }


def streaming_response(kind, parts):
    parts = list(parts)
    if kind == "translation":
        for part in parts:
            if part["frame"].startswith("event: delta"):
                data = json.loads(part["frame"].split("data: ", 1)[1].splitlines()[0])
                data["provisional"] = True
                part["frame"] = event("delta", data, part["delay"])["frame"]
    if kind == "translation" and not any(part["frame"].startswith("event: verified")
                                         for part in parts):
        done_index = next((index for index, part in enumerate(parts)
                           if part["frame"].startswith("event: done")), None)
        if done_index is not None:
            html = "".join(
                json.loads(part["frame"].split("data: ", 1)[1].splitlines()[0]).get("text", "")
                for part in parts if part["frame"].startswith("event: delta")
            )
            parts.insert(done_index, event("verified", {"html": html}))
    return {"parts": [
        event("meta", {"request_id": f"fixture-{kind}-2", "cache": "miss", "kind": kind}, 180),
        *parts,
    ]}


def set_mock(page, mock):
    page.evaluate("mock => window.__readerAIMocks.push(mock)", mock)


def open_menu(page):
    page.locator("#reader-ai").click()
    expect(page.locator("#reader-ai-menu")).to_be_visible()


def menu_bounds_clear_of_dock(page):
    menu = page.locator("#reader-ai-menu").bounding_box()
    dock = page.locator("#reader-tools").bounding_box()
    assert menu and dock, (menu, dock)
    assert menu["y"] + menu["height"] <= dock["y"] - 1, (menu, dock)
    return {"menu": menu, "dock": dock}


def drawer_bounds(page, width, height):
    box = page.locator("#reader-ai-panel").bounding_box()
    assert box, "AI drawer must have a visible bounding box"
    assert page.locator("#reader-ai-panel").evaluate('e => e.matches(":modal")')
    assert abs(box["x"] + box["width"] - width) <= 1, box
    if width < 768:
        assert abs(box["y"] + box["height"] - height) <= 1, box
    else:
        assert abs(box["y"]) <= 1 and abs(box["height"] - height) <= 1, box
    expected = APPROVED_DRAWER_BOUNDS.get(width)
    if expected:
        for key in ("x", "y", "height"):
            assert abs(box[key] - expected[key]) <= 8, (key, expected, box)
        width_error = abs(box["width"] - expected["width"]) / expected["width"]
        assert width_error <= .02, (expected, box, width_error)
    return {key: round(box[key], 3) for key in ("x", "y", "width", "height")}


def assert_article_unchanged(page, html, box, scroll_top):
    assert page.locator("#article-content").inner_html() == html
    assert page.locator("#article-view").evaluate("e => e.scrollTop") == scroll_top
    current = page.locator(".reader-article").bounding_box()
    assert current, "article must remain laid out behind the AI drawer"
    for key in ("x", "y", "width", "height"):
        assert abs(current[key] - box[key]) <= .5, (key, box, current)


def ai_keeps_article(page, surface):
    # Reading shortcuts must not discard the AI surface that owns focus.
    before = page.evaluate("""() => ({url:location.href,
        title:document.querySelector('#article-title').textContent,
        body:document.querySelector('#article-content').innerHTML,
        top:document.querySelector('#article-view').scrollTop,
        focus:document.activeElement.id})""")
    for key in ("j", "k"):
        page.keyboard.press(key)
        expect(page.locator(surface)).to_be_visible()
        after = page.evaluate("""() => ({url:location.href,
            title:document.querySelector('#article-title').textContent,
            body:document.querySelector('#article-content').innerHTML,
            top:document.querySelector('#article-view').scrollTop,
            focus:document.activeElement.id})""")
        assert after == before, (surface, key, before, after)


def article(page, base, signed_in=True):
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单" if signed_in else "登录")
    # The first shared fixture entry intentionally contains legacy merged AI
    # markup. This suite exercises the pure-original contract of phase one.
    page.locator(".entry").nth(1).click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-ai")).to_be_visible()


def open_social_entry(page, base, signed_in=True):
    page.goto(base + "/reader")
    expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单" if signed_in else "登录")
    if page.viewport_size["width"] < 768 and page.locator("#continuity-views").is_visible():
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(nav + ' [data-view="social"]').click()
    expect(page.locator(".social-entry")).to_have_count(4)
    page.locator(".social-entry").first.locator(".social-byline").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-ai")).to_be_visible()


def open_notification_entry(page, base, signed_in=True):
    page.goto(base + "/reader")
    expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单" if signed_in else "登录")
    if page.viewport_size["width"] < 768:
        page.locator("#mobile-more-trigger").click()
        page.locator('#mobile-more [data-view="notification"]').click()
    else:
        page.locator('#view-rail [data-view="notification"]').click()
    expect(page.locator(".notification-list .entry")).to_have_count(2)
    entry = page.locator(".notification-list .entry").first
    expect(entry).to_be_visible()
    if page.viewport_size["width"] < 768:
        entry.tap()
    else:
        entry.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-ai")).to_be_visible()


def activate_reader_control(page, selector):
    control = page.locator(selector)
    expect(control).to_be_visible()
    if page.viewport_size["width"] < 768:
        control.tap()
    else:
        control.click()


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for selector in ("#reader-layer", "#reader-ai-menu", "#reader-ai-panel", "#reader-ai-translation"):
        node = page.locator(selector)
        if node.is_visible():
            assert node.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), selector
            box = node.bounding_box()
            assert box["x"] >= -1 and box["y"] >= -1, (selector, box)
            assert box["x"] + box["width"] <= page.viewport_size["width"] + 1, (selector, box)
            assert box["y"] + box["height"] <= page.viewport_size["height"] + 1, (selector, box)


def translation_alignment(page):
    # Each pane has its own left edge; the result pane also has a border.
    # Compare text axes rather than hard-coding a responsive gutter value.
    axes = page.evaluate("""() => {
      const root = document.querySelector('#reader-ai-translation');
      const x = e => e.getBoundingClientRect().x;
      const axes = {
        title: x(document.querySelector('#reader-ai-translation-heading')) - x(root),
        status: parseFloat(getComputedStyle(document.querySelector('#reader-ai-translation-state')).paddingLeft),
      };
      for (const [name, selector] of [['source', '.reader-ai-source-pane'], ['result', '.reader-ai-result-pane']]) {
        const pane = document.querySelector(selector), left = x(pane) + pane.clientLeft;
        axes[name + 'Label'] = x(pane.querySelector('h3')) - left;
        axes[name + 'Body'] = x(pane.querySelector(name === 'source' ? '.prose' : '#reader-ai-result-content')) - left;
      }
      return axes;
    }""")
    assert max(axes.values()) - min(axes.values()) < .5, axes
    return axes


def translation_accessibility_and_type(page):
    # Covered chrome must leave both hit testing and keyboard navigation.
    expect(page.locator('#reader-tools')).to_be_hidden()
    page.locator('#reader-ai-translation-close').focus()
    focus = []
    for _ in range(12):
        page.keyboard.press('Tab')
        focus.append(page.evaluate('document.activeElement.id'))
    assert not {'share-article', 'reader-ai', 'original-link', 'back-to-top'} & set(focus), focus
    typography = page.evaluate("""() => ['#reader-ai-source-content .prose',
        '#reader-ai-result-content'].map(selector=>{
          const c=getComputedStyle(document.querySelector(selector));
          return {fontSize:c.fontSize,lineHeight:c.lineHeight,fontFamily:c.fontFamily};
        })""")
    assert typography[0] == typography[1], typography
    expected = '15px' if page.viewport_size['width'] < 768 else '16px'
    assert typography[0]['fontSize'] == expected, typography
    return {'focus_sequence': focus, 'typography': typography,
            'alignment': translation_alignment(page)}


def check_request(page, index, kind):
    request = page.evaluate("index => window.__readerAIRequests[index]", index)
    assert request["url"] == "/reader/api/ai/generate"
    assert request["method"] == "POST"
    assert request["credentials"] == "same-origin"
    assert request["cache"] == "no-store"
    assert request["headers"]["x-reader-subject"] == "fixture-user"
    assert request["headers"]["accept"] == "text/event-stream"
    assert set(request["body"]) == {"feed_id", "guid", "kind", "language"}, request
    assert request["body"]["feed_id"]
    assert request["body"]["guid"].startswith("urn:rss-pipeline:")
    assert request["body"]["kind"] == kind
    assert request["body"]["language"] == "zh"
    return request


def signed_in_flow(browser, base, output, width, theme):
    height = 844 if width < 768 else 900
    context = authenticated_context(browser, width, height, theme)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    article(page, base)
    original_content = page.locator("#article-content").text_content()
    original_html = page.locator("#article-content").inner_html()
    original_article_box = page.locator(".reader-article").bounding_box()
    original_scroll_top = page.locator("#article-view").evaluate("e => e.scrollTop")
    assert "AI 摘要" not in original_content
    expected_ai_fill = "rgb(184, 50, 36)" if theme == "light" else "rgb(255, 137, 117)"
    assert page.locator("#reader-ai").evaluate("e => getComputedStyle(e).backgroundColor") == expected_ai_fill
    expect(page.locator("#reader-dock-actions > :visible")).to_have_count(3)
    assert page.locator("#reader-dock-actions").evaluate("e => [...e.children].map(n => n.id)") == [
        "share-article", "reader-ai", "original-link", "back-to-top",
    ]
    assert page.locator("#reader-ai-menu [role='menuitem']").count() == 4
    expect(page.locator("#reader-ai-resume-summary")).to_be_hidden()
    expect(page.locator("#reader-ai-menu button:disabled")).to_have_count(0)
    assert page.evaluate("window.__readerAIRequests.length") == 0, "AI must only run after a user action"

    # A warm preprocessed result arrives through the same SSE contract.
    set_mock(page, cached_summary())
    open_menu(page)
    expect(page.locator("#reader-ai-menu [role='menuitem']:visible")).to_have_count(2)
    menu_dock_bounds = menu_bounds_clear_of_dock(page)
    no_overflow(page)
    capture(page, output, f"{width}-{theme}-menu.png")
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("正文保持原样")
    assert page.locator("#article-content").text_content() == original_content
    no_overflow(page)
    summary_box = page.locator("#reader-ai-panel").bounding_box()
    measured_drawer = drawer_bounds(page, width, height)
    heading_box = page.locator('#reader-ai-panel-title').bounding_box()
    expect(page.locator('#reader-ai-panel .reader-ai-mark')).to_have_count(0)
    status_box = page.locator('#reader-ai-summary-status').bounding_box()
    assert abs(heading_box['x'] - status_box['x']) < .5, (heading_box, status_box)
    article_box = page.locator(".reader-article").bounding_box()
    assert_article_unchanged(page, original_html, original_article_box, original_scroll_top)
    assert page.locator("#reader-ai-panel").evaluate('e => e.matches(":modal")')
    page.locator('#reader-ai-panel-close').focus()
    for _ in range(8):
        page.keyboard.press('Tab')
        assert page.locator('#reader-ai-panel').evaluate('e => e.contains(document.activeElement)')
    page.locator('#reader-ai-panel-close').focus()
    if width < 768:
        assert summary_box["x"] == 0 and summary_box["width"] == width
        assert abs(summary_box["y"] + summary_box["height"] - height) <= 1
        expect(page.locator('#reader-tools')).to_be_hidden()
    capture(page, output, f"{width}-{theme}-summary-instant.png")
    ai_keeps_article(page, '#reader-ai-panel')
    summary_request = check_request(page, 0, "summary")
    assert len(summary_request["body"]) == 4

    # Waiting is visible before the first meta frame, then deltas render as they arrive.
    page.locator("#reader-ai-panel-close").click()
    stream = streaming_response("summary", [
        event("delta", {"text": "分段到达的总结：长文需要连续的阅读节奏。"}, 170),
        event("delta", {"text": "\n标题保持原文，辅助内容不会写回正文。"}, 800),
        event("done", {
            "artifact_id": "fixture-artifact-2", "kind": "summary", "language": "zh",
            "origin": "realtime", "usage": {"estimated": True},
        }, 100),
    ])
    set_mock(page, stream)
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
    capture(page, output, f"{width}-{theme}-summary-waiting.png")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("分段到达", timeout=5000)
    capture(page, output, f"{width}-{theme}-summary-streaming.png")
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    assert page.locator("#reader-ai-summary-copy").inner_text().endswith("辅助内容不会写回正文。")
    check_request(page, 1, "summary")
    assert page.locator("#article-content").text_content() == original_content

    # HTTP failure is recoverable; the retry button starts a clean contract request.
    page.locator("#reader-ai-panel-close").click()
    set_mock(page, {"status": 503, "body": {"code": "ai_provider_unavailable"}})
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-error")).to_be_visible()
    capture(page, output, f"{width}-{theme}-summary-error.png")
    set_mock(page, cached_summary())
    page.locator("#reader-ai-summary-retry").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    check_request(page, 2, "summary")
    check_request(page, 3, "summary")

    # Translation shares the endpoint and preserves the original article title.
    page.locator("#reader-ai-panel-close").click()
    translated = streaming_response("translation", [
        event("delta", {"text": "<p>第一段译文包含 <strong>重点</strong>。</p><script>window.injected=true</script>"}, 140),
        event("delta", {"text": f"<p>第二段译文。</p><img src='{base}/fixtures/mountain.jpg' onerror=window.injected=true>"}, 140),
        event("done", {
            "artifact_id": "fixture-translation-1", "kind": "translation", "language": "zh",
            "origin": "realtime", "usage": {"estimated": False},
        }, 100),
    ])
    set_mock(page, translated)
    title = page.locator("#article-title").inner_text()
    scroll_top = page.locator("#article-view").evaluate("e => e.scrollTop")
    open_menu(page)
    page.locator("#reader-ai-translation-action").click()
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译完成 · 原文未被改写")
    ai_keeps_article(page, '#reader-ai-translation')
    expect(page.locator("#reader-ai-translation-heading")).to_have_text(title)
    expect(page.locator("#article-title")).to_have_text(title)
    assert page.locator("#reader-ai-source-content").text_content() == original_content
    assert "第一段译文" in page.locator("#reader-ai-result-content").inner_text()
    assert page.locator("#reader-ai-result-content script").count() == 0
    for image in page.locator("#reader-ai-result-content img").all():
        assert not image.evaluate("e => e.hasAttribute('onerror') || e.hasAttribute('onload')")
    assert page.evaluate("window.injected !== true")
    translation_axes = translation_alignment(page)
    if width >= 768:
        boxes = [page.locator(selector).bounding_box() for selector in (
            "#reader-ai-source-content", "#reader-ai-result-content",
        )]
        assert boxes[0]["x"] + boxes[0]["width"] <= boxes[1]["x"] + 1, boxes
    else:
        source_pane = page.locator(".reader-ai-source-pane")
        result_pane = page.locator(".reader-ai-result-pane")
        original_box = source_pane.bounding_box()
        translated_box = result_pane.bounding_box()
        assert original_box["y"] < translated_box["y"]
        page.locator('button[data-translation-focus="translated"]').click()
        expect(page.locator('button[data-translation-focus="translated"]')).to_have_attribute("aria-pressed", "true")
        translated_box = result_pane.bounding_box()
        original_box = source_pane.bounding_box()
        assert translated_box["y"] < original_box["y"]
        expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-result-pane")
        no_overflow(page)
        capture(page, output, f"{width}-{theme}-translation-translated-first.png")
        page.locator('button[data-translation-focus="original"]').click()
        expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-source-pane")
        assert page.locator("#article-view").evaluate("e => e.hidden")
    no_overflow(page)
    capture(page, output, f"{width}-{theme}-translation.png")
    check_request(page, 4, "translation")

    # A translation can be collapsed and resumed without cancelling; only its
    # explicit cancel action aborts its request and leaves a terminal status.
    page.locator("#reader-ai-translation-close").click()
    assert 4 not in page.evaluate("window.__readerAIAborts")
    open_menu(page)
    expect(page.locator("#reader-ai-resume-translation")).to_be_visible()
    page.locator("#reader-ai-resume-translation").click()
    expect(page.locator("#reader-ai-translation")).to_be_visible()
    set_mock(page, streaming_response("translation", [event("delta", {"text": "不会迟到覆盖的译文"}, 1600)]))
    page.locator("#reader-ai-translation-close").click()
    open_menu(page)
    page.locator("#reader-ai-translation-action").click()
    expect(page.locator("#reader-ai-translation-cancel")).to_be_visible()
    translation_request = page.evaluate("window.__readerAIRequests.length - 1")
    page.locator("#reader-ai-translation-close").click()
    assert translation_request not in page.evaluate("window.__readerAIAborts")
    open_menu(page)
    page.locator("#reader-ai-resume-translation").click()
    page.locator("#reader-ai-translation-cancel").click()
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译已取消 · 临时预览已清除")
    assert translation_request in page.evaluate("window.__readerAIAborts")
    expect(page.locator("#reader-ai-result-content")).not_to_contain_text("不会迟到覆盖的译文")

    # A failed structure validation clears the text-only provisional view.
    set_mock(page, streaming_response("translation", [
        event("delta", {"text": "<p>临时预览内容"}, 80),
        event("error", {"code": "translation_invalid", "retryable": True}, 500),
    ]))
    page.locator("#reader-ai-translation-close").click()
    open_menu(page)
    page.locator("#reader-ai-translation-action").click()
    expect(page.locator("#reader-ai-result-content")).to_contain_text("临时预览内容", timeout=5000)
    assert page.locator("#reader-ai-result-content").evaluate(
        "e => [...e.childNodes].every(node => node.nodeType === Node.TEXT_NODE)"
    )
    expect(page.locator("#reader-ai-translation-error")).to_contain_text("临时预览已清除")
    expect(page.locator("#reader-ai-result-content")).to_be_empty()
    check_request(page, 6, "translation")

    # Escape closes only the active AI surface and returns focus to its entry.
    page.keyboard.press("Escape")
    expect(page.locator("#reader-ai-translation")).to_be_hidden()
    expect(page.locator("#article-view")).to_be_visible()
    expect(page.locator("#reader-ai")).to_be_focused()
    assert page.locator("#article-view").evaluate("e => e.scrollTop") == scroll_top
    assert not errors, errors
    context.close()
    return {"viewport": [width, height], "theme": theme, "requests": 7,
            "summary_bounds": summary_box, "article_bounds": article_box,
            "approved_drawer_measurement": measured_drawer,
            "menu_and_dock_bounds": menu_dock_bounds,
            "translation_layout": "columns" if width >= 768 else "stacked_with_priority_switch",
            "translation_axes": translation_axes,
            "overflow": False, "javascript_errors": errors}


def observe_ai_surfaces(page):
    # Detect even a transient opening before the login prompt.
    page.evaluate("""() => {
        window.aiSurfaceChanges = [];
        const observer = new MutationObserver(records => {
            for (const record of records) window.aiSurfaceChanges.push(record.target.id);
        });
        for (const node of document.querySelectorAll('#reader-ai-panel, #reader-ai-translation')) {
            observer.observe(node, {attributeFilter: ['hidden', 'open']});
        }
    }""")


def guest_flow(browser, base, output, width, theme):
    context = authenticated_context(
        browser, width, 844 if width < 768 else 900, theme, signed_in=False,
    )
    context.route("**/reader/api/auth/providers", lambda r: r.fulfill(json={
        "providers": [{"id": "github", "name": "GitHub", "available": True}],
    }))
    page = context.new_page()
    errors, ai_requests, cases = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.on("request", lambda request: ai_requests.append(request.url)
            if "/reader/api/ai/" in request.url else None)
    for view, enter in (("article", article), ("social", open_social_entry),
                        ("notification", open_notification_entry)):
        enter(page, base, signed_in=False)
        page.locator("#article-view").evaluate("e => e.scrollTop = 420")
        original_top = page.locator("#article-view").evaluate("e => e.scrollTop")
        observe_ai_surfaces(page)
        for action in ("summary", "translation-action"):
            activate_reader_control(page, "#reader-ai")
            expect(page.locator("#reader-ai-menu")).to_be_visible()
            expect(page.locator("#reader-ai-resume-summary")).to_be_hidden()
            expect(page.locator("#reader-ai-resume-translation")).to_be_hidden()
            activate_reader_control(page, "#reader-ai-" + action)
            login = page.get_by_role("dialog", name="登录漫读")
            expect(login.get_by_role("button", name="使用 GitHub 登录")).to_be_visible()
            expect(page.locator("#reader-ai-panel")).to_be_hidden()
            expect(page.locator("#reader-ai-translation")).to_be_hidden()
            capture(page, output, f"{width}-{theme}-{view}-guest-{action}.png")
            login.get_by_role("button", name="继续公开阅读").click()
            expect(page.locator("#reader-ai")).to_be_focused()
            assert page.locator("#article-view").evaluate("e => e.scrollTop") == original_top
            changes = page.evaluate("window.aiSurfaceChanges")
            requests = page.evaluate("window.__readerAIRequests.length")
            assert not changes and not requests and not ai_requests, (changes, requests, ai_requests)
            cases.append({"view": view, "action": action, "login": "登录漫读",
                          "surface_changes": changes, "fetches": requests, "network": len(ai_requests)})
    assert not errors, errors
    viewport = page.evaluate("[innerWidth, innerHeight]")
    context.close()
    return {"viewport": viewport, "theme": theme, "cases": cases, "javascript_errors": errors}


def pending_session_flow(browser, base, signed_in, leave=False):
    context = authenticated_context(browser, 1440, 900, "light", signed_in=signed_in)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.add_init_script("""
        const fetchSession = window.fetch;
        const pending = new Promise(resolve => { window.releaseSession = resolve; });
        window.fetch = async (url, init) => {
            if (String(url).endsWith('/reader/api/auth/session')) await pending;
            return fetchSession(url, init);
        };
    """)
    page.goto(base + "/reader")
    page.locator(".entry").nth(1).click()
    expect(page.locator("#reader-ai")).to_be_visible()
    observe_ai_surfaces(page)
    set_mock(page, cached_summary())
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    login = page.get_by_role("dialog", name="登录漫读")
    expect(login).to_be_hidden()
    assert not page.evaluate("window.aiSurfaceChanges.length || window.__readerAIRequests.length")
    if leave:
        page.locator("#back-to-list").click()
        expect(page.locator("#reader-layer")).to_be_hidden()
    page.evaluate("window.releaseSession()")
    if signed_in:
        expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
        expect(login).to_be_hidden()
        if not leave:
            expect(page.locator("#reader-ai-summary-status")).to_contain_text("已完成")
            check_request(page, 0, "summary")
    else:
        expect(login).to_be_visible()
    requests = page.evaluate("window.__readerAIRequests.length")
    assert requests == int(signed_in and not leave)
    if not requests:
        assert not page.evaluate("window.aiSurfaceChanges.length")
    assert not errors, errors
    context.close()
    return {"signed_in": signed_in, "left_article": leave, "requests_before_resolution": 0,
            "requests_after_resolution": requests, "javascript_errors": errors}


def session_race_flow(browser, base, action, next_subject, stale_status=200):
    """Hold the AI session check while another tab confirms logout or a switch."""
    context = authenticated_context(browser, 1440, 900, "light")
    peer = context.new_page()
    if next_subject is None:
        peer.goto(base + "/reader")
        expect(peer.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
        peer.route("**/reader/api/auth/logout", lambda r: r.fulfill(json={}))
        peer.route("**/reader/api/auth/session", lambda r: r.fulfill(
            json={"kind": "anonymous", "authenticated": False}))
    else:
        peer.goto(base + "/healthz")
    page = context.new_page()
    errors, expected_http, network, held = [], [], [], []

    def console(message):
        if message.type != "error":
            return
        if (stale_status in (401, 403) and str(stale_status) in message.text
                and message.location["url"].endswith("/reader/api/auth/session")):
            expected_http.append(message.text)
        else:
            errors.append(message.text)

    page.on("console", console)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: network.append(r.url) if "/reader/api/ai/" in r.url else None)
    article(page, base)
    page.evaluate("""async () => {
        const url = performance.getEntriesByType('resource')
            .find(r => new URL(r.name).pathname === '/reader/assets/identity.js').name;
        const {IdentityAdapter} = await import(url);
        window.snapshot = () => {
            const {status, subject} = IdentityAdapter.current();
            return [status, subject];
        };
        window.transitions = [];
        addEventListener('reader:identitychange', () => transitions.push(snapshot()));
    }""")
    initial = page.evaluate("snapshot()")
    assert initial == ["authenticated", "fixture-user"]
    observe_ai_surfaces(page)
    open_menu(page)
    session = "**/reader/api/auth/session"

    def handle_session(route):
        if not held:
            held.append(route)
        else:
            route.fulfill(json={"kind": "user", "user": {"id": next_subject}, "authenticated": True}
                          if next_subject else {"kind": "anonymous", "authenticated": False})

    page.route(session, handle_session)
    with page.expect_request(session):
        page.locator("#reader-ai-" + action).click()
    with page.expect_request(session):
        if next_subject is None:
            peer.locator("#reader-account").click()
            peer.locator(".ac-menu").get_by_role("button", name="退出登录").click()
            peer.locator(".ac-confirm").get_by_role("button", name="退出登录").click()
        else:
            peer.evaluate("""() => {
                const channel = new BroadcastChannel('rss-reader:identity');
                channel.postMessage({type:'check', explicit:true, logout:false});
                channel.close();
            }""")
    expected = ["authenticated", next_subject] if next_subject else ["anonymous", None]
    page.wait_for_function("state => transitions.some(t => t[0] === state[0] && t[1] === state[1])",
                           arg=expected)
    confirmed = page.evaluate("snapshot()")
    assert confirmed == expected
    first, = held
    with page.expect_request_finished(lambda r: r == first.request):
        first.fulfill(status=stale_status, json=(
            {"kind": "user", "authenticated": True, "user": {"id": initial[1]}}
            if stale_status == 200 else {"code": "account_disabled" if stale_status == 403
                                         else "authentication_required"}))
    page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    result = page.evaluate("""() => ({current: snapshot(), transitions,
        surfaces: aiSurfaceChanges, fetches: __readerAIRequests.map(r => r.body.kind),
        prompts: document.querySelectorAll('dialog.account-dialog[open]').length})""")
    result.update(action=action, initial=initial, r2_confirmed=confirmed, r1_status=stale_status,
                  network=network, errors=errors, expected_http=expected_http)
    context.close()
    assert result["current"] == expected and result["transitions"] == [expected], result
    assert not result["surfaces"] and not result["fetches"] and not network and not errors, result
    assert not result["prompts"], result
    return result


def session_failure_flow(browser, base, status):
    context = authenticated_context(browser, 1440, 900, "light")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    article(page, base)
    observe_ai_surfaces(page)
    open_menu(page)
    page.evaluate("""status => {
        const original = window.fetch;
        window.fetch = async (url, init) => {
            if (!String(url).endsWith('/reader/api/auth/session')) return original(url, init);
            if (!status) throw new TypeError('offline fixture');
            return new Response('{}', {status});
        };
    }""", status)
    page.locator("#reader-ai-summary").click()
    login = page.get_by_role("dialog", name="登录漫读")
    if status:
        expect(login).to_be_visible()
        expect(page.locator("#reader-account")).to_have_attribute("aria-label", "登录")
    else:
        expect(page.locator("#share-toast")).to_contain_text("暂时无法确认登录状态")
        expect(login).to_be_hidden()
        expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
    assert not page.evaluate("aiSurfaceChanges.length || __readerAIRequests.length")
    assert not errors, errors
    context.close()
    return {"session": status or "offline", "login": bool(status), "requests": 0,
            "surface_changes": [], "javascript_errors": errors}


def generation_unauthorized_flow(browser, base, width, kind):
    context = authenticated_context(browser, width, 844 if width < 768 else 900, "light")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    article(page, base)
    set_mock(page, {"status": 401, "body": {"code": "session_expired"}})
    activate_reader_control(page, "#reader-ai")
    activate_reader_control(page, "#reader-ai-summary" if kind == "summary"
                            else "#reader-ai-translation-action")
    login = page.get_by_role("dialog", name="登录漫读")
    expect(login).to_be_visible()
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    expect(page.locator("#reader-ai-translation")).to_be_hidden()
    login.get_by_role("button", name="继续公开阅读").click()
    expect(page.locator("#reader-ai")).to_be_focused()
    expect(page.locator("#article-view")).to_be_visible()
    check_request(page, 0, kind)
    assert page.evaluate("window.__readerAIRequests.length") == 1
    assert not errors, errors
    context.close()
    return {"width": width, "kind": kind, "status": 401, "requests": 1,
            "login": "登录漫读", "javascript_errors": errors}


def expired_session_flow(browser, base, kind, resume):
    context = authenticated_context(browser, 1440, 900, "light")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    article(page, base)
    open_menu(page)
    # Missing SSE mock returns a local 503 so the real retry button is reachable.
    page.locator("#reader-ai-summary" if kind == "summary" else "#reader-ai-translation-action").click()
    expect(page.locator(f"#reader-ai-{kind}-retry")).to_be_visible()
    check_request(page, 0, kind)
    if resume:
        page.locator("#reader-ai-panel-close" if kind == "summary" else "#reader-ai-translation-close").click()
        open_menu(page)
    page.route("**/reader/api/auth/session", lambda r: r.fulfill(
        json={"kind": "anonymous", "authenticated": False}))
    selector = f"#reader-ai-resume-{kind}" if resume else f"#reader-ai-{kind}-retry"
    page.locator(selector).click()
    expect(page.get_by_role("dialog", name="登录漫读")).to_be_visible()
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    expect(page.locator("#reader-ai-translation")).to_be_hidden()
    assert page.evaluate("window.__readerAIRequests.length") == 1
    assert not errors, errors
    context.close()
    return {"action": selector, "signed_in_requests": 1, "expired_requests": 0,
            "login": "登录漫读", "javascript_errors": errors}


def social_ai_flow(browser, base, output, width):
    height = 844 if width < 768 else 900
    context = authenticated_context(browser, width, height, "light")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    open_social_entry(page, base)
    original_html = page.locator("#article-content").inner_html()
    original_text = page.locator("#article-content").inner_text()
    title = page.locator("#article-title").inner_text()
    expect(page.locator("#reader-ai-panel-title")).to_have_text("帖子总结")
    expect(page.locator("#reader-ai-panel-caption")).to_have_text("只对当前帖子生成")
    assert page.evaluate("window.__readerAIRequests.length") == 0, "Opening a social post must not generate AI"

    set_mock(page, streaming_response("summary", [
        event("delta", {"text": "社媒帖子总结第一段。"}),
        event("delta", {"text": "\n这是点击后流式生成的第二段。"}, 600),
        event("done", {"artifact_id": "social-summary", "kind": "summary", "language": "zh",
                        "origin": "realtime", "usage": {"estimated": False}}),
    ]))
    activate_reader_control(page, "#reader-ai")
    expect(page.locator("#reader-ai-menu")).to_be_visible()
    assert page.evaluate("window.__readerAIRequests.length") == 0, "Opening the AI menu must not generate AI"
    capture(page, output, f"social-{width}-signed-in-menu.png")
    activate_reader_control(page, "#reader-ai-summary")
    expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
    capture(page, output, f"social-{width}-signed-in-summary-waiting.png")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("社媒帖子总结第一段。")
    expect(page.locator("#reader-ai-summary-copy")).not_to_contain_text("第二段")
    capture(page, output, f"social-{width}-signed-in-summary-streaming.png")
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("第二段")
    summary_request = check_request(page, 0, "summary")
    assert summary_request["body"]["feed_id"] in {"stash", "x-subscriptions", "community"}
    assert page.locator("#article-content").inner_html() == original_html
    assert "社媒帖子总结" not in page.locator("#article-content").inner_text()
    no_overflow(page)
    capture(page, output, f"social-{width}-signed-in-summary.png")

    set_mock(page, streaming_response("translation", [
        event("delta", {"text": "<p>社媒帖子的全文翻译结果。</p>"}),
        event("done", {"artifact_id": "social-translation", "kind": "translation", "language": "zh",
                        "origin": "realtime", "usage": {"estimated": False}}),
    ]))
    activate_reader_control(page, "#reader-ai-panel-close")
    activate_reader_control(page, "#reader-ai")
    expect(page.locator("#reader-ai-menu")).to_be_visible()
    activate_reader_control(page, "#reader-ai-translation-action")
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译完成 · 原文未被改写")
    expect(page.locator("#reader-ai-translation-heading")).to_have_text(title)
    assert page.locator("#reader-ai-source-content").inner_text() == original_text
    expect(page.locator("#reader-ai-result-content")).to_contain_text("社媒帖子的全文翻译结果")
    translation_request = check_request(page, 1, "translation")
    assert translation_request["body"]["feed_id"] == summary_request["body"]["feed_id"]
    assert translation_request["body"]["guid"] == summary_request["body"]["guid"]
    assert page.locator("#article-content").inner_html() == original_html
    assert page.locator("#article-title").inner_text() == title
    expect(page.locator("#reader-ai-login-guide")).to_have_count(0)
    assert page.evaluate("window.__readerAIRequests.length") == 2
    no_overflow(page)
    capture(page, output, f"social-{width}-signed-in-translation.png")
    assert not errors, errors
    context.close()
    return {"viewport": [width, height], "identity": "signed-in",
            "view": "social", "feed_id": summary_request["body"]["feed_id"],
            "summary_on_click_only": True, "summary_streamed": True, "translation_streamed": True,
            "same_endpoint_contract": True, "body_unchanged": True,
            "input_method": "touch tap" if width < 768 else "desktop click",
            "javascript_errors": errors}


def notification_ai_flow(browser, base, output, width):
    height = 844 if width < 768 else 900
    context = authenticated_context(browser, width, height, "light")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    open_notification_entry(page, base)
    original_html = page.locator("#article-content").inner_html()
    original_text = page.locator("#article-content").inner_text()
    title = page.locator("#article-title").inner_text()
    expect(page.locator("#reader-ai-panel-title")).to_have_text("通知总结")
    expect(page.locator("#reader-ai-panel-caption")).to_have_text("只对当前通知生成")
    assert page.evaluate("window.__readerAIRequests.length") == 0

    set_mock(page, streaming_response("summary", [
        event("delta", {"text": "通知总结第一段。"}),
        event("delta", {"text": "\n这是点击后流式生成的第二段。"}, 500),
        event("done", {"artifact_id": "notification-summary", "kind": "summary", "language": "zh",
                        "origin": "realtime", "usage": {"estimated": False}}),
    ]))
    activate_reader_control(page, "#reader-ai")
    expect(page.locator("#reader-ai-menu")).to_be_visible()
    assert page.evaluate("window.__readerAIRequests.length") == 0
    activate_reader_control(page, "#reader-ai-summary")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("通知总结第一段。")
    expect(page.locator("#reader-ai-summary-copy")).not_to_contain_text("第二段")
    expect(page.locator("#reader-ai-summary-copy")).to_contain_text("这是点击后流式生成的第二段。")
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    summary_request = check_request(page, 0, "summary")
    assert summary_request["body"]["feed_id"] == "software-updates"
    assert page.locator("#article-content").inner_html() == original_html
    assert "通知总结第一段。" not in page.locator("#article-content").inner_text()
    capture(page, output, f"notification-{width}-summary.png")

    set_mock(page, streaming_response("translation", [
        event("delta", {"text": "<p>通知更新全文译文。</p>"}),
        event("done", {"artifact_id": "notification-translation", "kind": "translation", "language": "zh",
                        "origin": "realtime", "usage": {"estimated": False}}),
    ]))
    activate_reader_control(page, "#reader-ai-panel-close")
    activate_reader_control(page, "#reader-ai")
    expect(page.locator("#reader-ai-menu")).to_be_visible()
    activate_reader_control(page, "#reader-ai-translation-action")
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译完成 · 原文未被改写")
    expect(page.locator("#reader-ai-translation-heading")).to_have_text(title)
    assert page.locator("#reader-ai-source-content").inner_text() == original_text
    expect(page.locator("#reader-ai-result-content")).to_contain_text("通知更新全文译文")
    translation_request = check_request(page, 1, "translation")
    assert translation_request["body"]["feed_id"] == summary_request["body"]["feed_id"]
    assert translation_request["body"]["guid"] == summary_request["body"]["guid"]
    assert page.locator("#article-content").inner_html() == original_html
    assert page.locator("#article-title").inner_text() == title
    assert page.evaluate("window.__readerAIRequests.length") == 2
    no_overflow(page)
    capture(page, output, f"notification-{width}-translation.png")
    assert not errors, errors
    context.close()
    return {"viewport": [width, height], "identity": "signed-in",
            "view": "notification", "feed_id": summary_request["body"]["feed_id"],
            "summary_on_click_only": True, "summary_streamed": True, "translation_streamed": True,
            "same_endpoint_contract": True, "body_unchanged": True,
            "input_method": "touch tap" if width < 768 else "desktop click",
            "javascript_errors": errors}


def parser_contract(page):
    result = page.evaluate("""async () => {
      const {createSSEParser} = await import('/reader/assets/reader-ai.js');
      const expected = [
        {event:'meta', data:{request_id:'split-utf8', cache:'runtime', kind:'summary'}},
        {event:'delta', data:{text:'跨字节中文 🌿'}},
        {event:'done', data:{artifact_id:'cached', kind:'summary', language:'zh',
          origin:'realtime', usage:{estimated:false}}}
      ];
      const source = ': heartbeat\\r\\n\\r\\n' +
        'event: meta\\r\\ndata: ' + JSON.stringify(expected[0].data) + '\\r\\n\\r\\n' +
        'event: delta\\ndata: {"text":\\ndata: "跨字节中文 🌿"}\\n\\n' +
        'event: done\\ndata: ' + JSON.stringify(expected[2].data);
      const bytes = new TextEncoder().encode(source);
      for (const size of [1,2,3,7,13,bytes.length]) {
        const events = [];
        const parser = createSSEParser(event => events.push(event));
        for (let offset=0; offset<bytes.length; offset+=size) parser.feed(bytes.slice(offset,offset+size));
        parser.finish();
        if (JSON.stringify(events) !== JSON.stringify(expected)) throw new Error('SSE chunk boundary: ' + size);
      }
      let rejected = false;
      try { createSSEParser(() => {}).feed(new TextEncoder().encode('event: delta\\ndata: {broken\\n\\n')); }
      catch { rejected = true; }
      if (!rejected) throw new Error('Malformed SSE JSON must fail');
      return {chunk_sizes:[1,2,3,7,13,bytes.length], utf8:true, crlf:true,
        multiline_data:true, heartbeat:true, final_frame_without_blank_line:true, malformed_json_rejected:true};
    }""")
    return result


def recovery_and_keyboard_flow(browser, base, output):
    context = authenticated_context(browser, 768, 900, "light")
    def reading_links(route):
        response = route.fetch()
        root = ET.fromstring(response.body())
        for node in root.iter():
            if node.tag in ("description", "{http://purl.org/rss/1.0/modules/content/}encoded") and "<p>" in (node.text or ""):
                node.text = '<p><a href="https://fixtures.example.org/source-reference">原文参考链接</a></p>' + node.text
        route.fulfill(response=response, body=ET.tostring(root, encoding="utf-8"))

    context.route("**/feeds/*.xml", reading_links)
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    page = context.new_page()
    page.emulate_media(reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    article(page, base)
    parser_results = parser_contract(page)

    # Outside pointer activation dismisses after click, so the pointerdown and
    # focus transition cannot preempt a menu item's own click handler.
    page.locator("#reader-ai").click()
    expect(page.locator("#reader-ai-menu")).to_be_visible()
    page.locator("#article-title").click()
    expect(page.locator("#reader-ai-menu")).to_be_hidden()

    # Keyboard menus cycle through available actions and Escape preserves the reader.
    page.locator("#reader-ai").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-ai-summary")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator("#reader-ai-translation-action")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator("#reader-ai-summary")).to_be_focused()
    page.keyboard.press("End")
    expect(page.locator("#reader-ai-translation-action")).to_be_focused()
    page.keyboard.press("Home")
    expect(page.locator("#reader-ai-summary")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#reader-ai-menu")).to_be_hidden()
    page.locator("#reader-ai").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-ai-summary")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-ai")).to_be_focused()
    expect(page.locator("#reader-ai-menu")).to_be_hidden()
    set_mock(page, cached_summary())
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    expect(page.locator("#reader-ai-copy")).to_be_visible()
    expect(page.locator("#reader-ai-panel-close")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#reader-ai-copy")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-ai-copy")).to_have_accessible_name("已复制")
    assert page.evaluate("navigator.clipboard.readText()") == page.locator("#reader-ai-summary-copy").inner_text()
    no_overflow(page)
    page.keyboard.press("Escape")
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    expect(page.locator("#reader-layer")).to_be_visible()
    # Returning to prose keeps the existing next/previous shortcuts working.
    previous_url = page.url
    previous_title = page.locator('#article-title').inner_text()
    page.locator('#article-view').click(position={'x': 5, 'y': 400})
    page.keyboard.press('j')
    expect(page).not_to_have_url(previous_url)
    page.keyboard.press('k')
    expect(page).to_have_url(previous_url)
    expect(page.locator('#article-title')).to_have_text(previous_title)

    # Collapsing a waiting panel keeps its request alive. Explicit cancellation
    # aborts it, and a later request starts cleanly.
    set_mock(page, streaming_response("summary", [event("delta", {"text": "不能进入下一篇的迟到结果"}, 1600)]))
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
    waiting_request = page.evaluate("window.__readerAIRequests.length - 1")
    expect(page.locator(".reader-ai-shimmer span").first).to_have_css("animation-name", "none")
    expect(page.locator("#reader-ai-panel")).to_have_css("border-top-left-radius", "16px")
    expect(page.locator("#reader-ai-panel")).to_have_css(
        "border-top-right-radius", "0px" if page.viewport_size["width"] >= 768 else "16px",
    )
    page.locator("#reader-ai-panel-close").click()
    assert waiting_request not in page.evaluate("window.__readerAIAborts")
    open_menu(page)
    expect(page.locator("#reader-ai-resume-summary")).to_be_visible()
    page.locator("#reader-ai-resume-summary").click()
    expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
    page.locator("#reader-ai-summary-cancel").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("生成已取消")
    assert waiting_request in page.evaluate("window.__readerAIAborts")
    set_mock(page, cached_summary())
    page.locator("#reader-ai-summary-retry").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    expect(page.locator("#reader-ai-summary-copy")).not_to_contain_text("迟到结果")
    page.locator("#reader-ai-panel-close").click()

    # A terminal SSE error and early EOF offer recovery, without raw upstream text.
    set_mock(page, streaming_response("summary", [
        event("delta", {"text": "只是一段尚未完成的结果"}),
        event("error", {"code": "ai_timeout", "retryable": True, "message": "raw-upstream-detail"}),
    ]))
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-error")).to_contain_text("生成超时")
    expect(page.locator("#reader-ai-summary-error")).not_to_contain_text("raw-upstream-detail")
    expect(page.locator("#reader-ai-summary-retry")).to_be_enabled()
    capture(page, output, "ai-timeout-retryable.png")
    set_mock(page, streaming_response("summary", [event("delta", {"text": "连接断开的结果"})]))
    page.locator("#reader-ai-summary-retry").click()
    expect(page.locator("#reader-ai-summary-error")).to_contain_text("连接提前结束")
    set_mock(page, cached_summary())
    page.locator("#reader-ai-summary-retry").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    expect(page.locator("#reader-ai-summary-copy")).not_to_contain_text("连接断开")
    page.locator("#reader-ai-panel-close").click()

    # The translation error surface retries the same contract and handles long HTML.
    set_mock(page, {"status": 503, "body": {"code": "ai_model_unconfigured"}})
    open_menu(page)
    page.locator("#reader-ai-translation-action").click()
    expect(page.locator("#reader-ai-translation-error")).to_contain_text("尚未配置")
    long_html = ('<p>译文重试成功 <a href="https://fixtures.example.org/translated-reference">译文参考链接</a></p>'
                 '<pre><code>' + "long_filename_" * 100 + "</code></pre>")
    set_mock(page, {"parts": [
        event("meta", {"request_id": "translation-retry", "kind": "translation", "cache": "runtime"}),
        event("delta", {"text": long_html}),
        event("done", {"artifact_id": "translation-cached", "kind": "translation", "language": "zh",
                       "origin": "realtime", "usage": {"estimated": False}}),
    ]})
    page.locator("#reader-ai-translation-retry").click()
    expect(page.locator("#reader-ai-result-content")).to_contain_text("译文重试成功")
    translation_checks = {'768': translation_accessibility_and_type(page)}
    no_overflow(page)
    capture(page, output, "768-translation-retry-long-code.png")

    # Mobile priority changes DOM/reading/link order; desktop always restores source-left.
    source_pane = page.locator(".reader-ai-source-pane")
    result_pane = page.locator(".reader-ai-result-pane")
    source_link = source_pane.get_by_role("link", name="原文参考链接")
    result_link = result_pane.get_by_role("link", name="译文参考链接")
    expect(source_link).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    translation_checks['390'] = translation_accessibility_and_type(page)
    page.locator('button[data-translation-focus="translated"]').click()
    expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-result-pane")
    expect(page.locator(".reader-ai-translation-panes").get_by_role("article").first).to_have_accessible_name("译文 · 简体中文")
    page.locator("#reader-ai-translation-close").focus()
    page.keyboard.press("Tab")
    expect(result_link).to_be_focused()
    no_overflow(page)
    capture(page, output, "390-translated-first-reading-order.png")
    page.locator('button[data-translation-focus="original"]').click()
    expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-source-pane")
    page.locator("#reader-ai-translation-close").focus()
    page.keyboard.press("Tab")
    expect(source_link).to_be_focused()
    page.locator('button[data-translation-focus="translated"]').click()
    page.set_viewport_size({"width": 1440, "height": 900})
    translation_checks['1440'] = translation_accessibility_and_type(page)
    expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-source-pane")
    assert source_pane.bounding_box()["x"] < result_pane.bounding_box()["x"]
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".reader-ai-translation-pane").first).to_have_class("reader-ai-translation-pane reader-ai-result-pane")
    page.keyboard.press("Escape")
    expect(page.locator('#reader-tools')).to_be_visible()
    expect(page.locator('#reader-ai')).to_be_focused()
    page.set_viewport_size({"width": 768, "height": 900})

    # A server-side access failure is shown inline and never opens a login prompt.
    set_mock(page, {"status": 503, "body": {"code": "ai_provider_unavailable"}})
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-error")).to_be_visible()
    expect(page.locator("#reader-ai-login-guide")).to_have_count(0)
    page.locator("#reader-ai-panel-close").click()

    # Leaving the article aborts its generation and clears the AI surface.
    set_mock(page, streaming_response("summary", [event("delta", {"text": "旧文章结果"}, 1600)]))
    open_menu(page)
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
    last_request = page.evaluate("window.__readerAIRequests.length - 1")
    page.locator("#reader-ai-panel-close").click()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    assert last_request in page.evaluate("window.__readerAIAborts")
    page.locator(".entry").nth(2).click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    assert not errors, errors
    context.close()
    return {"viewport": [768, 900], "keyboard_menu": True, "copy": True, "reduced_motion": True,
            "close_and_navigation_abort": True, "sse_error_and_early_eof_retry": True,
            "translation_retry": True, "http_503_inline_error": True, "parser": parser_results,
            "mobile_dom_and_tab_priority": True, "desktop_order_restored_on_resize": True,
            'translation_checks': translation_checks, "javascript_errors": errors}


def responsive_drawer_flow(browser, base, output, width, height, theme, *, safe_bottom=False):
    context = authenticated_context(browser, width, height, theme)
    if safe_bottom:
        def add_safe_area(route):
            response = route.fetch()
            route.fulfill(
                response=response,
                body=response.body() + b"\n:root{--safe-bottom:34px!important}\n",
            )
        context.route("**/reader/assets/continuity.css*", add_safe_area)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    article(page, base)
    if safe_bottom:
        assert page.locator("#reader-layer").evaluate(
            "e => getComputedStyle(e).getPropertyValue('--safe-bottom').trim()"
        ) == "34px"
        expect(page.locator("#reader-tools")).to_have_css("padding-bottom", "42px")
    original_html = page.locator("#article-content").inner_html()
    original_article_box = page.locator(".reader-article").bounding_box()
    original_scroll_top = page.locator("#article-view").evaluate("e => e.scrollTop")

    open_menu(page)
    menu_dock_bounds = menu_bounds_clear_of_dock(page)
    assert page.evaluate("window.__readerAIRequests.length") == 0
    set_mock(page, cached_summary())
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    measured = drawer_bounds(page, width, height)
    if safe_bottom:
        expect(page.locator("#reader-ai-panel")).to_have_css("padding-bottom", "34px")
    assert_article_unchanged(page, original_html, original_article_box, original_scroll_top)
    no_overflow(page)
    capture(page, output, f"T774-c2-{width}x{height}-{theme}-drawer.png")

    page.locator("#reader-ai-panel-close").click()
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    expect(page.locator("#reader-ai")).to_be_focused()
    assert_article_unchanged(page, original_html, original_article_box, original_scroll_top)
    assert page.evaluate("window.__readerAIRequests.length") == 1
    assert not errors, errors
    context.close()
    return {
        "viewport": [width, height], "theme": theme, "safe_bottom_34px": safe_bottom,
        "drawer_bounds": measured, "menu_and_dock_bounds": menu_dock_bounds,
        "article_unchanged": True, "focus_restored": True, "javascript_errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Browser evidence must stay outside the repository"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-ai-") as state:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (output / "fixture.log").open("w") as log:
            server = subprocess.Popen(
                ["uv", "run", "--no-sync", "python", str(ROOT / "tests/reader_views_fixture.py"),
                 "--state", state, "--port", str(port)],
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Synthetic reader fixture did not start")
                matrix = []
                browser_version = ""
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    browser_version = browser.version
                    matrix.append(signed_in_flow(browser, base, output, 1440, "light"))
                    matrix.append(signed_in_flow(browser, base, output, 1440, "dark"))
                    matrix.append(signed_in_flow(browser, base, output, 390, "light"))
                    matrix.append(signed_in_flow(browser, base, output, 390, "dark"))
                    guest = [guest_flow(browser, base, output, width, theme)
                             for width in (1440, 390) for theme in ("light", "dark")]
                    pending = [pending_session_flow(browser, base, signed_in, leave)
                               for signed_in, leave in ((True, False), (False, False), (True, True))]
                    races = [
                        session_race_flow(browser, base, action, subject, status)
                        for action in ("summary", "translation-action")
                        for subject, status in ((None, 200), ("fixture-B", 200), ("fixture-B", 401),
                                                ("fixture-B", 403), ("fixture-user", 200))
                    ]
                    failures = [session_failure_flow(browser, base, status) for status in (401, 403, None)]
                    unauthorized = [generation_unauthorized_flow(browser, base, width, kind)
                                    for width in (1440, 390) for kind in ("summary", "translation")]
                    expired = [expired_session_flow(browser, base, kind, resume)
                               for kind in ("summary", "translation") for resume in (False, True)]
                    social = [social_ai_flow(browser, base, output, width) for width in (1440, 390)]
                    notification = [notification_ai_flow(browser, base, output, width)
                                    for width in (1440, 390)]
                    recovery = recovery_and_keyboard_flow(browser, base, output)
                    responsive = [
                        responsive_drawer_flow(
                            browser, base, output, width, height, theme,
                            safe_bottom=(width == 390),
                        )
                        for width, height in ((1024, 900), (861, 900), (768, 900), (844, 390), (390, 844))
                        for theme in ("light", "dark")
                    ]
                    browser.close()
                results = {"fixture": "isolated SQLite + synthetic RSS + contract-shaped in-browser SSE mocks",
                           "chromium": browser_version,
                           "matrix": matrix, "guest": guest, "social": social,
                           "notification": notification, "pending": pending, "expired": expired,
                           "generation_unauthorized": unauthorized,
                           "session_races": races, "session_failures": failures,
                           "recovery_and_keyboard": recovery,
                           "responsive_drawer": responsive}
                (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                print(json.dumps(results, ensure_ascii=False, indent=2))
            finally:
                server.terminate()
                server.wait(timeout=10)


def capture(page, output, name):
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / name), full_page=False)


if __name__ == "__main__":
    main()
