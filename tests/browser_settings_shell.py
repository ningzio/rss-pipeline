"""R4 settings shell checks against an isolated HTTPS settings/account fixture."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

TABS = ["account", "access", "subscriptions", "workflows", "ai"]
LABELS = ["账户与登录", "用户与访问", "订阅与视图", "聚合工作流", "AI 与密钥"]


def run(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "js_errors": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for width in (1440, 960, 959, 390, 320):
            for theme in ("light", "dark"):
                context = browser.new_context(ignore_https_errors=True, service_workers="block",
                    viewport={"width": width, "height": 1000 if width >= 960 else 844},
                    color_scheme=theme)
                page = context.new_page()
                page.on("pageerror", lambda error: result["js_errors"].append(str(error)))
                page.goto(base + "/reader/settings?tab=workflows")
                expect(page.locator('#settings-root[data-tab="workflows"]')).to_be_visible()
                expect(page.locator('.settings-brand')).to_have_attribute("href", "/reader")
                page.goto(base + "/admin")
                expect(page.locator('#settings-root[data-tab="workflows"]')).to_be_visible()
                assert page.evaluate("location.pathname") == "/reader/settings", page.url
                page.goto(base + "/reader/settings?tab=workflows")
                page.locator("#settings-account").click()
                menu = page.locator("dialog.ac-menu")
                expect(menu.locator("a")).to_have_count(0)
                expect(menu.get_by_role("button", name="登录", exact=True)).to_be_visible()
                page.keyboard.press("Escape")
                expect(page.locator("#settings-account")).to_be_focused()
                page.goto(base + "/reader/settings/aggregations/articles-en?emergency=1")
                page.locator("#settings-token").fill("settings-fixture-only")
                page.get_by_role("button", name="解锁设置", exact=True).click()
                expect(page.get_by_label("显示名称", exact=True)).to_have_value("英文文章")
                page.get_by_label("显示名称", exact=True).fill("草稿保留")
                page.locator("#settings-account").click()
                expect(menu.locator(".ac-menu-items a")).to_have_text(LABELS)
                assert [a.get_attribute("href") for a in menu.locator(".ac-menu-items a").all()] == [
                    f"/reader/settings?tab={tab}" for tab in TABS]
                if width == 390 and theme == "light":
                    page.screenshot(path=str(output / "390-light-avatar-menu.png"))
                page.keyboard.press("Escape")
                picker = page.locator(".settings-section-picker")
                if width < 960:
                    expect(picker).to_have_count(0)
                    expect(page.locator(".settings-nav-shell")).not_to_be_visible()
                    for tab, label in zip(TABS, LABELS):
                        page.locator("#settings-account").click()
                        menu = page.locator("dialog.ac-menu")
                        link = menu.get_by_role("link", name=label, exact=True)
                        expect(link).to_have_attribute("href", f"/reader/settings?tab={tab}")
                        link.click()
                        expect(page.locator(f'#settings-root[data-tab="{tab}"]')).to_be_visible()
                        expect(page.get_by_role("heading", name="设置", exact=True)).to_be_focused()
                        assert page.evaluate("new URLSearchParams(location.search).get('tab')") == tab, page.url
                    page.locator("#settings-account").click()
                    page.locator("dialog.ac-menu").get_by_role("link", name="聚合工作流", exact=True).click()
                    expect(page.locator('#settings-root[data-tab="workflows"]')).to_be_visible()
                    page.go_back()
                    expect(page.locator('#settings-root[data-tab="ai"]')).to_be_visible()
                    page.go_forward()
                    expect(page.locator('#settings-root[data-tab="workflows"]')).to_be_visible()
                    page.get_by_role("button", name="编辑聚合 草稿保留", exact=True).click()
                else:
                    expect(picker).to_have_count(0)
                    expect(page.locator(".settings-nav-shell")).to_be_visible()
                    nav_boxes = [page.locator(".settings-nav-link").nth(index).bounding_box() for index in range(5)]
                    content_box = page.locator(".settings-content").bounding_box()
                    assert all(box for box in nav_boxes) and content_box
                    assert nav_boxes[0]["x"] < content_box["x"]
                    assert [box["y"] for box in nav_boxes] == sorted(box["y"] for box in nav_boxes)
                    page.get_by_role("link", name="AI 与密钥", exact=True).click()
                    expect(page).to_have_url(base + "/reader/settings?tab=ai")
                    page.get_by_role("link", name="聚合工作流", exact=True).click()
                assert page.evaluate("new URLSearchParams(location.search).get('tab')") == "workflows", page.url
                expect(page.get_by_label("显示名称", exact=True)).to_have_value("草稿保留")
                if width >= 960:
                    page.go_back()
                    expect(page.locator('#settings-root[data-tab="ai"]')).to_be_visible()
                    page.go_forward()
                    expect(page.get_by_label("显示名称", exact=True)).to_have_value("草稿保留")
                assert page.locator("#settings-root").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                page.screenshot(path=str(output / f"shell-{width}-{theme}.png"))
                page.get_by_label("显示名称", exact=True).fill("英文文章")
                page.goto(base + "/reader/settings?tab=ai#tab=workflows")
                expect(page).to_have_url(base + "/reader/settings?tab=ai")
                page.goto(base + "/reader/settings#workflows")
                expect(page).to_have_url(base + "/reader/settings?tab=workflows")
                page.reload()
                expect(page.locator('#settings-root[data-tab="workflows"]')).to_be_visible()
                page.goto(base + "/reader/settings?tab=access")
                entry = page.get_by_role("textbox", name="添加邮箱或稳定标识")
                entry.fill("github:refresh-draft")
                prompts = []
                def dismiss_refresh(dialog):
                    prompts.append(dialog.message)
                    dialog.dismiss()
                page.once("dialog", dismiss_refresh)
                page.get_by_role("button", name="刷新", exact=True).click()
                assert len(prompts) == 1 and "账户草稿" in prompts[0], prompts
                expect(entry).to_have_value("github:refresh-draft")
                result["checks"].append(f"{width}/{theme}: masthead, /admin redirect, guest/menu, five links, nav, draft, history, query/hash, protected refresh")
                context.close()
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["js_errors"], result
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts)
