"""Offline Reader app-shell bootstrap in Chromium against reader_views_fixture.py.

Run with Playwright's Python environment, --base-url pointing to the isolated
fixture and --artifacts outside the repository.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261216.003"
CACHE = f"rss-reader-shell-{VERSION}"
SHELL_MODULES = (
    f"/reader/assets/settings-routing.js?v={VERSION}",
    f"/reader/assets/settings-icons.js?v={VERSION}",
    f"/admin/assets/visual.js?v={VERSION}",
    f"/admin/assets/runs.js?v={VERSION}",
    f"/admin/assets/canvas.js?v={VERSION}",
    f"/admin/assets/full_text.js?v={VERSION}",
)
VIEWS = ("文章", "社媒", "图片", "视频", "通知", "播客")
FIXTURE_COUNTS = ["25", "4", "2", "0", "2", "0"]


def assert_counts(page, values, status=None):
    for nav in ("#view-rail", "#view-bottom"):
        buttons = page.locator(nav + " [data-view]")
        expect(buttons).to_have_count(6)
        expect(page.locator(nav + " .count")).to_have_text(values)
        for button, title, value in zip(buttons.all(), VIEWS, values, strict=True):
            label = title + "，" + (status or value + " 条未读")
            expect(button).to_have_attribute("aria-label", label)
            expect(button).to_have_attribute("data-count-unread", "" if status else value)
            if button.is_visible():
                expect(button).to_have_accessible_name(label)
    return page.locator("#view-bottom [data-view]").evaluate_all("""buttons =>
      buttons.map(button => ({view: button.dataset.view,
        count: button.querySelector('.count').textContent,
        accessible_name: button.getAttribute('aria-label')}))
    """)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--width", type=int, choices=(390, 1440), default=390)
    parser.add_argument("--color-scheme", choices=("light", "dark"), default="light")
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    events = []
    console_errors = []
    phase = "online"
    label = f"{args.width}-{args.color_scheme}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": args.width, "height": 844 if args.width == 390 else 1000},
            color_scheme=args.color_scheme,
        )
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(
            {"phase": phase, "text": message.text}
        ) if message.type == "error" else None)
        page.on("requestfailed", lambda request: events.append(
            {"phase": phase, "url": request.url, "failure": request.failure}
        ))
        page.goto(args.base_url + "/reader")
        expect(page.locator(".entry")).to_have_count(25)
        page.evaluate("navigator.serviceWorker.ready")
        page.wait_for_function("() => navigator.serviceWorker.controller !== null")
        page.reload()
        expect(page.locator(".entry")).to_have_count(25)
        online_counts = assert_counts(page, FIXTURE_COUNTS)
        shell_caches = page.evaluate(
            "async () => (await caches.keys()).filter(name => name.startsWith('rss-reader-shell-'))"
        )
        assert shell_caches == [CACHE], shell_caches
        worker = page.evaluate("navigator.serviceWorker.controller.scriptURL")
        assert worker.endswith(f"/reader/sw.js?v={VERSION}"), worker
        cached = page.evaluate("""async cacheName =>
          (await (await caches.open(cacheName)).keys()).map(request => new URL(request.url).pathname + new URL(request.url).search)
        """, CACHE)
        for module in SHELL_MODULES:
            assert module in cached, module
        page.screenshot(path=str(output / f"{label}-online-shell.png"))

        phase = "offline"
        context.set_offline(True)
        page.reload(wait_until="domcontentloaded")
        shell_class = "continuity sources-collapsed" if args.width == 390 else "continuity"
        expect(page.locator("body")).to_have_class(shell_class, timeout=8000)
        expect(page.locator("#view-bottom [data-view]")).to_have_count(6)
        expect(page.locator("#feed-status")).to_contain_text("读取失败")
        expect(page.locator("#feed-status")).to_contain_text("点击刷新重试")
        # A failed subscription directory leaves counts unrequested. Navigation
        # uses an ellipsis here; the source index separately omits unknown digits.
        unknown_counts = assert_counts(page, ["…"] * 6, "正在读取计数")
        recovery_message = page.locator("#feed-status").inner_text()
        page.screenshot(path=str(output / f"{label}-offline-shell.png"))

        # Opening the picker requests counts even with no subscription directory.
        # Its offline failure must replace the pending status with an error.
        page.locator("#continuity-views").click()
        expect(page.locator("#view-bottom")).to_be_visible()
        failed_counts = assert_counts(page, ["—"] * 6, "计数暂不可用")
        page.screenshot(path=str(output / f"{label}-offline-counts-failed.png"))
        page.keyboard.press("Escape")
        expect(page.locator("#continuity-views")).to_have_attribute("aria-expanded", "false")

        context.set_offline(False)
        phase = "recovered"
        page.locator("#continuity-refresh").click()
        expect(page.locator(".entry")).to_have_count(25)
        expect(page.locator("#feed-status")).to_be_hidden()
        recovered_counts = assert_counts(page, FIXTURE_COUNTS)
        page.locator("#continuity-views").click()
        expect(page.locator("#view-bottom")).to_be_visible()
        assert_counts(page, FIXTURE_COUNTS)
        page.screenshot(path=str(output / f"{label}-online-recovered.png"))
        unexpected_console_errors = [error for error in console_errors if not (
            error["phase"] == "offline"
            and error["text"] == "Failed to load resource: net::ERR_INTERNET_DISCONNECTED"
        )]
        result = {
            "chromium": browser.version,
            "viewport": page.viewport_size,
            "cache": CACHE,
            "shell_caches": shell_caches,
            "service_worker": worker,
            "required_modules_cached": list(SHELL_MODULES),
            "offline_shell_booted": True,
            "online_counts": online_counts,
            "offline_pending_counts": unknown_counts,
            "offline_failed_counts": failed_counts,
            "recovered_counts": recovered_counts,
            "accessible_unknown_count_status_preserved": True,
            "offline_feed_error_has_recovery": recovery_message,
            "online_refresh_recovered": True,
            "page_errors": errors,
            "console_errors": console_errors,
            "unexpected_console_errors": unexpected_console_errors,
            "request_failures": events,
        }
        assert not errors, errors
        assert not unexpected_console_errors, unexpected_console_errors
        (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        browser.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
