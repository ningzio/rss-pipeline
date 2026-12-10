"""Video-view review regressions using isolated published subscription fixtures.

Run against tests/reader_views_fixture.py with --base-url and --artifacts outside
git. No production origins, credentials, or data are used.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_continuity_media import choose, guid, install
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def install_video(context, base):
    install(context, base, None)
    # Counts and XML are separate APIs; seed the same identities in both.
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    entries = [{"feed_id": "continuity-video", "guid": guid("video" + str(index)), "read": False}
               for index in range(4)]
    views["video"].update(total=4, unread=4, entries=entries)
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))


def capture(page, output, name):
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    assert page.locator("#timeline-scroll").evaluate(
        "e=>e.scrollWidth <= e.clientWidth"), name


def unread_filter(page, output, label):
    rows = page.locator(".video-entry")
    expect(rows).to_have_count(4)
    page.locator('[data-read-filter="unread"]').click()
    # Open/return marks only that entry; the projection must update immediately.
    rows.first.locator(".video-list-title button").click()
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    page.locator("#back-to-list").click()
    expect(rows).to_have_count(3)
    expect(page.locator("#unread-summary")).to_have_text("3 篇未读")
    page.locator("#mark-workflow-read").click()
    expect(rows).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("没有未读视频")
    expect(page.locator("#empty-action")).to_have_text("查看全部视频")
    capture(page, output, label + "-unread-empty")
    page.locator("#undo-read").click()
    expect(rows).to_have_count(3)
    # The recovery action must preserve the video view and show all four rows.
    page.locator("#mark-workflow-read").click()
    expect(rows).to_have_count(0)
    page.locator("#empty-action").click()
    expect(page.locator('[data-read-filter="all"]')).to_have_attribute("aria-pressed", "true")
    expect(rows).to_have_count(4)
    expect(page.locator(".video-entry.read")).to_have_count(4)
    page.locator("#undo-read").click()
    expect(page.locator(".video-entry.unread")).to_have_count(3)
    page.locator('[data-read-filter="unread"]').click()
    expect(rows).to_have_count(3)
    page.locator("#mark-workflow-read").click()
    expect(rows).to_have_count(0)
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=8000)
    # Expiry and a real reload keep the filter and read state consistent.
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(rows).to_have_count(0)
    page.locator("#empty-action").click()
    expect(rows).to_have_count(4)
    capture(page, output, label + "-read-list")
    return {"open_return": True, "bulk_undo": True, "empty_recovery": True,
            "expiry_reload": True}


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install_video(context, base)
    errors, console_errors = [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    label = f"{width}-{theme}"
    capture(page, output, label + "-list")
    result = {"unread": unread_filter(page, output, label)}
    assert not errors, errors
    assert not console_errors, console_errors
    result.update(javascript_errors=errors, console_errors=console_errors)
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width, theme in ((1440, "light"), (1440, "dark"),
                             (390, "light"), (390, "dark")):
            print(f"Checking {width}-{theme}", flush=True)
            results[f"{width}-{theme}"] = matrix(
                browser, args.base_url, output, width, theme)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
