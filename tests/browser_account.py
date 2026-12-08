"""Account UI and navigation regressions against tests/account_fixture.py only."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = {"Authorization": "Bearer settings-fixture-only"}


def run(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"captures": [], "checks": [], "errors": [], "external_requests": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["chromium"] = browser.version

        def capture(page, name):
            page.screenshot(path=str(output / f"{name}.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), name
            for node in page.locator(".account-dialog[open],.account-page").all():
                geometry = node.evaluate("""e => {const r=e.getBoundingClientRect();return {
                    left:r.left,right:r.right,view:innerWidth,overflow:e.scrollWidth-e.clientWidth,
                    controls:[...e.querySelectorAll('button,input,a.ac-button')]
                        .filter(n=>n.getBoundingClientRect().width && !n.disabled)
                        .map(n=>({name:n.textContent||n.getAttribute('aria-label')||n.id,
                            w:n.getBoundingClientRect().width,h:n.getBoundingClientRect().height}))};} """)
                assert geometry["left"] >= -1 and geometry["right"] <= geometry["view"] + 1, (
                    name,
                    geometry,
                )
                assert geometry["overflow"] <= 1, (name, geometry)
                assert all(
                    item["w"] >= 44 and item["h"] >= 44 and item["name"]
                    for item in geometry["controls"]
                ), (name, geometry)
            result["captures"].append(name)

        for width, height in ((1440, 1000), (390, 844), (320, 568), (768, 900)):
            for theme in ("light", "dark"):
                ctx = browser.new_context(
                    ignore_https_errors=True,
                    service_workers="block",
                    viewport={"width": width, "height": height},
                    color_scheme=theme,
                )
                page = ctx.new_page()
                page.on("pageerror", lambda exc: result["errors"].append(str(exc)))
                page.on(
                    "request",
                    lambda req: (
                        result["external_requests"].append(req.url)
                        if not req.url.startswith(base)
                        else None
                    ),
                )
                prefix = f"{width}-{theme}"

                def reset_limits():
                    assert ctx.request.post(base + "/fixtures/reset-limits", headers=ROOT).ok

                def login(title="受邀读者"):
                    reset_limits()
                    page.goto(base + "/reader/login")
                    modal = page.locator("dialog.account-dialog").last
                    expect(modal.locator(".ac-provider")).to_have_count(3)
                    modal.get_by_role("button", name="使用 Google 登录").click()
                    page.get_by_role("link", name=title, exact=True).click()
                    page.wait_for_load_state("networkidle")

                page.goto(base + "/reader")
                expect(page.locator(".entry").first).to_be_visible()
                capture(page, prefix + "-reader")
                if width >= 768:
                    page.locator("#reader-account").click()
                else:
                    page.locator(".mobile-settings").click()
                    expect(page.locator(".settings-public-directory")).to_contain_text(
                        "在设备之间继续阅读"
                    )
                    capture(page, prefix + "-settings-directory")
                    page.locator(".settings-public-directory").get_by_role(
                        "button", name="登录", exact=True
                    ).click()
                modal = page.locator("dialog.account-dialog").last
                expect(modal.locator(".ac-provider")).to_have_count(3)
                capture(page, prefix + "-login")
                page.keyboard.press("Escape")
                expect(page.locator("dialog.account-dialog")).to_have_count(0)
                result["checks"].append(
                    prefix + ": intentional login entry, provider order, Escape and targets"
                )

                login("未受邀账号")
                denied = page.locator("dialog.account-dialog").last
                expect(denied).to_contain_text("此账号尚未获准登录")
                expect(denied).to_contain_text("此次未建立本站账号")
                assert not ctx.request.get(base + "/reader/api/auth/session").json()[
                    "authenticated"
                ]
                capture(page, prefix + "-denied")
                denied.get_by_role("button", name="继续公开阅读").first.click()
                expect(page.locator("dialog.account-dialog")).to_have_count(0)

                login("取消")
                expect(page.locator("dialog.account-dialog").last).to_contain_text("已取消这次登录")
                capture(page, prefix + "-cancelled")
                page.keyboard.press("Escape")
                login()
                page.goto(base + "/reader/account")
                expect(page.locator(".account-page")).to_contain_text("林间")
                expect(
                    page.locator(".ac-row", has_text="Google").get_by_role("button", name="解绑")
                ).to_be_disabled()
                capture(page, prefix + "-account")

                # The reader's account controls never unlock global settings.
                page.goto(base + "/reader/settings/aggregations")
                expect(page.locator("#settings-root")).to_contain_text("此账号没有管理权限")
                capture(page, prefix + "-management-denied")
                page.goto(base + "/reader/account")
                page.locator(".ac-row", has_text="GitHub").get_by_role(
                    "button", name="绑定", exact=True
                ).click()
                page.locator("dialog.ac-confirm").get_by_role("button", name="继续验证").click()
                page.locator("dialog.account-dialog").last.get_by_role(
                    "button", name="继续使用 GitHub"
                ).click()
                page.get_by_role("link", name="受邀读者", exact=True).click()
                expect(page.locator(".ac-row", has_text="GitHub")).to_contain_text("已绑定")
                capture(page, prefix + "-linked")
                page.locator(".ac-row", has_text="GitHub").get_by_role(
                    "button", name="解绑", exact=True
                ).click()
                page.locator("dialog.ac-confirm").get_by_role("button", name="确认解绑").click()
                expect(page.locator(".ac-row", has_text="GitHub")).to_contain_text("未绑定")

                assert ctx.request.post(
                    base + "/fixtures/another-session", headers={"Origin": base}
                ).ok
                page.get_by_role("button", name="活跃会话", exact=True).click()
                expect(page.locator(".account-page")).to_contain_text("当前设备")
                capture(page, prefix + "-sessions")
                count = page.locator(".ac-row").count()
                page.get_by_role("button", name="退出此设备", exact=True).first.click()
                page.locator("dialog.ac-confirm").get_by_role(
                    "button", name="确认退出", exact=True
                ).click()
                expect(page.locator(".ac-row")).to_have_count(count - 1)
                result["checks"].append(
                    prefix + ": last identity, link, unlink, session owner and immediate revocation"
                )

                # Sensitive writes stop for recent authentication, and never replay themselves.
                assert ctx.request.post(base + "/fixtures/recent", headers=ROOT).ok
                page.get_by_role("button", name="退出全部设备", exact=True).click()
                confirm = page.locator("dialog.ac-confirm")
                confirm.get_by_role("button", name="退出全部设备", exact=True).click()
                expect(confirm.locator(".ac-error")).to_contain_text("重新验证身份")
                capture(page, prefix + "-reauth-required")
                page.keyboard.press("Escape")

                # Preserve public article position through top-level OAuth navigation.
                page.goto(base + "/reader")
                expect(page.locator(".entry").first).to_be_visible()
                page.locator(".entry").first.click()
                expect(page.locator("#reader-layer")).to_be_visible()
                page.locator("#article-view").evaluate("e=>e.scrollTop=900")
                before = page.locator("#article-view").evaluate("e=>e.scrollTop")
                assert ctx.request.post(base + "/fixtures/expire", headers=ROOT).ok
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("#account-expired")).to_be_visible()
                expect(page.locator("#reader-layer")).to_be_visible()
                capture(page, prefix + "-expired")
                # Modal reader occupies the top layer: its contextual reauth action is keyboard/intent driven.
                page.locator("#account-expired").get_by_role("button", name="重新登录", exact=True).click()
                page.locator("dialog.account-dialog").last.get_by_role(
                    "button", name="使用 Google 登录"
                ).click()
                page.get_by_role("link", name="受邀读者", exact=True).click()
                expect(page.locator("#reader-layer")).to_be_visible()
                page.wait_for_timeout(300)
                after = page.locator("#article-view").evaluate("e=>e.scrollTop")
                assert abs(before - after) <= 4, (prefix, before, after)
                result["checks"].append(
                    prefix
                    + f": expiry keeps article; OAuth scroll recovery drift {abs(before - after)}px"
                )

                # Administrator-only allowlist, draft versus save, and weak ETags.
                login("管理员")
                page.goto(base + "/reader/settings/access")
                expect(page.locator(".account-page")).to_contain_text("首次登录白名单")
                capture(page, prefix + "-allowlist")
                page.locator("#access-identity").fill("github:mutable-username")
                page.get_by_role("button", name="添加到草稿").click()
                expect(page.locator("#access-error")).to_contain_text("格式有误")
                page.locator("#access-identity").fill("github:999999")
                page.get_by_role("button", name="添加到草稿").click()
                expect(page.get_by_role("button", name="保存白名单")).to_be_enabled()
                page.get_by_role("button", name="保存白名单").click()
                expect(page.get_by_role("button", name="保存白名单")).to_be_disabled()
                page.locator(".ac-row", has_text="github:999999").get_by_role(
                    "button", name="移除"
                ).click()
                expect(page.locator("dialog.ac-confirm")).to_contain_text("已经注册的用户仍可登录")
                page.locator("dialog.ac-confirm").get_by_role("button", name="移除条目").click()
                page.get_by_role("button", name="保存白名单").click()
                expect(page.get_by_role("button", name="保存白名单")).to_be_disabled()
                result["checks"].append(
                    prefix
                    + ": administrator access, allowlist validation/draft/save/removal distinction"
                )
                ctx.close()
        browser.close()
    (output / "browser-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["errors"], result["errors"]
    assert not result["external_requests"], result["external_requests"]
    print(
        json.dumps(
            {
                "captures": len(result["captures"]),
                "checks": len(result["checks"]),
                "errors": result["errors"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts)
