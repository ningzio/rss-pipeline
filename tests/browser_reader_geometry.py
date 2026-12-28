"""Run against tests/reader_views_fixture.py with --base and --artifacts outside git."""

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from itertools import combinations
from pathlib import Path

from browser_reader_ai import (
    ROOT,
    authenticated_context,
    drawer_bounds,
    menu_bounds_clear_of_dock,
    no_overflow,
    open_menu,
)
from browser_reader_today_filter import READING_TITLE, VIEWS, pick_source, select_view
from playwright.sync_api import expect, sync_playwright

WRAP_TITLE = "一二三四五六七八九十一二三"


def open_list(browser, base, width, height, theme, errors, title=None):
    context = authenticated_context(browser, width, height, theme, signed_in=bool(title))
    page = context.new_page()

    def local_only(route):
        url = route.request.url
        if url.startswith(base + "/") and "/api/ai/" not in url:
            route.fallback()
        else:
            errors.append(url)
            route.abort()

    if title:
        def rename_article(route):
            response = route.fetch()
            rss = ET.fromstring(response.body())
            rss.find("./channel/item/title").text = title
            route.fulfill(response=response, body=ET.tostring(rss, encoding="utf-8"))

        context.route("**/feeds/solidot.xml", rename_article)
    page.route("**/*", local_only)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    return page


def layout(page):
    no_overflow(page)
    return {
        "title": page.locator("#article-title").bounding_box(),
        "meta": page.locator("#reading-meta").bounding_box(),
        "body": page.locator("#article-content").bounding_box(),
        "html_sha256": hashlib.sha256(page.locator("#article-content").inner_html().encode()).hexdigest(),
        "scroll": page.locator("#article-view").evaluate("e => e.scrollTop"),
    }


def drawer(page, output, label, title, scroll=0):
    page.locator(".entry").filter(has_text=title).click()
    expect(page.locator("#article-title")).to_have_text(title)
    expect(page.locator("#reader-loading")).to_be_hidden()
    page.evaluate("document.fonts.ready")
    if scroll:
        page.locator("#article-view").evaluate("(e, y) => e.scrollTop = y", scroll)
        expect(page.locator("#article-view")).to_have_js_property("scrollTop", scroll)
    before = layout(page)
    page.screenshot(path=output / f"{label}-before.png")
    open_menu(page)
    bounds = menu_bounds_clear_of_dock(page)
    gap = bounds["dock"]["y"] - bounds["menu"]["y"] - bounds["menu"]["height"]
    # The shared fetch mock returns a local 503 when the response queue is empty.
    page.locator("#reader-ai-summary").click()
    expect(page.locator("#reader-ai-summary-error")).to_be_visible()
    panel = drawer_bounds(page, **page.viewport_size)
    opened = layout(page)
    page.screenshot(path=output / f"{label}-open.png")
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#reader-ai-summary-retry")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#reader-ai-panel-close")).to_be_focused()
    if scroll:
        page.keyboard.press("Escape")
    else:
        page.locator("#reader-ai-panel-close").click()
    expect(page.locator("#reader-ai")).to_be_focused()
    expect(page.locator("#reader-ai-panel")).to_be_hidden()
    closed = layout(page)
    assert page.evaluate("window.__readerAIRequests.length") == 1
    page.context.close()
    return dict(label=label, before=before, opened=opened, closed=closed, panel=panel,
                gap=gap, bounds=bounds, focus_restored=True, tab_cycle=True)


def navigation(page):
    return page.evaluate("""() => {
      const boxes = {};
      for (const el of document.querySelectorAll('.rail a, .rail button, #reader-topbar button, #view-bottom button')) {
        const {x,y,width,height} = el.getBoundingClientRect();
        if (!width || !height) continue;
        const hit = document.elementFromPoint(x+width/2, y+height/2)?.closest('button,a');
        const name = e => e?.dataset.view || e?.id || e?.classList[0];
        boxes[name(el)] = {x,y,width,height,hit:name(hit),center:hit===el};
      }
      return {width:innerWidth, height:innerHeight, scrollWidth:document.documentElement.scrollWidth,
              boxes};
    }""")


def check_navigation(page, output, label):
    data = navigation(page)
    page.screenshot(path=output / f"{label}.png")
    boxes = data["boxes"]
    assert data["scrollWidth"] == data["width"], data
    for name, box in boxes.items():
        assert box["center"] and min(box["width"], box["height"]) >= 44, (name, box)
        assert 0 <= box["x"] <= data["width"] - box["width"], box
        assert 0 <= box["y"] <= data["height"] - box["height"], box
    for a, b in combinations(boxes.values(), 2):
        assert (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"]), (a, b)
    mobile = data["width"] < 768
    if mobile:
        assert len(boxes) == 8 and "mobile-more-trigger" in boxes
        assert page.locator("#view-bottom").bounding_box()["height"] == 72
    else:
        assert {*VIEWS, "rail-brand", "continuity-refresh", "rail-settings",
                "reader-account"} <= set(boxes)
        assert page.locator(".rail").bounding_box()["width"] == 252
    page.evaluate("""() => {
      window.clicks = [];
      document.addEventListener('click', event => {
        const el = event.target.closest('button,a');
        if (event.isTrusted && el) window.clicks.push(el.dataset.view || el.id || el.classList[0]);
      }, true);
    }""")
    for view in (*VIEWS[1:], "article"):
        select_view(page, view)
        no_overflow(page)
    page.locator("#continuity-refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator(".rail-settings").click()
    expect(page.locator("#settings-root")).to_be_visible()
    assert page.url.split("?", 1)[0].endswith("/reader/settings"), page.url
    page.go_back()
    expect(page.locator("#view-rail [data-view=article]") if not mobile else page.locator("#view-bottom [data-view=article]")).to_be_visible()
    if not mobile:
        page.locator("#reader-account").click()
        expect(page.locator("dialog.ac-menu[open]")).to_contain_text("登录后同步")
        page.keyboard.press("Escape")
        expect(page.locator("dialog.ac-menu[open]")).to_have_count(0)
        pick_source(page, "小众软件")
        expect(page.locator("#source-picker-name")).to_have_text("小众软件")
    data["trusted_clicks"] = page.evaluate("window.clicks")
    assert set(boxes) - {"rail-brand", "rail-settings", "reader-topbar-refresh"} <= set(data["trusted_clicks"]), data
    page.context.close()
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    errors, drawers, nav = [], [], {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for theme in ("light", "dark"):
            for w, h in ((1440, 900), (390, 844), (320, 844), (844, 390)):
                label = f"{w}x{h}-{theme}"
                page = open_list(browser, args.base, w, h, theme, errors)
                nav[label] = check_navigation(page, output, label)
                print(label, nav[label]["trusted_clicks"])
                for title in ([READING_TITLE, WRAP_TITLE] if w == 1440 else [READING_TITLE]):
                    page = open_list(browser, args.base, w, h, theme, errors, title)
                    case = label + ("-wrap" if title == WRAP_TITLE else "-standard")
                    result = drawer(page, output, case, title, 180 if w in (320, 844) else 0)
                    drawers.append(result)
                    print(case, result["panel"], result["gap"], result["opened"])
                    assert result["before"] == result["opened"] == result["closed"], result
                    assert abs(result["gap"] - 8) <= .5, result
                    if w < 768:
                        assert abs(result["panel"]["height"] - 396) <= 1, result
                    if title == WRAP_TITLE:
                        assert abs(result["before"]["title"]["height"] - 75.516) < 1, result
        results = dict(chromium=browser.version, drawers=drawers, navigation=nav, errors=errors)
        (output / "geometry.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
