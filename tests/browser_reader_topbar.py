"""Reader topbar ordering and account anchoring against account_fixture.py.

Use the isolated HTTPS account fixture. Evidence belongs outside the repository.
--before-css accepts the previous continuity.css to compare unrelated controls.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
UNCHANGED = (".rail-brand", "#view-rail", "#continuity-refresh", "#refresh", "#sync-status")


def settle(page):
    expect(page.locator(".entry").first).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#sync-status")).to_contain_text("已更新")
    page.evaluate("document.fonts.ready")


def geometry(page):
    return page.evaluate("""() => {
      const box = selector => {
        const node = document.querySelector(selector), r = node.getBoundingClientRect();
        return {x:r.x, y:r.y, width:r.width, height:r.height, right:r.right, bottom:r.bottom};
      };
      return Object.fromEntries(['.rail', '.rail-brand', '#view-rail', '#continuity-refresh',
        '.rail-settings', '#refresh', '#sync-status', '#reader-account'].map(s => [s, box(s)]));
    }""")


def check_order(page):
    bounds = geometry(page)
    account = bounds["#reader-account"]
    assert account["width"] >= 44 and account["height"] >= 44, bounds
    expect(page.locator(".rail-settings")).to_be_visible()
    expect(page.locator(".mobile-settings")).to_be_hidden()
    settings = bounds[".rail-settings"]
    refresh = bounds["#continuity-refresh"]
    assert account["right"] <= bounds[".rail"]["right"] + 1, bounds
    assert settings["width"] >= 44 and settings["height"] >= 44, bounds
    assert refresh["right"] <= settings["x"] and settings["right"] <= account["x"], bounds
    assert page.locator(".rail").evaluate("""node => {
      const account = document.querySelector('#reader-account').getBoundingClientRect();
      return [...node.children].every(child => {
        const r = child.getBoundingClientRect();
        return !r.width || r.right <= account.right;
      });
    }"""), bounds
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), bounds
    page.locator(".rail-settings").focus()
    page.keyboard.press("Tab")
    expect(page.locator("#reader-account")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator(".rail-settings")).to_be_focused()
    return bounds


def check_anchor(page):
    menu = page.locator("dialog.ac-menu[open]")
    account = page.locator("#reader-account")
    expect(menu).to_be_visible()
    expect(account).to_have_attribute("aria-expanded", "true")
    bounds, trigger = menu.bounding_box(), account.bounding_box()
    viewport = page.viewport_size
    assert abs(bounds["x"] + bounds["width"] - trigger["x"] - trigger["width"]) < 1, (
        bounds, trigger
    )
    assert abs(bounds["y"] - trigger["y"] - trigger["height"] - 8) < 1, (bounds, trigger)
    assert 0 < bounds["width"] <= min(320, viewport["width"] - 32), bounds
    assert bounds["x"] >= 16 and bounds["y"] + bounds["height"] <= viewport["height"] - 16
    assert bounds["height"] < viewport["height"], bounds
    return {"bounds": bounds, "trigger": trigger, "aligned": True}


def check_picture(locator, source):
    expect(locator).to_have_attribute("src", source)
    expect(locator).to_have_js_property("complete", True)
    assert locator.evaluate("image => image.naturalWidth > 0")


def run(base, output, before_css=None):
    output = output.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {"checks": {}, "captures": [], "javascript_errors": [], "console_errors": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width, height in ((390, 844), (1440, 1000)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    ignore_https_errors=True, service_workers="block", color_scheme=theme,
                    viewport={"width": width, "height": height}, has_touch=width == 390,
                )
                page = context.new_page()
                page.on("pageerror", lambda error: results["javascript_errors"].append(str(error)))
                page.on("console", lambda message: results["console_errors"].append(message.text)
                        if message.type == "error" else None)
                label = f"{width}-{theme}"
                page.goto(base + "/reader")
                settle(page)
                settings_entry = page.locator(".rail-settings")
                expect(settings_entry).to_be_visible()
                assert settings_entry.bounding_box()["width"] >= 44
                settings_entry.tap() if width == 390 else settings_entry.click()
                expect(page.locator("#settings-root")).to_be_visible()
                expect(page.locator('#settings-root[data-tab="account"]')).to_be_visible()
                page.screenshot(path=str(output / f"{label}-settings-entry.png"))
                results["captures"].append(f"{label}-settings-entry.png")
                page.locator(".settings-brand").click()
                settle(page)
                results["checks"][label + "-anonymous"] = check_order(page)
                page.locator("#reader-account").click()
                page.locator("dialog.ac-menu[open]").get_by_role("button", name="登录", exact=True).click()
                page.get_by_role("button", name="使用 Google 登录").click()
                page.get_by_role("link", name="受邀读者", exact=True).click()
                expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")

                if before_css:
                    page.route("**/reader/assets/continuity.css?*", lambda route: route.fulfill(
                        content_type="text/css", body=before_css.read_text(),
                    ))
                    page.reload()
                    expect(page.locator("#reader-account")).to_have_attribute(
                        "aria-label", "账户菜单"
                    )
                    settle(page)
                    previous = geometry(page)
                    page.unroute("**/reader/assets/continuity.css?*")
                    page.reload()
                    expect(page.locator("#reader-account")).to_have_attribute(
                        "aria-label", "账户菜单"
                    )
                    settle(page)
                    current = geometry(page)
                    for selector in UNCHANGED:
                        assert previous[selector] == current[selector], (selector, previous, current)
                    results["checks"][label + "-unchanged-controls"] = list(UNCHANGED)

                expect(page.locator(".rail-brand")).to_have_text("漫读")
                brand = page.locator(".rail-brand .brand-icon")
                assert brand.get_attribute("src").startswith("/reader/assets/icon.svg?")
                check_picture(brand, brand.get_attribute("src"))
                expect(page.locator(".rail-brand svg")).to_have_count(0)
                check_picture(page.locator("#reader-account img.ac-avatar"),
                              base + "/fixtures/mountain.jpg")
                results["checks"][label + "-authenticated"] = check_order(page)
                name = label + "-topbar.png"
                page.locator("#reader-account").blur()
                page.screenshot(path=str(output / name))
                results["captures"].append(name)
                page.locator("#reader-account").click()
                menu = page.locator("dialog.ac-menu")
                expect(menu).to_contain_text("林间")
                check_picture(menu.locator(".ac-profile img.ac-avatar"),
                              base + "/fixtures/mountain.jpg")
                results["checks"][label + "-menu-anchor"] = check_anchor(page)
                name = label + "-account-open.png"
                page.screenshot(path=str(output / name))
                results["captures"].append(name)

                # Keep the open menu attached when crossing the mobile breakpoint.
                page.set_viewport_size({"width": 1440 if width == 390 else 390,
                                        "height": 1000 if width == 390 else 844})
                page.wait_for_function("""() => {
                    const menu = document.querySelector('dialog.ac-menu').getBoundingClientRect();
                    const trigger = document.querySelector('#reader-account').getBoundingClientRect();
                    return Math.abs(menu.right - trigger.right) < 1
                      && Math.abs(menu.top - trigger.bottom - 8) < 1;
                }""")
                results["checks"][label + "-resized-menu-anchor"] = check_anchor(page)
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_function("""() => {
                    const menu = document.querySelector('dialog.ac-menu').getBoundingClientRect();
                    const trigger = document.querySelector('#reader-account').getBoundingClientRect();
                    return Math.abs(menu.right - trigger.right) < 1
                      && Math.abs(menu.top - trigger.bottom - 8) < 1;
                }""")
                page.keyboard.press("Escape")
                expect(menu).to_have_count(0)
                expect(page.locator("#reader-account")).to_be_focused()
                expect(page.locator("#reader-account")).to_have_attribute("aria-expanded", "false")
                page.keyboard.press("Enter")
                results["checks"][label + "-keyboard-menu-anchor"] = check_anchor(page)
                page.keyboard.press("Escape")
                page.locator("#reader-account").click()
                page.locator("#reader-account").click()
                expect(menu).to_have_count(0)
                page.locator("#reader-account").click()
                page.mouse.click(8, 80)
                expect(menu).to_have_count(0)

                # The avatar fallback must preserve the same order and anchor.
                session = context.request.get(base + "/reader/api/auth/session").json()
                session["user"]["picture"] = None
                pattern = "**/reader/api/auth/session"
                page.route(pattern, lambda route: route.fulfill(json=session))
                page.reload()
                expect(page.locator("#reader-account .ac-avatar")).to_have_text("R")
                settle(page)
                results["checks"][label + "-fallback-order"] = check_order(page)
                page.locator("#reader-account").click()
                expect(menu.locator(".ac-profile .ac-avatar")).to_have_text("R")
                results["checks"][label + "-fallback-menu-anchor"] = check_anchor(page)
                page.keyboard.press("Escape")
                page.unroute(pattern)
                page.locator("#reader-account").click()
                menu.get_by_role("link", name="订阅与视图", exact=True).click()
                expect(page.locator("#settings-root")).to_be_visible()
                results["checks"][label + "-settings-navigation"] = True
                context.close()
        browser.close()
    (output / "topbar-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2)
    )
    assert not results["javascript_errors"], results["javascript_errors"]
    assert not results["console_errors"], results["console_errors"]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--before-css", type=Path)
    args = parser.parse_args()
    run(args.base_url.rstrip("/"), args.artifacts, args.before_css)
