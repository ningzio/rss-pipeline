"""Reader UX regressions in real Chromium, using isolated published RSS data.

Run: .venv/bin/python tests/browser_reader_audit.py --artifacts /path/outside/repo
Uses .venv for the fixture server and Playwright's Chromium for the walkthrough.
No production data/config, remote feeds, AI keys, or external image requests.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen

from browser_reader_controls import (
    BrowserErrors,
    choose_source,
    close_reader,
    open_sources,
    refresh,
)
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261220.001"
REPRESENTATIVE = {
    "R02": {"390-light"}, "R03": {"1440-light", "390-dark"},
    "R04": {"1440-dark"}, "R05": {"390-light"}, "R06": {"1440-light"},
    "R07": {"1440-light"}, "R08": {"390-light"}, "R09": {"1440-light"},
    "R10": {"390-dark"}, "R11": {"1440-light"}, "R12": {"1440-light"},
    "R13": {"390-light"}, "R14": {"1440-light"}, "R15": {"1440-light", "390-dark"},
}


def shot(page, output, name):
    parts = name.split("-")
    if parts[0] not in {"R00", "R01"} and "-".join(parts[2:4]) not in REPRESENTATIVE[parts[0]]:
        return
    page.screenshot(path=str(output / f"{name}.png"))


def load(page, base, query=""):
    page.goto(base + "/reader" + query)
    expect(page.locator("#refresh")).to_be_enabled()
    if page.evaluate("history.state?.list?.source") not in (None, "*"):
        choose_workflow(page, "*")
    expect(page.locator(".entry")).to_have_count(34)
    # The final empty feed can still replace list nodes after all 34 rows have
    # arrived. Wait for the scope load before interacting with those nodes.
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    expect(page.locator("#continuity-refresh")).to_have_attribute("aria-busy", "false")


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for selector in ("#article-view", "#timeline-view"):
        pane = page.locator(selector)
        if pane.is_visible():
            assert pane.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), selector

def choose_workflow(page, feed):
    title = {"engineering": "技术观察", "photography": "山野摄影",
             "world": "世界各地的城市、建筑与公共空间研究札记", "empty": "稍后更新",
             "*": "全部来源"}[feed]
    choose_source(page, title)


def check_reader_layout(page, width):
    mobile = width < 768
    layer = page.locator("#reader-layer")
    expect(layer).to_have_attribute("aria-modal", "true" if mobile else "false")
    native_modal = layer.evaluate("e => e.matches(':modal')")
    assert native_modal == mobile
    expect(page.locator("#shell-root")).to_have_js_property("inert", mobile)
    expect(page.locator("#timeline-view")).to_have_js_property("inert", True)
    nav = page.locator("#view-rail")
    if mobile:
        expect(nav).to_be_hidden()
        expect(page.locator("#view-bottom")).to_be_hidden()
    else:
        expect(nav).to_be_visible()
        expect(nav.locator(".active")).to_be_visible()
        nav.locator(".active").click(trial=True)
        rail = page.locator(".rail").bounding_box()
        assert rail["x"] == 0 and rail["width"] == 252, rail
    box = layer.bounding_box()
    assert box["x"] == (0 if mobile else 252) and box["x"] + box["width"] == width, box
    return {"width": width, "aria_modal": layer.get_attribute("aria-modal"),
            "native_modal": native_modal, "sidebar_visible": nav.is_visible(),
            "reader_left": box["x"], "reader_width": box["width"]}


def check_reader_focus(page, width, opener):
    expect(page.locator("#article-title")).to_be_focused()
    entered = page.evaluate("document.activeElement.id")
    back = page.locator("#back-to-list")
    expect(back).to_have_accessible_name("返回列表")
    box = back.bounding_box()
    x, y = (14, 3.5) if width < 768 else (288, 9.5)
    assert box["width"] == box["height"] == 44, box
    assert abs(box["x"] - x) <= 8 and abs(box["y"] - y) <= 8, box
    back.focus()
    page.keyboard.press("Shift+Tab")
    reverse_target = page.evaluate("document.activeElement.id")
    if width < 768:
        # At scrollTop zero the original link is the last enabled control.
        expect(page.locator("#original-link")).to_be_focused()
        page.keyboard.press("Tab")
        expect(back).to_be_focused()
    else:
        # Traverse the intervening source controls with real keyboard input.
        expect(page.locator("#reader-layer:focus-within")).to_have_count(0)
        for _ in range(10):
            if page.locator(".rail :focus").count():
                break
            page.keyboard.press("Shift+Tab")
        expect(page.locator(".rail :focus")).to_be_visible()
        expect(page.locator("#reader-layer")).to_be_visible()
    target = page.evaluate("document.activeElement.id")
    close_reader(page)
    expect(page.locator("#shell-root")).to_have_js_property("inert", False)
    expect(page.locator("#timeline-view")).to_have_js_property("inert", False)
    expect(opener).to_be_focused()
    return {"entered": entered, "shift_tab_from_back": reverse_target, "tab_sequence_end": target,
            "restored_to": opener.get_attribute("data-entry")}


def check_list_navigation(page, width, theme):
    expect(page.locator("#timeline-heading")).to_have_accessible_name("文章")
    expect(page.locator("#continuity-views")).to_have_accessible_name("选择阅读视图")
    mobile = width < 768
    active = page.locator("#view-bottom .active" if mobile else "#view-rail .active")
    expect(active).to_have_attribute("aria-pressed", "true")
    background, foreground = {
        (True, "light"): ("rgb(249, 234, 230)", "rgb(184, 50, 36)"),
        (True, "dark"): ("rgb(64, 44, 36)", "rgb(255, 137, 117)"),
        (False, "light"): ("rgb(25, 32, 28)", "rgb(255, 255, 255)"),
        (False, "dark"): ("rgb(239, 244, 236)", "rgb(32, 40, 35)"),
    }[mobile, theme]
    expect(active).to_have_css("background-color", background)
    expect(active).to_have_css("color", foreground)
    count = active.locator(".count")
    expect(count).to_have_count(1)
    if mobile:
        # The approved mobile navigation has no per-view count. Keep the existing
        # candidate count and verify its text against the active button fill.
        expect(count).to_have_css("background-color", "rgba(0, 0, 0, 0)")
        expect(count).to_have_css("color", foreground)
        contrast = count.evaluate("""e => {
          const rgb = value => (value.match(/[\\d.]+/g) || []).slice(0, 3).map(Number);
          const luminance = color => {
            const channels = rgb(color).map(value => {
              const channel = value / 255;
              return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
            });
            return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
          };
          const background = luminance(getComputedStyle(e.parentElement).backgroundColor);
          const text = luminance(getComputedStyle(e).color);
          return (Math.max(background, text) + 0.05) / (Math.min(background, text) + 0.05);
        }""")
        assert contrast >= 4.5, contrast
    else:
        badge_background, badge_foreground = {
            "light": ("rgb(215, 239, 113)", "rgb(53, 68, 27)"),
            "dark": ("rgb(202, 223, 102)", "rgb(45, 57, 19)"),
        }[theme]
        expect(count).to_have_css("background-color", badge_background)
        expect(count).to_have_css("color", badge_foreground)
    active.hover()
    expect(active).to_have_css("background-color", background)
    expect(active).to_have_css("color", foreground)
    page.mouse.move(0, 0)


def walk(page, context, base, output, width, theme):
    label = f"{width}-{theme}"
    load(page, base)
    check_list_navigation(page, width, theme)
    rows = page.locator(".entry")
    shot(page, output, f"R00-after-{label}-list")
    expect(page.locator("#unread-summary")).to_have_text("30 篇未读")

    # R08: a long workflow title must leave the unread count legible.
    choose_workflow(page, "world")
    summary = page.locator("#unread-summary" if width < 768 else "#continuity-summary")
    expect(summary).to_be_visible()
    expect(summary).to_have_text("3 篇未读")
    assert summary.bounding_box()["height"] < 24
    no_overflow(page)
    shot(page, output, f"R08-after-{label}-long-workflow")

    # R07: source selection is an inline index at every viewport.
    panel = open_sources(page)
    tab = panel.locator(".continuity-source-row").filter(has_text="技术观察")
    tab.focus()
    page.keyboard.press("Enter")
    expect(panel).to_be_hidden()
    expect(page.locator("#toggle-workflows")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#source-picker-name")).to_have_text("技术观察")
    page.keyboard.press("Tab")
    assert page.locator(":focus").is_visible()
    shot(page, output, f"R07-after-{label}-filter-focus")

    # R09/R10: preserve HTML word boundaries and long unbroken titles.
    expect(rows.filter(has_text="Small tools").locator(".entry-excerpt")).to_have_text(
        "A small beginning First paragraph. Second paragraph.",
    )
    shot(page, output, f"R09-after-{label}-excerpt")
    title = page.locator(".entry-title").filter(has_text="ReleaseNotes")
    assert title.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.clientHeight > 40")
    shot(page, output, f"R10-after-{label}-long-title")

    # R01: mobile and desktop have the same ordered article controls.
    opener = rows.first
    opener_key = opener.get_attribute("data-entry")
    opener.click()
    # AI artifacts are separate; the published original body retains its heading.
    expect(page.locator("#article-content .content-label")).to_have_count(0)
    expect(page.locator("#article-content h2")).to_have_text("写入队列与背压")
    expect(page.locator("#article-body-empty")).to_be_hidden()
    layout = check_reader_layout(page, width)
    expect(page.locator("#back-to-list")).to_be_visible()
    expect(page.locator("#previous-article, #next-article")).to_have_count(0)
    expect(page.locator("#reader-previous")).to_be_visible()
    expect(page.locator("#reader-previous")).to_be_disabled()
    expect(page.locator("#reader-next")).to_be_visible()
    expect(page.locator("#reader-next")).to_be_enabled()
    shot(page, output, f"R01-after-{label}-article")
    focus = check_reader_focus(page, width, opener)
    expect(opener).to_have_attribute("data-entry", opener_key)
    opener.click()
    expect(page.locator("#article-title")).to_be_focused()
    # R03: the reader owns its scroller. Return before refreshing the list.
    content = page.locator("#article-content")
    page.locator("#article-view").evaluate("e => e.scrollTop = 920")
    before = page.locator("#article-view").evaluate("e => e.scrollTop")
    assert before == 920
    page.wait_for_function("() => history.state.readTop === 920")
    direct = page.url
    shot(page, output, f"R03-after-{label}-reading-position")
    page.reload()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", before)
    close_reader(page)
    rail = page.locator("#timeline-scroll")
    rail.evaluate("e => e.scrollTop = 250")
    before_list = rail.evaluate("e => e.scrollTop")
    before_key = rows.first.get_attribute("data-entry")
    before_title = rows.first.locator(".entry-title").inner_text()
    refresh(page)
    assert rail.evaluate("e => e.scrollTop") == before_list
    expect(rows.first).to_have_attribute("data-entry", before_key)
    expect(rows.first.locator(".entry-title")).to_have_text(before_title)
    rows.first.click()
    expect(page.locator("#reader-loading")).to_be_hidden()
    assert page.url == direct
    after = page.locator("#article-view").evaluate("e => e.scrollTop")
    assert after == 0  # A new opening starts at the beginning; reload restores it.
    shot(page, output, f"R03-after-{label}-refresh-reset")
    # Code and wide tables scroll within their own blocks, never the document.
    scrolls = {}
    for selector in ("pre", ".article-table"):
        block = content.locator(selector)
        metrics = block.evaluate("""e => ({
            clientWidth: e.clientWidth, scrollWidth: e.scrollWidth, before: e.scrollLeft
        })""")
        assert metrics["scrollWidth"] > metrics["clientWidth"], (selector, metrics)
        assert metrics["before"] == 0, (selector, metrics)
        block.evaluate("e => e.scrollLeft = 150")
        metrics["after"] = block.evaluate("e => e.scrollLeft")
        assert metrics["after"] > 0, (selector, metrics)
        scrolls[selector] = metrics
        for sibling in ("pre", ".article-table"):
            expected = scrolls[sibling]["after"] if sibling in scrolls else 0
            expect(content.locator(sibling)).to_have_js_property("scrollLeft", expected)
        expect(page.locator("#article-view")).to_have_js_property("scrollLeft", 0)
        assert page.evaluate("window.scrollX") == 0
    no_overflow(page)
    print(label, "independent horizontal scrolling passed", scrolls)
    if width == 1440:
        page.keyboard.press("j")
        expect(page.locator("#article-title")).to_have_text("Small tools, long lives")
        page.keyboard.press("k")
        expect(page.locator("#article-title")).to_contain_text("SQLite in production")
    close_reader(page)
    expect(page.locator("#timeline-view")).to_be_visible()
    # R11: figure images keep their natural size, ratio and responsive bounds.
    load(page, base, "?audit=photo")
    choose_workflow(page, "photography")
    rows.filter(has_text="摄影师").click()
    image = content.locator("img")
    expect(image).to_be_visible()
    page.wait_for_function("() => document.querySelector('#article-content img').naturalWidth === 64")
    assert image.evaluate("e => Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)") < .01
    assert image.bounding_box()["width"] <= content.bounding_box()["width"]
    small_image = image.evaluate("""e => ({natural: [e.naturalWidth, e.naturalHeight],
      rendered: [e.getBoundingClientRect().width, e.getBoundingClientRect().height]})""")
    assert small_image["rendered"] == small_image["natural"] == [64, 64], small_image
    shot(page, output, f"R11-after-{label}-small-image")
    close_reader(page)
    choose_workflow(page, "photography")
    rows.first.click()
    image = content.locator("img")
    image.scroll_into_view_if_needed()
    page.wait_for_function("() => document.querySelector('#article-content img').naturalWidth > 100")
    ratio_error = image.evaluate("e => Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)")
    assert ratio_error < 0.01
    photo = image.evaluate("""e => ({natural: [e.naturalWidth, e.naturalHeight],
      rendered: [e.getBoundingClientRect().width, e.getBoundingClientRect().height]})""")
    assert abs(photo["rendered"][0] - min(photo["natural"][0],
               content.bounding_box()["width"])) < 1, photo
    shot(page, output, f"R00-after-{label}-photo")
    no_overflow(page)

    # R02 is a passing baseline scenario, retained as a regression safeguard.
    load(page, base, "?audit=return")
    if width == 390:
        row = rows.nth(17)
        row.scroll_into_view_if_needed()
        list_y = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
        row.click()
        page.keyboard.press("j")
        close_reader(page)
        expect(page.locator("#timeline-view")).to_be_visible()
        assert abs(page.locator("#timeline-scroll").evaluate("e => e.scrollTop") - list_y) < 2
        shot(page, output, f"R02-after-{label}-return-list")

    # R12: a different real tab reads an item; this list updates without refresh.
    unread = page.locator(".entry.unread").first
    key = unread.get_attribute("data-entry")
    # The count API resolves independently of the RSS list.
    expect(page.locator("#unread-summary")).to_have_text(re.compile(r"^\d+ 篇未读$"))
    count_before = int(page.locator("#unread-summary").inner_text().split()[0])
    selector = ".entry[data-entry=" + json.dumps(key) + "]"
    other = context.new_page()
    load(other, base)
    other.locator(selector).click()
    expect(page.locator(selector)).to_have_class(re.compile(r"(?:^| )read(?: |$)"))
    expect(page.locator("#unread-summary")).to_have_text(f"{count_before - 1} 篇未读")
    page.bring_to_front()
    shot(page, output, f"R12-after-{label}-other-tab")
    other.close()

    # R04: failed refresh preserves cached-in-memory articles and the active one.
    rows.first.click()
    current_title = page.locator("#article-title").inner_text()
    current_key = rows.first.get_attribute("data-entry")
    close_reader(page)
    page.route("**/feeds/engineering.xml", lambda route: route.fulfill(status=503, body="fixture"))
    refresh(page)
    expect(rows).to_have_count(34)
    cached = page.locator(".entry").filter(has=page.get_by_text(current_title, exact=True))
    expect(cached).to_have_attribute("data-entry", current_key)
    cached.click()
    expect(page.locator("#article-title")).to_have_text(current_title)
    close_reader(page)
    expect(page.locator("#feed-status")).to_contain_text("已保留可阅读的内容")
    shot(page, output, f"R04-after-{label}-failed-refresh")
    # A failed directory fetch also preserves data; recovery removes the warning.
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(status=503, body="fixture"))
    refresh(page)
    expect(rows).to_have_count(34)
    page.unroute("**/reader/api/subscriptions")

    # R05: first-load failure is different from an honestly empty workflow.
    page.goto(base + "/reader?audit=first-failure")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(rows).to_have_count(6)
    expect(page.locator("#feed-status")).to_contain_text("已保留可阅读的内容")
    choose_workflow(page, "engineering")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    expect(page.locator("#empty-copy")).to_contain_text("刷新重试")
    shot(page, output, f"R05-after-{label}-failed-feed")
    choose_workflow(page, "empty")
    expect(page.locator("#empty-title")).to_have_text("稍后更新暂时没有条目")
    expect(page.locator("#feed-status")).to_be_hidden()
    shot(page, output, f"R00-after-{label}-empty-workflow")
    page.unroute("**/feeds/engineering.xml")
    refresh(page)
    choose_workflow(page, "engineering")
    refresh(page)
    expect(rows).to_have_count(28)
    expect(page.locator("#feed-status")).to_be_hidden()

    # R15: a valid title-only feed item offers a way to keep reading.
    rows.filter(has_text="只提供标题").click()
    expect(page.locator("#article-body-empty")).to_contain_text("没有正文")
    expect(page.locator("#original-link")).to_have_attribute(
        "href", "https://fixtures.example.org/engineering/27",
    )
    shot(page, output, f"R15-after-{label}-empty-body")
    # Responsive switches and direct links keep the selected article reachable.
    direct = page.url
    resized = []
    for breakpoint in (1024, 1023, 768, 767, 390, 1440):
        page.set_viewport_size({"width": breakpoint, "height": 844})
        expect(page.locator("#article-view")).to_be_visible()
        resized.append(check_reader_layout(page, breakpoint))
        no_overflow(page)
    page.set_viewport_size({"width": width, "height": 1000 if width == 1440 else 844})
    page.goto(direct.replace("?audit=first-failure", "?audit=deep-link"))
    expect(page.locator("#article-title")).to_have_text("只提供标题的行业快讯")
    page.set_viewport_size({"width": 390, "height": 844})
    close_reader(page)
    expect(page.locator("#timeline-view")).to_be_visible()
    assert "#entry=" not in page.url
    page.set_viewport_size({"width": width, "height": 1000 if width == 1440 else 844})

    # R13: a missing article tells the reader what happened and how to recover.
    missing = quote(json.dumps(["engineering", fixture_guid("no-longer-published")], separators=(",", ":")))
    load(page, base, "?audit=missing#entry=" + missing)
    expect(page.locator("#reader-notice")).to_contain_text("这篇文章已不在当前订阅中")
    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator("#timeline-view")).to_be_visible()
    shot(page, output, f"R13-after-{label}-missing-link")
    choose_workflow(page, "*")
    expect(page.locator("#reader-notice")).to_be_hidden()
    page.goto(base + "/reader?audit=malformed#entry=%E0%A4%A")
    expect(page.locator("#reader-notice")).to_be_visible()
    expect(page.locator("#reader-layer")).to_be_hidden()
    choose_workflow(page, "*")
    expect(page.locator("#reader-notice")).to_be_hidden()
    no_overflow(page)
    return {"viewport": width, "theme": theme,
            "independent_scroll": scrolls,
            "reader_layout": layout, "reader_focus": focus, "resized_layouts": resized,
            "article_scroll_before_reload_and_after_reopen": [before, after],
            "list_scroll_preserved_on_refresh": before_list,
            "image_measurements": {"small": small_image, "photo": photo},
            "no_horizontal_overflow": True, "interactions": "passed"}


def slow_feed(browser, base, output):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block")
    page = context.new_page()
    errors = BrowserErrors(context, network=("/feeds/engineering.xml",))
    held = []
    page.route("**/reader/api/subscriptions", lambda route: held.append(route))
    page.goto(base + "/reader")
    expect(page.locator("#loading-state")).to_be_visible()
    expect(page.locator("#empty-state")).to_be_hidden()
    shot(page, output, "R06-after-1440-light-loading")
    stalled = []
    page.route("**/feeds/engineering.xml", lambda route: stalled.append(route))
    for route in held:
        route.continue_()
    page.unroute("**/reader/api/subscriptions")
    expect(page.locator(".entry")).to_have_count(6)
    expect(page.locator("#refresh")).to_be_disabled()
    shot(page, output, "R06-after-1440-light-pending-feed")
    page.locator(".entry").first.click()
    expect(page.locator("#article-view")).to_be_visible()
    # Use the real deadline: this catches a hanging request with no release.
    expect(page.locator("#refresh")).to_be_enabled(timeout=15000)
    expect(page.locator("#sync-status")).to_have_text("部分订阅未能读取，可点击刷新重试")
    assert stalled
    close_reader(page)
    expect(page.locator("#feed-status")).to_contain_text("已保留可阅读的内容")
    expect(page.locator(".entry")).to_have_count(6)
    for route in stalled:
        route.abort()
    result = {"healthy_rows_before_timeout": 6, "actual_request_timeout": "passed",
              **errors.result()}
    context.close()
    return result


def pwa(browser, base, output):
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors = BrowserErrors(context, network=("/reader/api/subscriptions",
                                             "/reader/api/auth/session"))
    load(page, base)
    # Seed an older cache before reinstallation to verify activation cleanup.
    page.evaluate("""async () => {
      const registration = await navigator.serviceWorker.ready;
      await registration.unregister();
      await caches.open('rss-reader-shell-20261206.7');
    }""")
    page.reload()
    page.wait_for_function("() => navigator.serviceWorker.controller !== null")
    page.wait_for_function("""async () =>
      !(await caches.keys()).includes('rss-reader-shell-20261206.7')""")
    page.evaluate("""async version => {
      const cache = await caches.open('rss-reader-shell-' + version);
      const response = await cache.match('/reader');
      const html = await response.text();
      const stale = html.replace('class="continuity-brand">漫读',
        'class="continuity-brand">漫读（旧版缓存）');
      if (stale === html) throw new Error('Visible brand sentinel was not installed');
      await cache.put('/reader', new Response(stale, {headers:{'Content-Type':'text/html'}}));
      const cssURL = '/reader/assets/reader.css?v=' + version;
      const css = await cache.match(cssURL).then(r => r.text());
      await cache.put(cssURL, new Response(css + '/* cached-version-sentinel */',
        {headers:{'Content-Type':'text/css'}}));
    }""", VERSION)
    page.reload()
    expect(page.locator(".continuity-brand")).to_be_visible()
    expect(page.locator(".continuity-brand")).to_have_text("漫读")
    result = page.evaluate("""async () => {
      const registration = await navigator.serviceWorker.ready;
      const css = await fetch('/reader/assets/reader.css?v=future-audit-version').then(r=>r.text());
      return {worker: registration.active.scriptURL, caches: await caches.keys(),
        exact_asset_version: !css.includes('cached-version-sentinel')};
    }""")
    assert result["worker"].endswith("/reader/sw.js?v=" + VERSION)
    assert result["caches"] == ["rss-reader-shell-" + VERSION]
    assert result["exact_asset_version"]
    shot(page, output, "R14-after-1440-light-fresh-shell")
    context.set_offline(True)
    page.reload()
    expect(page.locator(".continuity-brand")).to_be_visible()
    expect(page.locator(".continuity-brand")).to_have_text("漫读")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    result["offline_shell_with_honest_data_error"] = True
    result.update(errors.result())
    context.close()
    return result


def check_browser(base, output):
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    has_touch=width == 390, reduced_motion="reduce", service_workers="block",
                )
                seeded = ["rss-reader:read:v1:engineering:" + fixture_guid(f"engineering-{n}")
                          for n in range(5, 9)]
                # Context scripts also run in new about:blank tabs with no storage origin.
                context.add_init_script("""if (location.origin === """ + json.dumps(base) + """
                    && !localStorage.getItem('audit-seeded')) {
                  for (const key of """ + json.dumps(seeded) + """) localStorage.setItem(key, '1');
                  localStorage.setItem('audit-seeded','1');
                }""")
                page = context.new_page()
                errors = BrowserErrors(context, http=(("/feeds/engineering.xml", 503),
                    ("/reader/api/subscriptions", 503)))
                result = walk(page, context, base, output, width, theme)
                results.append({**result, **errors.result()})
                context.close()
        results.append({"slow_feed": slow_feed(browser, base, output)})
        results.append({"pwa": pwa(browser, base, output)})
        results.append({"chromium": browser.version})
        browser.close()
    (output / "T-15-regression-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryFile(mode="w+") as log:
        process = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), str(ROOT / "tests/reader_audit_fixture.py"),
             "--port", str(port)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen(base + "/healthz", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("Reader audit fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
