"""Account UI and navigation regressions against tests/account_fixture.py only."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = {"Authorization": "Bearer settings-fixture-only"}


def run(base, output, widths=None):
    output.mkdir(parents=True, exist_ok=True)
    result = {
        "captures": [], "checks": [], "api_checks": [], "errors": [],
        "console_errors": [], "expected_http_errors": [], "external_requests": [],
    }

    def save_result():
        (output / "browser-results.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2)
        )

    def console_message(message):
        if message.type == "error":
            expected = message.text.startswith("Failed to load resource:") and any(
                f" {status} (" in message.text for status in (401, 403, 409, 412, 429)
            )
            result["expected_http_errors" if expected else "console_errors"].append(message.text)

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
            save_result()

        for width, height in ((1440, 1000), (390, 844), (320, 568), (768, 900)):
            if widths is not None and width not in widths:
                continue
            for theme in ("light", "dark"):
                ctx = browser.new_context(
                    ignore_https_errors=True,
                    service_workers="block",
                    viewport={"width": width, "height": height},
                    color_scheme=theme,
                )
                page = ctx.new_page()
                page.on("pageerror", lambda exc: result["errors"].append(str(exc)))
                page.on("console", console_message)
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
                    expect(modal.locator(".ac-provider")).to_have_count(1)
                    modal.get_by_role("button", name="使用 Google 登录").click()
                    page.get_by_role("link", name=title, exact=True).click()
                    page.wait_for_load_state("networkidle")

                def api_check(role, method, path, expected, **kwargs):
                    response = ctx.request.fetch(base + path, method=method, **kwargs)
                    result["api_checks"].append({
                        "viewport": prefix, "role": role, "method": method,
                        "path": path, "expected": expected, "actual": response.status,
                    })
                    save_result()
                    assert response.status == expected, (role, path, response.status)
                    if path.startswith(("/admin/api/", "/reader/api/settings/", "/reader/api/auth/")):
                        assert response.headers.get("cache-control") == "no-store", path
                        assert "application/json" in response.headers.get("content-type", ""), path
                    return response

                def check_access(role):
                    status = 401 if role == "anonymous" else 403 if role == "reader" else 200
                    for path in ("/reader", "/reader/api/subscriptions", "/feeds/articles-zh.xml"):
                        api_check(role, "GET", path, 200)
                    for path in ("/reader/api/auth/identities", "/reader/api/auth/sessions"):
                        api_check(role, "GET", path, 401 if role == "anonymous" else 200)
                    for path in (
                        "/admin/api/config", "/admin/api/schema", "/admin/api/secrets",
                        "/reader/api/settings/subscriptions", "/reader/api/settings/access",
                        "/reader/api/settings/users",
                    ):
                        api_check(role, "GET", path, status)
                    snapshot = api_check(role, "GET", "/reader/api/auth/session", 200).json()
                    assert snapshot["authenticated"] == (role != "anonymous")
                    if role != "anonymous":
                        assert snapshot["kind"] == "user"
                        assert snapshot["user"]["role"] == role
                        assert snapshot["user"]["picture"] == base + "/fixtures/mountain.jpg"
                        api_check(role, "GET", "/admin/api/config", 401,
                                  headers={"Authorization": "Bearer invalid-fixture"})
                        api_check(role, "GET", "/reader/api/auth/identities", 401, headers=ROOT)
                    if role != "admin":
                        for path in ("/admin/api/config/validate", "/reader/api/settings/inspect"):
                            api_check(role, "POST", path, status, data={}, headers={"Origin": base})
                    else:
                        access = ctx.request.get(base + "/reader/api/settings/access")
                        policy = access.json()
                        api_check(role, "PUT", "/reader/api/settings/access", 403, data=policy)
                        api_check(role, "PUT", "/reader/api/settings/access", 428,
                                  data=policy, headers={"Origin": base})
                        api_check(role, "PUT", "/reader/api/settings/access", 412, data=policy,
                                  headers={"Origin": base, "If-Match": '"stale"'})
                        api_check(role, "PUT", "/reader/api/settings/access", 200, data=policy,
                                  headers={"Origin": base, "If-Match": "W/" + access.headers["etag"]})
                    result["checks"].append(prefix + f": {role} access matrix and private no-store JSON")

                def save_allowlist(*, conflict=False):
                    pending = []

                    def hold_save(route):
                        if route.request.method == "PUT":
                            pending.append(route)
                        else:
                            route.continue_()

                    pattern = "**/reader/api/settings/access"
                    page.route(pattern, hold_save)
                    with page.expect_request(
                        lambda r: r.method == "PUT" and r.url.endswith("/settings/access")
                    ):
                        page.get_by_role("button", name="保存白名单", exact=True).click()
                    section = page.locator(".ac-section").filter(
                        has=page.get_by_role("heading", name="首次登录白名单", exact=True)
                    )
                    expect(section).to_have_attribute("aria-busy", "true")
                    for control in section.locator("button,input").all():
                        expect(control).to_be_disabled()
                    assert len(pending) == 1
                    with page.expect_response(
                        lambda r: r.request.method == "PUT" and r.url.endswith("/settings/access")
                    ) as response:
                        if conflict:
                            pending[0].fulfill(status=412, json={"detail": "Synthetic conflict"})
                        else:
                            pending[0].continue_()
                    assert response.value.status == (412 if conflict else 200)
                    page.unroute(pattern, hold_save)
                    expect(page.locator("#access-identity")).to_be_enabled()
                    save = page.get_by_role("button", name="保存白名单", exact=True)
                    if conflict:
                        expect(save).to_be_enabled()
                        expect(page.locator(".settings-account-panel > .ac-error")).to_contain_text("草稿已保留")
                    else:
                        expect(save).to_be_disabled()

                page.goto(base + "/reader")
                expect(page.locator(".entry").first).to_be_visible()
                check_access("anonymous")
                capture(page, prefix + "-reader")
                page.locator("#reader-account").click()
                guest_menu = page.locator("dialog.ac-menu[open]")
                expect(guest_menu).to_contain_text("公开阅读可以继续，登录后同步已读状态。")
                expect(guest_menu).not_to_contain_text("收藏")
                expect(guest_menu.locator(".ac-menu-items a")).to_have_count(0)
                capture(page, prefix + "-guest-account-menu")
                guest_menu.get_by_role("button", name="登录", exact=True).click()
                modal = page.locator("dialog.account-dialog").last
                expect(modal).to_contain_text("同步已读状态，在另一台设备继续阅读。")
                expect(modal).not_to_contain_text("收藏")
                expect(modal.locator(".ac-provider")).to_have_count(1)
                assert ctx.request.get(base + "/reader/api/auth/providers").json()[
                    "providers"
                ] == [{"id": "google", "name": "Google", "available": True}]
                capture(page, prefix + "-login")
                page.keyboard.press("Escape")
                expect(page.locator("dialog.account-dialog")).to_have_count(0)
                result["checks"].append(
                    prefix + ": intentional login entry, Google-only providers, Escape and targets"
                )

                page.goto(base + "/reader/account")
                anonymous_account = page.locator(".account-page")
                expect(anonymous_account).to_contain_text("登录后管理账户")
                expect(anonymous_account).not_to_contain_text("收藏")
                capture(page, prefix + "-anonymous-account")

                page.goto(base + "/reader/settings?tab=account")
                account_settings = page.locator(".settings-account-panel")
                expect(account_settings).to_contain_text("账户与登录")
                expect(account_settings).to_contain_text(
                    "公开阅读可以继续，登录后同步已读状态。"
                )
                expect(account_settings).not_to_contain_text("收藏")
                capture(page, prefix + "-anonymous-account-settings")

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
                if width in (390, 1440):
                    page.goto(base + "/reader")
                    expect(page.locator(".entry").first).to_be_visible()
                    account_button = page.locator("#reader-account")
                    expect(account_button).to_be_visible()
                    expect(account_button.locator("img.ac-avatar")).to_have_attribute(
                        "src", base + "/fixtures/mountain.jpg"
                    )
                    expect(account_button.locator("img.ac-avatar")).to_have_js_property("complete", True)
                    assert account_button.locator("img.ac-avatar").evaluate("image=>image.naturalWidth>0")
                    account_button.click()
                    menu = page.locator("dialog.ac-menu[open]")
                    expect(menu).to_be_visible()
                    expect(menu.locator(".ac-profile img.ac-avatar")).to_be_visible()
                    geometry = page.evaluate("""() => {
                        const trigger = document.querySelector('#reader-account').getBoundingClientRect();
                        const menu = document.querySelector('dialog.ac-menu').getBoundingClientRect();
                        return {trigger:{top:trigger.top,bottom:trigger.bottom,right:trigger.right},
                                menu:{top:menu.top,right:menu.right,left:menu.left}};
                    }""")
                    assert geometry["menu"]["top"] >= geometry["trigger"]["bottom"]
                    assert abs(geometry["menu"]["right"] - geometry["trigger"]["right"]) <= 1
                    capture(page, prefix + "-account-menu")
                    expect(account_button).to_have_attribute("aria-expanded", "true")
                    page.keyboard.press("Escape")
                    expect(page.locator("dialog.ac-menu")).to_have_count(0)
                    expect(account_button).to_be_focused()
                    expect(account_button).to_have_attribute("aria-expanded", "false")
                    account_button.click()
                    account_button.click()
                    expect(page.locator("dialog.ac-menu")).to_have_count(0)
                    account_button.click()
                    # The anchored menu covers the heading on narrow screens.
                    page.mouse.click(8, 80)
                    expect(page.locator("dialog.ac-menu")).to_have_count(0)
                    expect(account_button).to_have_attribute("aria-expanded", "false")

                    session = ctx.request.get(base + "/reader/api/auth/session").json()
                    session["user"]["picture"] = None
                    pattern = "**/reader/api/auth/session"
                    page.route(pattern, lambda route: route.fulfill(json=session))
                    page.reload()
                    expect(page.locator("#reader-account .ac-avatar")).to_have_text("R")
                    page.locator("#reader-account").click()
                    expect(page.locator("dialog.ac-menu .ac-profile .ac-avatar")).to_have_text("R")
                    capture(page, prefix + "-account-menu-fallback")
                    page.keyboard.press("Escape")
                    page.unroute(pattern)
                    result["checks"].append(prefix + ": picture in button/menu, email initial, anchored menu, Escape and toggle")
                page.goto(base + "/reader/account")
                expect(page.locator(".account-page")).to_contain_text("林间")
                expect(
                    page.locator(".ac-row", has_text="Google").get_by_role("button", name="解绑")
                ).to_be_disabled()
                capture(page, prefix + "-account")
                check_access("reader")
                api_check("reader", "DELETE", "/reader/api/auth/sessions/another-owner", 403)
                api_check("reader", "DELETE", "/reader/api/auth/sessions/another-owner", 404,
                          headers={"Origin": base})

                # The reader's account controls never unlock global settings.
                page.goto(base + "/reader/settings/aggregations")
                expect(page.locator("#settings-root")).to_contain_text("当前账户没有管理权限")
                capture(page, prefix + "-management-denied")
                page.goto(base + "/reader/account")
                expect(page.locator(".ac-row", has_text="GitHub")).to_have_count(0)
                expect(page.locator(".ac-row", has_text="Linux.do")).to_have_count(0)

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
                    prefix + ": last identity, Google-only account, session owner and immediate revocation"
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
                check_access("admin")
                page.goto(base + "/reader/settings/access")
                expect(page.locator(".settings-account-panel")).to_contain_text("首次登录白名单")
                registered_users = page.locator(".ac-section").filter(
                    has=page.get_by_role("heading", name="已注册用户", exact=True)
                )
                expect(registered_users).to_contain_text("不删除其外部保存的内容")
                expect(registered_users).not_to_contain_text("收藏")
                capture(page, prefix + "-allowlist")
                page.locator("#access-identity").fill("google_email:mutable-username")
                page.get_by_role("button", name="添加到草稿").click()
                expect(page.locator("#access-error")).to_contain_text("格式有误")
                page.locator("#access-identity").fill("google_email:new-reader@example.test")
                page.get_by_role("button", name="添加到草稿").click()
                expect(page.get_by_role("button", name="保存白名单")).to_be_enabled()
                if width == 1440 and theme == "light":
                    save_allowlist(conflict=True)
                    result["checks"].append(prefix + ": failed save retains draft and unlocks controls")
                save_allowlist()
                assert "google_email:new-reader@example.test" in ctx.request.get(
                    base + "/reader/api/settings/access"
                ).json()["allowlist"]
                page.locator(".ac-row", has_text="google_email:new-reader@example.test").get_by_role(
                    "button", name="移除"
                ).click()
                expect(page.locator("dialog.ac-confirm")).to_contain_text("已经注册的用户仍可登录")
                page.locator("dialog.ac-confirm").get_by_role("button", name="移除条目").click()
                save_allowlist()
                assert "google_email:new-reader@example.test" not in ctx.request.get(
                    base + "/reader/api/settings/access"
                ).json()["allowlist"]
                result["checks"].append(
                    prefix
                    + ": administrator access, allowlist validation/draft/save/removal; controls lock while saving"
                )
                ctx.close()
        browser.close()
    save_result()
    assert not result["errors"], result["errors"]
    assert not result["console_errors"], result["console_errors"]
    assert not result["external_requests"], result["external_requests"]
    print(
        json.dumps(
            {
                "captures": len(result["captures"]),
                "checks": len(result["checks"]),
                "api_checks": len(result["api_checks"]),
                "errors": result["errors"],
                "console_errors": result["console_errors"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--width", type=int, choices=(1440, 390, 320, 768), action="append")
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts, args.width)
