"""Picture-view review regressions against an isolated reader fixture.

Run with --base-url http://127.0.0.1:<fixture-port> and --artifacts outside git.
The fixture is tests/reader_views_fixture.py; published subscriptions and images
are replaced with synthetic content. No production origin is allowed.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_continuity_media import choose, install
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def capture(page, output, name):
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    assert page.locator(".picture-list").evaluate("e=>e.scrollWidth <= e.clientWidth"), name


def metrics(page):
    return page.evaluate("""() => {
      const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      const style=e=>{const s=getComputedStyle(e);return {fontSize:s.fontSize,lineHeight:s.lineHeight,
        margin:s.margin,padding:s.padding,gap:s.gap,color:s.color,background:s.backgroundColor,
        border:s.border,borderRadius:s.borderRadius,boxShadow:s.boxShadow}};
      return {viewport:{w:innerWidth,h:innerHeight,dpr:devicePixelRatio},
        grid:{rect:rect(document.querySelector('.picture-list')),style:style(document.querySelector('.picture-list'))},
        cards:[...document.querySelectorAll('.picture-entry')].map(e=>({rect:rect(e),
          title:{rect:rect(e.querySelector('.picture-title')),style:style(e.querySelector('.picture-title'))},
          button:rect(e.querySelector('.picture-title button')),
          preview:{rect:rect(e.querySelector('.picture-preview')),style:style(e.querySelector('.picture-preview'))},
          meta:{rect:rect(e.querySelector('.picture-meta')),style:style(e.querySelector('.picture-meta'))}}))};
    }""")


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install(context, base, None, long_picture_title=True)
    errors, console_errors, expected_http = [], [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.on("response", lambda response: expected_http.append(response.url)
            if response.status == 404 and "/t160/mountain.webp" in response.url else None)
    page.goto(base + "/reader")
    choose(page, "picture")
    expect(page.locator(".picture-entry")).to_have_count(4)
    for image in page.locator(".picture-preview img").all():
        image.evaluate("e=>e.decode()")
    prefix = f"{width}-{theme}"
    heading = page.locator(".picture-title").first
    title_button = heading.get_by_role("button", name="查看图文：摄影日记 · mountain", exact=True)
    assert heading.evaluate("e=>getComputedStyle(e).fontSize") == heading.evaluate(
        "e=>getComputedStyle(e).getPropertyValue('--signal-type-base').trim()")
    expect(heading).to_have_css("line-height", "22.4px")
    assert title_button.bounding_box()["height"] >= 44
    # Removing redundant glyphs must leave explicit status and action names.
    label = page.locator(".picture-entry .read-label").first
    expect(label).to_have_text("未读")
    assert label.evaluate("e=>getComputedStyle(e,'::before').content") == "none"
    bulk = page.get_by_role("button", name="将当前结果标为已读", exact=True)
    expect(bulk.locator("svg")).to_have_count(0)
    assert bulk.bounding_box()["height"] >= 44
    page.locator(".picture-preview").first.focus()
    page.keyboard.press("Tab")
    expect(title_button).to_be_focused()
    capture(page, output, prefix + "-picture")
    credit = page.locator(".picture-credit").first
    expect(credit).to_have_text("林间来信 · 测试来源")
    expect(page.locator(".picture-meta .entry-time").first).to_be_visible()
    long_title = page.locator(".picture-title button").last
    expect(long_title).to_contain_text("雨后的城市边缘")
    assert long_title.evaluate("e=>e.scrollWidth <= e.clientWidth")
    geometry = metrics(page)
    page.keyboard.press("Enter")
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    expect(page.locator("#article-title")).to_have_text("摄影日记 · mountain")
    expect(page.locator("#original-link")).to_have_attribute("href", "https://x.com/fixture/status/0")
    context.route("https://x.com/fixture/status/0", lambda route: route.fulfill(
        content_type="text/html", body='<meta charset="utf-8"><h1>隔离原文入口</h1>'))
    with page.expect_popup() as popup:
        page.locator("#original-link").click()
    expect(popup.value.get_by_role("heading")).to_have_text("隔离原文入口")
    popup.value.close()
    page.go_back()
    expect(page.locator("#reader-layer[open]")).to_have_count(0)
    expect(label).to_have_text("已读")
    expect(label.locator("svg")).to_have_count(0)
    # Single picture: only the redundant count disappears; exit stays available.
    page.locator(".picture-preview").nth(1).click()
    expect(page.locator("#lightbox-image")).to_be_visible()
    expect(page.locator("#lightbox-position")).not_to_be_visible()
    expect(page.locator("#lightbox-navigation")).not_to_be_visible()
    expect(page.locator("#lightbox-close")).to_be_visible()
    expect(page.locator("#lightbox-title")).to_have_text("摄影日记 · coast")
    expect(page.locator(".picture-close-label")).to_be_visible()
    dialog = page.locator("#image-lightbox").bounding_box()
    assert dialog["width"] <= 940 and dialog["x"] >= 0
    image_box = page.locator("#lightbox-image").bounding_box()
    footer_box = page.locator(".lightbox-footer").bounding_box()
    assert image_box["y"] + image_box["height"] <= footer_box["y"]
    capture(page, output, prefix + "-single")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox[open]")).to_have_count(0)
    page.locator(".picture-preview").first.click()
    expect(page.locator("#lightbox-image")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("1 / 2")
    box = page.locator("#lightbox-image").bounding_box()
    capture(page, output, prefix + "-multi")
    page.mouse.move(width / 2, 440)
    page.mouse.wheel(0, 180)
    expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "0")
    expect(page.locator(".lightbox-footer")).to_have_css("opacity", "0")
    assert page.locator(".lightbox-toolbar").evaluate("e=>e.inert")
    assert page.locator("#lightbox-image").bounding_box() == box
    capture(page, output, prefix + "-hidden")
    page.keyboard.press("Tab")
    expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "1")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#lightbox-position")).to_have_text("2 / 2")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox[open]")).to_have_count(0)
    page.locator(".picture-preview").nth(3).click()
    long_dialog_title = page.locator("#lightbox-title")
    expect(long_dialog_title).to_contain_text("雨后的城市边缘")
    assert long_dialog_title.evaluate("e=>e.scrollWidth <= e.clientWidth")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox[open]")).to_have_count(0)
    # Failed original and thumbnail: status stays legible in both themes.
    failure_context = browser.new_context(
        viewport=page.viewport_size, color_scheme=theme, service_workers="block")
    install(failure_context, base, None)
    failure_context.route("**/t160/mountain.webp", lambda route: route.fulfill(status=404, body="missing"))
    failure_page = failure_context.new_page()
    failure_page.on("pageerror", lambda error: errors.append(str(error)))
    failure_page.on("console", lambda message: console_errors.append(message.text)
                    if message.type == "error" else None)
    failure_page.on("response", lambda response: expected_http.append(response.url)
                    if response.status == 404 and "/t160/mountain.webp" in response.url else None)
    failure_page.goto(base + "/reader")
    choose(failure_page, "picture")
    expect(failure_page.locator(".picture-error").first).to_be_visible()
    capture(failure_page, output, prefix + "-failed-thumbnail")
    failure_page.locator(".picture-preview").first.click()
    expect(failure_page.locator("#lightbox-status")).to_contain_text("图片暂时无法加载")
    expect(failure_page.locator("#lightbox-status")).to_be_visible()
    status_color = failure_page.locator("#lightbox-status").evaluate("e=>getComputedStyle(e).color")
    muted = failure_page.evaluate("""() => {
      const probe=document.createElement('span');
      probe.style.color=getComputedStyle(document.body).getPropertyValue('--signal-muted');
      document.body.append(probe);
      const color=getComputedStyle(probe).color;
      probe.remove();
      return color;
    }""")
    assert status_color == muted, status_color
    capture(failure_page, output, prefix + "-failed")
    failure_page.keyboard.press("ArrowRight")
    expect(failure_page.locator("#lightbox-image")).to_be_visible()
    failure_page.keyboard.press("Escape")
    failure_context.close()
    # Text-only batch action still marks the scoped queue and supports undo.
    read_before = page.locator(".picture-entry.read").count()
    bulk.click()
    expect(page.locator(".picture-entry.read")).to_have_count(4)
    expect(page.locator(".picture-entry .read-label", has_text="已读")).to_have_count(4)
    expect(page.locator(".picture-entry .read-label svg")).to_have_count(0)
    page.locator("#undo-read").click()
    expect(page.locator(".picture-entry.read")).to_have_count(read_before)
    # Single-image counts are omitted consistently when reusing the shared viewer.
    choose(page, "social")
    page.locator('[data-social-image="0"]').nth(2).click()
    expect(page.locator("#lightbox-position")).to_have_text("1 / 1")
    expect(page.locator("#lightbox-position")).not_to_be_visible()
    expect(page.locator("#image-lightbox")).to_have_attribute("data-entry-view", "social")
    expect(page.locator(".lightbox-toolbar")).to_have_css("border-bottom-width", "1px")
    expect(page.locator(".lightbox-footer")).to_have_css("border-top-width", "1px")
    page.keyboard.press("Escape")
    assert not errors, errors
    assert expected_http, "Failed-image regression must exercise an actual 404"
    assert len(console_errors) == len(expected_http), (console_errors, expected_http)
    context.close()
    return {"geometry": geometry, "status_color": status_color,
            "keyboard_text_entry_and_original": True, "single_and_multi_viewer": True,
            "chrome_image_geometry_unchanged": True, "cross_view_scope": True,
            "text_read_state_and_bulk_undo": True, "picture_viewer_without_rules": True,
            "page_errors": errors, "expected_http_errors": expected_http,
            "expected_console_errors": console_errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1440, 390, 320, 768):
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                results[key] = matrix(browser, args.base_url, output, width, theme)
                (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                print(key + " passed", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
