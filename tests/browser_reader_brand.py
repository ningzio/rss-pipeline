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
    return {"pixels": pixels, "palette": tokens, "source": image.get_attribute("src")}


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
            assert icon_url in [icon["src"] for icon in manifest["icons"]]
            apple_url = page.locator('link[rel="apple-touch-icon"]').get_attribute("href")
            assert apple_url in [icon["src"] for icon in manifest["icons"]]
            for url in (icon_url, apple_url, manifest_url):
                response = context.request.get(base + url)
                assert response.status == 200 and response.headers["cache-control"] == "no-store"
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator(".rail-account").click()
    expect(page.locator("dialog.account-dialog[open]")).to_be_visible()
    result["login"] = check_brand(page, "dialog.account-dialog[open] .ac-brand", theme)
    capture(page, output, prefix + "-login")
    page.get_by_role("button", name="关闭", exact=True).click()
    expect(page.locator("dialog.account-dialog[open]")).to_have_count(0)
    # Exercise both in-reader settings and a standalone deep link.
    page.locator(".rail-settings").click()
    expect(page.locator(".settings-brand")).to_be_visible()
    result["settings_guest"] = check_brand(page, ".settings-brand", theme)
    capture(page, output, prefix + "-settings-guest")
    page.locator(".settings-brand").click()
    expect(page.locator("#shell-root")).to_be_visible()
    result["settings_return"] = check_brand(page, ".rail-brand", theme)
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
