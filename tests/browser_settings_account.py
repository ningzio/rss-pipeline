"""Account tab OAuth saves on the isolated synthetic account fixture."""

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "js_errors": [], "console_errors": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for width, theme in ((1440, "light"), (1440, "dark"), (390, "light"), (390, "dark")):
            context = browser.new_context(ignore_https_errors=True, service_workers="block",
                viewport={"width": width, "height": 1000 if width == 1440 else 844}, color_scheme=theme)
            page = context.new_page()
            page.on("pageerror", lambda error: result["js_errors"].append(str(error)))
            page.on("console", lambda message: result["console_errors"].append(message.text)
                    if message.type == "error" else None)
            page.goto(base + "/reader/settings?tab=account")
            expect(page.locator(".settings-account-panel")).to_contain_text("账户与登录")
            expect(page.locator(".settings-account-panel")).to_contain_text("公开阅读可以继续")
            page.locator(".settings-account-panel").get_by_role("button", name="登录", exact=True).click()
            login = page.locator("dialog.account-dialog").last
            expect(login.get_by_role("button", name="使用 Google 登录", exact=True)).to_be_visible()
            expect(login.get_by_role("button", name="使用 GitHub 登录", exact=True)).to_have_count(0)
            assert page.request.post(base + "/fixtures/reset-limits", headers={
                "Origin": base, "Authorization": "Bearer settings-fixture-only",
            }).ok
            login.get_by_role("button", name="使用 Google 登录", exact=True).click()
            page.get_by_role("link", name="受邀读者", exact=True).click()
            expect(page).to_have_url(base + "/reader/settings?tab=account")
            expect(page.locator(".settings-account-panel")).to_contain_text("林间")
            # Browser Back suspends the embedded settings shell. Re-entering from
            # the reader menu must reopen it through the reader's navigation hook.
            page.locator(".settings-brand").click()
            expect(page.locator(".entry").first).to_be_visible()
            for returning in (False, True):
                page.locator("#reader-account").click()
                page.locator("dialog.ac-menu").get_by_role("link", name="账户与登录", exact=True).click()
                expect(page.locator("#settings-root")).to_be_visible()
                expect(page).to_have_url(base + "/reader/settings?tab=account")
                expect(page.locator(".settings-account-panel")).to_contain_text("林间")
                if not returning:
                    page.go_back()
                    expect(page.locator("#settings-root")).not_to_be_visible()
                    expect(page.locator(".entry").first).to_be_visible()
            page.screenshot(path=str(output / f"account-{width}-{theme}-history-reentry.png"))
            result["checks"].append(f"{width}px/{theme}: reader menu reopens account after browser Back")
            google = page.locator(".settings-account-panel .ac-row", has_text="Google")
            expect(google).to_contain_text("已绑定")
            expect(google.get_by_role("button", name="解绑", exact=True)).to_be_disabled()

            identities = page.request.get(base + "/reader/api/auth/identities").json()["identities"]
            assert [item["provider"] for item in identities] == ["google"], identities
            page.screenshot(path=str(output / f"account-{width}-{theme}-identity.png"))
            assert page.request.post(base + "/fixtures/another-session", headers={"Origin": base}).ok
            page.locator(".settings-account-panel").get_by_role("button", name="管理活跃会话", exact=True).click()
            expect(page).to_have_url(base + "/reader/settings?tab=account&section=sessions")
            expect(page.locator(".settings-account-panel")).to_contain_text("当前设备")
            sessions = page.request.get(base + "/reader/api/auth/sessions").json()["sessions"]
            before = len(sessions)
            before_rows = page.locator(".settings-account-panel .ac-row").count()
            assert before >= 2 and sum(item["current"] for item in sessions) == 1, sessions
            sessions_panel = page.locator(".settings-account-panel")
            expect(sessions_panel).not_to_contain_text("约")
            expect(sessions_panel).not_to_contain_text("近似")
            expect(sessions_panel).not_to_contain_text("不代表实时在线")
            first_row = sessions_panel.locator(".ac-row").first
            expected_active = page.evaluate(
                "seconds => new Date(seconds * 1000).toLocaleString(undefined, "
                "{ dateStyle: 'medium', timeStyle: 'short' })",
                sessions[0]["last_seen_at"],
            )
            expected_login = page.evaluate(
                "seconds => new Date(seconds * 1000).toLocaleString(undefined, "
                "{ dateStyle: 'medium', timeStyle: 'short' })",
                sessions[0]["created_at"],
            )
            expect(first_row).to_contain_text(f"最近活跃 {expected_active}")
            expect(first_row).to_contain_text(f"登录于 {expected_login}")
            assert re.search(r"\d{1,2}:\d{2}", first_row.inner_text())
            page.get_by_role("button", name="退出此设备", exact=True).first.click()
            page.locator("dialog.ac-confirm").get_by_role("button", name="确认退出", exact=True).click()
            expect(page.locator(".settings-account-panel .ac-row")).to_have_count(before_rows - 1)
            sessions = page.request.get(base + "/reader/api/auth/sessions").json()["sessions"]
            assert len(sessions) == before - 1 and sum(item["current"] for item in sessions) == 1, sessions
            page.screenshot(path=str(output / f"account-{width}-{theme}-sessions.png"))
            page.reload()
            expect(page.locator(".settings-account-panel")).to_contain_text("当前设备")
            page.get_by_role("button", name="退出当前设备", exact=True).click()
            page.locator("dialog.ac-confirm").get_by_role("button", name="确认退出", exact=True).click()
            expect(page.locator(".settings-account-panel").get_by_role("button", name="登录", exact=True)).to_be_visible()
            assert not page.request.get(base + "/reader/api/auth/session").json()["authenticated"]
            page.locator(".settings-account-panel").get_by_role("button", name="登录", exact=True).click()
            assert page.request.post(base + "/fixtures/reset-limits", headers={
                "Origin": base, "Authorization": "Bearer settings-fixture-only",
            }).ok
            page.locator("dialog.account-dialog").last.get_by_role("button", name="使用 Google 登录", exact=True).click()
            expect(page).to_have_url(re.compile(r"/fixtures/oauth/google\?state="))
            page.get_by_role("link", name="受邀读者", exact=True).click()
            expect(page).to_have_url(base + "/reader/settings?tab=account&section=sessions")
            expect(page.locator(".settings-account-panel")).to_contain_text("当前设备")
            result["checks"].append(f"{width}px/{theme}: login, last-identity protection, identity read, session revoke/save roundtrip, sessions deep link/reload, logout and OAuth return to sessions")
            context.close()
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["js_errors"], result["js_errors"]
    assert not result["console_errors"], result["console_errors"]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts)
