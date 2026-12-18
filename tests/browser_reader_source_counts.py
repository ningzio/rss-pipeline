"""Source counts use the lightweight snapshot even when full XML cannot load.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
All intercepted subscriptions, XML and counts are synthetic. Real Chromium
controls response timing, exercises the visible retry button and verifies the
podcast completion rule independently of article read marks.
"""

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")


def install(context, base, *, podcast=False, hold_feed=True):
    controls = {"counts": [], "feeds": [], "feed_bodies": {}, "requests": [], "failures": []}
    views = {view: {"total": 0, "unread": 0, "entries": []} for view in VIEWS}
    subscriptions = []
    for feed, title, total, unread in (("zh", "中文", 100, 8),
                                       ("en", "英文", 100, 0),
                                       ("community", "社区", 50, 7)):
        # Subscription IDs deliberately differ from feed IDs.
        subscriptions.append({"id": "sub-" + feed, "workflow_id": feed, "title": title,
                              "view": "article", "status": "ready",
                              "url": f"{base}/feeds/{feed}.xml"})
        items = []
        for index in range(total):
            guid = feed + str(index)
            views["article"]["entries"].append(
                {"feed_id": feed, "guid": guid, "read": index >= unread})
            items.append(f"<item><guid>{guid}</guid><title>合成文章 {index}</title>"
                         "<description>隔离测试正文</description></item>")
        xml = '<rss version="2.0"><channel><title>Fixture</title>'
        xml += "".join(items) + "</channel></rss>"
        controls["feed_bodies"][feed] = xml
        if hold_feed and feed == "zh":
            context.route("**/feeds/zh.xml", lambda route: controls["feeds"].append(route))
        else:
            context.route(f"**/feeds/{feed}.xml", lambda route, request, body=xml:
                          route.fulfill(body=body, content_type="application/rss+xml"))
    views["article"].update(total=250, unread=15)
    # When XML loads first, also test a browser-only read after legacy migration.
    # Slow XML cases rely solely on server reads, without waiting for migration.
    if not hold_feed:
        views["article"]["entries"][100]["read"] = False
        views["article"]["unread"] = 16
        context.add_init_script("localStorage.setItem('rss-reader:read:v1:en:en0','1')")
    read_keys = [[entry["feed_id"], entry["guid"]]
                 for entry in views["article"]["entries"] if entry["read"]]
    context.add_init_script("for (const [feed,guid] of " + json.dumps(read_keys) + ") "
                            "localStorage.setItem('rss-reader:read:v1:'+encodeURIComponent(feed)"
                            "+':'+encodeURIComponent(guid),'1')")
    if podcast:
        # The snapshot includes podcast audio attached to article feeds. No
        # podcast XML/audio catalog needs to finish before listing these sources.
        entries = [
            {"feed_id": "zh", "guid": "unfinished", "read": True,
             "audio_id": "unfinished", "audio_kind": "native", "audio_completed": False},
            {"feed_id": "zh", "guid": "complete", "read": False,
             "audio_id": "complete", "audio_kind": "native", "audio_completed": True},
            {"feed_id": "en", "guid": "no-audio", "read": False, "podcast_item": True},
            {"feed_id": "community", "guid": "local-complete", "read": False,
             "audio_id": "local-complete", "audio_kind": "native", "audio_completed": False},
        ]
        views["podcast"].update(total=4, unread=2, entries=entries)
        context.add_init_script("localStorage.setItem('rss-reader:audio:v1:guest:progress',"
                                "JSON.stringify({'local-complete':{completed:true}}))")
        context.route("**/reader/api/audio", lambda route: controls["feeds"].append(route))
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": subscriptions}))
    context.route("**/reader/api/view-counts", lambda route: controls["counts"].append(route))
    controls["payload"] = {"subject": None, "views": views}
    return controls


def row(page, feed="*"):
    identity = "*" if feed == "*" else json.dumps([feed, "subscription:sub-" + feed],
                                                  separators=(",", ":"))
    return page.locator(f".continuity-source-row[data-source='{identity}']")


def wait_for_count_request(page, controls):
    deadline = time.monotonic() + 5
    while not controls["counts"] and time.monotonic() < deadline:
        page.wait_for_timeout(25)
    assert controls["counts"], "Expected a new view-counts request"
    stable_since = time.monotonic()
    count = len(controls["counts"])
    while time.monotonic() - stable_since < 0.2:
        page.wait_for_timeout(25)
        if len(controls["counts"]) != count:
            count = len(controls["counts"])
            stable_since = time.monotonic()
    request = controls["counts"][-1]
    for stale in controls["counts"][:-1]:
        try:
            stale.abort("aborted superseded count request")
        except PlaywrightError:
            pass
    controls["counts"].clear()
    return request


def snapshot(page, output, label, controls):
    page.screenshot(path=str(output / f"{label}.png"))
    return {"tab": page.locator('#view-rail .active').inner_text(),
            "summary": page.locator("#continuity-source-summary").inner_text(),
            "header": page.locator("#continuity-summary").inner_text(),
            "rows": page.locator(".continuity-source-row").all_inner_texts(),
            "requests": list(controls["requests"]), "failures": list(controls["failures"])}


def assert_article(page):
    expect(page.locator('#view-rail [data-view="article"] .count')).to_have_text("15")
    expect(page.locator("#continuity-source-summary")).to_have_text("3 个来源，15 篇未读")
    expect(page.locator("#continuity-summary")).to_have_text("15 篇未读")
    for feed, total, unread in (("*", 250, 15), ("zh", 100, 8),
                                 ("en", 100, 0), ("community", 50, 7)):
        expect(row(page, feed).locator(".source-index-detail")).to_have_text(f"{total} 篇文章")
        expect(row(page, feed).locator(".source-index-count b")).to_have_text(str(unread))


def run(browser, base, output, width, theme, scenario, height=960):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  has_touch=width < 768, color_scheme=theme,
                                  service_workers="block")
    if scenario == "legacy-abort-signals":
        context.add_init_script("AbortSignal.any=undefined; AbortSignal.timeout=undefined;")
    controls = install(context, base, podcast=scenario == "podcast",
                       hold_feed=scenario != "late-counts")
    page = context.new_page()
    errors, console_errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.on("request", lambda request: controls["requests"].append(request.url))
    page.on("requestfailed", lambda request: controls["failures"].append(
        {"url": request.url, "failure": request.failure}))
    page.goto(base + "/reader")
    if scenario == "late-counts":
        expect(page.locator("#article-list > [data-entry]")).to_have_count(250)
        page.wait_for_timeout(300)
    request = wait_for_count_request(page, controls)
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-summary")).to_have_text("3 个来源，未读数待读取")
    expect(row(page, "zh").locator(".source-index-count")).to_have_text(" 待读取")
    label = f"{width}-{theme}-{scenario}"
    result = {"pending": snapshot(page, output, label + "-pending", controls)}
    expected_console_failures = 0
    if scenario in ("error", "timeout", "refresh-retry-visible"):
        if scenario == "error":
            request.fulfill(status=503, json={"detail": "fixture count failure"})
            expected_console_failures = 1
        elif scenario == "refresh-retry-visible":
            request.fulfill(status=503, json={"detail": "fixture count failure"})
            expected_console_failures = 1
        expect(page.locator("#continuity-source-summary")).to_contain_text(
            "计数读取失败", timeout=15000 if scenario == "timeout" else 6000)
        expect(row(page, "zh").locator(".source-index-count")).to_have_text(" 计数读取失败")
        retry = page.get_by_role("button", name="重试计数", exact=True)
        expect(retry).to_be_visible()
        result["failed"] = snapshot(page, output, label + "-failed", controls)
        if scenario == "timeout":
            request.fulfill(json=controls["payload"])
            expect(retry).to_be_visible()  # Expired response cannot recover the state.
        if scenario == "refresh-retry-visible":
            zh_feed = next(route for route in controls["feeds"]
                           if route.request.url.endswith("/feeds/zh.xml"))
            zh_feed.fulfill(body=controls["feed_bodies"]["zh"],
                            content_type="application/rss+xml")
            controls["feeds"].remove(zh_feed)
            expect(page.locator("#continuity-refresh")).to_be_enabled(timeout=15000)
            expect(page.locator("#sync-status")).to_contain_text("已更新", timeout=15000)
            second_request = wait_for_count_request(page, controls)
            count_requests = [url for url in controls["requests"]
                              if url.endswith("/reader/api/view-counts")]
            assert len(count_requests) == 2, count_requests
            retry_pending_ms = 5200
            page.wait_for_timeout(retry_pending_ms)
            expect(page.locator("#continuity-source-summary")).to_contain_text("计数读取失败")
            expect(page.get_by_role("button", name="重试计数", exact=True)).to_be_visible()
            result["background_retry_pending_ms"] = retry_pending_ms
            result["viewport"] = {"width": width, "height": height}
            result["failed-during-background-retry"] = snapshot(
                page, output, label + "-failed-during-background-retry", controls)
            second_request.fulfill(json=controls["payload"])
            expect(page.get_by_role("button", name="重试计数", exact=True)).to_have_count(0)
            assert_article(page)
            request = None
        if scenario != "refresh-retry-visible":
            retry.click()
            request = wait_for_count_request(page, controls)
            expect(page.locator("#continuity-source-summary")).to_contain_text("计数读取失败")
            expect(page.get_by_role("button", name="重试计数", exact=True)).to_be_visible()
    if scenario == "slow-counts":
        # Mobile networks can take longer than the old 4s deadline. The page
        # stays pending until the same synthetic snapshot arrives after 5s.
        page.wait_for_timeout(5000)
        count_requests = [url for url in controls["requests"]
                          if url.endswith("/reader/api/view-counts")]
        failed_count_requests = [item for item in controls["failures"]
                                 if item["url"].endswith("/reader/api/view-counts")]
        assert len(count_requests) == 1, count_requests
        assert not failed_count_requests, failed_count_requests
        expect(page.locator("#continuity-source-summary")).to_have_text("3 个来源，未读数待读取")
    if scenario == "identity-change":
        # The event object must not be treated as scheduleViewCounts(force).
        count_request_count = sum(url.endswith("/reader/api/view-counts")
                                  for url in controls["requests"])
        page.evaluate("window.dispatchEvent(new CustomEvent('reader:identitychange'))")
        page.wait_for_timeout(300)
        assert sum(url.endswith("/reader/api/view-counts")
                   for url in controls["requests"]) == count_request_count, controls["requests"]
        assert len(controls["counts"]) == 0
        assert not any(item["url"].endswith("/reader/api/view-counts")
                       for item in controls["failures"]), controls["failures"]
    if scenario == "late-counts":
        expect(page.locator("#refresh")).to_be_enabled()
        expect(page.locator("#article-list > [data-entry]")).to_have_count(250)
    if request is not None:
        request.fulfill(json=controls["payload"])
        assert_article(page)
    if scenario == "slow-feed" and width == 1440 and theme == "light":
        # Prove the count persists after the real product's 12s XML deadline.
        expect(page.locator("#refresh")).to_be_enabled(timeout=15000)
        assert any("/feeds/zh.xml" in item["url"] for item in controls["failures"])
        assert_article(page)
    if scenario == "podcast":
        page.locator("#continuity-source-back").click()
        if width < 768:
            page.locator("#mobile-more-trigger").click()
            page.locator('#mobile-more-views [data-view="podcast"]').click()
        else:
            page.locator('#view-rail [data-view="podcast"]').click()
        page.locator("#toggle-workflows").click()
        expect(page.locator('#view-rail [data-view="podcast"] .count')).to_have_text("1")
        expect(page.locator("#continuity-source-summary")).to_have_text("3 个来源，1 条未听完")
        expect(page.locator("#continuity-summary")).to_have_text("1 条未听完")
        for feed, total, unread in (("*", 4, 1), ("zh", 2, 1), ("en", 1, 0),
                                     ("community", 1, 0)):
            expect(row(page, feed).locator(".source-index-detail")).to_have_text(f"{total} 条节目")
            expect(row(page, feed).locator(".source-index-count b")).to_have_text(str(unread))
        deadline = time.monotonic() + 3
        while not any("/reader/api/audio" in url for url in controls["requests"]):
            assert time.monotonic() < deadline, controls["requests"]
            page.wait_for_timeout(25)
    result["ready"] = snapshot(page, output, label + "-ready", controls)
    expect(page.get_by_role("button", name="重试计数", exact=True)).to_have_count(0)
    assert not errors, errors
    assert len(console_errors) == expected_console_failures, console_errors
    if console_errors:
        assert all("503" in error for error in console_errors), console_errors
    result.update(page_errors=errors, console_errors=console_errors)
    for route in controls["feeds"]:
        route.abort("aborted")
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        for width, theme in ((1440, "light"), (390, "light"), (390, "dark")):
            for scenario in ("slow-feed", "late-counts", "error", "timeout", "podcast"):
                label = f"{width}-{theme}-{scenario}"
                results[label] = run(browser, args.base_url, output, width, theme, scenario)
                print(label + " passed", flush=True)
        label = "390-light-slow-counts"
        results[label] = run(browser, args.base_url, output, 390, "light", "slow-counts")
        print(label + " passed", flush=True)
        label = "390-light-legacy-abort-signals"
        results[label] = run(browser, args.base_url, output, 390, "light", "legacy-abort-signals")
        print(label + " passed", flush=True)
        label = "390-light-identity-change"
        results[label] = run(browser, args.base_url, output, 390, "light", "identity-change")
        print(label + " passed", flush=True)
        for width in (390, 1440):
            height = 844 if width == 390 else 1000
            label = f"{width}x{height}-light-refresh-retry-visible"
            results[label] = run(browser, args.base_url, output, width, "light",
                                 "refresh-retry-visible", height=height)
            print(label + " passed", flush=True)
        browser.close()
    (output / "source-counts-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2))
    print("Source counts browser checks passed", flush=True)


if __name__ == "__main__":
    main()
