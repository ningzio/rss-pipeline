"""Reader brand regression matrix against tests/reader_views_fixture.py only.

Run with --base-url http://127.0.0.1:<fixture-port> --artifacts <task scratch dir>.
Checks the rendered mark in every reader view, settings and login, including
dark SVG rendering, palette tokens, navigation, favicon and PWA consistency.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")
PALETTES = {
    "light": {"page": "#f5f5f4", "surface": "#eaeae7", "paper": "#fcfcfb",
              "ink": "#242625", "muted": "#5e6361", "line": "#dcddd8",
              "strong": "#7d827f", "accent": "#38556b", "selected": "#e8edf0",
              "error": "#9c4141", "success": "#34684f", "ring": "#38556b",
              "on-accent": "#fff"},
    "dark": {"page": "#1c1e1f", "surface": "#282b2c", "paper": "#232627",
             "ink": "#e0e3e1", "muted": "#afb5b1", "line": "#3a403d",
             "strong": "#7d8782", "accent": "#a8bed0", "selected": "#2c3841",
             "error": "#e6abab", "success": "#a1c5af", "ring": "#a8bed0",
             "on-accent": "#1c1e1f"},
}


def check_brand(page, selector, theme):
    brand = page.locator(selector)
    expect(brand).to_be_visible()
    expect(brand).to_have_text("漫读")
    expect(brand.locator("img")).to_have_count(1)
    expect(brand.locator("svg")).to_have_count(0)
    image = brand.locator("img")
    expect(image).to_be_visible()
    pixels = image.evaluate("""async img => {
      await img.decode();
      const c = document.createElement('canvas'); c.width=c.height=26;
      const ctx=c.getContext('2d'); ctx.drawImage(img,0,0,26,26);
      return {ink:[...ctx.getImageData(3,13,1,1).data],
              paper:[...ctx.getImageData(7,18,1,1).data]};
    }""")
    assert pixels["ink"] == ([36, 36, 39, 255] if theme == "light" else [237, 237, 240, 255])
    assert pixels["paper"] == ([255, 255, 255, 255] if theme == "light" else [30, 30, 33, 255]), pixels
    assert image.get_attribute("src") == page.locator('link[rel="icon"]').get_attribute("href")
    tokens = brand.evaluate("""(e,names) => Object.fromEntries(names.map(n =>
      [n,getComputedStyle(e).getPropertyValue('--'+n).trim()]))""", list(PALETTES[theme]))
    assert tokens == PALETTES[theme], tokens
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    # Detect the retired mark even if it was reintroduced under another class.
    assert not page.locator('path[d="M4 5h16M4 12h11M4 19h16"]').count()
    return {"name": brand.inner_text(), "title": page.title(), "pixels": pixels,
            "palette": tokens, "source": image.get_attribute("src")}


def capture(page, output, name):
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / f"{name}.png"))


def matrix(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 900 if width >= 768 else 844},
                                  color_scheme=theme, service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    result = {"views": {}}
    prefix = f"{width}-{theme}"
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page).to_have_title("阅读 · 漫读")
    expect(page.locator(".rail-brand")).to_have_attribute("aria-label", "漫读首页")
    expect(page.locator(".sources-brand")).to_have_text("漫读")
    expect(page.locator(".mobile-brand-label")).to_have_text("漫读")
    for view in VIEWS:
        if width < 768:
            page.locator("#continuity-views").click()
        nav = "#view-rail" if width >= 768 else "#view-bottom"
        page.locator(f'{nav} [data-view="{view}"]').click()
        expect(page.locator("body")).to_have_attribute("data-view", view)
        expect(page.locator("#refresh")).to_be_enabled()
        result["views"][view] = check_brand(page, ".rail-brand", theme)
        if view == "article":
            capture(page, output, prefix + "-home")
            icon_url = page.locator('link[rel="icon"]').get_attribute("href")
            manifest_url = page.locator('link[rel="manifest"]').get_attribute("href")
            manifest = context.request.get(base + manifest_url).json()
            assert manifest["name"] == manifest["short_name"] == "漫读"
            assert icon_url in [icon["src"] for icon in manifest["icons"]]
            apple_url = page.locator('link[rel="apple-touch-icon"]').get_attribute("href")
            assert apple_url in [icon["src"] for icon in manifest["icons"]]
            for url in (icon_url, apple_url, manifest_url):
                response = context.request.get(base + url)
                assert response.status == 200 and response.headers["cache-control"] == "no-store"
    # Article open/close updates the tab title through separate code paths.
    page.goto(base + "/reader?view=article")
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page).to_have_title(page.locator("#article-title").inner_text() + " · 漫读")
    page.locator("#back-to-list").click()
    expect(page).to_have_title("阅读 · 漫读")
    page.locator(".rail-account").click()
    guest_menu = page.locator("dialog.ac-menu[open]")
    expect(guest_menu).to_contain_text("公开阅读可以继续，登录后同步已读状态。")
    expect(guest_menu).not_to_contain_text("收藏")
    guest_menu.get_by_role("button", name="登录", exact=True).click()
    login_dialog = page.locator("dialog.account-dialog[open]")
    expect(login_dialog).to_be_visible()
    expect(login_dialog).to_contain_text("同步已读状态，在另一台设备继续阅读。")
    expect(login_dialog).not_to_contain_text("收藏")
    expect(page.get_by_role("dialog", name="登录漫读", exact=True)).to_be_visible()
    result["login"] = check_brand(page, "dialog.account-dialog[open] .ac-brand", theme)
    capture(page, output, prefix + "-login")
    page.get_by_role("button", name="关闭", exact=True).click()
    expect(page.locator("dialog.account-dialog[open]")).to_have_count(0)
    for path, text in (
        ("/reader/login", "登录漫读"),
        ("/reader/login?result=cancelled", "你还没有登录漫读，阅读位置已保留。"),
        ("/reader/login?result=not_allowlisted", "漫读目前仅接受受邀账号。你可以换用已受邀的账号，或继续公开阅读。"),
    ):
        page.goto(base + path)
        expect(page.get_by_text(text, exact=True)).to_be_visible()
        if path == "/reader/login":
            login_dialog = page.locator("dialog.account-dialog[open]")
            expect(login_dialog).to_contain_text("同步已读状态，在另一台设备继续阅读。")
            expect(login_dialog).not_to_contain_text("收藏")
        check_brand(page, "dialog.account-dialog[open] .ac-brand", theme)
        expect(page).to_have_title("阅读 · 漫读")
        page.get_by_role("button", name="关闭", exact=True).click()
    # The logout confirmation shares the same branded dialog shell.
    page.evaluate("""async () => {
      const url = document.querySelector('script[src*="/reader/assets/reader.js"]').src;
      (await import(url.replace('/reader.js?', '/account.js?'))).confirmLogout();
    }""")
    expect(page.get_by_role("dialog", name="退出漫读？", exact=True)).to_be_visible()
    check_brand(page, "dialog.account-dialog[open] .ac-brand", theme)
    page.get_by_role("button", name="取消", exact=True).click()
    # Exercise both in-reader settings and a standalone deep link.
    page.goto(base + "/reader/settings?emergency=1")
    expect(page.locator(".settings-brand")).to_be_visible()
    result["settings_guest"] = check_brand(page, ".settings-brand", theme)
    capture(page, output, prefix + "-settings-guest")
    page.locator(".settings-brand").click()
    expect(page.locator("#shell-root")).to_be_visible()
    result["settings_return"] = check_brand(page, ".rail-brand", theme)
    page.goto(base + "/reader/settings?emergency=1")
    expect(page.locator(".settings-brand")).to_have_text("漫读")
    expect(page).to_have_title("设置 · 漫读")
    capture(page, output, prefix + "-settings-login")
    context.set_extra_http_headers({"Authorization": "Bearer views-fixture-only"})
    page.goto(base + "/reader/settings")
    expect(page.locator(".settings-frame")).to_be_visible()
    result["settings_admin"] = check_brand(page, ".settings-brand", theme)
    capture(page, output, prefix + "-settings-admin")
    assert not errors, errors
    result["javascript_errors"] = errors
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"localhost", "127.0.0.1"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    result = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["chromium"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                result[key] = matrix(browser, args.base_url.rstrip("/"), output, width, theme)
                print(key + " passed", flush=True)
        browser.close()
    (output / "brand-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
