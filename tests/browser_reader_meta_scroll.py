"""T-76 list meta regressions in real Chromium on reader_views_fixture.py.

Run with Playwright's Python, --base-url pointing to the isolated fixture,
and --artifacts outside the repository. Browser routes supply long queues in
all five views without changing the fixture configuration or database.
"""

import argparse
import hashlib
import json
from pathlib import Path

from browser_reader_compact_header import geometry
from browser_reader_views import check_targets, no_overflow
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification")
META = "#list-meta"
SCROLLER = "#timeline-scroll"
TOTAL = 35


def fixture_routes(context):
    sources = [{"id": view, "title": "滚动夹具-" + view, "view": view} for view in VIEWS]
    directory = [{"id": "meta-scroll", "title": "滚动验证", "sources": sources}]
    items = "".join(
        f"<item><guid>urn:rss-pipeline:{hashlib.sha256(f'{view}-{index}'.encode()).hexdigest()}</guid>"
        f"<title>滚动阅读验证 {index + 1:02d}</title>"
        f'<source id="{view}" view="{view}">滚动夹具-{view}</source>'
        "<description>用于验证列表滚动与页头过渡的合成正文。</description></item>"
        for view in VIEWS for index in range(TOTAL)
    )
    context.route("**/reader/api/feeds", lambda route: route.fulfill(json=directory))
    context.route("**/feeds/meta-scroll.xml", lambda route: route.fulfill(
        content_type="application/rss+xml",
        body=f"<rss version='2.0'><channel><title>滚动夹具</title>{items}</channel></rss>",
    ))


def load(page, base):
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(TOTAL)
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(nav + ' [data-view="article"]').click()
    assert_meta(page, False)


def scroll(page, top):
    page.locator(SCROLLER).evaluate("(e, top) => e.scrollTop = top", top)
    page.evaluate("() => new Promise(requestAnimationFrame)")


def assert_meta(page, collapsed):
    expect(page.locator(META)).to_have_attribute("aria-hidden", str(collapsed).lower())
    expect(page.locator(META)).to_have_js_property("inert", collapsed)
    page.wait_for_function("""collapsed => {
      const e = document.querySelector('#list-meta');
      const height = e.getBoundingClientRect().height;
      return collapsed ? height < .1 : height > 0 && getComputedStyle(e).opacity === '1'
        && e.getAnimations().length === 0;
    }""", arg=collapsed)


def capture(page, output, label):
    page.screenshot(path=str(output / f"{label}.png"))
    return geometry(page)


def matrix(page, base, output, label):
    load(page, base)
    results = {}
    mobile = page.viewport_size["width"] < 768
    nav = "#view-bottom" if mobile else "#view-rail"
    for view in VIEWS:
        page.locator(f'{nav} [data-view="{view}"]').click()
        expect(page.locator(".entry")).to_have_count(TOTAL)
        assert_meta(page, False)
        before = geometry(page)
        if mobile:
            assert before["header"]["height"] == 105, before
        check_targets(page, ["#refresh", "#mark-workflow-read", "#toggle-workflows"])
        scroll(page, 6)
        assert not page.locator(META).evaluate("e => e.inert")
        scroll(page, 60)
        assert_meta(page, True)
        down = capture(page, output, label + "-" + view + "-down")
        assert down["refresh"] == before["refresh"], (before, down)
        assert before["header"]["height"] - down["header"]["height"] >= 45
        if mobile:
            assert down["header"]["height"] == 59
            assert down["brand"] == before["brand"]
        # Even a one-pixel upward change starts expansion on the next frame.
        scroll(page, 59)
        assert not page.locator(META).evaluate("e => e.inert")
        assert_meta(page, False)
        up = capture(page, output, label + "-" + view + "-up")
        assert up["header"] == before["header"]
        scroll(page, 180)
        assert_meta(page, True)
        scroll(page, 0)
        assert_meta(page, False)
        top = geometry(page)
        assert top["header"] == before["header"]
        # At the bottom, resizing the viewport must not simulate a reversal.
        page.locator(SCROLLER).evaluate("e => e.scrollTop = e.scrollHeight")
        assert_meta(page, True)
        page.wait_for_timeout(250)
        assert_meta(page, True)
        scroll(page, page.locator(SCROLLER).evaluate("e => e.scrollTop - 1"))
        assert_meta(page, False)
        scroll(page, 0)
        assert_meta(page, False)
        no_overflow(page)
        results[view] = {"before": before, "down": down, "up": up, "top": top,
                         "small_threshold": True, "one_pixel_up": True,
                         "bottom_stable": True, "brand_and_refresh_fixed": True}
    return results


def undo_and_counts(page, context, base, output, label):
    load(page, base)
    scroll(page, 100)
    assert_meta(page, True)
    other = context.new_page()
    load(other, base)
    other.locator(".entry").first.click()
    expect(page.locator("#unread-summary")).to_have_text("34 篇未读")
    expect(page.locator("#source-picker-count")).to_have_text("34")
    # A read arriving from another tab updates the hidden row without revealing it.
    assert_meta(page, True)
    other.close()
    scroll(page, 99)
    assert_meta(page, False)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-seconds")).to_have_text("6")
    expect(page.locator("#source-picker-count")).to_have_text("0")
    scroll(page, 350)
    assert_meta(page, False)
    expect(page.locator("#undo-read")).to_be_in_viewport()
    expect(page.locator("#undo-read-countdown")).to_be_in_viewport()
    check_targets(page, ["#undo-read-countdown"])
    capture(page, output, label + "-undo-locked")
    page.wait_for_timeout(1100)
    expect(page.locator("#read-undo-seconds")).to_have_text("5")
    scroll(page, 600)
    assert_meta(page, False)
    page.locator("#undo-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    expect(page.locator("#unread-summary")).to_have_text("34 篇未读")
    expect(page.locator("#source-picker-count")).to_have_text("34")
    scroll(page, 800)
    assert_meta(page, True)
    scroll(page, 799)
    assert_meta(page, False)
    page.locator("#mark-workflow-read").click()
    scroll(page, 1000)
    assert_meta(page, False)
    page.locator("#undo-read-countdown").click()
    expect(page.locator("#unread-summary")).to_have_text("34 篇未读")
    page.locator("#mark-workflow-read").click()
    scroll(page, 1200)
    assert_meta(page, False)
    # Keep the real six-second timeout; after expiry scrolling can hide again.
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=7500)
    scroll(page, 1400)
    assert_meta(page, True)
    scroll(page, 0)
    assert_meta(page, False)
    return {"hidden_cross_tab_count": True, "text_and_countdown_undo": True,
            "countdown_pins_meta": True, "real_six_second_expiry": True,
            "scroll_hides_after_undo_or_expiry": True}


def input_and_sources(page, base, output, label):
    load(page, base)
    mobile = page.viewport_size["width"] < 768
    if mobile:
        session = page.context.new_cdp_session(page)
        box = page.locator(SCROLLER).bounding_box()

        def swipe(start, distance):
            x = box["x"] + box["width"] / 2
            session.send("Input.dispatchTouchEvent", {
                "type": "touchStart", "touchPoints": [{"x": x, "y": start}],
            })
            for step in range(1, 11):
                session.send("Input.dispatchTouchEvent", {
                    "type": "touchMove",
                    "touchPoints": [{"x": x, "y": start + distance * step / 10}],
                })
                page.wait_for_timeout(30)
            session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(350)

        swipe(box["y"] + 350, -180)
        assert_meta(page, True)
        swipe(box["y"] + 200, 80)
        assert_meta(page, False)
        page.locator("#toggle-workflows").tap()
        expect(page.locator("#source-scrim")).to_be_visible()
        page.locator('.source-row:not(.all)').tap()
        expect(page.locator("#source-scrim")).to_be_hidden()
        expect(page.locator("#source-picker-name")).to_have_text("滚动夹具-article")
        # T-72 returns focus to the picker; touch scrolling must still work.
        scroll(page, 150)
        assert_meta(page, True)
    else:
        page.locator(SCROLLER).hover()
        page.mouse.wheel(0, 180)
        assert_meta(page, True)
        page.mouse.wheel(0, -40)
        assert_meta(page, False)
    scroll(page, 0)
    assert_meta(page, False)
    page.locator("#mark-workflow-read").focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#mark-workflow-read")).to_be_focused()
    scroll(page, 200)
    assert_meta(page, False)
    capture(page, output, label + "-keyboard-focus")
    page.locator(SCROLLER).focus()
    scroll(page, 400)
    assert_meta(page, True)
    scroll(page, 0)
    assert_meta(page, False)
    reversed_midway = page.evaluate("""async () => {
      const scroller = document.querySelector('#timeline-scroll');
      const meta = document.querySelector('#list-meta');
      const frame = () => new Promise(requestAnimationFrame);
      scroller.scrollTop = 100;
      await frame(); await frame();
      const closing = meta.inert;
      scroller.scrollTop = 99;
      await frame(); await frame();
      return closing && !meta.inert;
    }""")
    assert reversed_midway
    assert_meta(page, False)
    # A near-fitting queue must not oscillate when collapse removes overflow.
    scroll(page, 0)
    assert_meta(page, False)
    page.locator("#article-list").evaluate("e => e.style.display = 'none'")
    page.locator(SCROLLER).evaluate("""e => {
      const spacer = document.createElement('div');
      spacer.style.height = (e.clientHeight + 30) + 'px';
      e.append(spacer);
    }""")
    scroll(page, 30)
    page.wait_for_timeout(350)
    assert_meta(page, False)
    capture(page, output, label + "-short-queue-stable")
    return {"native_touch_or_wheel": True, "keyboard_focus_protected": True,
            "picker_return_focus_scrolls": mobile, "near_fitting_queue_stable": True,
            "mid_transition_reversal": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results, errors = {}, []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        cases = [(width, height, theme, "no-preference")
                 for width, height in ((390, 844), (320, 740), (900, 1000), (1440, 1000))
                 for theme in ("light", "dark")]
        cases += [(390, 844, "light", "reduce"), (1440, 1000, "dark", "reduce")]
        for width, height, theme, motion in cases:
            label = f"{width}-{theme}-{motion}"
            context = browser.new_context(
                viewport={"width": width, "height": height}, color_scheme=theme,
                reduced_motion=motion, has_touch=width < 768, service_workers="block",
            )
            context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
            context.on("page", lambda page: page.on("console", lambda message:
                errors.append(message.text) if message.type == "error" else None))
            fixture_routes(context)
            page = context.new_page()
            results[label] = matrix(page, args.base_url, output, label)
            results[label + "-inputs"] = input_and_sources(page, args.base_url, output, label)
            if width in (390, 1440) and (theme == "light" or motion == "reduce"):
                page.close()
                page = context.new_page()
                results[label + "-undo"] = undo_and_counts(page, context, args.base_url, output, label)
            context.close()
            print(label + " passed", flush=True)
        browser.close()
    assert not errors, errors
    results["javascript_errors"] = errors
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("All list meta scroll regressions passed.")


if __name__ == "__main__":
    main()
