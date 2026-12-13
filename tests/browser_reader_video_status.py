"""Video status copy must only offer an original destination when one exists.

Run on reader_views_fixture.py with --base-url localhost and --artifacts outside
this repository. All subscriptions, players and read state are isolated fixtures.
--baseline-assets can serve reader-media.js/reader-video.js from a scratch folder.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_continuity_media import choose, guid
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def install(context, base):
    key = "video-status"
    items = []
    for index, (linked, embedded) in enumerate(((False, True), (True, True),
                                               (False, False), (True, False))):
        original = f"<link>https://example.org/video/{index}</link>" if linked else ""
        media = (
            '<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ'
            '?autoplay=0&amp;playsinline=1"/>' if embedded else
            f'<enclosure url="{base}/status-broken.mp4" type="video/mp4"/>'
        )
        items.append(
            f'<item><guid>{guid(key + str(index))}</guid><title>合成视频 {index}</title>'
            f'<pubDate>Sun, 13 Dec 2026 01:0{9 - index}:00 GMT</pubDate>'
            f'{original}<description>播放器状态夹具</description>{media}</item>'
        )
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": [{"id": key, "workflow_id": key, "title": "状态夹具",
                           "view": "video", "status": "ready",
                           "url": f"{base}/feeds/{key}.xml"}]}))
    views = {v: {"total": 0, "unread": 0, "entries": []}
             for v in ("article", "social", "picture", "video", "notification", "podcast")}
    views["video"] = {"total": 4, "unread": 4, "entries": [
        {"feed_id": key, "guid": guid(key + str(i)), "read": False} for i in range(4)]}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(
        json={"subject": None, "views": views}))
    context.route(f"**/feeds/{key}.xml*", lambda r: r.fulfill(
        content_type="application/rss+xml", body=(
            '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
            '<channel><title>合成视频</title>' + ''.join(items) + '</channel></rss>')))
    context.route("https://www.youtube.com/embed/**", lambda r: r.fulfill(
        content_type="text/html", body=(
            '<meta charset="utf-8"><body style="margin:0;background:#151718;'
            'color:#e0e3e1;display:grid;place-items:center;height:100vh">'
            '隔离播放器外壳</body>')))
    context.route("**/status-broken.mp4", lambda r: r.fulfill(
        content_type="video/mp4", body=b"invalid video fixture"))


def matrix(browser, base, output, width, theme, baseline):
    context = browser.new_context(
        viewport={"width": width, "height": 1000 if width >= 768 else 844},
        color_scheme=theme, device_scale_factor=2, has_touch=width < 768,
        service_workers="block")
    install(context, base)
    if baseline:
        for name in ("reader-media.js", "reader-video.js"):
            context.route(f"**/reader/assets/{name}*", lambda r, request, name=name: r.fulfill(
                path=str(baseline / name), content_type="text/javascript"))
    errors, console = [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    page.evaluate("document.fonts.ready")
    label = f"{width}-{theme}"
    states, failures = [], []

    def check(row, name, expected):
        status = row.locator(".video-status")
        actual = status.inner_text()
        states.append({"state": name, "text": actual, "expected": expected,
                       "original_links": row.locator(".video-original").count(),
                       "inline_links": row.locator(".video-inline a").count()})
        row.screenshot(path=str(output / f"{label}-{name}.png"))
        if actual != expected:
            failures.append({"state": name, "actual": actual, "expected": expected})
        assert row.locator(".video-inline a").count() == 0

    rows = page.locator(".video-entry")
    for index in range(4):
        row = rows.nth(index)
        linked, embedded = index in (1, 3), index < 2
        assert row.locator(".video-original").count() == int(linked)
        row.locator(".video-preview").click()
        if embedded:
            expect(row.locator("iframe")).to_be_visible()
            expect(row.locator(".video-status")).to_contain_text("无法播放")
            expected = ("无法播放时可显示封面，或前往原文观看。" if linked else
                        "无法播放时可显示封面并重新加载播放器。")
            check(row, f"{index}-ready", expected)
            row.get_by_role("button", name="显示封面", exact=True).click()
            expect(row.locator("iframe")).to_have_count(0)
            expect(row.get_by_role("button", name="全屏播放", exact=True)).to_be_disabled()
            check(row, f"{index}-cover", "已显示封面，可重新加载播放器。")
            row.get_by_role("button", name="重新加载播放器", exact=True).click()
            expect(row.locator("iframe")).to_be_visible()
        else:
            expect(row.locator(".video-status")).to_contain_text("加载失败")
            expected = ("视频加载失败。可以重试或前往原文观看。" if linked else
                        "视频加载失败。可以重试。")
            check(row, f"{index}-failed", expected)
            row.get_by_role("button", name="重新加载播放器", exact=True).click()
            expect(row.locator(".video-status")).to_contain_text("加载失败")
            check(row, f"{index}-retried", expected)
        page.get_by_role("button", name="收起播放器", exact=True).click()
        expect(row.locator(".video-preview")).to_be_focused()
        expect(page.locator("iframe,video")).to_have_count(0)

    # Exercise the real 15s timeout without fake clocks or synthetic DOM events.
    for index in (0, 1):
        row = rows.nth(index)
        context.unroute("https://www.youtube.com/embed/**")
        pending = []
        context.route("https://www.youtube.com/embed/**", lambda r: pending.append(r))
        row.locator(".video-preview").click()
        expect(row.locator(".video-status")).to_have_text("正在加载视频…")
        expect(row.locator(".video-status")).to_contain_text("加载超时", timeout=18000)
        expected = ("视频加载超时。可以重试或前往原文观看。" if index == 1 else
                    "视频加载超时。可以重试。")
        check(row, f"{index}-timeout", expected)
        expect(row.locator("iframe")).to_have_count(0)
        page.get_by_role("button", name="收起播放器", exact=True).click()
        for route in pending:
            route.abort()
    assert not errors, errors
    assert not console, console
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    result = {"states": states, "failures": failures, "pageerrors": errors,
              "console_errors": console}
    (output / f"{label}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--baseline-assets", type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                print(f"Checking {width}-{theme}", flush=True)
                results[f"{width}-{theme}"] = matrix(
                    browser, args.base_url, output, width, theme, args.baseline_assets)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    failures = {k: v["failures"] for k, v in results.items()
                if isinstance(v, dict) and v["failures"]}
    assert not failures, failures
    print("Video status matrix passed (4/4)")


if __name__ == "__main__":
    main()
