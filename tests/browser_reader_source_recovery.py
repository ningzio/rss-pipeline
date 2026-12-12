"""Source recovery regressions on the isolated reader_views_fixture in Chromium.

Run with Playwright's Python, --base-url pointing to that staging fixture and
--artifacts outside the repository. Browser interceptions simulate config changes
and outages; no server configuration, production data or secrets are changed.
"""

import argparse
import json
import traceback
from pathlib import Path

from browser_reader_views import load, no_overflow, source, view
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def capture(page, output, label):
    no_overflow(page)
    page.screenshot(path=str(output / f"{label}.png"))
    state = page.evaluate("""() => ({
      url: location.href, history: history.state,
      title: document.getElementById('list-title').textContent,
      selected: Array.from(document.querySelectorAll('.source-row[aria-pressed="true"]'),
        row => row.dataset.source),
      count: document.querySelectorAll('.entry').length,
    })""")
    (output / f"{label}-state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2))


def all_articles(page, count=7):
    if count is not None:
        expect(page.locator(".entry")).to_have_count(count)
    expect(page.locator(".source-row.all")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#list-title")).to_have_text("全部文章")
    assert page.evaluate("history.state.list.source") == "*"


def refresh(page):
    button = page.locator("#continuity-refresh")
    expect(button).to_be_visible()
    button.click()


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
    hold = True
    feed_requests = []
    page.on("request", lambda request: feed_requests.append(request.url))

    def directory(route):
        response = route.fetch()
        data = response.json()
        data["subscriptions"] = [s for s in data["subscriptions"] if s["workflow_id"] != "articles-zh"]
        if hold:
            pending.append((route, response, data))
        else:
            route.fulfill(response=response, json=data)

    page.route("**/reader/api/subscriptions", directory)
    refresh(page)
    for _ in range(100):
        if pending:
            break
        page.wait_for_timeout(20)
    assert pending, "Expected the staged subscription directory request"
    # The current directory owns selection validity. Keep the cached selection
    # until it arrives; removal then falls back without fetching the old feed.
    expect(page.locator("#refresh")).to_be_disabled()
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("history.state.list.source") == selected
    hold = False
    route, response, data = pending.pop()
    route.fulfill(response=response, json=data)
    expect(page.locator("#refresh")).to_be_enabled()
    assert not any(url.endswith("/feeds/articles-zh.xml") for url in feed_requests)
    all_articles(page)
    capture(page, output, label + "-R02-fallback")
    # Keep serving the changed subscription directory on reload.
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    all_articles(page)
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    all_articles(page)
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-layer")).to_be_visible()
    # A cold article route loads its target feed only. Its saved return scope
    # remains all articles; closing loads the remaining feeds in that view.
    all_articles(page, count=None)
    target = page.url.split("/reader/feeds/", 1)[1].split("/", 1)[0]
    assert page.locator(".entry").evaluate_all(
        "rows => [...new Set(rows.map(row => JSON.parse(row.dataset.entry)[0]))]",
    ) == [target]
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    all_articles(page)
    page.go_forward()
    expect(page.locator("#reader-layer")).to_be_visible()
    all_articles(page)
    page.go_back()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    all_articles(page)
    assert not any(url.endswith("/feeds/articles-zh.xml") for url in feed_requests)
    capture(page, output, label + "-R02-history-return")
    # Refreshing an open article after its source disappears also repairs the
    # saved return list, so the missing-article recovery cannot revive that filter.
    page.unroute_all(behavior="wait")
    # The restored directory may reselect the stale history identity noted
    # above. Select the subscription explicitly for this independent subcase.
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    source(page, "小众软件")
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    return {"pending_directory_selection_preserved": True, "fallback_count": 7,
            "removed_subscription_not_fetched": True,
            "reload_keeps_all": True, "reader_reload_and_close_keep_all": True,
            "back_forward_keep_all": True, "removed_article_return_keeps_all": True,
            "removed_article_forward_keeps_all": True}


def pending_feed_preserves_source(page, base, output, label):
    load(page, base)
    source(page, "小众软件")
    selected = page.evaluate("history.state.list.source")
    pending = []

    def feed(route):
        pending.append((route, route.fetch()))

    page.route("**/feeds/articles-zh.xml", feed)
    refresh(page)
    for _ in range(100):
        if pending:
            break
        page.wait_for_timeout(20)
    assert pending, "Expected the staged feed request"
    expect(page.locator("#refresh")).to_be_disabled()
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#list-title")).to_have_text("小众软件")
    expect(page.locator('.source-row[aria-pressed="true"] .filter-name')).to_have_text("小众软件")
    assert page.evaluate("history.state.list.source") == selected
    capture(page, output, label + "-R02-pending-feed")
    route, response = pending.pop()
    route.fulfill(response=response)
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("history.state.list.source") == selected
    return {"pending_feed_keeps_source_and_cached_entries": True,
            "successful_feed_keeps_source": True}


def failed_refresh_preserves_source(page, base, output, label):
    load(page, base)
    source(page, "小众软件")
    selected = page.evaluate("history.state.list.source")
    page.route("**/feeds/articles-zh.xml", lambda route: route.fulfill(status=503))
    refresh(page)
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#feed-status")).to_be_visible()
    assert page.evaluate("history.state.list.source") == selected
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(status=503))
    refresh(page)
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(18)
    assert page.evaluate("history.state.list.source") == selected
    capture(page, output, label + "-R02-failed-refresh")
    return {"feed_and_directory_failure_keep_source_and_cached_entries": True}


def scoped_errors(page, base, output, label):
    page.route("**/feeds/articles-en.xml", lambda route: route.fulfill(status=503))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    # articles-en is now the two-item Anthropic subscription; OpenAI is separate.
    expect(page.locator(".entry")).to_have_count(23)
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
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(status=503))
    refresh(page)
    expect(page.locator("#refresh")).to_be_enabled()
    view(page, "video")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    page.unroute_all(behavior="wait")
    refresh(page)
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
                for check in (empty_source_history, removed_source, pending_feed_preserves_source,
                              failed_refresh_preserves_source, scoped_errors):
                    page = context.new_page()
                    page.on("pageerror", lambda error: result["javascript_errors"].append(str(error)))
                    try:
                        matrix[check.__name__] = check(
                            page, args.base_url.rstrip("/"), output, label,
                        )
                    except Exception as error:
                        message = f"{label} {check.__name__}: {error!r}"
                        failures.append(message)
                        matrix[check.__name__] = {"failure": repr(error), "traceback": traceback.format_exc()}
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
