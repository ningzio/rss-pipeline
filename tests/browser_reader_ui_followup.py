"""T-413 approved reader refinements in Chromium with synthetic RSS/SSE only.

Run with --base-url pointing to reader_views_fixture.py and --artifacts outside
git. Touch gestures use Chromium input events, not dispatched DOM handlers.
"""

import argparse
import json
from pathlib import Path
from xml.sax.saxutils import escape

from browser_reader_ai import authenticated_context, cached_summary, event, set_mock
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]


def install(context, base, subject="fixture-user"):
    body = ('<p>背景正文保留链接与可横滚代码块，用于检查面板的焦点隔离。</p>'
            '<p><a href="https://fixtures.example.org/reference">背景参考链接</a></p>'
            '<pre tabindex="0"><code>' + 'const article = "unchanged"; ' * 40
            + '</code></pre>' + '<p>长文内容仍可在总结关闭后继续阅读。</p>' * 40)
    items = ''.join(
        f'<item><guid>{fixture_guid(f"followup-{i}")}</guid><title>阅读与思考：连续阅读的日常 {i + 1}</title>'
        '<pubDate>Fri, 11 Dec 2026 12:00:00 GMT</pubDate><source>阅读札记</source>'
        f'<description>{escape(body)}</description></item>' for i in range(2))
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": [{"id": "followup", "workflow_id": "followup", "view": "article",
                           "kind": "aggregation", "status": "ready", "title": "阅读札记",
                           "url": base + "/fixtures/followup.xml"}],
    }))
    context.route("**/fixtures/followup.xml", lambda r: r.fulfill(
        content_type="application/rss+xml", body='<rss version="2.0"><channel><title>Fixture</title>'
        + items + '</channel></rss>'))
    counts = {view: {"total": 0, "unread": 0, "entries": []} for view in (
        "article", "social", "notification", "picture", "video", "podcast")}
    counts["article"] = {"total": 2, "unread": 2, "entries": [
        {"feed_id": "followup", "guid": fixture_guid(f"followup-{i}"), "read": False} for i in range(2)]}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(json={
        "subject": subject, "views": counts}))
    context.add_init_script("""window.__touchEvidence = [];
      for (const name of ['pointerdown','pointerup']) document.addEventListener(name, e => {
        if (e.pointerType === 'touch') window.__touchEvidence.push({type:e.type,
          trusted:e.isTrusted, pointerType:e.pointerType, x:e.clientX, y:e.clientY});
      }, true);""")


def activate(page, selector):
    node = page.locator(selector)
    if page.viewport_size["width"] < 768:
        node.tap()
    else:
        node.click()


def open_ai(page, mock, kind="summary"):
    set_mock(page, mock)
    activate(page, "#reader-ai")
    activate(page, "#reader-ai-summary" if kind == "summary" else "#reader-ai-translation-action")


def borders(page, selector):
    values = page.locator(selector).evaluate_all("""nodes => {
      const rgb=s=>s.match(/[\\d.]+/g).map(Number);
      const bg=e=>{if(!e)return [255,255,255];const c=rgb(getComputedStyle(e).backgroundColor);
        return bg(e.parentElement).map((v,i)=>c[i]*(c[3]??1)+v*(1-(c[3]??1)));};
      const lum=c=>c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;})
        .reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
      const ratio=(a,b)=>(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05);
      return nodes.filter(e=>e.getClientRects().length).map(e=>{
        const s=getComputedStyle(e),c=rgb(s.borderTopColor),outer=bg(e.parentElement),inner=bg(e);
        return {text:e.textContent.trim(),border:s.borderTopColor,inside:inner,outside:outer,
          insideRatio:ratio(c,inner),outsideRatio:ratio(c,outer)};});
    }""")
    assert values, selector
    for value in values:
        assert min(value["insideRatio"], value["outsideRatio"]) > 3, value
    return values


def touch_drag(context, page, selector, dx=0, dy=80):
    box = page.locator(selector).bounding_box()
    x, y = box["x"] + 60, box["y"] + 28
    session = context.new_cdp_session(page)
    session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for step in range(1, 6):
        page.wait_for_timeout(30)  # Deliver a human-speed drag across separate frames.
        session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
            {"x": x + dx * step / 5, "y": y + dy * step / 5}]})
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    page.wait_for_timeout(100)  # Let Chromium complete the native touch gesture.
    session.detach()


def tab_loop(page, last):
    expect(page.locator("#reader-ai-panel-close")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator(last)).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#reader-ai-panel-close")).to_be_focused()
    trail = []
    for _ in range(8):
        page.keyboard.press("Tab")
        assert page.locator("#reader-ai-panel").evaluate("e=>e.contains(document.activeElement)")
        trail.append(page.evaluate("document.activeElement.id"))
    return trail


def verify(browser, base, out, width, theme):
    context = authenticated_context(browser, width, 844 if width == 390 else 900, theme)
    install(context, base)
    page = context.new_page()
    errors, console_errors = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda e: console_errors.append(e.text) if e.type == "error" else None)
    label = f"{width}-{theme}"
    record = {"viewport": [width, page.viewport_size["height"]], "theme": theme}
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(2)
    page.evaluate("document.fonts.ready")
    expect(page.locator("#timeline-heading")).to_have_css("font-weight", "600")
    expect(page.locator("#continuity-views svg")).to_be_visible()
    expect(page.locator(".read-label").first).to_have_text("未读")
    expect(page.locator("#article-list > .entry-with-audio").first).to_have_css("border-bottom-width", "1px")
    page.screenshot(path=str(out / f"{label}-home.png"))
    if width == 390:
        activate(page, "#continuity-views")
    nav = "#view-rail" if width >= 768 else "#view-bottom"
    counter = page.locator(nav + ' [data-view="article"]')
    expect(counter.locator(".count")).to_have_text("2")
    expect(counter).to_have_attribute("aria-label", "文章，2 条未读")
    expect(counter).to_have_attribute("data-count-total", "2")
    assert all("/" not in text for text in page.locator(nav + " .count").all_text_contents())
    page.screenshot(path=str(out / f"{label}-counts.png"))
    if width == 390:
        page.keyboard.press("Escape")
    activate(page, "#toggle-workflows")
    expect(page.locator(".source-index-heading h1")).to_have_css("font-weight", "600")
    activate(page, "#continuity-source-back")
    activate(page, ".entry >> nth=0")
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#article-title")).to_have_css("font-weight", "600")
    expect(page.locator(".article-read-state")).to_contain_text("已读")
    if width >= 768:
        expect(page.locator(".reader-bar-status")).to_be_visible()
    original = page.locator("#article-content").text_content()
    page.screenshot(path=str(out / f"{label}-reader.png"))
    activate(page, "#reader-ai")
    expect(page.locator("#reader-ai-menu [role=menuitem]:visible")).to_have_count(2)
    expect(page.locator("#reader-ai-menu")).not_to_contain_text("聊本文")
    page.screenshot(path=str(out / f"{label}-ai-menu.png"))
    set_mock(page, cached_summary())
    activate(page, "#reader-ai-summary")
    expect(page.locator("#reader-ai-summary-status")).to_have_text("总结已完成 · 原文未被改写")
    expect(page.locator("#reader-ai-panel .reader-ai-mark")).to_have_count(0)
    expect(page.locator("#reader-ai-panel")).not_to_contain_text("即将推出")
    record["copy_border"] = borders(page, "#reader-ai-copy")
    if width >= 768:
        page.locator("#reader-ai-copy").hover()
        record["copy_hover_border"] = borders(page, "#reader-ai-copy")
        page.mouse.move(0, 0)
    assert page.locator("#reader-ai-panel").evaluate("e=>e.matches(':modal')") == (width == 390)
    if width == 390:
        record["success_tabs"] = tab_loop(page, "#reader-ai-copy")
        # Native modal inertness is effective even without an inert attribute.
        page.locator("#article-content a").evaluate("e=>e.focus()")
        assert page.locator("#reader-ai-panel").evaluate("e=>e.contains(document.activeElement)")
        names = [node.get("name", {}).get("value") for node in
                 context.new_cdp_session(page).send("Accessibility.getFullAXTree")["nodes"]
                 if not node.get("ignored")]
        assert "背景参考链接" not in names, names
        before = page.locator("#article-view").evaluate("e=>e.scrollTop")
        page.touchscreen.tap(30, 150)
        assert page.locator("#article-view").evaluate("e=>e.scrollTop") == before
        page.mouse.move(80, 250)
        page.mouse.wheel(0, 300)
        touch_drag(context, page, "#article-title", dy=-80)
        assert page.locator("#article-view").evaluate("e=>e.scrollTop") == before
        expect(page.locator("#reader-ai-panel")).to_be_visible()
        record["background"] = {"keyboard_blocked": True, "ax_excluded": True,
                                 "outside_tap_and_scroll_blocked": True, "article_scroll": before}
    else:
        # Desktop remains usable alongside the nonmodal summary.
        page.locator("#article-content a").focus()
        expect(page.locator("#article-content a")).to_be_focused()
        panel_box = page.locator("#reader-ai-panel").bounding_box()
        article_box = page.locator(".reader-article").bounding_box()
        assert article_box["x"] + article_box["width"] <= panel_box["x"]
    page.screenshot(path=str(out / f"{label}-summary.png"))
    page.keyboard.press("Escape")
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-ai")).to_be_focused()

    if width == 390:
        open_ai(page, {"parts": [event("meta", {"request_id": "waiting", "cache": "miss",
                                                  "kind": "summary"}, 10000)]})
        expect(page.locator("#reader-ai-summary-status")).to_have_text("正在生成总结…")
        record["loading_tabs"] = tab_loop(page, "#reader-ai-panel-close")
        page.screenshot(path=str(out / f"{label}-loading.png"))
        last_request = page.evaluate("window.__readerAIRequests.length - 1")
        touch_drag(context, page, ".reader-ai-panel-head", dy=22)
        expect(page.locator("#reader-ai-panel")).to_be_visible()
        touch_drag(context, page, ".reader-ai-panel-head", dy=-45)
        expect(page.locator("#reader-ai-panel")).to_be_visible()
        touch_drag(context, page, ".reader-ai-panel-head", dx=70, dy=12)
        expect(page.locator("#reader-ai-panel")).to_be_visible()
        touch_drag(context, page, ".reader-ai-panel-head")
        expect(page.locator("#reader-ai-panel")).to_be_hidden()
        expect(page.locator("#reader-ai")).to_be_focused()
        assert last_request in page.evaluate("window.__readerAIAborts")
        record["swipe"] = {"short_up_horizontal_kept_open": True, "down_closed": True,
                            "request_aborted": True}
        page.screenshot(path=str(out / f"{label}-swipe-closed.png"))
        long_summary = cached_summary()
        long_summary["parts"][1] = event("delta", {"text": "总结段落供独立滚动。\n" * 100})
        open_ai(page, long_summary)
        expect(page.locator("#reader-ai-copy")).to_be_visible()
        body = page.locator(".reader-ai-panel-body")
        assert body.evaluate("e=>e.scrollHeight > e.clientHeight")
        touch_drag(context, page, ".reader-ai-panel-body", dy=-100)
        page.wait_for_function("document.querySelector('.reader-ai-panel-body').scrollTop > 0")
        expect(page.locator("#reader-ai-panel")).to_be_visible()
        record["long_summary_scrolled"] = body.evaluate("e=>e.scrollTop")
        assert record["long_summary_scrolled"] > 0
        for size in (768, 767, 1440, 390):
            page.set_viewport_size({"width": size, "height": 844})
            expect(page.locator("#reader-ai-panel")).to_be_visible()
            expect(page.locator("#reader-ai-panel")).to_have_js_property("open", True)
            assert page.locator("#reader-ai-panel").evaluate("e=>e.matches(':modal')") == (size < 768)
        page.keyboard.press("Escape")
        expect(page.locator("#reader-ai")).to_be_focused()
        record["resize_widths"] = [768, 767, 1440, 390]

    open_ai(page, {"status": 503, "body": {"code": "ai_provider_unavailable"}})
    expect(page.locator("#reader-ai-summary-status")).to_have_text("生成失败")
    if width == 390:
        record["error_tabs"] = tab_loop(page, "#reader-ai-summary-retry")
    page.screenshot(path=str(out / f"{label}-error.png"))
    set_mock(page, cached_summary())
    activate(page, "#reader-ai-summary-retry")
    expect(page.locator("#reader-ai-summary-status")).to_contain_text("总结已完成")
    activate(page, "#reader-ai-panel-close")
    expect(page.locator("#reader-ai")).to_be_focused()
    translated = {"parts": [
        event("meta", {"request_id": "translation", "cache": "preprocess", "kind": "translation"}),
        event("delta", {"text": "<p>译文分段显示，阅读位置保持清晰。</p>"}, 500),
        event("done", {"artifact_id": "translation", "kind": "translation", "language": "zh",
                       "origin": "preprocess", "usage": {"estimated": False}}, 1000)]}
    open_ai(page, translated, "translation")
    expect(page.locator("#reader-ai-translation-state")).to_have_text("正在翻译全文…")
    page.screenshot(path=str(out / f"{label}-translating.png"))
    expect(page.locator("#reader-ai-translation-state")).to_have_text("翻译完成 · 原文未被改写")
    record["translation_borders"] = borders(page, "#reader-ai-translation-close")
    if width == 390:
        record["order_borders"] = borders(page, "[data-translation-focus][type=button]")
        activate(page, "button[data-translation-focus=translated]")
        record["order_switched_borders"] = borders(page, "[data-translation-focus][type=button]")
    page.screenshot(path=str(out / f"{label}-translation.png"))
    page.keyboard.press("Escape")
    assert page.locator("#article-content").text_content() == original
    record["touch_events"] = page.evaluate("window.__touchEvidence")
    assert all(e["trusted"] for e in record["touch_events"])
    record.update(pageerrors=errors, console_errors=console_errors)
    assert not errors and not console_errors, record
    context.close()

    guest = browser.new_context(viewport={"width": width, "height": 844 if width == 390 else 900},
                                color_scheme=theme, has_touch=width == 390, service_workers="block")
    install(guest, base, None)
    anonymous_requests = []

    def anonymous_ai(route):
        request = route.request
        anonymous_requests.append({"body": request.post_data_json,
                                   "reader_subject": request.headers.get("x-reader-subject")})
        kind = request.post_data_json["kind"]
        body = "event: meta\ndata: {\"request_id\":\"guest\",\"kind\":\"summary\",\"cache\":\"miss\"}\n\n"
        body += "event: delta\ndata: {\"text\":\"匿名阅读仍可按需生成。\"}\n\n"
        body += "event: done\ndata: {\"artifact_id\":\"guest-result\",\"kind\":\"summary\",\"language\":\"zh\",\"origin\":\"realtime\",\"usage\":{\"estimated\":false}}\n\n"
        if kind == "translation":
            original = "<p>原文保持不变。</p>"
            body = "event: meta\ndata: {\"request_id\":\"guest-translation\",\"kind\":\"translation\",\"cache\":\"miss\"}\n\n"
            body += "event: delta\ndata: " + json.dumps({"text": original}, ensure_ascii=False) + "\n\n"
            body += "event: done\ndata: {\"artifact_id\":\"guest-translation\",\"kind\":\"translation\",\"language\":\"zh\",\"origin\":\"realtime\",\"usage\":{\"estimated\":false}}\n\n"
        route.fulfill(status=200, content_type="text/event-stream", body=body,
                      headers={"Cache-Control": "no-store"})

    guest.route("**/reader/api/ai/generate", anonymous_ai)
    page = guest.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda e: console_errors.append(e.text) if e.type == "error" else None)
    page.goto(base + "/reader")
    activate(page, ".entry >> nth=0")
    expect(page.locator("#reader-loading")).to_be_hidden()
    activate(page, "#reader-ai")
    activate(page, "#reader-ai-summary")
    expect(page.locator("#reader-ai-summary-status")).to_contain_text("已完成")
    assert anonymous_requests[0]["reader_subject"] is None
    assert anonymous_requests[0]["body"]["kind"] == "summary"
    record["anonymous_request"] = anonymous_requests[0]
    page.screenshot(path=str(out / f"{label}-anonymous-summary.png"))
    guest.close()
    assert not errors and not console_errors, record
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1440, 390):
            for theme in ("light", "dark"):
                results.append(verify(browser, args.base_url, out, width, theme))
                print(f"{width} {theme} passed", flush=True)
        (out / "results.json").write_text(json.dumps({"chromium": browser.version, "matrix": results},
                                                    ensure_ascii=False, indent=2))
        browser.close()


if __name__ == "__main__":
    main()
