"""T-67 runtime regressions in Chromium, backed by reader_views_fixture only.

Run with Playwright's Python environment and --artifacts outside this repository.
Creates its own staging server, fixture config and SQLite state under a temp dir.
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

from browser_reader_design import contrast
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "rss-reader:read:v1:"
COUNTS = {"article": 25, "social": 4, "picture": 2, "video": 0, "notification": 2, "podcast": 0}


def load(page, base):
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(25)
    expect(page.locator("#refresh")).to_be_enabled()


def view(page, name):
    if page.viewport_size["width"] < 768 and page.locator("body.continuity").count():
        page.locator("#continuity-views").click()
    nav = "#view-rail" if page.viewport_size["width"] >= 768 else "#view-bottom"
    page.locator(nav + f' [data-view="{name}"]').click()
    expect(page.locator(".entry")).to_have_count(COUNTS[name])


def source(page, title):
    if page.locator("body.continuity").count():
        if title == "全部":
            if page.viewport_size["width"] < 768:
                page.locator("#continuity-views").click()
            nav = "#view-rail" if page.viewport_size["width"] >= 768 else "#view-bottom"
            page.locator(nav + " .active").click()
            return
        page.locator("#toggle-workflows").click()
        page.locator(".continuity-source-row").filter(has=page.locator(".source-index-name", has_text=re.compile("^" + re.escape(title)))).click()
        expect(page.locator("#continuity-source-index")).to_be_hidden()
        return
    if page.viewport_size["width"] < 768:
        page.locator("#toggle-workflows").click()
    page.locator(".source-row").filter(has=page.locator(".filter-name", has_text=re.compile("^" + re.escape(title) + "$"))).click()
    if page.viewport_size["width"] < 768:
        expect(page.locator("#source-scrim")).to_be_hidden()


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for selector in ("#timeline-view", "#article-view"):
        node = page.locator(selector)
        if node.is_visible():
            assert node.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), selector


def capture(page, out, label, state):
    page.screenshot(path=str(out / f"{label}-{state}.png"))


def check_targets(page, selectors):
    for selector in selectors:
        for node in page.locator(selector).all():
            if node.is_visible():
                box = node.bounding_box()
                assert box["width"] >= 43.9 and box["height"] >= 43.9, (selector, box)


def check_view_selection(page, selected):
    nav = "#view-rail" if page.viewport_size["width"] >= 768 else "#view-bottom"
    buttons = page.locator(nav + " [data-view]")
    expect(page.locator(nav + " .active")).to_have_attribute("data-view", selected)
    assert buttons.evaluate_all("nodes => nodes.map(e => e.dataset.view)") == list(COUNTS)
    states = buttons.evaluate_all("""nodes => {
      const probe = document.createElement('span');
      document.body.append(probe);
      const color = token => {
        probe.style.color = `var(${token})`;
        return getComputedStyle(probe).color;
      };
      const accent = color('--accent'), muted = color('--muted');
      probe.remove();
      return nodes.map(e => {
        const s = getComputedStyle(e);
        return {view: e.dataset.view, pressed: e.getAttribute('aria-pressed'),
          colors: [e, ...e.querySelectorAll('svg, span')].map(n => getComputedStyle(n).color),
          expected: e.classList.contains('active') ? accent : muted,
          background: s.backgroundColor, outline: s.outlineStyle, shadow: s.boxShadow,
          borders: ['Top', 'Right', 'Bottom', 'Left'].map(side =>
            s[`border${side}Width`] === '0px' || s[`border${side}Color`] === 'rgba(0, 0, 0, 0)')};
      });
    }""")
    for state in states:
        assert state["pressed"] == str(state["view"] == selected).lower(), state
        assert set(state["colors"]) == {state["expected"]}, state
        assert state["background"] == "rgba(0, 0, 0, 0)", state
        assert state["outline"] == "none" and state["shadow"] == "none", state
        assert all(state["borders"]), state
    colors = contrast(page, [nav + " .active", nav + " .active .count"])
    assert min(color["ratio"] for color in colors) >= 4.5, colors
    check_targets(page, [nav + " [data-view]"])
    # Selection stays box-free after pointer input; keyboard focus stays visible.
    page.keyboard.press("Tab")
    active = page.locator(nav + " .active")
    active.focus()
    focus = active.evaluate("""e => {
      const s = getComputedStyle(e);
      return {width: parseFloat(s.outlineWidth), offset: parseFloat(s.outlineOffset),
        style: s.outlineStyle};
    }""")
    assert focus["style"] == "solid" and focus["width"] >= 2, focus
    assert focus["width"] + focus["offset"] <= 0, focus
    active.click()
    active.evaluate("e => e.blur()")


def wait_reader(page):
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()


def walk(page, context, base, out, width, theme):
    label = f"{width}-{theme}"
    load(page, base)
    page.evaluate("document.fonts.ready")
    assert page.locator(".entry-thumbnail").count() == 0
    assert page.locator("#article-list img, #article-list .prose").count() == 0
    colors = contrast(page, [".entry-title", ".entry-excerpt", ".entry-source", ".entry-time", ".source-row", "#list-title"])
    assert min(color["ratio"] for color in colors) >= 4.5, colors
    capture(page, out, label, "list")
    all_keys = set()
    for name, count in COUNTS.items():
        view(page, name)
        check_view_selection(page, name)
        all_keys.update(page.locator(".entry").evaluate_all("rows => rows.map(e => e.dataset.entry)"))
        assert page.locator(".entry").count() == count
        no_overflow(page)
        if name == "picture":
            assert page.locator(".entry-thumbnail").count() == 2
            capture(page, out, label, "picture-fallback")
        if name == "video":
            expect(page.locator("#empty-title")).to_have_text("这里还没有订阅源")
            capture(page, out, label, "empty-view")
    assert len(all_keys) == 33
    view(page, "article")
    source(page, "阮一峰")
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_contain_text("阮一峰")
    capture(page, out, label, "empty-source")
    page.locator("#empty-action").click()
    expect(page.locator(".entry")).to_have_count(25)
    source(page, "小众软件")
    expect(page.locator(".entry")).to_have_count(18)

    if width == 1440:
        resizer = page.locator("#source-resizer")
        box = resizer.bounding_box()
        page.mouse.move(box["x"] + 4, box["y"] + 100)
        page.mouse.down()
        page.mouse.move(box["x"] + 76, box["y"] + 100)
        page.mouse.up()
        assert page.locator("#workflow-navigation").bounding_box()["width"] == 320
        resizer.focus()
        page.keyboard.press("Home")
        expect(resizer).to_have_attribute("aria-valuenow", "200")
        page.keyboard.press("End")
        expect(resizer).to_have_attribute("aria-valuenow", "360")
        page.keyboard.press("ArrowLeft")
        expect(resizer).to_have_attribute("aria-valuenow", "352")
        page.locator("#collapse-sources").click()
        expect(page.locator("#workflow-navigation")).to_be_hidden()
        capture(page, out, label, "collapsed")
        page.reload()
        expect(page.locator(".entry")).to_have_count(18)
        expect(page.locator("#workflow-navigation")).to_be_hidden()
        page.locator("#expand-sources").click()
        assert page.locator("#workflow-navigation").bounding_box()["width"] == 352
        # Restore the approved default for the remaining comparisons.
        page.locator("#source-resizer").focus()
        page.keyboard.press("Home")
        for _ in range(6):
            page.keyboard.press("ArrowRight")
        expect(page.locator("#source-resizer")).to_have_attribute("aria-valuenow", "248")
    else:
        page.locator("#toggle-workflows").click()
        expect(page.locator("#workflow-navigation")).to_have_attribute("aria-modal", "true")
        capture(page, out, label, "sources")
        page.go_back()
        expect(page.locator("#source-scrim")).to_be_hidden()
        expect(page.locator(".entry")).to_have_count(18)

    row = page.locator(".entry").nth(5)
    row.scroll_into_view_if_needed()
    # The scroll now animates the list header. Settle its geometry before
    # recording the position; otherwise Playwright's click scrolls again.
    expect(page.locator("#list-meta")).to_have_attribute("aria-hidden", "true")
    page.wait_for_function("() => document.querySelector('#list-meta').getAnimations().length === 0")
    row.focus()
    key = row.get_attribute("data-entry")
    snapshot = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
    length = page.evaluate("navigation.currentEntry.index")
    row.click()
    wait_reader(page)
    assert page.evaluate("navigation.currentEntry.index") == length + 1
    assert page.evaluate("document.getElementById('shell-root').inert") == (width < 768)
    assert page.locator("#reader-layer").evaluate("e => e.matches(':modal')") == (width < 768)
    expect(page.locator("#article-title")).to_be_focused()
    assert page.locator(".reader-article").bounding_box()["width"] == (660 if width == 1440 else 338)
    feed_id, guid = json.loads(key)
    assert page.url == base + f"/reader/feeds/{feed_id}/entries/{guid.rsplit(':', 1)[1][:12]}"
    check_targets(page, ["#close-reader", "#back-to-list", "#reader-tools .icon"])
    expect(page.locator("#previous-article, #next-article, #reader-dock, #wake-tools")).to_have_count(0)
    capture(page, out, label, "reader")
    # A white-space click does not dismiss the opaque reading layer.
    page.locator("#article-view").click(position={"x": 8, "y": 240})
    wait_reader(page)
    if width >= 768:
        page.keyboard.press("j")
    assert page.evaluate("navigation.currentEntry.index") == length + (2 if width >= 768 else 1)
    page.locator("#article-title").focus()
    page.mouse.move(100, 100)
    page.wait_for_timeout(220)
    page.locator("#article-view").evaluate("e => e.scrollTop = 700")
    page.wait_for_timeout(100)
    expect(page.locator("#reader-layer")).to_have_class(re.compile("tools-hidden"))
    capture(page, out, label, "chrome-hidden")
    page.locator("#article-view").evaluate("e => e.scrollTop = 680")
    expect(page.locator("#reader-layer")).not_to_have_class(re.compile("tools-hidden"))
    if width == 390:
        expect(page.locator("#close-reader")).to_be_visible()
    page.locator("#article-title").focus()
    page.locator("#article-view").evaluate("e => e.scrollTop = e.scrollHeight")
    expect(page.locator("#reader-layer")).not_to_have_class(re.compile("tools-hidden"))
    capture(page, out, label, "reader-end")
    page.locator("#article-view").evaluate("e => e.scrollTop = 420")
    page.wait_for_timeout(200)
    read_top = page.locator("#article-view").evaluate("e => e.scrollTop")
    page.reload()
    wait_reader(page)
    assert page.evaluate("navigation.currentEntry.index") == length + (2 if width >= 768 else 1)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", read_top)
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    assert not page.evaluate("location.hash")
    expect(page.locator("#timeline-scroll")).to_have_js_property("scrollTop", snapshot)
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("document.activeElement.dataset.entry") == key
    page.go_forward()
    wait_reader(page)
    if width >= 768:
        page.go_forward()
        wait_reader(page)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", read_top)
    page.locator("#close-reader" if width == 1440 else "#back-to-list").click()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    capture(page, out, label, "returned")

    # Empty body and absent links keep share/original disabled and reachable.
    page.locator(".entry").filter(has_text="只有标题").click()
    wait_reader(page)
    expect(page.locator("#article-body-empty")).to_be_visible()
    expect(page.locator("#share-article")).to_be_disabled()
    expect(page.locator("#original-link")).to_have_attribute("aria-disabled", "true")
    capture(page, out, label, "empty-body")
    page.wait_for_timeout(2500)
    expect(page.locator("#reader-layer")).not_to_have_class(re.compile("tools-hidden"))
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()

    # Grouped images, full-size failure fallback, native back and caption.
    page.route("**/*full=1", lambda route: route.abort())
    page.locator(".entry").filter(has_text="多图阅读验证").click()
    wait_reader(page)
    title = page.locator("#article-title").text_content()
    page.locator("#article-content img").first.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("1 / 3")
    expect(page.locator("#lightbox-caption")).to_have_text("夹具图注 1")
    expect(page.locator("#lightbox-image")).to_be_visible()
    assert "preview=1" in page.locator("#lightbox-image").get_attribute("src")
    page.locator("#lightbox-next").click()
    expect(page.locator("#lightbox-position")).to_have_text("2 / 3")
    capture(page, out, label, "gallery-2")
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text(title)
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#lightbox-position")).to_have_text("1 / 3")
    if width == 390:
        page.locator("#lightbox-stage").evaluate("""e => {
          e.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true,pointerType:'touch',isPrimary:true,clientX:200,clientY:250}));
          e.dispatchEvent(new PointerEvent('pointerup', {bubbles:true,pointerType:'touch',isPrimary:true,clientX:120,clientY:255}));
        }""")
        expect(page.locator("#lightbox-position")).to_have_text("2 / 3")
    page.go_back()
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    wait_reader(page)
    assert "/reader/feeds/articles-zh/entries/" in page.url
    page.go_back()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    view(page, "social")
    page.locator(".entry").first.click()
    wait_reader(page)
    assert page.locator("#article-content .rsshub-quote").count() == 1
    expect(page.locator("#article-content .rsshub-quote-author")).to_have_text("引用作者")
    assert "外层条目" in page.locator("#article-content").text_content()
    assert page.locator("#article-content img").count() == 1
    capture(page, out, label, "social-fallback-reader")
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    no_overflow(page)
    return {"min_text_contrast": min(color["ratio"] for color in colors), "all_workflows_reachable": len(all_keys), "history_refresh_focus_scroll": True,
            "gallery_and_fallback": True, "source_resize_and_empty": True}


def dock_geometry(page, left):
    boxes = {}
    for selector in ("#reader-layer", ".reader-article", "#reader-tools"):
        boxes[selector] = page.locator(selector).bounding_box()
    panel = boxes["#reader-layer"]
    assert abs(panel["x"] - left) < 1, boxes
    assert abs(panel["width"] - (page.viewport_size["width"] - left)) < 1, boxes
    assert panel["y"] == 0 and panel["height"] == page.viewport_size["height"], boxes
    center = panel["x"] + panel["width"] / 2
    article = boxes[".reader-article"]
    assert abs(article["x"] + article["width"] / 2 - center) < 1, boxes
    tools = boxes["#reader-tools"]
    assert abs(panel["x"] + panel["width"] - tools["x"] - tools["width"] - 24) < 1, boxes
    assert abs(panel["height"] - tools["y"] - tools["height"] - 24) < 1, boxes
    assert not page.locator("#reader-layer").evaluate("e => e.matches(':modal')")
    assert not page.locator("#shell-root").evaluate("e => e.inert")
    assert page.locator("#timeline-view").evaluate("e => e.inert")
    assert not page.locator(".rail").evaluate("e => e.inert")
    no_overflow(page)
    return boxes


def docked_reader(page, base, out, theme):
    """Desktop docking and list/navigation semantics use real pointer/key events."""
    label = f"1440-{theme}"
    load(page, base)
    page.evaluate("document.fonts.ready")
    source(page, "小众软件")
    page.evaluate("document.fonts.ready")
    row = page.locator(".entry").nth(8)
    row.scroll_into_view_if_needed()
    # T-76 moves the row while its meta header collapses. A click during that
    # transition retries scrolling, so a pre-transition snapshot is stale.
    expect(page.locator("#list-meta")).to_have_attribute("aria-hidden", "true")
    page.wait_for_function("() => document.querySelector('#list-meta').getAnimations().length === 0")
    key = row.get_attribute("data-entry")
    list_top = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
    row_top = row.bounding_box()["y"]
    assert list_top > 0
    row.click()
    wait_reader(page)
    assert page.evaluate("history.state.list.listTop") == list_top
    page.evaluate("document.fonts.ready")
    geometry = dock_geometry(page, 328)
    assert geometry[".reader-article"]["width"] == 660
    assert geometry["#reader-layer"]["x"] == page.locator("#workflow-navigation").evaluate("e => e.getBoundingClientRect().right")
    capture(page, out, label, "docked-reader")

    # The source edge remains draggable without closing or resetting the article.
    resizer = page.locator("#source-resizer")
    box = resizer.bounding_box()
    page.mouse.move(box["x"] + 2, box["y"] + 100)
    page.mouse.down()
    page.mouse.move(box["x"] + 74, box["y"] + 100)
    page.mouse.up()
    expect(resizer).to_have_attribute("aria-valuenow", "320")
    dock_geometry(page, 400)
    page.locator("#collapse-sources").click()
    expect(page.locator("#workflow-navigation")).to_be_hidden()
    dock_geometry(page, 80)
    capture(page, out, label, "docked-collapsed")
    page.locator("#reader-expand-sources").click()
    expect(page.locator("#workflow-navigation")).to_be_visible()
    dock_geometry(page, 400)
    resizer.focus()
    page.keyboard.press("Home")
    for _ in range(6):
        page.keyboard.press("ArrowRight")
    expect(resizer).to_have_attribute("aria-valuenow", "248")
    dock_geometry(page, 328)

    # Desktop keyboard navigation can reach the still-interactive navigation.
    page.locator("#close-reader").focus()
    page.locator("#original-link").focus()
    for _ in range(25):
        page.keyboard.press("Tab")
        if page.locator("#shell-root").evaluate("e => e.contains(document.activeElement)"):
            break
    else:
        raise AssertionError("Desktop reader traps keyboard focus away from navigation")
    assert not page.locator("#timeline-view").evaluate("e => e.contains(document.activeElement)")

    for method in ("close", "escape", "back"):
        if method == "close":
            page.locator("#close-reader").click()
        elif method == "escape":
            page.keyboard.press("Escape")
        else:
            page.go_back()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        assert not page.evaluate("location.hash")
        expect(page.locator("#timeline-scroll")).to_have_js_property("scrollTop", list_top)
        assert abs(row.bounding_box()["y"] - row_top) < 1
        expect(page.locator(".entry").nth(8)).to_have_class(re.compile(r"\bread\b"))
        assert page.locator(".entry").nth(8).get_attribute("data-entry") == key
        assert page.evaluate("document.activeElement.dataset.entry") == key
        if method != "back":
            page.locator(".entry").nth(8).click()
            wait_reader(page)
            assert page.evaluate("history.state.list.listTop") == list_top

    # A source or view change exits reading and displays the requested new list.
    page.locator(".entry").nth(8).click()
    wait_reader(page)
    source(page, "Solidot 奇客")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator(".entry")).to_have_count(2)
    expect(page.locator("#list-title")).to_have_text("Solidot 奇客")
    assert not page.evaluate("location.hash")
    page.locator(".entry").first.click()
    wait_reader(page)
    view(page, "social")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#list-title")).to_have_text("全部社媒")
    assert not page.evaluate("location.hash")
    view(page, "article")
    source(page, "小众软件")
    expect(page.locator(".entry").nth(8)).to_have_class(re.compile(r"\bread\b"))

    # Reopening the reader across modal breakpoints must keep the gallery on top.
    page.locator(".entry").filter(has_text="多图阅读验证").click()
    wait_reader(page)
    page.locator("#article-content img").first.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("1 / 3")
    page.wait_for_function("history.state.readTop === document.getElementById('article-view').scrollTop")
    gallery_snapshot = page.evaluate("""() => ({hash: location.hash,
      index: navigation.currentEntry.index, state: history.state,
      readTop: document.getElementById('article-view').scrollTop})""")
    for width, height in ((390, 844), (1440, 1000)):
        page.set_viewport_size({"width":width,"height":height})
        expect(page.locator("#image-lightbox")).to_be_visible()
        expect(page.locator("#lightbox-position")).to_have_text("1 / 3")
        expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", str(width < 768).lower())
        assert page.locator("#image-lightbox").evaluate("e => e.matches(':modal') && e.contains(document.activeElement)")
        assert page.locator("#lightbox-next").evaluate("""e => {
          const box = e.getBoundingClientRect();
          return e.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
        }""")
        assert page.evaluate("""() => ({hash: location.hash,
          index: navigation.currentEntry.index, state: history.state,
          readTop: document.getElementById('article-view').scrollTop})""") == gallery_snapshot
    capture(page, out, label, "gallery-after-responsive-reader")
    page.locator("#lightbox-next").click()
    expect(page.locator("#lightbox-position")).to_have_text("2 / 3")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    wait_reader(page)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", gallery_snapshot["readTop"])
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()

    # The 768px shell breakpoint is also the modal/docked-reader breakpoint.
    page.locator(".entry").nth(8).click()
    wait_reader(page)
    feed_id, guid = json.loads(key)
    reader_url = base + f"/reader/feeds/{feed_id}/entries/{guid.rsplit(':', 1)[1][:12]}"
    widths = {}
    for width in (767, 768, 1199, 1200, 390, 1440):
        height = 844 if width < 768 else 1000
        page.set_viewport_size({"width":width,"height":height})
        wait_reader(page)
        panel = page.locator("#reader-layer")
        expect(panel).to_have_attribute("aria-modal", str(width < 768).lower())
        assert panel.evaluate("e => e.matches(':modal')") == (width < 768)
        if width < 768:
            box = panel.bounding_box()
            assert box["x"] == 0 and box["width"] == width, box
            assert page.locator("#shell-root").evaluate("e => e.inert")
            expect(page.locator("#reader-expand-sources")).to_be_hidden()
            widths[str(width)] = box
        else:
            widths[str(width)] = dock_geometry(page, 328 if width >= 1200 else 80)
        assert page.url == reader_url
    page.set_viewport_size({"width":768,"height":1000})
    page.locator("#reader-expand-sources").click()
    expect(page.locator("#workflow-navigation")).to_have_attribute("aria-modal", "true")
    expect(page.locator("#source-scrim")).to_be_visible()
    title = page.locator("#article-title").text_content()
    drawer_hash = page.evaluate("location.hash")
    for shortcut in ("j", "k"):
        page.keyboard.press(shortcut)
        expect(page.locator("#article-title")).to_have_text(title)
        assert page.evaluate("location.hash") == drawer_hash
    page.keyboard.press("Escape")
    expect(page.locator("#source-scrim")).to_be_hidden()
    wait_reader(page)
    page.locator("#reader-expand-sources").click()
    expect(page.locator("#source-scrim")).to_be_visible()
    page.set_viewport_size({"width":1200,"height":1000})
    expect(page.locator("#source-scrim")).to_be_hidden()
    expect(page.locator("#workflow-navigation")).to_be_visible()
    page.locator("#collapse-sources").click()
    expect(page.locator("#workflow-navigation")).to_be_hidden()
    page.set_viewport_size({"width":1199,"height":1000})
    expect(page.locator("#source-scrim")).to_be_hidden()
    expect(page.locator("#workflow-navigation")).to_be_hidden()
    dock_geometry(page, 80)
    page.locator("#reader-expand-sources").click()
    source(page, "Solidot 奇客")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#source-scrim")).to_be_hidden()
    expect(page.locator(".entry")).to_have_count(2)
    assert not page.evaluate("location.hash")
    return {"geometry": geometry, "source_drag_collapse_expand": True,
            "keyboard_navigation": True, "source_and_view_exit": True,
            "close_escape_back_scroll_read_focus": True, "responsive_reader": widths,
            "tablet_source_drawer_exit": True, "drawer_shortcuts_and_breakpoint_reset": True,
            "gallery_survives_modal_breakpoints": True}


def read_undo_and_sync(context, base, out):
    page = context.new_page()
    page.goto(base + "/reader")
    page.evaluate("localStorage.clear()")
    load(page, base)
    source(page, "小众软件")
    stored_key = PREFIX + "articles-zh:" + quote(fixture_guid("appinn-1"), safe="")
    page.evaluate("key => {localStorage.setItem('unrelated-preference','keep'); localStorage.setItem(key,'0')}", stored_key)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-message")).to_have_text("已将 18 篇文章标为已读")
    page.locator(".entry").first.click()
    wait_reader(page)
    assert page.locator("#read-undo-toast").evaluate("e => e.parentElement.id") == "reader-layer"
    assert page.locator("#read-undo-progress").evaluate("e => getComputedStyle(e).strokeDasharray") != "none"
    ring = page.locator("#read-undo-progress").evaluate("e => parseFloat(getComputedStyle(e).strokeDashoffset)")
    page.wait_for_timeout(300)
    assert page.locator("#read-undo-progress").evaluate("e => parseFloat(getComputedStyle(e).strokeDashoffset)") > ring + .03
    capture(page, out, "1440-light", "reader-undo")
    page.locator("#undo-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator(".entry.read")).to_have_count(1)
    assert page.evaluate("localStorage.getItem('unrelated-preference')") == "keep"
    assert page.evaluate("key => localStorage.getItem(key)", stored_key) == "0"
    other = context.new_page()
    load(other, base)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry.unread")).to_have_count(0)
    # An explicit read of an already-marked key in another tab supersedes bulk undo.
    other.locator(".entry").filter(has_text="阅读验证 02").first.click()
    wait_reader(other)
    page.wait_for_timeout(100)
    page.locator("#undo-read").click()
    expect(page.locator(".entry.read")).to_have_count(2)
    other.keyboard.press("Escape")
    expect(other.locator("#reader-layer")).not_to_be_visible()
    expect(other.locator(".entry.read")).to_have_count(2)
    page.locator("#mark-workflow-read").click()
    page.locator(".entry").first.click()
    wait_reader(page)
    page.locator("#article-content img").first.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    page.locator("#undo-read").focus()
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=7500)
    expect(page.locator("#lightbox-close")).to_be_focused()
    page.locator("#undo-read").evaluate("e => e.click()")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator(".entry.read")).to_have_count(18)
    view(page, "picture")
    expect(page.locator(".entry.unread")).to_have_count(2)
    other.close()
    page.close()
    return {"exact_snapshot": True, "explicit_read_wins": True, "cross_tab_sync": True, "real_6s_expiry": True}


def deep_links(context, base, out):
    page = context.new_page()
    key = json.dumps(["articles-zh", fixture_guid("appinn-0")], separators=(",", ":"))
    url = base + "/reader#entry=" + quote(key)
    pending = []
    page.route("**/feeds/**", lambda route: pending.append(route))
    page.goto(url)
    expect(page.locator("#article-title")).to_have_text("正在打开这篇文章")
    capture(page, out, "390", "direct-loading")
    page.wait_for_timeout(150)
    for route in pending:
        route.continue_()
    page.unroute("**/feeds/**")
    wait_reader(page)
    page.go_back()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    assert page.url == base + "/reader"
    page.close()
    page = context.new_page()
    page.route("**/feeds/articles-zh.xml", lambda route: route.abort())
    page.goto(url)
    expect(page.locator("#article-title")).to_have_text("暂时无法载入这篇文章")
    assert "#entry=" in page.url
    expect(page.locator("#retry-entry")).to_be_visible()
    capture(page, out, "390", "direct-retry")
    page.unroute("**/feeds/articles-zh.xml")
    page.locator("#retry-entry").click()
    wait_reader(page)
    page.goto(base + "/reader#entry=" + quote('["articles-zh","missing"]'))
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#reader-notice")).to_be_visible()
    page.wait_for_function("() => !location.hash")
    assert "#" not in page.url
    capture(page, out, "390", "direct-missing")
    page.goto(base + "/reader#entry=%invalid")
    expect(page.locator("#reader-notice")).to_be_visible()
    page.wait_for_function("() => !location.hash")
    assert "#" not in page.url
    page.close()
    return {"cold_loading_back": True, "partial_failure_retry": True, "missing_and_malformed": True}


def supplemental(context, base, out):
    page = context.new_page()
    load(page, base)
    # Unknown/missing subscription views fall back to article; no-name items stay reachable.
    def future_view(route):
        response = route.fetch()
        data = response.json()
        for subscription in data["subscriptions"]:
            if subscription["workflow_id"] == "software-updates":
                if fallback_view is None:
                    subscription.pop("view")
                else:
                    subscription["view"] = fallback_view
        route.fulfill(response=response, json=data)
    page.route("**/reader/api/subscriptions", future_view)
    for fallback_view in ("future-view", None):
        page.reload()
        expect(page.locator(".entry")).to_have_count(27)
        expect(page.locator(".entry").filter(has_text="旧条目仍然可达")).to_have_count(1)
    page.unroute("**/reader/api/subscriptions", future_view)
    load(page, base)
    page.locator(".entry").first.click()
    wait_reader(page)
    expect(page.locator("#article-title")).to_have_text("多图阅读验证：文章、图注与原图")
    assert page.url == base + "/reader/feeds/articles-zh/entries/" + fixture_guid("appinn-0").rsplit(":", 1)[1][:12]
    # Focus remains within the modal, including after the chrome hides.
    # The mobile reader remains modal, including after the chrome hides.
    page.set_viewport_size({"width":390,"height":844})
    expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", "true")
    page.locator("#original-link").focus()
    for _ in range(12):
        page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('reader-layer').contains(document.activeElement)")
    page.evaluate("""() => {
      window.copied = '';
      Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText:async value => {window.copied=value;}}});
      Object.defineProperty(navigator, 'share', {configurable:true, value:async () => {throw new DOMException('cancelled','AbortError');}});
    }""")
    page.locator("#share-article").click()
    expect(page.locator("#share-toast")).to_contain_text("链接已复制")
    assert page.evaluate("window.copied") == "https://fixtures.example.org/appinn/0"
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    # Tablet is a source drawer over a wide list; other desktop widths stay fluid.
    for width in (900, 1199, 1200, 1280, 1600, 320):
        page.set_viewport_size({"width":width,"height":900 if width >= 768 else 844})
        no_overflow(page)
        if width in (900, 1199):
            expect(page.locator("#workflow-navigation")).to_be_hidden()
            before = page.locator("#timeline-view").bounding_box()
            page.locator("#expand-sources").click()
            expect(page.locator("#workflow-navigation")).to_have_attribute("aria-modal", "true")
            assert before == page.locator("#timeline-view").bounding_box()
            page.keyboard.press("Escape")
            expect(page.locator("#source-scrim")).to_be_hidden()
        if width in (900, 1280, 320):
            capture(page, out, str(width), "responsive")
    page.set_viewport_size({"width":390,"height":844})
    page.locator(".entry").first.click()
    wait_reader(page)
    page.evaluate("document.documentElement.style.setProperty('--safe-bottom','34px'); document.documentElement.style.setProperty('--safe-top','47px')")
    tools = page.locator("#reader-tools").bounding_box()
    assert abs(844 - tools["y"] - tools["height"] - 46) < 1
    capture(page, out, "390", "safe-47-34")
    page.evaluate("document.documentElement.style.removeProperty('--safe-bottom'); document.documentElement.style.removeProperty('--safe-top')")
    page.emulate_media(reduced_motion="reduce")
    assert page.locator("#reader-tools").evaluate("e => getComputedStyle(e).transitionDuration") == "0s"
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    page.set_viewport_size({"width":1440,"height":1000})
    page.goto(base + "/reader")
    page.evaluate("navigator.serviceWorker.ready")
    page.wait_for_function("() => navigator.serviceWorker.controller !== null")
    cached = page.evaluate("""async () => {
      const cache = await caches.open('rss-reader-shell-20261209.173');
      return (await cache.keys()).map(r => r.url);
    }""")
    for asset in ("reader-chrome.js", "account.js", "identity.js", "account.css",
                  "reader-video.js", "reader-audio.js", "reader-audio.css"):
        assert base + f"/reader/assets/{asset}?v=20261209.173" in cached, asset
    context.set_offline(True)
    page.reload()
    expect(page.locator("#view-rail [data-view]")).to_have_count(6)
    expect(page.locator("#feed-status")).to_contain_text("读取失败")
    capture(page, out, "1440", "offline-shell")
    context.set_offline(False)
    page.close()
    return {"unknown_view_fallback": True, "modal_focus_trap": True, "share_cancel_copy": True,
            "responsive_widths": [320, 900, 1199, 1200, 1280, 1600], "safe_area_47_34": True,
            "reduced_motion": True, "pwa_offline_shell": True}


def subscription_settings(context, base, out):
    page = context.new_page()
    # /admin is a legacy redirect. The current reader setting is a subscription
    # radio group, rather than the retired source-view schema dropdown.
    page.goto(base + "/admin")
    expect(page).to_have_url(base + "/reader/settings/aggregations")
    expect(page.locator("#settings-token")).not_to_be_visible()
    page.get_by_text("使用管理员令牌应急登录", exact=True).click()
    page.locator("#settings-token").fill("views-fixture-only")
    page.get_by_role("button", name="解锁设置", exact=True).click()
    expect(page.locator("#settings-root")).to_have_attribute("data-auth", "unlocked")
    page.goto(base + "/reader/settings/subscriptions")
    row = page.locator(".settings-sub-row").filter(has=page.get_by_text("小众软件", exact=True))
    row.get_by_role("button", name="编辑", exact=True).click()
    dialog = page.get_by_role("dialog", name="编辑订阅", exact=True)
    expect(dialog).to_be_visible()
    assert dialog.locator(".settings-view-choice").all_text_contents() == ["文章", "社媒", "图片", "视频", "通知", "播客"]
    assert dialog.get_by_role("radio").evaluate_all("nodes => nodes.map(node => node.value)") == list(COUNTS)
    for width in (1440, 390):
        page.set_viewport_size({"width":width,"height":1000 if width == 1440 else 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        capture(page, out, str(width), "subscription-view-settings")
    # A staging-only save proves the control sends the enum and hot-applies it.
    dialog.get_by_role("radio", name="通知", exact=True).check()
    with page.expect_response(lambda response: response.url.endswith("/reader/api/settings/subscriptions/articles-zh") and response.request.method == "PATCH") as saved:
        dialog.get_by_role("button", name="保存订阅", exact=True).click()
    assert saved.value.status == 200
    expect(dialog).not_to_be_visible()
    response = context.request.get(base + "/reader/api/subscriptions")
    subscription = next(s for s in response.json()["subscriptions"] if s["id"] == "articles-zh")
    assert subscription["view"] == "notification"
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator('#view-bottom [data-view="notification"]').click()
    expect(page.locator(".entry")).to_have_count(20)
    source(page, "小众软件")
    expect(page.locator(".entry")).to_have_count(18)
    page.close()
    return {"legacy_admin_redirect": True, "subscription_view_options": True,
            "desktop_mobile": True, "staging_hot_apply": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--only-edge", action="store_true", help="Run only failure, sync, PWA and settings cases")
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside the repository"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-views-") as temporary:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (out / "staging.log").open("w") as log:
            server = subprocess.Popen([str(ROOT / ".venv/bin/python"), str(ROOT / "tests/reader_views_fixture.py"), "--state", temporary, "--port", str(port)], cwd=ROOT, env={**os.environ, 'PYTHONPATH':str(ROOT)}, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Staging fixture did not start")
                result = {"fixture": "12 isolated subscriptions/workflows; synthetic data; no production requests", "matrix": {}}
                errors = []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    result["chromium"] = browser.version
                    for width, height in (() if args.only_edge else ((1440, 1000), (390, 844))):
                        for theme in ("light", "dark"):
                            context = browser.new_context(viewport={"width":width,"height":height}, color_scheme=theme, has_touch=width == 390, device_scale_factor=1)
                            page = context.new_page()
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            print(f"Testing {width}-{theme}", flush=True)
                            result["matrix"][f"{width}-{theme}"] = walk(page, context, base, out, width, theme)
                            context.close()
                    result["docked_reader"] = {}
                    for theme in ("light", "dark"):
                        context = browser.new_context(viewport={"width":1440,"height":1000}, color_scheme=theme)
                        page = context.new_page()
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        result["docked_reader"][theme] = docked_reader(page, base, out, theme)
                        context.close()
                    context = browser.new_context(viewport={"width":1440,"height":1000})
                    context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                    result["read_undo"] = read_undo_and_sync(context, base, out)
                    context.close()
                    context = browser.new_context(viewport={"width":390,"height":844}, has_touch=True)
                    context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                    result["deep_links"] = deep_links(context, base, out)
                    context.close()
                    context = browser.new_context(viewport={"width":1440,"height":1000})
                    context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                    result["supplemental"] = supplemental(context, base, out)
                    result["subscription_settings"] = subscription_settings(context, base, out)
                    context.close()
                    browser.close()
                assert not errors, errors
                result["javascript_errors"] = errors
                (out / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
                print(json.dumps(result, indent=2, ensure_ascii=False))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
