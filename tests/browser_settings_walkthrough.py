"""Settings deep-link login and initial-load recovery on an isolated HTTPS fixture.

Run tests/account_fixture.py with a fresh synthetic state first. --baseline-assets
records the same interactions with original assets instead of asserting fixes.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

TABS = ["account", "access", "subscriptions", "workflows", "ai"]
LABELS = ["账户与登录", "用户与访问", "订阅与视图", "聚合工作流", "AI 与密钥"]


def run(base, output, baseline_assets=None):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "pageerrors": [], "console_errors": [], "expected_http": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["browser"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    ignore_https_errors=True, service_workers="block", color_scheme=theme,
                    viewport={"width": width, "height": 1000 if width == 1440 else 844},
                    has_touch=width == 390, is_mobile=width == 390,
                )
                if baseline_assets:
                    context.route("**/reader/assets/settings.js?*", lambda route: route.fulfill(
                        path=baseline_assets / "settings.js", content_type="text/javascript"))
                page = context.new_page()
                page.on("pageerror", lambda error: result["pageerrors"].append(str(error)))
                page.on("console", lambda msg: result["console_errors"].append(msg.text)
                        if msg.type == "error" else None)
                page.on("response", lambda response: result["expected_http"].append({
                    "url": response.url, "status": response.status,
                }) if response.status >= 400 else None)
                prefix = f"{width}-{theme}"

                def record(name, passed, data=None):
                    result["checks"].append({"cell": prefix, "name": name,
                                             "passed": bool(passed), "data": data})
                    if not baseline_assets:
                        assert passed, (prefix, name, data)

                def shot(name):
                    page.screenshot(path=str(output / f"{prefix}-{name}.png"))

                # The initiating tab and nested selection survive a real OAuth round trip.
                for tab, extra in (("workflows", "&workflow=articles-zh"),
                                   ("ai", "&provider=fixture-openai"), ("access", ""),
                                   ("subscriptions", ""), ("account", "&section=sessions"),
                                   ("workflows", "&workflow=articles-zh&panel=runs"),
                                   ("ai", "&panel=advanced")):
                    context.clear_cookies()
                    destination = f"/reader/settings?tab={tab}{extra}"
                    page.goto(base + destination)
                    expect(page.locator('#settings-root[data-auth="public"]')).to_be_visible()
                    page.locator("#settings-stage").get_by_role(
                        "button", name="登录", exact=True).click()
                    page.get_by_role("button", name="使用 Google 登录", exact=True).click()
                    page.get_by_role("link", name="管理员", exact=True).click()
                    expect(page.locator('#settings-root[data-auth="unlocked"]')).to_be_visible()
                    # Wait for account rendering as well as the async config reads.
                    expect(page.locator("#settings-root")).not_to_contain_text("正在读取账户…")
                    shot(f"oauth-{tab}" + ("-" + extra.split("panel=")[-1]
                                          if "panel=" in extra else ""))
                    record(f"oauth_preserves_{tab}", page.url == base + destination,
                           {"expected": destination, "actual": page.url})
                    # Fixture-only limit reset keeps repeated synthetic OAuth flows independent.
                    response = context.request.post(base + "/fixtures/reset-limits",
                                                    headers={"Origin": base})
                    assert response.ok

                # Read errors must not be mistaken for valid empty configuration.
                for index, endpoint in enumerate(("/admin/api/config", "/admin/api/schema",
                                                  "/admin/api/secrets",
                                                  "/reader/api/settings/subscriptions")):
                    def fail(route):
                        route.fulfill(status=503, json={"detail": "合成设置读取失败，请重试。"})

                    page.route("**" + endpoint, fail)
                    page.goto(base + "/reader/settings?tab=subscriptions")
                    page.wait_for_timeout(300)
                    notice = page.locator(".settings-notice")
                    retry = page.get_by_role("button", name="重新读取设置", exact=True)
                    shot(f"initial-load-error-{index}")
                    record(f"initial_error_visible_{index}", notice.is_visible()
                           and "合成设置读取失败" in notice.inner_text())
                    record(f"initial_error_not_empty_{index}", page.get_by_role(
                        "button", name="添加订阅", exact=True).count() == 0
                        and not page.get_by_text("还没有订阅。", exact=False).count())
                    page.unroute("**" + endpoint, fail)
                    if retry.is_visible():
                        retry.click()
                    else:
                        page.reload()
                    expect(page.locator(".settings-sub-row")).to_have_count(10)
                    expect(page.get_by_role("button", name="添加订阅", exact=True)).to_be_visible()
                    expect(notice).not_to_be_visible()
                    shot(f"initial-load-recovered-{index}")
                    record(f"initial_retry_recovers_{index}", page.locator(
                        "#settings-root").get_attribute("data-tab") == "subscriptions")

                # The list has no breadcrumb destination; details retain a real return link.
                for tab in ("workflows", "ai"):
                    page.goto(base + f"/reader/settings?tab={tab}")
                    expect(page.locator("#entity-list .button-list").first).to_be_visible()
                    crumbs = page.locator(".settings-crumb")
                    shot(f"list-spacing-{tab}")
                    record(f"no_empty_crumb_{tab}", crumbs.count() == 0,
                           crumbs.evaluate_all("es=>es.map(e=>({text:e.textContent,"
                                               "height:e.getBoundingClientRect().height,"
                                               "margin:getComputedStyle(e).marginBottom}))"))
                page.goto(base + "/reader/settings?tab=workflows&workflow=articles-zh")
                expect(page.locator(".settings-crumb a")).to_be_visible()
                page.locator(".settings-crumb a").click()
                expect(page).to_have_url(base + "/reader/settings?tab=workflows")
                record("detail_breadcrumb_returns_to_list", True)
                # All five entry links and the narrow-shell subtraction remain available.
                for tab, label in zip(TABS, LABELS):
                    page.locator("#settings-account").click()
                    page.locator("dialog.ac-menu").get_by_role("link", name=label,
                                                            exact=True).click()
                    expect(page.locator("#settings-root")).to_have_attribute("data-tab", tab)
                record("five_menu_links", True)
                assert page.locator(".settings-section-picker").count() == 0
                context.close()
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["pageerrors"], result["pageerrors"]
    print(json.dumps({"checks": len(result["checks"]), "pageerrors": result["pageerrors"],
                      "console_errors": result["console_errors"],
                      "failed_checks": [c for c in result["checks"] if not c["passed"]]},
                     ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--baseline-assets", type=Path)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts, args.baseline_assets)
