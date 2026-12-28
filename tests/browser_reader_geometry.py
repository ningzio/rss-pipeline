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


def open_list(browser, base, width, height, theme, errors, title=None, *, signed_in=None,
              session_user=None, broken_avatar=False, expected_http_failures=None):
    if signed_in is None:
        signed_in = bool(title)
    context = authenticated_context(browser, width, height, theme, signed_in=signed_in)
    if session_user is not None:
        context.route(
            "**/reader/api/auth/session",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "kind": "user", "authenticated": True, "user": session_user,
                }),
            ),
        )
    if broken_avatar:
        context.route(
            "**/fixtures/avatar-404.png",
            lambda route: route.fulfill(status=404, content_type="text/plain", body="missing"),
        )
    page = context.new_page()
    expected_http_failures = expected_http_failures if expected_http_failures is not None else []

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
    def console_error(message):
        if message.type != "error":
            return
        location = message.location.get("url", "")
        if broken_avatar and ("avatar-404.png" in location or "404" in message.text):
            expected_http_failures.append({"kind":"console","text":message.text,"url":location})
        else:
            errors.append(message.text)

    page.on("console", console_error)
    page.on("response", lambda response: expected_http_failures.append({
        "kind":"response","status":response.status,"url":response.url,
    }) if broken_avatar and response.status == 404 and "avatar-404.png" in response.url else None)
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    return page


def account_visual(page, expected, label):
    result = page.evaluate("""expected => {
      const button = document.querySelector('#reader-account');
      const visual = expected === 'guest-label'
        ? button.querySelector(':scope > span:not(.ac-avatar)')
        : button.querySelector(':scope > svg, :scope > .ac-avatar');
      if (!visual) return {aria:button.getAttribute('aria-label'), visual:null};
      const rect = visual.getBoundingClientRect(), style = getComputedStyle(visual);
      const hit = document.elementFromPoint(rect.x+rect.width/2, rect.y+rect.height/2)
        ?.closest('button,a');
      return {
        aria:button.getAttribute('aria-label'), tag:visual.tagName, className:visual.className,
        box:{x:rect.x,y:rect.y,width:rect.width,height:rect.height}, display:style.display,
        visibility:style.visibility, opacity:style.opacity,
        visible:rect.width>0 && rect.height>0 && style.display!=='none'
          && style.visibility==='visible' && Number(style.opacity)>0,
        centerHit:hit===button,
      };
    }""", expected)
    assert result["visible"] and result["centerHit"], (label, result)
    assert result["box"]["width"] >= 16 and result["box"]["height"] >= 16, (label, result)
    assert result["aria"] == ("登录" if expected.startswith("guest") else "账户菜单"), (label, result)
    if expected == "guest":
        assert result["tag"].lower() == "svg", (label, result)
    elif expected == "guest-label":
        assert result["tag"] == "SPAN" and result["className"] == "", (label, result)
    else:
        assert result["className"] == "ac-avatar", (label, result)
        assert result["tag"] in {"SPAN", "IMG"}, (label, result)
    return result


def account_visibility_flow(browser, base, output, theme, state, errors, expected_http_failures):
    signed_in = state != "guest"
    session_user = None if not signed_in else {
        "id": "fixture-user", "display_name": "测试读者",
    }
    broken_avatar = state == "broken-picture-fallback"
    if broken_avatar:
        session_user["picture"] = base + "/fixtures/avatar-404.png"
    page = open_list(
        browser, base, 844, 390, theme, errors, signed_in=signed_in,
        session_user=session_user, broken_avatar=broken_avatar,
        expected_http_failures=expected_http_failures,
    )
    account = page.locator("#reader-account")
    if broken_avatar:
        expect(account.locator("span.ac-avatar")).to_be_visible()
        expect(account.locator("img.ac-avatar")).to_have_count(0)
    visual = account_visual(page, "guest" if not signed_in else "avatar-fallback", state)
    page.screenshot(path=output / f"account-844x390-{theme}-{state}.png")
    page.evaluate("""() => {
      window.accountTrustedClicks = 0;
      document.querySelector('#reader-account').addEventListener('click', event => {
        if (event.isTrusted) window.accountTrustedClicks += 1;
      });
    }""")
    account.click()
    expect(page.locator("dialog.ac-menu[open]")).to_be_visible()
    assert page.evaluate("window.accountTrustedClicks") == 1
    page.keyboard.press("Escape")
    expect(page.locator("dialog.ac-menu[open]")).to_have_count(0)

    page.set_viewport_size({"width": 844, "height": 900})
    page.wait_for_timeout(100)
    resized = account_visual(
        page, "guest-label" if not signed_in else "avatar-fallback", state,
    )
    setting = page.locator(".rail-settings")
    setting_box = setting.bounding_box()
    setting_icon = setting.locator("svg").bounding_box()
    assert setting_box and setting_icon and setting_icon["width"] > 0 and setting_icon["height"] > 0
    setting_style = setting.locator("svg").evaluate("e => getComputedStyle(e).visibility")
    assert setting_style == "visible", (state, setting_style, setting_box, setting_icon)
    account.click()
    expect(page.locator("dialog.ac-menu[open]")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("dialog.ac-menu[open]")).to_have_count(0)
    page.screenshot(path=output / f"account-844x900-{theme}-{state}.png")
    page.context.close()
    return {"theme":theme,"state":state,"compact_visual":visual,"resized_visual":resized,
            "trusted_clicks":2,"settings_icon_visible_after_resize":True,
            "broken_picture_fell_back_to_initial":broken_avatar}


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
        if data["width"] == 844:
            data["account_visual"] = account_visual(page, "guest", label)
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
    errors, drawers, nav, expected_http_failures = [], [], {}, []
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
        accounts = [
            account_visibility_flow(browser,args.base,output,theme,state,errors,expected_http_failures)
            for theme in ("light","dark")
            for state in ("guest","no-picture-fallback","broken-picture-fallback")
        ]
        results = dict(chromium=browser.version, drawers=drawers, navigation=nav,
                       account_visibility=accounts, errors=errors,
                       expected_http_failures=expected_http_failures)
        (output / "geometry.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
