"""T-68 reader-state regressions against tests/settings_fixture.py over HTTPS.

All directory changes are browser request interceptions; no configuration writes.
Run with --base <fixture URL> --artifacts <task scratch dir>. CHROMIUM_PATH can
select an installed Chromium when Playwright's default browser is unavailable.
"""

import argparse
import json
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

WORKFLOW = "articles-en"
TITLE = "英文文章"


def reader_regressions(browser, base, output, width, result):
    context = browser.new_context(
        ignore_https_errors=True, viewport={"width": width, "height": 1000 if width == 1440 else 844},
        service_workers="block",
    )
    page = context.new_page()
    page.on("pageerror", lambda error: result["errors"].append(str(error)))
    mode = {"value": "normal"}
    requests = []

    def intercept(route):
        response = route.fetch()
        data = response.json()
        if mode["value"] == "picture":
            for subscription in data["subscriptions"]:
                if subscription["workflow_id"] == WORKFLOW:
                    subscription["view"] = "picture"
        if mode["value"] == "removed":
            data["subscriptions"] = [s for s in data["subscriptions"] if s["workflow_id"] != WORKFLOW]
        route.fulfill(response=response, json=data)

    page.route("**/reader/api/subscriptions", intercept)
    page.route("**/feeds/fixture-paused.xml", lambda route: route.fulfill(
        status=200, content_type="application/rss+xml",
        body="<rss version='2.0'><channel><title>Paused empty fixture</title></channel></rss>",
    ))
    page.on("request", lambda request: requests.append(request.url))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry").first).to_be_visible()
    page.locator("#continuity-refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    assert sum("/feeds/fixture-paused.xml" in url for url in requests) == 1
    result["checks"].append(f"{width}: empty paused snapshot fetched once and retained")
    page.locator("#toggle-workflows").click()
    page.locator("#continuity-source-index").get_by_role("button", name=TITLE, exact=False).click()
    first = page.locator(".entry").first
    key = first.get_attribute("data-entry")
    first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#article-view").evaluate("e => e.scrollTop = 150")
    scroll = page.locator("#article-view").evaluate("e => e.scrollTop")
    read_keys = page.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('rss-reader:read:v1:'))")

    def enter_settings():
        # The reading layer intentionally protects its background controls. A
        # programmatic activation exercises restoring an open reading bookmark.
        page.evaluate("document.querySelector('.rail-settings').click()")
        expect(page.locator("#settings-root")).to_be_visible()

    enter_settings()
    page.locator(".settings-brand").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#article-title")).not_to_have_text("正在打开这篇文章")
    assert page.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('rss-reader:read:v1:'))") == read_keys
    assert abs(page.locator("#article-view").evaluate("e => e.scrollTop") - scroll) <= 1
    result["checks"].append(f"{width}: modal, prose scroll and stable local read keys restored")
    enter_settings()
    mode["value"] = "picture"
    page.locator(".settings-brand").click()
    nav = "#view-rail" if width >= 768 else "#view-bottom"
    expect(page.locator(f'{nav} [data-view="picture"]')).to_have_attribute("aria-pressed", "true")
    assert page.locator(".entry").evaluate_all("(entries,key)=>entries.some(e=>e.dataset.entry===key)", key)
    result["checks"].append(f"{width}: changed subscription view follows article and source filter")
    enter_settings()
    mode["value"] = "removed"
    page.locator(".settings-brand").click()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#reader-notice")).to_contain_text("原订阅已移除")
    assert "#entry=" not in page.url
    expect(page.locator(f'{nav} [data-view="picture"]')).to_have_attribute("aria-pressed", "true")
    assert not any("/feeds/deleted-fixture.xml" in url for url in requests)
    result["checks"].append(f"{width}: removal returns same view; invalid feed never fetched")
    page.screenshot(path=str(output / f"{width}-subscription-removed.png"))
    context.close()


def dirty_back_regression(browser, base, output, result):
    context = browser.new_context(ignore_https_errors=True,
                                  viewport={"width": 1440, "height": 1000}, service_workers="block")
    page = context.new_page()
    page.on("pageerror", lambda error: result["errors"].append(str(error)))
    page.goto(base + "/reader/settings?emergency=1")
    page.locator("#settings-token").fill("settings-fixture-only")
    page.get_by_role("button", name="解锁设置").click()
    expect(page.locator("#settings-root")).to_have_attribute("data-auth", "unlocked")
    page.locator(".settings-brand").click()
    expect(page.locator("#settings-root")).not_to_be_visible()
    expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
    page.locator("#reader-account").click()
    page.locator("dialog.ac-menu").get_by_role("link", name="聚合工作流", exact=True).click()
    page.get_by_role("button", name=f"编辑聚合 {TITLE}", exact=True).click()
    name = page.get_by_role("textbox", name="显示名称", exact=True)
    name.fill("内存草稿，不提交")
    before = page.evaluate("history.length")
    depth = page.evaluate("history.state.settingsDepth")
    url = page.url
    page.evaluate("depth => history.go(-depth)", depth)
    dialog = page.get_by_role("dialog", name="返回阅读")
    expect(dialog).to_be_visible()
    assert page.url == url
    assert page.evaluate("history.length") == before
    page.get_by_role("button", name="继续编辑", exact=True).click()
    expect(name).to_have_value("内存草稿，不提交")
    page.evaluate("depth => history.go(-depth)", depth)
    expect(dialog).to_be_visible()
    page.get_by_role("button", name="放弃更改", exact=True).click()
    expect(page.locator("#settings-root")).not_to_be_visible()
    assert "/reader/settings" not in page.url
    result["checks"].append("dirty Back preserves draft and existing history; explicit discard returns to Reader")
    page.screenshot(path=str(output / "1440-dirty-back-return.png"))
    context.close()


def main(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "errors": []}
    with sync_playwright() as driver:
        options = {"headless": True}
        if os.getenv("CHROMIUM_PATH"):
            options["executable_path"] = os.environ["CHROMIUM_PATH"]
        browser = driver.chromium.launch(**options)
        for width in (1440, 390):
            reader_regressions(browser, base, output, width, result)
        dirty_back_regression(browser, base, output, result)
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["errors"], result["errors"]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    arguments = parser.parse_args()
    main(arguments.base.rstrip("/"), arguments.artifacts)
