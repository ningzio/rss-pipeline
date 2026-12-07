"""Real Chromium T-68 regressions against the isolated HTTPS settings fixture.

Run using the browser environment with --base https://127.0.0.1:<fixture-port>
--artifacts <task scratch directory>. Start tests/settings_fixture.py first.
"""

import argparse
import json
import re
from pathlib import Path

from browser_reader_compact_header import header_checks
from playwright.sync_api import expect, sync_playwright

TOKEN = "settings-fixture-only"


def login(page):
    page.locator("#settings-token").fill(TOKEN)
    page.get_by_role("button", name="解锁设置", exact=True).click()
    expect(page.locator('.settings-frame')).to_be_visible()


def capture(page, output, name):
    page.screenshot(path=str(output / f"{name}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    assert page.locator("#settings-root").evaluate("e => e.scrollWidth <= e.clientWidth + 1"), name


def navigate(page, path):
    page.locator(f'#settings-root a[data-route="{path}"]').filter(visible=True).first.click()


def compact_reader(page, base, output, prefix, width, result):
    """Keep T-71's compact header while the new gear joins all five views."""
    nav = "#view-rail" if width == 1440 else "#view-bottom"
    for view in ("article", "social", "picture", "video", "notification"):
        page.locator(f'{nav} [data-view="{view}"]').click()
        header_checks(page, width == 390)
        if width == 390:
            gear = page.locator(".mobile-settings").bounding_box()
            sync = page.locator("#sync-status").bounding_box()
            refresh = page.locator("#refresh").bounding_box()
            assert gear["width"] >= 44 and gear["height"] >= 44
            assert sync["x"] + sync["width"] <= gear["x"]
            assert gear["x"] + gear["width"] <= refresh["x"]
        page.screenshot(path=str(output / f"{prefix}-reader-{view}.png"))
    page.locator(f'{nav} [data-view="article"]').click()
    previous_status = page.locator("#sync-status").text_content()
    page.locator("#sync-status").evaluate(
        "e => e.textContent = '部分订阅未能读取，可点击刷新重试'",
    )
    header_checks(page, width == 390)
    page.locator("#sync-status").evaluate("(e, text) => e.textContent = text", previous_status)
    if width == 390:
        page.locator("#toggle-workflows").click()
    page.locator(".source-row").filter(
        has=page.locator(".filter-name", has_text=re.compile("^英文文章$")),
    ).click()
    count = page.locator(".entry.unread").count()
    assert count > 0
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry.unread")).to_have_count(count)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-seconds")).to_have_text("6")
    expect(page.locator("#read-undo-seconds")).to_have_text("5", timeout=2500)
    page.locator("#undo-read-countdown").click()
    expect(page.locator(".entry.unread")).to_have_count(count)
    page.locator("#mark-workflow-read").click()
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(count)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=7500)
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry.unread")).to_have_count(0)
    result["checks"].append(
        prefix + ": T-71 five-view header, gear targets/no overlap, long status, "
        "refresh, source filter, both undo controls and expiry persistence",
    )
    page.evaluate("localStorage.clear()")
    page.evaluate("history.replaceState(null, '', '/reader')")
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry").first).to_be_visible()


def main(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "errors": [], "screenshots": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (1440, 390):
            for theme in ("light", "dark"):
                prefix = f"{width}-{theme}"
                context = browser.new_context(ignore_https_errors=True,
                    viewport={"width": width, "height": 1000 if width == 1440 else 844},
                    color_scheme=theme)
                page = context.new_page()
                page.on("pageerror", lambda error: result["errors"].append(str(error)))
                page.goto(base + "/reader")
                expect(page.locator(".entry").first).to_be_visible()
                expect(page.locator("#refresh")).to_be_enabled()
                compact_reader(page, base, output, prefix, width, result)
                count = page.locator(".entry").count()
                assert count > 10
                # Existing local read identities survive the settings visit.
                page.locator("#timeline-scroll").evaluate("e => e.scrollTop = 500")
                scroll = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
                entry = page.locator(".entry").nth(3)
                entry.click()
                expect(page.locator("#reader-layer")).to_be_visible()
                page.locator("#article-view").evaluate("e => e.scrollTop = 600")
                page.locator("#close-reader").click()
                expect(page.locator("#reader-layer")).not_to_be_visible()
                scroll = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
                read_keys = page.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('rss-reader:read:v1:'))")
                page.locator(".rail-settings" if width == 1440 else ".mobile-settings").click()
                expect(page.locator("#settings-token")).to_be_visible()
                capture(page, output, prefix + "-login")
                assert page.locator(".settings-auth-wall [data-return]").count() == 1
                page.locator("#settings-token").fill("incorrect-fixture")
                page.get_by_role("button", name="解锁设置", exact=True).click()
                expect(page.locator("#settings-login-error")).to_contain_text("令牌不正确")
                expect(page.locator("#settings-token")).to_have_value("")
                capture(page, output, prefix + "-login-error")
                login(page)
                if width == 390:
                    expect(page.get_by_role("navigation", name="设置目录", exact=True)).to_be_visible()
                    capture(page, output, prefix + "-settings-home")
                    navigate(page, "subscriptions")
                expect(page.locator(".settings-sub-row").nth(6)).to_be_visible()
                capture(page, output, prefix + "-subscriptions")
                assert page.locator(".settings-sub-row").count() >= 7
                expect(page.locator("#settings-root")).to_contain_text("准备中")
                expect(page.locator("#settings-root")).to_contain_text("暂停中")
                expect(page.locator("#settings-root")).to_contain_text("订阅失效")
                page.locator('[data-return]').filter(visible=True).first.click()
                expect(page.locator("#settings-root")).not_to_be_visible()
                expect(page.locator("#refresh")).to_be_enabled()
                assert abs(page.locator("#timeline-scroll").evaluate("e => e.scrollTop") - scroll) < 2
                assert page.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('rss-reader:read:v1:'))") == read_keys
                assert page.evaluate("localStorage.getItem('rss-pipeline-admin-token')") is None
                result["checks"].append(prefix + ": login/error, three states, DOM/list/read-key restoration")
                # Session is reused without token input, and deep routes stay protected.
                page.locator(".rail-settings" if width == 1440 else ".mobile-settings").click()
                expect(page.locator(".settings-frame")).to_be_visible()
                if width == 390:
                    page.locator('a.settings-root-link').click()
                    navigate(page, "aggregations")
                else:
                    navigate(page, "aggregations")
                capture(page, output, prefix + "-aggregations")
                page.get_by_role("button", name="编辑聚合 英文文章", exact=True).click()
                capture(page, output, prefix + "-aggregate-editor")
                page.get_by_role("button", name="运行记录", exact=True).click()
                expect(page.locator(".settings-runs-page")).to_be_visible()
                assert page.locator("#detail:visible input").count() == 0
                capture(page, output, prefix + "-runs")
                page.get_by_role("button", name="返回配置", exact=True).click()
                expect(page.locator("#detail")).to_be_visible()
                if width == 390:
                    page.locator('a.settings-root-link').click()
                navigate(page, "keys")
                capture(page, output, prefix + "-keys")
                page.get_by_role("button", name=re.compile("编辑提供商")).first.click()
                capture(page, output, prefix + "-provider")
                assert page.locator('#settings-root input[type="password"]').count() == 0
                page.get_by_role("button", name="替换密钥", exact=True).click()
                capture(page, output, prefix + "-replace-key")
                expect(page.locator('dialog input[type="password"]')).to_have_value("")
                page.locator("dialog[open]").get_by_role("button", name="取消", exact=True).click()
                result["checks"].append(prefix + ": aggregate/list/runs/provider/key-only-write surfaces")
                context.close()
        browser.close()
    result["screenshots"] = sorted(str(path) for path in output.glob("*.png"))
    (output / "browser-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["errors"], result["errors"]
    print(json.dumps({"checks": len(result["checks"]), "screenshots": len(result["screenshots"]),
                      "js_errors": result["errors"]}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    main(args.base.rstrip("/"), args.artifacts)
