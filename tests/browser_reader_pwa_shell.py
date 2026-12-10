"""Offline Reader app-shell bootstrap in Chromium against reader_views_fixture.py.

Run with Playwright's Python environment, --base-url pointing to the isolated
fixture and --artifacts outside the repository.
"""

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261210.003"
CACHE = f"rss-reader-shell-{VERSION}"
SHELL_MODULES = (
    f"/reader/assets/settings-routing.js?v={VERSION}",
    f"/reader/assets/settings-icons.js?v={VERSION}",
    f"/admin/assets/visual.js?v={VERSION}",
    f"/admin/assets/runs.js?v={VERSION}",
    f"/admin/assets/canvas.js?v={VERSION}",
    f"/admin/assets/full_text.js?v={VERSION}",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    events = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="light")
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("requestfailed", lambda request: events.append(
            {"url": request.url, "failure": request.failure}
        ))
        page.goto(args.base_url + "/reader")
        expect(page.locator(".entry")).to_have_count(25)
        page.evaluate("navigator.serviceWorker.ready")
        page.wait_for_function("() => navigator.serviceWorker.controller !== null")
        page.reload()
        expect(page.locator(".entry")).to_have_count(25)
        cached = page.evaluate("""async cacheName =>
          (await (await caches.open(cacheName)).keys()).map(request => new URL(request.url).pathname + new URL(request.url).search)
        """, CACHE)
        for module in SHELL_MODULES:
            assert module in cached, module
        page.screenshot(path=str(output / "390-light-online-shell.png"))

        context.set_offline(True)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("body")).to_have_class("continuity sources-collapsed", timeout=8000)
        expect(page.locator("#view-bottom [data-view]")).to_have_count(6)
        expect(page.locator("#feed-status")).to_contain_text("读取失败")
        unknown_counts = page.locator("#view-bottom .count").all_text_contents()
        assert len(unknown_counts) == 6 and all(not value.strip() for value in unknown_counts), unknown_counts
        for button in page.locator("#view-bottom [data-view]").all():
            expect(button).to_have_attribute("aria-label", re.compile("未读数待读取"))
        page.screenshot(path=str(output / "390-light-offline-shell.png"))
        result = {
            "chromium": browser.version,
            "viewport": page.viewport_size,
            "cache": CACHE,
            "required_modules_cached": list(SHELL_MODULES),
            "offline_shell_booted": True,
            "unknown_count_placeholders_removed": True,
            "accessible_unknown_count_status_preserved": True,
            "offline_feed_error_has_recovery": page.locator("#feed-status").inner_text(),
            "page_errors": errors,
            "offline_requests": events,
        }
        assert not errors, errors
        (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        context.set_offline(False)
        browser.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
