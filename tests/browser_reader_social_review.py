"""Social review regressions with real Chromium and isolated synthetic feeds.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
Covers wording, read/undo, source filtering, loading/failure and metadata geometry.
"""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_social import (
    SUBSCRIPTIONS,
    TOTAL,
    feed_xml,
    fixtures,
    install_routes,
    row,
)
from browser_reader_views import no_overflow, source
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def choose(page):
    if page.viewport_size["width"] < 768:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(nav + ' [data-view="social"]').click()


def refresh(page):
    page.locator("#continuity-refresh").click()


def capture(page, output, name, selector=None):
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".jpg")), type="jpeg", quality=88, scale="css")
    if selector:
        page.locator(selector).first.screenshot(
            path=str(output / (name + "-detail2x.jpg")), type="jpeg", quality=88, scale="device")


def geometry(page):
    return page.locator(".social-entry").evaluate_all("""rows=>rows.map(row=>{
      const box=e=>e.getBoundingClientRect().toJSON();
      const css=e=>{const s=getComputedStyle(e);return Object.fromEntries(
        ['display','fontSize','lineHeight','fontWeight','gap','margin','padding','border','borderRadius',
         'boxShadow','color','backgroundColor','flexShrink','textOverflow','overflowWrap'] .map(k=>[k,s[k]]))};
      const selectors=['.social-byline','.social-avatar','.social-identity','.social-post-meta','.social-time',
        '.social-origin','.social-read-state','.social-post-content','.social-quote',
        '.social-quote-head svg','.social-more'];
      return {key:row.dataset.entry,box:box(row),elements:Object.fromEntries(selectors.map(sel=>{
        const e=row.querySelector(sel);return [sel,e?{box:box(e),css:css(e),text:e.textContent.slice(0,80),
          scrollWidth:e.scrollWidth,clientWidth:e.clientWidth}:null];}))};
    })""")


def normal(page, context, base, output, label):
    page.goto(base + "/reader")
    choose(page)
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#unread-summary")).to_have_text(f"{TOTAL} 条未读")
    expect(page.locator("#list-keyboard-hint")).to_have_text("Enter 打开帖子　J / K 切换帖子")
    expect(row(page, "quote").locator(".social-quote-head")).to_have_text("引用作者")
    expect(row(page, "nested").locator(".social-quote-head").first).to_have_text("引用内容")
    capture(page, output, label + "-list", ".social-byline")
    measured = geometry(page)
    for entry in measured:
        elements = entry["elements"]
        avatar = elements[".social-avatar"]["box"]
        identity = elements[".social-identity"]["box"]
        meta = elements[".social-post-meta"]["box"]
        content = elements[".social-post-content"]["box"]
        assert elements[".social-byline"]["css"]["display"] == "grid", entry
        assert abs(avatar["x"] - content["x"]) < 1, entry
        assert identity["x"] >= avatar["x"] + avatar["width"] - 1, entry
        assert abs(identity["x"] - meta["x"]) < 1, entry
        origin = elements[".social-origin"]
        assert origin["scrollWidth"] <= origin["clientWidth"] + 1, origin
    no_overflow(page)
    long_name = row(page, "long-name", "community")
    long_name.scroll_into_view_if_needed()
    capture(page, output, label + "-long-name", ".social-byline")
    long_name.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#social-reading-meta .social-avatar")).to_have_count(1)
    expect(page.locator("#article-origin")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(long_name).to_be_focused()
    community = row(page, "community", "community")
    expect(community.locator(".social-more")).to_be_visible()
    community.locator(".social-more").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#article-content")).to_contain_text("这是社区长文")
    no_overflow(page)
    capture(page, output, label + "-reader", "#social-reading-meta")
    page.keyboard.press("Escape")
    short = row(page, "short")
    short.focus()
    page.keyboard.press("Space")
    expect(page.locator("#reader-layer")).to_be_visible()
    with page.expect_popup() as popup:
        page.locator("#original-link").click()
    assert popup.value.url == "https://x.com/fixture/status/short"
    popup.value.close()
    capture(page, output, label + "-short-reader", "#social-reading-meta")
    page.keyboard.press("Escape")
    expect(short).to_have_class(re.compile(r"\bread\b"))
    page.reload()
    expect(row(page, "short")).to_have_class(re.compile(r"\bread\b"))
    source(page, "空来源")
    expect(page.locator("#empty-title")).to_have_text("这里还没有帖子")
    capture(page, output, label + "-empty-source")
    source(page, "全部")
    page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".social-entry.unread")).to_have_count(0)
    expect(page.locator("#read-undo-message")).to_contain_text("条帖子标为已读")
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator("#empty-title")).to_have_text("没有未读帖子")
    expect(page.locator("#empty-copy")).to_have_text("所有帖子仍在这里，可以切回全部继续阅读。")
    expect(page.locator("#empty-action")).to_have_text("查看全部帖子")
    capture(page, output, label + "-unread-empty", "#empty-state")
    page.locator("#undo-read").click()
    expect(page.locator(".social-entry").first).to_be_visible()
    page.locator('[data-read-filter="all"]').click()
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    source(page, "X 订阅")
    expect(page.locator(".social-entry")).to_have_count(15)
    page.locator("#toggle-workflows").click()
    expect(page.locator(".source-index-detail").first).to_have_text(f"{TOTAL} 条帖子")
    capture(page, output, label + "-sources")
    page.locator("#continuity-source-back").click()
    assert page.locator(".social-entry").count() == 15
    page.go_back()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    return {"geometry": measured, "checks": "wording, alignment, long name, original, keyboard, "
            "read persistence, source, unread-empty, bulk undo, history"}


def states(browser, base, output, width, height, theme):
    results = {}
    for mode in ("loading", "failure", "empty", "no-sources", "directory-failure", "cached"):
        context = browser.new_context(viewport={"width": width, "height": height},
                                      color_scheme=theme, service_workers="block")
        install_routes(context, base)
        held, errors = [], []
        if mode == "no-sources":
            context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
                json={"subscriptions": []}))
        elif mode == "directory-failure":
            context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
                status=503, json={"detail": "synthetic directory failure"}))
        if mode in {"loading", "failure", "empty"}:
            def feed(route):
                if mode == "loading":
                    held.append(route)
                else:
                    route.fulfill(status=503 if mode == "failure" else 200,
                                  content_type="application/rss+xml", body=feed_xml([]))
            context.route("**/feeds/*.xml", feed)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/reader")
        choose(page)
        if mode == "loading":
            expect(page.locator("#loading-state")).to_be_visible()
            expect(page.locator("#empty-state")).to_be_hidden()
        elif mode == "cached":
            expect(page.locator(".social-entry")).to_have_count(TOTAL)
            context.route("**/feeds/*.xml", lambda route: held.append(route))
            refresh(page)
            expect(page.locator("#feed-status")).to_have_text(
                "正在刷新，已显示的帖子可以继续阅读。")
            expect(page.locator(".social-entry")).to_have_count(TOTAL)
        else:
            expect(page.locator("#refresh")).to_be_enabled()
            expect(page.locator("#empty-state")).to_be_visible()
            expect(page.locator("#empty-title")).to_have_text(
                "订阅暂时不可用" if "failure" in mode else
                "还没有社媒订阅" if mode == "no-sources" else "这里还没有帖子")
        capture(page, output, f"{width}-{theme}-{mode}")
        results[mode] = {"cards": page.locator(".social-entry").count(),
                         "status": page.locator("#feed-status").inner_text(),
                         "empty": page.locator("#empty-title").inner_text()}
        if mode == "loading":
            for route in held:
                key = urlparse(route.request.url).path.split("/")[-1].removesuffix(".xml")
                route.fulfill(content_type="application/rss+xml", body=feed_xml(fixtures(base).get(key, [])))
            expect(page.locator(".social-entry")).to_have_count(TOTAL)
        elif mode == "cached":
            for route in held:
                route.fulfill(status=503, body="synthetic failure")
            expect(page.locator("#feed-status")).to_contain_text("已保留")
            expect(page.locator(".social-entry")).to_have_count(TOTAL)
            capture(page, output, f"{width}-{theme}-cached-failure")
        elif mode in {"failure", "directory-failure"}:
            if mode == "directory-failure":
                context.unroute("**/reader/api/subscriptions")
                context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
                    json={"subscriptions": SUBSCRIPTIONS}))
            else:
                context.unroute("**/feeds/*.xml", feed)
            refresh(page)
            expect(page.locator(".social-entry")).to_have_count(TOTAL)
        assert not errors, errors
        context.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results, errors = {}, []
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width, height, theme in ((1440, 1000, "light"), (1440, 1000, "dark"),
                                     (390, 844, "light"), (390, 844, "dark"),
                                     (320, 800, "light"), (768, 900, "dark")):
            label = f"{width}-{theme}"
            print(label, flush=True)
            context = browser.new_context(viewport={"width": width, "height": height},
                                          device_scale_factor=2, color_scheme=theme,
                                          service_workers="block")
            def external(route):
                if urlparse(route.request.url).hostname not in {"127.0.0.1", "localhost"}:
                    route.fulfill(body="synthetic destination")
                else:
                    route.continue_()
            context.route("**/*", external)
            install_routes(context, args.base_url)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            results[label] = normal(page, context, args.base_url, output, label)
            context.close()
            if width in {1440, 390}:
                results[label]["states"] = states(browser, args.base_url, output, width, height, theme)
        assert not errors, errors
        results["pageerrors"] = errors
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("Social review passed", flush=True)


if __name__ == "__main__":
    main()
