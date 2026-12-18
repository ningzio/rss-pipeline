"""Settings review regressions on an isolated settings/account HTTPS fixture.

Use a fresh tests/account_fixture.py state and --base/--artifacts. Optional
--baseline-assets serves the three original settings assets for before evidence;
the same real interactions run, but findings are recorded rather than asserted.
All writes use synthetic fixture configuration, never a deployed instance.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def geometry(locator):
    return locator.evaluate("""e => {
      const r=e.getBoundingClientRect(), s=getComputedStyle(e);
      return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height,
        scrollWidth:e.scrollWidth,clientWidth:e.clientWidth,top:s.top,
        border:s.borderBottomWidth,radius:s.borderRadius,shadow:s.boxShadow,
        gap:s.gap,padding:s.padding,alignContent:s.alignContent};
    }""")


def reading_preferences(browser, base, output, width, theme, result):
    """Discover preferences through the account and the existing tab route."""
    context = browser.new_context(
        ignore_https_errors=True, service_workers="block", color_scheme=theme,
        viewport={"width": width, "height": 1000 if width == 1440 else 844},
        has_touch=width == 390, is_mobile=width == 390,
    )
    page = context.new_page()
    page.on("pageerror", lambda error: result["js_errors"].append(str(error)))
    page.on("console", lambda msg: result["console_errors"].append(msg.text)
            if msg.type == "error" else None)
    page.goto(base + "/reader/settings?tab=account")
    guest_link = page.locator("#reading-info").get_by_role("link", name="阅读偏好", exact=True)
    expect(guest_link).to_be_visible()
    guest_link.tap() if width == 390 else guest_link.click()
    expect(page.get_by_role("heading", name="阅读偏好", exact=True)).to_be_visible()
    page.screenshot(path=str(output / f"{width}-{theme}-guest-reading-preferences.png"))
    page.go_back()
    page.locator(".settings-account-panel").get_by_role("button", name="登录", exact=True).click()
    page.get_by_role("button", name="使用 Google 登录", exact=True).click()
    page.get_by_role("link", name="受邀读者", exact=True).click()
    link = page.locator("#reading-info").get_by_role("link", name="阅读偏好", exact=True)
    expect(link).to_be_visible()
    expect(link).to_have_attribute("href", "/reader/settings?tab=account&section=reading-info")
    assert geometry(link)["height"] >= 44
    page.screenshot(path=str(output / f"{width}-{theme}-account-preferences-entry.png"))
    link.tap() if width == 390 else link.click()
    expect(page).to_have_url(base + "/reader/settings?tab=account&section=reading-info")
    expect(page.get_by_role("heading", name="阅读偏好", exact=True)).to_be_visible()
    expect(page.locator('[name="read-mode"]')).to_have_count(3)
    page.screenshot(path=str(output / f"{width}-{theme}-reading-preferences.png"))
    page.get_by_role("radio", name="滑出列表顶部时", exact=False).check()
    page.reload()
    expect(page.get_by_role("radio", name="滑出列表顶部时", exact=False)).to_be_checked()
    page.go_back()
    expect(page.locator("#reading-info").get_by_role("link", name="阅读偏好", exact=True)).to_be_visible()
    context.close()
    return {"passed": True, "data": {"route": "?tab=account&section=reading-info",
                                      "guest": True, "non_admin": True, "back": True, "reload": True}}


def run(base, output, baseline_assets=None):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "js_errors": [], "console_errors": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["browser"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    ignore_https_errors=True, service_workers="block",
                    viewport={"width": width, "height": 1000 if width == 1440 else 844},
                    color_scheme=theme, has_touch=width == 390, is_mobile=width == 390,
                )
                if baseline_assets:
                    def serve_asset(name):
                        def serve(route):
                            route.fulfill(path=baseline_assets / name, content_type=(
                                "text/css" if name.endswith("css") else "text/javascript"))
                        return serve

                    for name in ("settings.css", "settings.js", "settings-editor.js"):
                        context.route(
                            "**/reader/assets/" + name + "?*",
                            serve_asset(name),
                        )
                page = context.new_page()
                page.on("pageerror", lambda error: result["js_errors"].append(str(error)))
                page.on("console", lambda msg: result["console_errors"].append(msg.text)
                        if msg.type == "error" else None)
                prefix = f"{width}-{theme}"
                checks = {"width": width, "theme": theme}

                def shot(name):
                    page.screenshot(path=str(output / f"{prefix}-{name}.png"))

                def verify(name, passed, data=None):
                    checks[name] = {"passed": bool(passed), "data": data}
                    if not baseline_assets:
                        assert passed, (prefix, name, data)

                page.goto(base + "/reader/settings?tab=subscriptions&emergency=1")
                page.locator("#settings-token").fill("settings-fixture-only")
                page.get_by_role("button", name="解锁设置", exact=True).click()
                expect(page.get_by_role("button", name="添加订阅", exact=True)).to_be_visible()
                signal = page.evaluate("""() => {
                  const root=document.querySelector('#settings-root');
                  const tools=root.querySelector('.settings-topbar-tools');
                  const brand=root.querySelector('.settings-brand').getBoundingClientRect();
                  const heading=root.querySelector('.settings-page-heading').getBoundingClientRect();
                  const vars=getComputedStyle(root);
                  const visible=e=>!!e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
                  const targets=[...root.querySelectorAll('button,a[href],input:not([type=radio]):not([type=checkbox]):not([type=hidden]),select,textarea,summary')]
                    .filter(visible).map(e=>({name:e.getAttribute('aria-label')||e.textContent.trim(),
                      width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height}));
                  const choiceTargets=[...root.querySelectorAll('input[type=radio],input[type=checkbox]')]
                    .filter(visible).map(e=>{const label=e.closest('label');const r=(label||e).getBoundingClientRect();
                      return {name:label?.textContent.trim()||e.name,width:r.width,height:r.height};});
                  const broken=[...targets,...choiceTargets].filter(e=>e.width<44||e.height<44);
                  const tabs=[...root.querySelectorAll('.settings-nav-link[data-tab]')].map(e=>e.dataset.tab);
                  return {canvas:vars.getPropertyValue('--signal-canvas').trim(),ink:vars.getPropertyValue('--signal-ink').trim(),
                    coral:vars.getPropertyValue('--signal-coral').trim(),lime:vars.getPropertyValue('--signal-lime').trim(),
                    background:getComputedStyle(root).backgroundColor,brandFirst:root.querySelector('.settings-topbar').firstElementChild.classList.contains('settings-brand'),
                    accountLast:tools.lastElementChild.id==='settings-account',brandX:brand.x,contentX:heading.x,tabs,broken,
                    pageOverflow:document.documentElement.scrollWidth>innerWidth+1||root.scrollWidth>root.clientWidth+1,
                    containsCollectionCopy:root.innerText.includes('收藏')};
                }""")
                expected_signal = {
                    "light": {"canvas": "#f3f5f1", "ink": "#151918", "coral": "#b83224", "lime": "#d7ef71"},
                    "dark": {"canvas": "#171b1a", "ink": "#f3f6ef", "coral": "#ff725f", "lime": "#cadf66"},
                }[theme]
                verify("signal_palette_and_shell_order", all(
                    signal[key] == value for key, value in expected_signal.items())
                    and signal["brandFirst"] and signal["accountLast"], signal)
                verify("mobile_brand_aligns_with_content", width >= 768
                       or abs(signal["brandX"] - signal["contentX"]) <= 1,
                       {"brand_x": signal["brandX"], "content_x": signal["contentX"]})
                verify("visible_targets_minimum_44px", not signal["broken"], signal["broken"])
                verify("settings_no_horizontal_overflow", not signal["pageOverflow"])
                verify("no_removed_collection_copy", not signal["containsCollectionCopy"])
                statuses = page.locator(".settings-status").evaluate_all("""es=>es.map(e=>({
                  label:e.getAttribute('aria-label'),title:e.title,role:e.getAttribute('role'),
                  text:e.textContent,icon:getComputedStyle(e.querySelector('svg')).display,
                  width:e.getBoundingClientRect().width}))""")
                labels = {"更新正常": "正常", "准备中": "准备", "暂停中": "暂停", "订阅失效": "失效"}
                verify("compact_status_preserves_information", all(
                    entry["role"] == "img" and entry["title"] == entry["label"]
                    and entry["label"] in labels and entry["text"] == labels[entry["label"]]
                    and entry["icon"] != "none" and entry["width"] <= (64 if width == 1440 else 78)
                    for entry in statuses) and {entry["label"] for entry in statuses} == set(labels), statuses)
                borders = page.locator(".settings-sub-row").evaluate_all(
                    "es=>es.map(e=>getComputedStyle(e).borderBottomWidth)")
                verify("subscription_rows_no_repeated_dividers", set(borders) == {"0px"}, borders)
                if width == 1440:
                    expect(page.locator(".settings-sub-head")).to_have_css("border-bottom-width", "1px")
                shot("compact-subscriptions")
                page.locator(".settings-sub-row").last.scroll_into_view_if_needed()
                shot("compact-subscriptions-states")
                menus = page.locator(".settings-more")
                first = menus.first
                first.locator("summary").click()
                first.get_by_role("button", name="复制地址", exact=True).focus()
                page.keyboard.press("Escape")
                shot("menu-escape")
                verify("escape_closes_and_restores_focus", not first.evaluate("e=>e.open")
                       and first.locator("summary").evaluate("e=>e===document.activeElement"))
                # Reset an old menu through its own summary if baseline Esc failed.
                if first.evaluate("e=>e.open"):
                    first.locator("summary").click()
                first.locator("summary").click()
                page.get_by_role("heading", name="设置", exact=True).click()
                shot("menu-outside")
                verify("outside_closes", not first.evaluate("e=>e.open"))
                if first.evaluate("e=>e.open"):
                    first.locator("summary").click()
                # Opening a later menu then an earlier one avoids baseline overlap
                # blocking the second summary and proves exactly one remains open.
                menus.nth(1).locator("summary").click()
                first.locator("summary").click()
                shot("menu-exclusive")
                verify("one_menu_open", page.locator(".settings-more[open]").count() == 1)
                page.goto(base + "/reader/settings?tab=subscriptions")
                page.get_by_role("button", name="添加订阅", exact=True).click()
                dialog = page.locator("dialog.settings-subscription-dialog")
                read = dialog.get_by_role("button", name="读取标题", exact=True)
                box = geometry(read)
                shot("subscription-form")
                verify("form_controls_keep_intrinsic_height", box["height"] <= 48, box)
                page.keyboard.press("Escape")

                page.goto(base + "/reader/settings?tab=access")
                identity = page.locator("#access-identity")
                expect(identity).to_be_visible()
                border = identity.evaluate("""e => {
                  const s=getComputedStyle(e);
                  const luminance=color=>color.match(/[\\d.]+/g).slice(0,3)
                    .map(v=>Number(v)/255)
                    .map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
                    .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
                  const a=luminance(s.borderColor),b=luminance(s.backgroundColor);
                  return {color:s.borderColor,background:s.backgroundColor,
                    ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
                }""")
                shot("access-input-border")
                verify("access_input_boundary_wcag_aa", border["ratio"] >= 3, border)
                identity.fill("invalid-id")
                page.get_by_role("button", name="添加到草稿", exact=True).click()
                expect(identity).to_have_attribute("aria-invalid", "true")
                expect(page.locator("#access-error")).to_be_visible()
                # An invalid edit must keep the error until the value is valid.
                identity.fill("google_email:still-invalid")
                expect(identity).to_have_attribute("aria-invalid", "true")
                identity.fill("google_email:ui-notes@example.test")
                corrected = identity.get_attribute("aria-invalid") is None and not page.locator(
                    "#access-error"
                ).is_visible()
                shot("access-corrected-input")
                verify("access_error_clears_while_editing", corrected)
                expect(identity).to_be_focused()
                expect(identity).to_have_value("google_email:ui-notes@example.test")
                identity.fill("")

                def long_subscriptions(route):
                    response = route.fetch()
                    data = response.json()
                    for entry in data["subscriptions"]:
                        entry["title"] = "UnbrokenSubscription" * 18
                    route.fulfill(response=response, json=data)

                page.route("**/reader/api/settings/subscriptions", long_subscriptions)
                page.goto(base + "/reader/settings?tab=subscriptions")
                expect(page.locator(".settings-sub-identity strong").first).to_have_text(
                    "UnbrokenSubscription" * 18)
                box = geometry(page.locator("#settings-root"))
                targets = [geometry(link) for link in page.locator(".settings-sub-origin a").all()]
                shot("long-subscription")
                verify("long_subscription_no_overflow", box["scrollWidth"] <= box["clientWidth"] + 1, box)
                verify("subscription_links_minimum_target", all(
                    target["width"] >= 44 and target["height"] >= 44 for target in targets), targets)
                page.unroute("**/reader/api/settings/subscriptions", long_subscriptions)

                page.goto(base + "/reader/settings?tab=workflows&workflow=articles-zh")
                title = page.get_by_label("显示名称", exact=True)
                expect(title).to_be_visible()
                views = page.locator(".settings-view-tile")
                views.last.scroll_into_view_if_needed()
                positions = [geometry(tile) for tile in views.all()]
                shot("six-views")
                page.locator(".settings-basic-views").screenshot(
                    path=str(output / f"{prefix}-six-views-detail.png"))
                verify("six_views_even_grid", len(positions) == 6
                       and (width < 768 or len({r["y"] for r in positions}) == 1), positions)
                page.mouse.move(width - 30, 420)
                panel = page.locator(".settings-fold").first
                delta = panel.bounding_box()["y"] - page.locator(".settings-topbar").bounding_box()["height"] + 120
                page.mouse.wheel(0, delta)
                page.wait_for_timeout(180)
                header = geometry(page.locator(".settings-fold > .section-head").first)
                topbar = geometry(page.locator(".settings-topbar"))
                shot("sticky-header")
                verify("sticky_header_flush", abs(header["y"] - topbar["bottom"]) < 0.1,
                       {"header": header, "topbar": topbar})
                original = title.input_value()
                title.fill("UnbrokenTitle" * 30)
                box = geometry(page.locator("#settings-root"))
                shot("long-workflow")
                verify("long_workflow_no_overflow", box["scrollWidth"] <= box["clientWidth"] + 1, box)
                title.fill(original)
                # Reload a long name too: the breadcrumb must wrap along with the
                # overview, including a provider whose name is not an identifier.
                def long_names(route):
                    response = route.fetch()
                    data = response.json()
                    for provider in data["ai"]["providers"]:
                        if provider["id"] == "fixture-custom":
                            provider["name"] = "UnbrokenProvider" * 25
                    route.fulfill(response=response, json=data)

                page.route("**/admin/api/config", long_names)
                page.once("dialog", lambda prompt: prompt.accept())
                page.goto(base + "/reader/settings?tab=ai&provider=fixture-custom")
                expect(page.get_by_label("显示名称", exact=True)).to_have_value("UnbrokenProvider" * 25)
                box = geometry(page.locator("#settings-root"))
                shot("long-provider")
                verify("long_provider_no_overflow", box["scrollWidth"] <= box["clientWidth"] + 1, box)
                if not baseline_assets:
                    expect(page.get_by_role("heading", name="UnbrokenProvider" * 25,
                                            exact=True)).to_be_visible()
                    parent = page.locator(".settings-crumb")
                    verify("detail_return_does_not_repeat_title", parent.inner_text().strip() == "密钥")
                    parent.get_by_role("link", name="密钥", exact=True).click()
                    expect(page.get_by_role("button", name="添加提供商", exact=True)).to_be_visible()
                    expect(page).to_have_url(base + "/reader/settings?tab=ai")
                page.unroute("**/admin/api/config", long_names)

                page.goto(base + "/reader/settings?tab=ai")
                expect(page.locator(".settings-entity").first).to_be_visible()
                borders = page.locator(".settings-entity").evaluate_all(
                    "es=>es.map(e=>getComputedStyle(e).borderBottomWidth)")
                verify("provider_rows_no_repeated_dividers", set(borders) == {"0px"}, borders)
                shot("providers-without-dividers")
                page.get_by_role("button", name="添加提供商", exact=True).click()
                page.get_by_role("tab", name="自定义模型 API", exact=True).click()
                page.get_by_role("textbox", name="Provider ID", exact=True).fill("review-save-provider")
                page.get_by_role("textbox", name="显示名称", exact=True).fill("保存回归夹具")
                page.get_by_role("textbox", name="API 地址", exact=True).fill("https://fixtures.example/v1")
                page.get_by_role("dialog").get_by_role("button", name="添加提供商", exact=True).click()
                if width >= 960:
                    page.locator('.settings-nav-link[data-tab="ai"]').click()
                else:
                    page.locator("#settings-account").click()
                    page.locator("dialog.ac-menu").get_by_role("link", name="AI 与密钥", exact=True).click()
                save = page.get_by_role("button", name="保存密钥配置", exact=True)
                shot("dirty-provider-list")
                verify("dirty_ai_list_can_save", save.is_visible() and save.is_enabled())
                if not baseline_assets:
                    with page.expect_response(lambda r: r.url == base + "/admin/api/config"
                                              and r.request.method == "PUT") as written:
                        save.click()
                    assert written.value.ok, written.value.text()
                    expect(page.locator(".settings-notice")).to_contain_text("已保存并生效")
                    persisted = page.request.get(base + "/admin/api/config").json()
                    assert any(p["id"] == "review-save-provider" for p in persisted["ai"]["providers"])
                page.get_by_role("button", name="编辑提供商 保存回归夹具", exact=True).click()
                page.get_by_role("button", name="删除提供商", exact=True).click()
                if not baseline_assets:
                    deletion = page.locator("dialog[open]")
                    expect(deletion).to_contain_text("确认后仍需保存密钥配置才会生效")
                    shot("delete-provider-confirmation")
                    deletion.get_by_role("button", name="取消", exact=True).click()
                    expect(page.get_by_role("button", name="删除提供商", exact=True)).to_be_visible()
                    page.get_by_role("button", name="删除提供商", exact=True).click()
                    page.locator("dialog[open]").get_by_role(
                        "button", name="确认删除提供商", exact=True,
                    ).click()
                verify("provider_delete_confirms", not baseline_assets)
                shot("deleted-provider")
                verify("provider_delete_returns_to_list", page.url.endswith("?tab=ai")
                       and page.get_by_role("button", name="添加提供商", exact=True).is_visible())
                verify("provider_delete_can_save", save.is_visible() and save.is_enabled())
                if not baseline_assets:
                    with page.expect_response(lambda r: r.url == base + "/admin/api/config"
                                              and r.request.method == "PUT") as written:
                        save.click()
                    assert written.value.ok, written.value.text()
                    expect(page.locator(".settings-notice")).to_contain_text("已保存并生效")
                    page.reload()
                    expect(page.get_by_role("button", name="编辑提供商 保存回归夹具", exact=True)).to_have_count(0)
                    persisted = page.request.get(base + "/admin/api/config").json()
                    assert all(p["id"] != "review-save-provider" for p in persisted["ai"]["providers"]), persisted["ai"]
                    checks["provider_add_delete_persisted"] = True
                result["checks"].append(checks)
                context.close()
                if not baseline_assets:
                    checks["account_reading_preferences_entry"] = reading_preferences(
                        browser, base, output, width, theme, result)
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["js_errors"], result
    assert not result["console_errors"], result
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--baseline-assets", type=Path)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts, args.baseline_assets)
