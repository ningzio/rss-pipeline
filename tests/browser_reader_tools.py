"""T-78 reading tools in real Chromium, using isolated staging fixtures only.

Run with Playwright's Python environment and --artifacts outside the repository.
System share is intercepted to check its payload; clipboard and smooth scrolling
use Chromium's real APIs. No production data, keys or external requests are used.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from browser_reader_continuity import wheel
from browser_reader_today_filter import select_view
from browser_reader_views import ROOT, capture, load, no_overflow, source, wait_reader
from playwright.sync_api import expect, sync_playwright


def scroll(page, top):
    page.locator("#article-view").evaluate("(e, top) => e.scrollTop = top", top)
    page.wait_for_timeout(40)


def geometry(page):
    panel = page.locator("#reader-layer").bounding_box()
    tools = page.locator("#reader-tools").bounding_box()
    mobile = page.viewport_size["width"] < 768
    expected_left = 0 if mobile else 252
    expected_width = page.viewport_size["width"] - expected_left
    expected_height = 117 if mobile or page.viewport_size["width"] <= 860 else 69
    assert abs(panel["x"] - expected_left) < 1 and abs(panel["width"] - expected_width) < 1
    assert abs(tools["x"] - expected_left) < 1 and abs(tools["width"] - expected_width) < 1
    assert abs(tools["y"] + tools["height"] - page.viewport_size["height"]) < 1
    assert abs(tools["height"] - expected_height) < 8, tools
    buttons = page.locator("#reader-tools .reader-dock-actions > .reader-tool:visible")
    boxes = buttons.evaluate_all("nodes => nodes.map(e => {const r = e.getBoundingClientRect(); return {x:r.x,y:r.y,width:r.width,height:r.height};})")
    for box in boxes:
        assert box["width"] >= 48 and box["height"] == 48, boxes
        assert box["x"] >= tools["x"] and box["x"] + box["width"] <= tools["x"] + tools["width"], boxes
    for first, second in zip(boxes, boxes[1:]):
        assert second["x"] >= first["x"] + first["width"], boxes
    assert buttons.evaluate_all("nodes => nodes.every(e => getComputedStyle(e).borderRadius === (e.id === 'back-to-top' ? '50%' : '9px') && !getComputedStyle(e).backgroundColor.includes('rgba'))")
    no_overflow(page)
    return {"panel": panel, "tools": tools, "buttons": boxes}


def check_tools(page, context, base, out, width, theme):
    label = f"{width}-{theme}"
    load(page, base)
    source(page, "小众软件")
    page.locator(".entry").nth(2).click()
    wait_reader(page)
    page.evaluate("document.fonts.ready")
    layer = page.locator("#reader-layer")
    scroller = page.locator("#article-view")
    tools = page.locator("#reader-tools")
    top_button = page.locator("#back-to-top")
    expect(page.locator("#reader-dock-nav")).to_be_visible()
    expect(page.locator("#reader-previous")).to_be_visible()
    expect(page.locator("#reader-next")).to_be_visible()
    expect(layer).to_have_attribute("aria-modal", "true" if width < 768 else "false")
    assert tools.evaluate("e => Array.from(e.children).map(n => n.id)") == [
        "reader-dock-nav", "reader-dock-actions",
    ]
    expect(page.locator("#reader-previous")).to_be_enabled()
    expect(page.locator("#reader-next")).to_be_enabled()
    expect(page.locator("#reader-dock-progress")).to_contain_text("3 / 18")
    current_title = page.locator("#article-title").text_content()
    previous_title = page.locator(".entry").nth(1).locator(".entry-title").text_content()
    page.locator("#reader-previous").tap() if width < 768 else page.locator("#reader-previous").click()
    expect(page.locator("#article-title")).to_have_text(previous_title)
    expect(page.locator("#reader-next")).to_be_enabled()
    page.locator("#reader-next").tap() if width < 768 else page.locator("#reader-next").click()
    expect(page.locator("#article-title")).to_have_text(current_title)
    if width >= 768:
        active = page.locator(".rail-link.active").first
        expected_active = "rgb(239, 244, 236)" if theme == "dark" else "rgb(21, 25, 24)"
        assert active.evaluate("e => getComputedStyle(e).backgroundColor") == expected_active
        active.hover()
        assert active.evaluate("e => getComputedStyle(e).backgroundColor") == expected_active
    expect(page.locator("#listen-article, #reader-ai-slot, #article-audio-state")).to_have_count(0)
    expect(top_button).to_be_hidden()
    initial = geometry(page)
    capture(page, out, label, "top")
    # Stationary desktop tools must stay visible beyond the former idle timeout.
    page.wait_for_timeout(2600)
    expect(tools).to_have_css("opacity", "1")
    page.locator("#article-title").focus()
    height = scroller.evaluate("e => e.clientHeight")
    scroll(page, height - 16)
    expect(top_button).to_be_hidden()
    for _ in range(5):
        wheel(page, 40)
        page.wait_for_timeout(24)
    expect(top_button).not_to_have_attribute("hidden", "")
    expect(tools).to_have_css("opacity", "0")
    expect(tools).to_have_js_property("inert", True)
    assert tools.evaluate("e => getComputedStyle(e).pointerEvents") == "none"
    capture(page, out, label, "down-faded")
    # Upward motion restores immediately; no desktop wake dot or second tap.
    wheel(page, -32)
    expect(tools).to_have_css("opacity", "1")
    expect(top_button).to_be_visible()
    scrolled = geometry(page)
    capture(page, out, label, "up-restored")
    for _ in range(3):
        wheel(page, 40)
        page.wait_for_timeout(24)
    expect(tools).to_have_css("opacity", "0")
    page.wait_for_timeout(700)
    expect(tools).to_have_css("opacity", "0")
    capture(page, out, label, "idle-hidden")
    # Keyboard input reveals the inert dock before focus enters its controls.
    page.keyboard.press("Tab")
    page.locator("#share-article").focus()
    expect(tools).to_have_css("opacity", "1")
    expect(tools).to_have_js_property("inert", False)
    page.keyboard.press("Tab")
    if page.locator("#reader-ai").is_visible():
        expect(page.locator("#reader-ai")).to_be_focused()
        page.keyboard.press("Tab")
    expect(page.locator("#original-link")).to_be_focused()
    page.keyboard.press("Tab")
    expect(top_button).to_be_focused()
    # Observe intermediate real scroll positions, not just the requested option.
    before = scroller.evaluate("e => {window.topPositions=[]; e.addEventListener('scroll', () => window.topPositions.push(e.scrollTop)); return e.scrollTop;}")
    page.keyboard.press("Enter")
    expect(scroller).to_have_js_property("scrollTop", 0, timeout=3000)
    positions = page.evaluate("window.topPositions")
    assert any(0 < position < before for position in positions), positions
    expect(top_button).to_be_hidden()
    expect(scroller).to_be_focused()
    assert page.evaluate("history.state.readTop") == 0
    if width >= 768:
        title = page.locator("#article-title").text_content()
        page.keyboard.press("j")
        expect(page.locator("#article-title")).not_to_have_text(title)
        page.keyboard.press("k")
        expect(page.locator("#article-title")).to_have_text(title)
    original = page.locator("#original-link").get_attribute("href")
    title = page.locator("#article-title").text_content()
    page.evaluate("Object.defineProperty(navigator, 'share', {configurable:true, value:async data => {window.sharedArticle=data;}})")
    page.locator("#share-article").click()
    expect(page.locator("#share-article")).to_be_enabled()
    assert page.evaluate("window.sharedArticle") == {"title": title, "url": original}
    # Absent system share and a cancelled share both use the real clipboard.
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    page.evaluate("Object.defineProperty(navigator, 'share', {configurable:true, value:undefined})")
    page.locator("#share-article").click()
    expect(page.locator("#share-toast")).to_contain_text("链接已复制")
    assert page.evaluate("navigator.clipboard.readText()") == original
    page.evaluate("Object.defineProperty(navigator, 'share', {configurable:true, value:async () => {throw new DOMException('cancelled','AbortError');}})")
    page.locator("#share-article").click()
    expect(page.locator("#share-toast")).to_contain_text("链接已复制")
    assert page.evaluate("navigator.clipboard.readText()") == original
    capture(page, out, label, "share-copied")
    # Intercept only the synthetic original URL so opening a new tab stays local.
    context.route("https://fixtures.example.org/**", lambda route: route.fulfill(body="Fixture original"))
    with page.expect_popup() as popup:
        page.locator("#original-link").click()
    original_page = popup.value
    original_page.wait_for_url(original)
    assert original_page.evaluate("window.opener === null")
    original_page.close()
    page.keyboard.press("Escape")
    expect(layer).not_to_be_visible()
    # A different article starts at the top; title-only/missing-link items work.
    page.locator(".entry").filter(has_text="只有标题").click()
    wait_reader(page)
    expect(page.locator("#reader-previous")).to_be_enabled()
    expect(page.locator("#reader-next")).to_be_disabled()
    expect(page.locator("#reader-dock-progress")).to_contain_text("18 / 18")
    expect(page.locator("#share-article")).to_be_disabled()
    expect(page.locator("#original-link")).to_have_attribute("aria-disabled", "true")
    assert page.locator("#original-link").get_attribute("href") is None
    expect(top_button).to_be_hidden()
    expect(scroller).to_have_js_property("scrollTop", 0)
    capture(page, out, label, "empty-body")
    page.keyboard.press("Escape")
    expect(layer).not_to_be_visible()
    select_view(page, "notification")
    expect(page.locator(".entry")).to_have_count(2)
    page.locator(".entry").first.click()
    wait_reader(page)
    assert scroller.evaluate("e => e.scrollHeight === e.clientHeight")
    expect(top_button).to_be_hidden()
    expect(tools).to_have_css("opacity", "1")
    if width >= 768:
        page.locator('#view-rail [data-view="article"]').click()
        expect(layer).to_be_hidden()
        expect(page.locator("#timeline-title")).to_have_text("文章")
    return {"top_geometry": initial, "scrolled_geometry": scrolled,
            "desktop_sidebar_navigation": width >= 768,
            "direction_reveals_and_idle_stays_hidden": True, "keyboard_reveals": True,
            "smooth_scroll_intermediate_positions": len(positions),
            "native_share_payload": True, "real_clipboard_fallbacks": True,
            "original_new_tab_no_opener": True, "legacy_audio_ai_entry_points_removed": True,
            "missing_body_links_and_short_body": True}


def check_responsive(page, base, out):
    load(page, base)
    source(page, "小众软件")
    page.locator(".entry").nth(2).click()
    wait_reader(page)
    widths = {}
    for width in (1600, 1200, 1024, 861, 860, 811, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 844 if width < 768 else 1000})
        widths[str(width)] = geometry(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("document.documentElement.style.setProperty('--safe-bottom','34px')")
    box = page.locator("#reader-tools").bounding_box()
    assert abs(box["y"] + box["height"] - 844) < 1
    assert abs(box["height"] - 151) < 8
    capture(page, out, "390", "safe-area")
    page.evaluate("document.documentElement.style.removeProperty('--safe-bottom')")
    page.emulate_media(reduced_motion="reduce")
    expect(page.locator("#reader-tools")).to_have_css("transition-duration", "0s")
    scroll(page, 1250)
    expect(page.locator("#reader-tools")).to_have_css("opacity", "1")
    page.locator("#back-to-top").click()
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", 0)
    expect(page.locator("#back-to-top")).to_be_hidden()
    return {"widths": widths, "safe_bottom_34": True, "reduced_motion": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside the repository"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-tools-") as state:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (out / "staging.log").open("w") as log:
            server = subprocess.Popen([
                str(ROOT / ".venv/bin/python"), str(ROOT / "tests/reader_views_fixture.py"),
                "--state", state, "--port", str(port),
            ], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Staging fixture did not start")
                errors = []
                results = {"fixture": "Synthetic published RSS in isolated SQLite; no production access", "matrix": {}}
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    results["chromium"] = browser.version
                    for width, height in ((1440, 1000), (390, 844)):
                        for theme in ("light", "dark"):
                            context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme, has_touch=width < 768)
                            context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                            page = context.new_page()
                            label = f"{width}-{theme}"
                            print("Testing " + label, flush=True)
                            results["matrix"][label] = check_tools(page, context, base, out, width, theme)
                            context.close()
                    context = browser.new_context(viewport={"width": 1440, "height": 1000})
                    page = context.new_page()
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    results["responsive"] = check_responsive(page, base, out)
                    context.close()
                    browser.close()
                assert not errors, errors
                results["javascript_errors"] = errors
                (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                print(json.dumps(results, ensure_ascii=False, indent=2))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
