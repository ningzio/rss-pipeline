"""Scoped XML loading in real Chromium against reader_views_fixture.

Run with --base-url pointing at that isolated fixture and --artifacts outside
git. The subscription directory, rather than a hardcoded feed list, defines
the expected default view. No production requests or T-81 APIs are used.
"""

import argparse
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_views import no_overflow, source, view, wait_reader
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]


def ready(page):
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#article-list")).to_have_attribute("aria-busy", "false")


def refresh(page):
    control = page.locator("#continuity-refresh")
    if not control.is_visible():
        control = page.locator("#refresh")
    control.click()
    ready(page)


def feeds(requests):
    return Counter(urlparse(url).path for url in requests if "/feeds/" in url
                   and urlparse(url).path.endswith(".xml"))


def paths(subscriptions, view_id):
    return Counter(urlparse(s["url"]).path for s in subscriptions if s["view"] == view_id)


def view_nav(page):
    return "#view-rail" if page.viewport_size["width"] >= 768 else "#view-bottom"


def walk(context, base, out, width, subscriptions):
    page = context.new_page()
    requests, errors = [], []
    page.on("request", lambda request: requests.append(request.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(25)
    ready(page)
    assert feeds(requests) == paths(subscriptions, "article"), requests
    assert not any("/reader/api/audio" in url for url in requests)
    expected_counts = {"article": "25", "social": "4", "picture": "2",
                       "video": "0", "notification": "2", "podcast": "0"}
    if width < 768:
        page.locator("#continuity-views").click()
    view_counts = {
        view_id: page.locator(f'{view_nav(page)} [data-view="{view_id}"] .count').inner_text()
        for view_id in expected_counts
    }
    page.screenshot(path=str(out / f"{width}-view-counts-menu.png"))
    if width < 768:
        page.keyboard.press("Escape")
    for view_id, count in expected_counts.items():
        expect(page.locator(f'{view_nav(page)} [data-view="{view_id}"] .count')).to_have_text(count)
    assert not context.cookies()

    # A restored single-source list fetches only that source.
    source(page, "小众软件")
    requests.clear()
    page.reload()
    expect(page.locator(".entry")).to_have_count(18)
    ready(page)
    assert feeds(requests) == Counter({"/feeds/articles-zh.xml": 1})
    expect(page.locator('#view-rail [data-view="article"] .count')).to_have_text("25")
    requests.clear()
    source(page, "全部")
    expect(page.locator(".entry")).to_have_count(25)
    ready(page)
    assert feeds(requests) == paths(subscriptions, "article") - Counter({"/feeds/articles-zh.xml": 1})
    expect(page.locator('#view-rail [data-view="article"] .count')).to_have_text("25")

    requests.clear()
    view(page, "social")
    ready(page)
    assert feeds(requests) == paths(subscriptions, "social")
    requests.clear()
    view(page, "article")
    ready(page)
    assert not feeds(requests), "A loaded view must reuse its entries"
    source(page, "Solidot 奇客")
    requests.clear()
    refresh(page)
    assert feeds(requests) == Counter({"/feeds/solidot.xml": 1})
    assert sum("/reader/api/subscriptions" in url for url in requests) == 1

    # A failed source keeps its body and local read state; retry cannot widen
    # the selected scope to all article feeds or feeds in other views.
    page.locator(".entry").first.click()
    wait_reader(page)
    page.go_back()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    requests.clear()
    page.route("**/feeds/solidot.xml", lambda route: route.abort())
    refresh(page)
    expect(page.locator(".entry")).to_have_count(2)
    expect(page.locator(".entry.read")).to_have_count(1)
    expect(page.locator("#feed-status")).to_contain_text("读取失败")
    assert feeds(requests) == Counter({"/feeds/solidot.xml": 1})
    page.unroute("**/feeds/solidot.xml")
    requests.clear()
    refresh(page)
    assert feeds(requests) == Counter({"/feeds/solidot.xml": 1})
    expect(page.locator("#feed-status")).to_be_hidden()

    # If metadata is unavailable, retain the selected entries and offer retry.
    # Never replace the failure with a fetch of every XML in the last catalog.
    page.route("**/reader/api/subscriptions", lambda route: route.abort())
    requests.clear()
    refresh(page)
    expect(page.locator(".entry")).to_have_count(2)
    expect(page.locator("#feed-status")).to_contain_text("读取失败")
    assert not feeds(requests)
    page.unroute("**/reader/api/subscriptions")
    refresh(page)
    expect(page.locator("#feed-status")).to_be_hidden()

    # Source search stays inside the current view and does not fetch its peers.
    page.locator("#toggle-workflows").click()
    requests.clear()
    page.locator("#continuity-source-search").fill("Solidot")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    assert not feeds(requests)
    no_overflow(page)
    page.screenshot(path=str(out / f"{width}-source-search.png"))
    page.go_back()

    # A cold canonical route fetches the target feed first. Back loads
    # only the rest of that view; it must not leave the list half populated.
    target = fixture_guid("account-0")
    requests.clear()
    page.goto(base + "/reader/feeds/x-subscriptions/entries/" + target.rsplit(":", 1)[1][:12])
    wait_reader(page)
    ready(page)
    assert feeds(requests) == Counter({"/feeds/x-subscriptions.xml": 1})
    expect(page.locator("#article-title")).to_have_text("作者未提供的帖子")
    assert not any("/reader/api/audio" in url for url in requests)
    no_overflow(page)
    page.screenshot(path=str(out / f"{width}-direct-social.png"))
    requests.clear()
    page.go_back()
    expect(page.locator(".entry")).to_have_count(4)
    ready(page)
    assert feeds(requests) == paths(subscriptions, "social") - Counter({"/feeds/x-subscriptions.xml": 1})
    assert not any("/read-state" in url for url in requests)

    # Changing scope while four workers are blocked cancels the old queue.
    view(page, "article")
    ready(page)
    held = []

    def hold_articles(route):
        if urlparse(route.request.url).path in paths(subscriptions, "article"):
            held.append(route)
        else:
            route.continue_()

    page.route("**/feeds/**", hold_articles)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_disabled()
    for _ in range(100):
        if len(held) == 4:
            break
        page.wait_for_timeout(20)
    assert len(held) == 4
    requests.clear()
    view(page, "notification")
    ready(page)
    assert feeds(requests) == paths(subscriptions, "notification"), requests
    for route in held:
        route.abort()
    page.unroute("**/feeds/**")
    no_overflow(page)
    page.screenshot(path=str(out / f"{width}-switched-while-loading.png"))
    assert not errors, errors
    page.close()
    return {"default_view": "article", "default_sources": [s["id"] for s in subscriptions
            if s["view"] == "article"], "saved_source_only": True,
            "switch_and_cache": True, "selected_refresh_and_retry": True,
            "source_search_scope": True, "direct_feed_then_back": True,
            "rapid_switch_cancels_old_queue": True, "anonymous": True,
            "view_counts": view_counts,
            "javascript_errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        metadata = browser.new_context()
        response = metadata.request.get(args.base_url + "/reader/api/subscriptions")
        assert response.status == 200
        subscriptions = response.json()["subscriptions"]
        metadata.close()
        result = {"chromium": browser.version, "matrix": {}}
        for width, height in ((1440, 1000), (390, 844)):
            context = browser.new_context(viewport={"width": width, "height": height},
                                          service_workers="block", reduced_motion="reduce")
            result["matrix"][str(width)] = walk(context, args.base_url, out, width, subscriptions)
            context.close()
        browser.close()
    (out / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
