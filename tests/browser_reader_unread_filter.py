"""Unread-filter regression in Chromium against reader_views_fixture.py.

Run with Playwright's Python environment, --base-url pointing to the isolated
fixture and --artifacts outside the repository. Uses current Continuity controls
without depending on the retired compact-header geometry or localStorage keys.
"""

import argparse
import json
from pathlib import Path

from browser_reader_views import load, source
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(page, base, output, label):
    load(page, base)
    page.locator("#continuity-refresh").click()
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    expect(page.locator(".entry.unread")).to_have_count(25)
    page.locator('[data-read-filter="unread"]').click()
    page.screenshot(path=str(output / f"{label}-before-bulk.png"))
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("未读已经读完")
    expect(page.locator("#read-undo-toast")).to_be_visible()
    page.screenshot(path=str(output / f"{label}-after-bulk.png"))
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(25)
    expect(page.locator("#unread-summary")).to_have_text("25 篇未读")
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    page.screenshot(path=str(output / f"{label}-after-undo.png"))

    # The same projection must update within a selected source, while all-mode
    # continues to show its read rows and undo restores them in either filter.
    source(page, "小众软件")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    arrow_geometry = page.locator(".continuity-source-row").evaluate_all("""rows => rows.map(row => {
      const r = row.getBoundingClientRect(), icon = row.lastElementChild.querySelector('svg').getBoundingClientRect();
      return {rowRight:r.right, arrowRight:icon.right, delta:icon.right-r.right};
    })""")
    assert all(item["delta"] <= 0 for item in arrow_geometry), arrow_geometry
    page.screenshot(path=str(output / f"{label}-source-arrows.png"))
    page.locator(".continuity-source-row").filter(has_text="小众软件").click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    expect(page.locator(".entry.unread")).to_have_count(18)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry")).to_have_count(0)
    page.locator('[data-read-filter="all"]').click()
    expect(page.locator(".entry.read")).to_have_count(18)
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(18)
    page.locator('[data-read-filter="unread"]').click()

    # Opening an item marks just that item read; returning reapplies the filter.
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator(".entry.unread")).to_have_count(17)
    expect(page.locator("#unread-summary")).to_have_text("17 篇未读")

    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=8000)
    page.reload()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator(".entry.unread")).to_have_count(0)
    page.locator('[data-read-filter="all"]').click()
    expect(page.locator(".entry.read")).to_have_count(18)
    source(page, "全部")
    expect(page.locator(".entry")).to_have_count(25)
    expect(page.locator(".entry.unread")).to_have_count(7)
    expect(page.locator("#unread-summary")).to_have_text("7 篇未读")
    return {"refresh": True, "bulk_empty_and_undo": True,
            "source_scope_and_filter_switch": True, "open_and_return": True,
            "expiry_reload_and_other_sources": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    has_touch=width == 390, service_workers="block", device_scale_factor=1,
                )
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                label = f"{width}-{theme}"
                results[label] = verify(page, args.base_url, output, label)
                context.close()
        browser.close()
    assert not errors, errors
    results["javascript_errors"] = errors
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
