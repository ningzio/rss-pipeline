"""Reader topbar ordering and account anchoring against account_fixture.py.

Use the isolated HTTPS account fixture. Evidence belongs outside the repository.
--before-css accepts the previous continuity.css to compare unrelated controls.
--pending-t165 records the old menu anchor while the dependency is unavailable.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
UNCHANGED = (".rail-brand", "#view-rail", "#continuity-refresh", "#refresh", "#sync-status")


def geometry(page):
    return page.evaluate("""() => {
      const box = selector => {
        const node = document.querySelector(selector), r = node.getBoundingClientRect();
        return {x:r.x, y:r.y, width:r.width, height:r.height, right:r.right, bottom:r.bottom};
      };
      return Object.fromEntries(['.rail', '.rail-brand', '#view-rail', '#continuity-refresh',
        '#refresh', '#sync-status', '.rail-settings', '#reader-account'].map(s => [s, box(s)]));
    }""")


def check_order(page):
    bounds = geometry(page)
    settings, account = bounds[".rail-settings"], bounds["#reader-account"]
    rail_style = page.locator(".rail").evaluate("""node => {
      const style = getComputedStyle(node);
      return {paddingRight:parseFloat(style.paddingRight), gap:parseFloat(style.columnGap)};
    }""")
    assert settings["width"] >= 44 and settings["height"] >= 44, bounds
    assert account["width"] >= 44 and account["height"] >= 44, bounds
    assert settings["y"] + settings["height"] / 2 == account["y"] + account["height"] / 2
    assert abs(account["x"] - settings["right"] - rail_style["gap"]) < 1, bounds
    assert abs(account["right"] - bounds[".rail"]["right"] + rail_style["paddingRight"]) < 1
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


def run(base, output, before_css=None, pending_t165=False):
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
                expect(page.locator(".entry").first).to_be_visible()
                results["checks"][label + "-anonymous"] = check_order(page)
                page.locator("#reader-account").click()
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
                    page.evaluate("document.fonts.ready")
                    previous = geometry(page)
                    page.unroute("**/reader/assets/continuity.css?*")
                    page.reload()
                    expect(page.locator("#reader-account")).to_have_attribute(
                        "aria-label", "账户菜单"
                    )
                    page.evaluate("document.fonts.ready")
                    current = geometry(page)
                    for selector in UNCHANGED:
                        assert previous[selector] == current[selector], (selector, previous, current)
                    results["checks"][label + "-unchanged-controls"] = list(UNCHANGED)

                results["checks"][label + "-authenticated"] = check_order(page)
                name = label + "-topbar.png"
                page.locator(".rail-settings").blur()
                page.screenshot(path=str(output / name))
                results["captures"].append(name)
                page.locator("#reader-account").click()
                menu = page.locator("dialog.ac-menu")
                expect(menu).to_be_visible()
                expect(menu).to_contain_text("林间")
                bounds = menu.bounding_box()
                account = page.locator("#reader-account").bounding_box()
                aligned = (
                    abs(bounds["x"] + bounds["width"] - account["x"] - account["width"]) < 1
                    and 0 <= bounds["y"] - account["y"] - account["height"] <= 16
                    and bounds["x"] >= 0 and bounds["y"] + bounds["height"] <= height
                )
                results["checks"][label + "-menu-anchor"] = {
                    "bounds": bounds, "aligned": aligned, "asserted": not pending_t165,
                }
                if not pending_t165:
                    assert aligned, (label, bounds, account)
                name = label + "-account-open.png"
                page.screenshot(path=str(output / name))
                results["captures"].append(name)
                page.keyboard.press("Escape")
                expect(menu).to_have_count(0)
                expect(page.locator("#reader-account")).to_be_focused()
                page.locator(".rail-settings").click()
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
    parser.add_argument("--pending-t165", action="store_true")
    args = parser.parse_args()
    run(args.base_url.rstrip("/"), args.artifacts, args.before_css, args.pending_t165)
