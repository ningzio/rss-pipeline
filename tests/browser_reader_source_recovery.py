"""Source recovery regressions on the isolated reader_views_fixture in Chromium.

Run with Playwright's Python, --base-url pointing to that staging fixture and
--artifacts outside the repository. Browser interceptions simulate config changes
and outages; no server configuration, production data or secrets are changed.
"""

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from browser_reader_views import load, no_overflow, source, view
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def capture(page, output, label):
    no_overflow(page)
    page.screenshot(path=str(output / f"{label}.png"))


def empty_source_history(page, base, output, label):
    load(page, base)
    source(page, "阮一峰")
    expect(page.locator("#empty-state")).to_be_visible()
    page.locator("#empty-action").click()
    expect(page.locator(".entry")).to_have_count(25)
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    capture(page, output, label + "-R01-reloaded")
    expect(page.locator(".entry")).to_have_count(25)
    assert page.evaluate("history.state.list.source") == "*"
    expect(page.locator('.source-row.all')).to_have_attribute("aria-pressed", "true")
    # Opening, reloading and closing the reader must keep the same all-source list.
    page.locator(".entry").first.click()
    page.reload()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#refresh")).to_be_enabled()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator(".entry")).to_have_count(25)
    assert page.evaluate("history.state.list.source") == "*"
    return {"all_after_reload": 25, "reader_return_keeps_all": True}


def removed_source(page, base, output, label):
    load(page, base)
    source(page, "小众软件")
    selected = page.evaluate("history.state.list.source")
    pending = []

    def directory(route):
        response = route.fetch()
        feeds = response.json()
        for feed in feeds:
            if feed["id"] == "articles-zh":
                feed["sources"] = [s for s in feed["sources"] if s["title"] != "小众软件"]
        route.fulfill(response=response, json=feeds)

    def feed(route):
        response = route.fetch()
        root = ET.fromstring(response.body())
        channel = root.find("channel")
        for item in list(channel.findall("item")):
            node = item.find("source")
            if node is not None and node.text == "小众软件":
                channel.remove(item)
        body = ET.tostring(root, encoding="unicode")
        pending.append((route, response, body))

    page.route("**/reader/api/feeds", directory)
    page.route("**/feeds/articles-zh.xml", feed)
    page.locator("#refresh").click()
    for _ in range(100):
        if pending:
            break
        page.wait_for_timeout(20)
    assert pending, "Expected the staged feed request"
    # A directory can arrive before its feed. Do not clear a valid selection
    # while loading or discard readable cached entries on a failed fetch.
    expect(page.locator("#refresh")).to_be_disabled()
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("history.state.list.source") == selected
    route, response, body = pending.pop()
    route.fulfill(response=response, body=body)
    expect(page.locator("#refresh")).to_be_enabled()
    capture(page, output, label + "-R02-fallback")
    expect(page.locator(".entry")).to_have_count(7)
    expect(page.locator(".source-row.all")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#list-title")).to_have_text("全部文章")
    assert page.evaluate("history.state.list.source") == "*"
    # Keep serving the changed feed when the page is reloaded.
    page.unroute("**/feeds/articles-zh.xml", feed)
    page.route("**/feeds/articles-zh.xml", lambda route: route.fulfill(
        content_type="application/rss+xml", body=body,
    ))
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(7)
    # Refreshing an open article after its source disappears also repairs the
    # saved return list, so the missing-article recovery cannot revive that filter.
    page.unroute_all(behavior="wait")
    load(page, base)
    source(page, "小众软件")
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.route("**/reader/api/feeds", directory)
    page.route("**/feeds/articles-zh.xml", lambda route: route.fulfill(
        content_type="application/rss+xml", body=body,
    ))
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#reader-notice")).to_be_visible()
    expect(page.locator(".entry")).to_have_count(7)
    assert page.evaluate("history.state.list.source") == "*"
    capture(page, output, label + "-R02-reader-return")
    return {"pending_selection_preserved": True, "fallback_count": 7,
            "reload_keeps_all": True, "removed_article_return_keeps_all": True}


def failed_refresh_preserves_source(page, base, output, label):
    load(page, base)
    source(page, "小众软件")
    selected = page.evaluate("history.state.list.source")
    page.route("**/feeds/articles-zh.xml", lambda route: route.fulfill(status=503))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#feed-status")).to_be_visible()
    assert page.evaluate("history.state.list.source") == selected
    page.route("**/reader/api/feeds", lambda route: route.fulfill(status=503))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("history.state.list.source") == selected
    capture(page, output, label + "-R02-failed-refresh")
    return {"feed_and_directory_failure_keep_source_and_cached_entries": True}


def scoped_errors(page, base, output, label):
    page.route("**/feeds/articles-en.xml", lambda route: route.fulfill(status=503))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(22)
    expect(page.locator("#feed-status")).to_be_visible()
    view(page, "video")
    capture(page, output, label + "-R03-unrelated-error")
    expect(page.locator("#empty-title")).to_have_text("这里还没有订阅源")
    expect(page.locator("#empty-action")).to_be_visible()
    expect(page.locator("#feed-status")).to_be_hidden()
    expect(page.locator("#sync-status")).to_contain_text("部分订阅")
    page.locator("#empty-action").click()
    source(page, "阮一峰")
    expect(page.locator("#empty-title")).to_have_text("阮一峰暂时没有条目")
    expect(page.locator("#empty-action")).to_be_visible()
    expect(page.locator("#feed-status")).to_be_hidden()
    # Errors from the selected workflow still render the existing error state.
    source(page, "Anthropic Engineering")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    expect(page.locator("#feed-status")).to_be_visible()
    expect(page.locator("#empty-action")).to_be_hidden()
    capture(page, output, label + "-R03-relevant-error")
    # Directory failures affect every view, including a currently empty view.
    page.route("**/reader/api/feeds", lambda route: route.fulfill(status=503))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    view(page, "video")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    page.unroute_all(behavior="wait")
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#empty-title")).to_have_text("这里还没有订阅源")
    return {"unrelated_error_keeps_empty_state": True, "global_sync_reports_failure": True,
            "relevant_and_directory_errors_visible": True, "retry_recovers": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside the repository"
    output.mkdir(parents=True, exist_ok=True)
    result = {"matrix": {}, "javascript_errors": []}
    failures = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        result["chromium"] = browser.version
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                label = f"{width}-{theme}"
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    is_mobile=width == 390, has_touch=width == 390, service_workers="block",
                )
                matrix = result["matrix"][label] = {}
                for check in (empty_source_history, removed_source,
                              failed_refresh_preserves_source, scoped_errors):
                    page = context.new_page()
                    page.on("pageerror", lambda error: result["javascript_errors"].append(str(error)))
                    try:
                        matrix[check.__name__] = check(
                            page, args.base_url.rstrip("/"), output, label,
                        )
                    except Exception as error:
                        message = f"{label} {check.__name__}: {error}"
                        failures.append(message)
                        matrix[check.__name__] = {"failure": str(error)}
                        page.screenshot(path=str(output / f"{label}-{check.__name__}-failed.png"))
                    finally:
                        page.close()
                context.close()
                print(f"Tested {label}", flush=True)
        browser.close()
    result["failures"] = failures
    text = json.dumps(result, ensure_ascii=False, indent=2)
    (output / "results.json").write_text(text)
    print(text)
    assert not failures, "\n".join(failures)
    assert not result["javascript_errors"], result["javascript_errors"]


if __name__ == "__main__":
    main()
