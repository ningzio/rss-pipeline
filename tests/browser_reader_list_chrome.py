"""List-page Continuity chrome regression in the isolated reader fixture.

Run with the browser Python environment and a fixture server, for example:
``PYTHONPATH=.:tests python tests/browser_reader_list_chrome.py --base-url ...
--artifacts /tmp/list-chrome``.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def state(page):
    return page.evaluate("""() => {
      const header = document.querySelector('.list-header');
      const scroller = document.querySelector('#timeline-scroll');
      return {
        scrollTop: scroller.scrollTop,
        transform: header.style.transform,
        opacity: header.style.opacity,
        inert: header.inert,
        hidden: header.getAttribute('aria-hidden'),
      };
    }""")


def scroll(page, top):
    page.locator("#timeline-scroll").evaluate("(node, value) => node.scrollTop = value", top)
    page.wait_for_timeout(220)


def wake(page, width):
    page.locator("#timeline-scroll").focus()
    page.mouse.move(width / 2, page.viewport_size["height"] / 2)
    page.mouse.wheel(0, -40)
    page.wait_for_timeout(35)
    page.mouse.wheel(0, -40)
    page.wait_for_timeout(240)


def verify(page, base, artifacts, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(25)
    header = page.locator(".list-header")
    if width < 768:
        page.locator("#timeline-scroll").focus()
        page.mouse.move(width / 2, height / 2)
        page.mouse.wheel(0, 700)
        page.wait_for_timeout(35)
        page.mouse.wheel(0, 100)
        page.wait_for_timeout(240)
        hidden = state(page)
        assert hidden["inert"] and hidden["hidden"] == "true" and hidden["opacity"] == "0", hidden
        page.screenshot(path=str(artifacts / f"{width}-hidden.png"))

        wake(page, width)
        shown = state(page)
        assert not shown["inert"] and shown["hidden"] == "false" and shown["opacity"] == "1", shown
        header_box = header.bounding_box()
        scroll_box = page.locator("#timeline-scroll").bounding_box()
        assert abs(header_box["y"] - scroll_box["y"]) < 1, (header_box, scroll_box)
        page.screenshot(path=str(artifacts / f"{width}-revealed.png"))
    else:
        scroll(page, 800)
        hidden = shown = state(page)
        assert not hidden["inert"] and hidden["opacity"] == "", hidden

    scroll(page, 0)
    top = state(page)
    assert top["scrollTop"] == 0 and not top["inert"] and top["opacity"] in ("", "1"), top
    if width < 768:
        expect(page.locator("#continuity-views")).to_be_visible()
        page.locator("#continuity-views").click()
        page.locator('#view-bottom [data-view="social"]').click()
        expect(page.locator("body")).to_have_attribute("data-view", "social")
        scroll(page, 500)
        wake(page, width)
        page.locator("#toggle-workflows").click()
        expect(page.locator("#continuity-source-index")).to_be_visible()
        page.locator("#continuity-source-back").click()
    return {"hidden": hidden, "revealed": shown, "top": top}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    errors = []
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((390, 844), (402, 874), (1440, 1000)):
            context = browser.new_context(
                viewport={"width": width, "height": height},
                has_touch=width < 768,
                service_workers="block",
            )
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            results[str(width)] = verify(page, args.base_url, args.artifacts, width, height)
            context.close()
        browser.close()
    assert not errors, errors
    (args.artifacts / "list-chrome.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps({"results": results, "page_errors": errors}, ensure_ascii=False))


if __name__ == "__main__":
    main()
