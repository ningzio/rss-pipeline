"""Measure the compact Signal reader header in a synthetic Chromium fixture.

Run with --base-url set to reader_views_fixture.py and --artifacts outside git.
"""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def measure(page):
    return page.evaluate("""() => {
      const box = element => {
        if (!element) return null;
        const rect = element.getBoundingClientRect();
        return {x:rect.x,y:rect.y,width:rect.width,height:rect.height,
          top:rect.top,right:rect.right,bottom:rect.bottom,left:rect.left};
      };
      const header = document.querySelector('.list-header');
      const rail = document.querySelector('.rail');
      const first = document.querySelector('#article-list .entry');
      const filters = [...document.querySelectorAll('.entry-filters button')];
      return {
        viewport:{width:innerWidth,height:innerHeight,dpr:devicePixelRatio},
        theme:matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light',
        header:box(header),rail:box(rail),firstEntry:box(first),
        listHeaderOverflow:header.scrollWidth-header.clientWidth,
        viewHeading:box(document.querySelector('.list-heading')),
        brand:box(document.querySelector('.rail-brand')),
        refresh:box(document.querySelector('#continuity-refresh')),
        settings:box(document.querySelector('.rail-settings')),
        account:box(document.querySelector('#reader-account')),
        viewTitle:box(document.querySelector('#timeline-title')),
        count:box(document.querySelector('#unread-summary')),
        source:box(document.querySelector('#toggle-workflows')),
        filters:filters.map(box),markRead:box(document.querySelector('#mark-workflow-read')),
        toolbar:box(document.querySelector('.header-bottom')),
        dateLabel:{display:getComputedStyle(document.querySelector('.date-label')).display},
        firstTitle:box(first?.querySelector('.entry-title')),
      };
    }""")


def check_case(browser, base, output, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  has_touch=width < 768, color_scheme=theme,
                                  service_workers="block")
    page = context.new_page()
    page_errors, console_errors, count_responses = [], [], []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.on("response", lambda response: count_responses.append({
        "status": response.status, "url": response.url,
    }) if response.url.endswith("/reader/api/view-counts") else None)
    page.goto(base + "/reader", wait_until="domcontentloaded")
    expect(page.locator(".entry")).to_have_count(25)
    expect(page.locator("#unread-summary")).to_have_text("25 篇未读")
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")

    if width < 768:
        page.locator("#continuity-views").click()
        expect(page.locator("body")).to_have_class(re.compile("views-open"))
        page.keyboard.press("Escape")
        page.locator("#today-filter").click()
        expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
        page.locator("#today-filter").click()
        expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")

    geometry = measure(page)
    if width < 768:
        expect(page.locator("#timeline-title")).to_be_visible()
        expect(page.locator("#list-title")).to_be_hidden()
        expect(page.locator(".mobile-sort-label")).to_be_hidden()
        expect(page.locator(".date-label")).to_be_hidden()
        expect(page.locator("#mark-workflow-read")).to_be_visible()
        assert geometry["listHeaderOverflow"] <= 0, geometry
        assert geometry["viewHeading"]["top"] == geometry["rail"]["bottom"]
        assert geometry["viewTitle"]["right"] < geometry["markRead"]["left"]
        assert max(item["top"] for item in geometry["filters"]) == min(
            item["top"] for item in geometry["filters"]), geometry["filters"]
        assert abs(geometry["source"]["top"] - geometry["filters"][0]["top"]) <= 1
        assert geometry["markRead"]["height"] == geometry["markRead"]["width"] == 44
        assert geometry["markRead"]["bottom"] <= geometry["toolbar"]["top"]
        assert geometry["toolbar"]["bottom"] == 152, geometry
        if width == 390:
            assert geometry["firstEntry"]["top"] <= 156, geometry
    else:
        expect(page.locator("#timeline-title")).to_be_visible()
        expect(page.locator(".mobile-sort-label")).to_be_hidden()
        expect(page.locator(".date-label")).to_be_visible()

    assert any(item["status"] == 200 for item in count_responses), count_responses
    assert not page_errors, page_errors
    assert not console_errors, console_errors
    label = f"{width}-{theme}"
    page.screenshot(path=str(output / f"{label}.png"), full_page=False)
    result = {"geometry": geometry, "view_count_responses": count_responses,
              "page_errors": page_errors, "console_errors": console_errors}
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        matrix = ((1440, 900, "light"), (1440, 900, "dark"),
                  (390, 844, "light"), (390, 844, "dark"),
                  (320, 740, "light"), (320, 740, "dark"))
        for width, height, theme in matrix:
            label = f"{width}-{theme}"
            results[label] = check_case(browser, args.base_url, output,
                                        width, height, theme)
            print(label + " passed", flush=True)
        browser.close()
    (output / "signal-header-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2))
    print("Signal header browser checks passed", flush=True)


if __name__ == "__main__":
    main()
