"""Settings return races in real Chromium against reader_views_fixture.py.

Run with --base-url http://127.0.0.1:<fixture-port> --artifacts <outside-repo-dir>.
--assets-root can serve an exported baseline's HTML/assets over the same fixture.
The IndexedDB gate delays a real successful open; no product handlers are called.
"""

import argparse
import json
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ("initial-race", "return-before-ready", "directory-pending", "settled",
             "back-before-import", "forward-during-import", "immediate")
READINESS_GATE = """(() => {
  const open = IDBFactory.prototype.open;
  let gated = false;
  IDBFactory.prototype.open = function(...args) {
    const request = open.apply(this, args);
    if (gated || args[0] !== 'rss-reader:read:v2') return request;
    gated = true;
    let success;
    Object.defineProperty(request, 'onsuccess', {
      get: () => success, set: callback => { success = callback; },
    });
    request.addEventListener('success', event => {
      window.releaseReadDB = () => success.call(request, event);
    });
    return request;
  };
})();"""


def read_ready(page):
    page.evaluate("""async () => {
      const url = document.querySelector('script[src*="/reader.js"]').src;
      await (await import(url.replace('/reader.js?', '/read-state.js?'))).readState.ready;
    }""")


def settled(page):
    expect(page.locator(".entry").first).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled()


def expect_shell(page, base, navigation=True):
    expect(page).to_have_url(base + "/reader")
    expect(page.locator("#shell-root")).to_be_visible()
    expect(page.locator("#shell-root")).to_have_js_property("inert", False)
    expect(page.locator("#settings-root")).to_be_hidden()
    if navigation:
        expect(page.locator('#view-rail [data-view="podcast"]')).to_have_count(1)
    expect(page.locator(".rail-settings")).to_be_visible()


def expect_settings(page):
    expect(page.locator('#settings-root[data-tab="account"]')).to_be_visible()
    expect(page.locator("#shell-root")).to_be_hidden()
    expect(page.locator("#settings-root")).to_have_attribute("data-auth", "public")
    expect(page.locator(".settings-brand")).to_be_visible()


def measure(page):
    return page.evaluate("""() => ({url:location.href, history:history.state,
      shellVisible:!!document.querySelector('#shell-root') && !document.querySelector('#shell-root').hidden,
      settingsVisible:!!document.querySelector('#settings-root') && !document.querySelector('#settings-root').hidden,
      navigationCount:document.querySelectorAll('#view-rail [data-view]').length,
      viewport:[innerWidth,innerHeight], dpr:devicePixelRatio})""")


def scenario(browser, base, output, width, height, theme, name, assets_root):
    context = browser.new_context(
        viewport={"width": width, "height": height}, color_scheme=theme,
        service_workers="block", has_touch=width == 390,
    )
    page = context.new_page()
    result = {"states": {}, "page_errors": [], "console_errors": [], "http_errors": []}
    page.on("pageerror", lambda error: result["page_errors"].append(str(error)))
    page.on("console", lambda message: result["console_errors"].append(message.text)
            if message.type == "error" else None)
    page.on("response", lambda response: result["http_errors"].append(
        {"url": response.url, "status": response.status}) if response.status >= 400 else None)
    readiness_gate = name in ("initial-race", "return-before-ready")
    if readiness_gate:
        page.add_init_script(READINESS_GATE)
    pending = []
    hold_import = name in ("initial-race", "back-before-import", "forward-during-import")
    hold_directory = name == "directory-pending"
    directory = []

    def route_request(route):
        nonlocal hold_import
        path = urlsplit(route.request.url).path
        if urlsplit(route.request.url).netloc != urlsplit(base).netloc:
            raise AssertionError("Browser fixture must stay local: " + route.request.url)
        if path == "/reader/api/subscriptions" and hold_directory:
            directory.append(route)
            return
        if path == "/reader/assets/settings.js" and hold_import:
            pending.append(route)
            return
        if assets_root:
            if path == "/reader":
                target = assets_root / "rss_pipeline/reader_page.html"
            elif path.startswith("/reader/assets/"):
                target = assets_root / "rss_pipeline/reader_assets" / path.removeprefix(
                    "/reader/assets/")
            elif path.startswith("/admin/assets/"):
                target = assets_root / "rss_pipeline/admin_assets" / path.removeprefix(
                    "/admin/assets/")
            else:
                route.continue_()
                return
            route.fulfill(path=target, content_type=mimetypes.guess_type(target.name)[0]
                          or "application/octet-stream")
        else:
            route.continue_()

    context.route("**/*", route_request)

    def release_import():
        nonlocal hold_import
        assert len(pending) == 1, pending
        hold_import = False
        route_request(pending.pop())

    def enter():
        target = page.locator(".rail-settings")
        target.tap() if width == 390 else target.click()

    try:
        assert not context.cookies()
        page.goto(base + "/reader", wait_until="domcontentloaded")
        if readiness_gate:
            page.wait_for_function("() => typeof window.releaseReadDB === 'function'")
        elif name not in ("directory-pending", "immediate"):
            settled(page)
        if name == "directory-pending":
            read_ready(page)
            for _ in range(100):
                if directory:
                    break
                page.wait_for_timeout(10)
            assert directory
        result["states"]["initial"] = measure(page)
        enter()
        expect(page).to_have_url(base + "/reader/settings")
        if name == "initial-race":
            assert pending
            page.evaluate("window.releaseReadDB()")
            read_ready(page)
            release_import()
        elif name in ("back-before-import", "forward-during-import"):
            assert pending
            page.go_back()
            expect_shell(page, base)
            if name == "forward-during-import":
                page.go_forward()
                expect(page).to_have_url(base + "/reader/settings")
            release_import()
            if name == "back-before-import":
                page.wait_for_timeout(1000)
                expect_shell(page, base)
                result["states"]["late_import"] = measure(page)
                enter()
        expect_settings(page)
        result["states"]["settings"] = measure(page)
        page.locator(".settings-brand").click()
        # Two asynchronous history traversals originally escaped to about:blank.
        page.wait_for_timeout(1000)
        expect_shell(page, base, navigation=name != "return-before-ready")
        result["states"]["brand_return"] = measure(page)
        if name == "return-before-ready":
            page.evaluate("window.releaseReadDB()")
            read_ready(page)
        hold_directory = False
        for route in directory:
            route.continue_()
        directory.clear()
        settled(page)
        expect_shell(page, base)
        page.screenshot(path=str(output / "brand-return.png"))

        # Forward/back reuse the settings instance, including nested depth.
        page.go_forward()
        expect_settings(page)
        result["states"]["forward"] = measure(page)
        page.go_back()
        expect_shell(page, base)
        page.go_forward()
        expect_settings(page)
        page.get_by_role("link", name="阅读偏好", exact=True).click()
        expect(page).to_have_url(base + "/reader/settings?tab=account&section=reading-info")
        assert page.evaluate("history.state.settingsDepth") == 2
        page.go_back()
        expect(page).to_have_url(base + "/reader/settings?tab=account")
        assert page.evaluate("history.state.settingsDepth") == 1
        page.go_forward()
        expect(page).to_have_url(base + "/reader/settings?tab=account&section=reading-info")
        page.locator(".settings-brand").click()
        page.wait_for_timeout(1000)
        expect_shell(page, base)
        result["states"]["nested_return"] = measure(page)
        enter()
        expect_settings(page)
        page.locator(".settings-brand").click()
        page.wait_for_timeout(1000)
        expect_shell(page, base)
        result["states"]["repeated_return"] = measure(page)
        assert not result["page_errors"], result["page_errors"]
        assert not result["console_errors"], result["console_errors"]
        assert not result["http_errors"], result["http_errors"]
        result["passed"] = True
    except Exception as error:
        result["passed"] = False
        result["failure"] = str(error)
        result["states"]["failure"] = measure(page)
        page.screenshot(path=str(output / "failure.png"))
    finally:
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--assets-root", type=Path)
    parser.add_argument("--scenario", action="append", choices=SCENARIOS)
    args = parser.parse_args()
    assert urlsplit(args.base_url).hostname == "127.0.0.1", "Use isolated local staging only"
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside the repository"
    output.mkdir(parents=True, exist_ok=True)
    result = {"matrix": {}}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["chromium"] = browser.version
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                for name in args.scenario or SCENARIOS:
                    label = f"{width}-{theme}-{name}"
                    destination = output / label
                    destination.mkdir(exist_ok=True)
                    value = scenario(browser, args.base_url, destination, width, height,
                                     theme, name, args.assets_root)
                    result["matrix"][label] = value
                    print(label, "PASS" if value["passed"] else "FAIL: " + value["failure"],
                          flush=True)
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert all(value["passed"] for value in result["matrix"].values()), "Settings return failed"


if __name__ == "__main__":
    main()
