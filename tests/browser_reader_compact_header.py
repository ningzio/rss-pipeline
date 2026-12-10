"""Compact shared headers in Chromium against reader_views_fixture.py.

Run with Playwright's Python environment, --base-url pointing to the isolated
fixture and --artifacts outside the repository. Optional --before-css captures
the baseline stylesheet without modifying the worktree or production state.
"""

import argparse
import json
from pathlib import Path

from browser_reader_design import contrast
from browser_reader_views import COUNTS, check_targets, load, no_overflow, source, view
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def geometry(page):
    return page.evaluate("""() => {
      const box = selector => {
        const {x, y, width, height, bottom} = document.querySelector(selector).getBoundingClientRect();
        return {x, y, width, height, bottom};
      };
      return {header: box('.list-header'), list: box('#timeline-scroll'),
        podcastFilters: document.querySelector('#podcast-filters') ? box('#podcast-filters') : null,
        brand: box('.mobile-brand-label'), sync: box('#sync-status'),
        refresh: box('#refresh'), meta: box('.header-bottom'),
        markRead: box('#mark-workflow-read')};
    }""")


def capture(page, output, label):
    page.evaluate("document.fonts.ready")
    page.screenshot(path=str(output / f"{label}.png"))
    return geometry(page)


def header_checks(page, mobile):
    bounds = geometry(page)
    no_overflow(page)
    check_targets(page, ["#refresh", "#mark-workflow-read"])
    filter_height = bounds["podcastFilters"]["height"] if bounds["podcastFilters"] else 0
    if filter_height:
        check_targets(page, ["#podcast-filters button"])
    if mobile:
        check_targets(page, ["#toggle-workflows"])
        assert bounds["list"]["y"] - filter_height <= page.viewport_size["height"] * .15, bounds
        assert bounds["header"]["height"] - filter_height == 105, bounds
        assert bounds["brand"]["bottom"] <= bounds["refresh"]["bottom"], bounds
        assert bounds["sync"]["y"] >= bounds["refresh"]["y"], bounds
        assert bounds["sync"]["bottom"] <= bounds["refresh"]["bottom"], bounds
        assert bounds["sync"]["x"] >= bounds["brand"]["x"] + bounds["brand"]["width"], bounds
        assert bounds["sync"]["x"] + bounds["sync"]["width"] <= bounds["refresh"]["x"], bounds
        heading = page.locator("#timeline-heading").bounding_box()
        assert heading["height"] <= 1 or page.locator(".list-heading").bounding_box()["height"] == 1
        if page.locator("#mark-workflow-read").is_visible():
            assert bounds["markRead"]["y"] == bounds["meta"]["y"], bounds
    summary = ["#source-picker-name", "#source-picker-count"] if mobile else ["#unread-summary"]
    colors = contrast(page, [".mobile-brand-label", "#sync-status", "#mark-workflow-read", *summary])
    assert min(color["ratio"] for color in colors) >= 4.5, colors
    return bounds


def interactions(page, base, output, label):
    view(page, "article")
    expect(page.locator("#unread-summary")).to_have_text("25 篇未读")
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#sync-status")).to_contain_text("已更新")
    expect(page.locator(".entry")).to_have_count(25)
    source(page, "小众软件")
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#unread-summary")).to_have_text("18 篇未读")
    # Bulk read must update the unread-only projection, not just its summary.
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator(".entry.unread")).to_have_count(18)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("未读已经读完")
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(18)
    page.locator('[data-read-filter="all"]').click()
    expect(page.locator(".entry")).to_have_count(18)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator("#read-undo-toast")).to_be_visible()
    expect(page.locator("#read-undo-seconds")).to_have_text("6")
    capture(page, output, label + "-countdown")
    expect(page.locator("#read-undo-seconds")).to_have_text("5", timeout=2500)
    page.locator("#undo-read-countdown").click()
    expect(page.locator("#unread-summary")).to_have_text("18 篇未读")
    expect(page.locator(".entry.unread")).to_have_count(18)
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    page.locator("#mark-workflow-read").click()
    page.locator("#undo-read").click()
    expect(page.locator("#unread-summary")).to_have_text("18 篇未读")
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=7500)
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    page.reload()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    return {"refresh": True, "source_drawer_and_filter": True, "unread_count": True,
            "countdown_circle_undo": True, "text_undo": True, "expiry_persistence": True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--before-css", type=Path)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        for width, height in ((390, 844), (1440, 1000)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    has_touch=width == 390, service_workers="block", device_scale_factor=1,
                )
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                label = f"{width}-{theme}"
                if args.before_css:
                    page.route("**/reader/assets/reader.css?*", lambda route: route.fulfill(
                        content_type="text/css", body=args.before_css.read_text(),
                    ))
                    load(page, args.base_url)
                    results[label + "-before"] = capture(page, output, label + "-before")
                    page.unroute("**/reader/assets/reader.css?*")
                load(page, args.base_url)
                results[label + "-after"] = capture(page, output, label + "-after")
                if width == 1440 and args.before_css:
                    assert results[label + "-before"] == results[label + "-after"]
                for name, count in COUNTS.items():
                    view(page, name)
                    expect(page.locator("#unread-summary")).to_have_text(f"{count} 篇未读")
                    results[label + "-" + name] = header_checks(page, width == 390)
                    if width == 390:
                        capture(page, output, label + "-" + name)
                results[label + "-interactions"] = interactions(page, args.base_url, output, label)
                context.close()
        browser.close()
    assert not errors, errors
    results["javascript_errors"] = errors
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
