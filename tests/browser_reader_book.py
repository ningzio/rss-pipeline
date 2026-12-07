"""Book reading interactions in Chromium, using reader_audit_fixture.py only.

Start the fixture with .venv/bin/python tests/reader_audit_fixture.py --port 8848.
Run with the browser venv: python tests/browser_reader_book.py --base-url
http://127.0.0.1:8848 --artifacts /path/outside/the/repository.
"""

import argparse
import json
import re
from pathlib import Path

from browser_reader_audit import load, no_overflow
from browser_reader_design import contrast, targets
from playwright.sync_api import expect, sync_playwright


def choose(page, feed):
    if page.locator("#toggle-workflows").is_visible():
        page.locator("#toggle-workflows").click()
    page.locator(f'[data-feed="{feed}"]').click()



def refresh_feedback(page):
    status = page.locator("#sync-status")
    article = page.locator("#article-view")
    desktop = page.viewport_size["width"] >= 768
    for pattern, message in (("**/feeds/engineering.xml", "部分订阅未能读取"),
                             ("**/reader/api/feeds", "工作流列表暂不可用")):
        before = article.evaluate("e => e.scrollTop") if desktop else page.evaluate("scrollY")
        page.route(pattern, lambda route: route.fulfill(status=503, body="fixture failure"))
        page.locator("#refresh").click()
        expect(page.locator("#refresh")).to_be_enabled()
        expect(status).to_be_visible()
        expect(status).to_contain_text(message)
        expect(status).to_contain_text("可点击刷新重试")
        after = article.evaluate("e => e.scrollTop") if desktop else page.evaluate("scrollY")
        assert before == after
        page.unroute(pattern)
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(status).to_be_visible()
    expect(status).to_contain_text("已更新")


def focus_breakpoints(page):
    # A long real feed title must never run underneath the original-link hitbox.
    page.locator("#back-to-list").click()
    choose(page, "engineering")
    page.locator(".entry").first.click()
    page.locator("#focus-article").click()
    page.keyboard.press("j")
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_contain_text("ReleaseNotesFor")
    for width in (768, 900, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 1000})
        title = page.locator("#article-title").bounding_box()
        source = page.locator("#original-link").bounding_box()
        intersects = (source["x"] < title["x"] + title["width"]
                      and source["x"] + source["width"] > title["x"]
                      and source["y"] < title["y"] + title["height"]
                      and source["y"] + source["height"] > title["y"])
        assert not intersects, (width, title, source)
        if width < 960:
            assert source["y"] > 930
        targets(page, ["#original-link"])
        no_overflow(page)
    page.keyboard.press("k")
    page.keyboard.press("k")

def desktop_focus(page):
    choose(page, "engineering")
    page.locator(".entry").first.click()
    page.evaluate("document.fonts.ready")
    content = page.locator("#article-content")
    expect(content.locator(".content-label")).to_have_text(["AI 摘要", "AI 翻译", "原文"])
    for selector in ("pre", "table"):
        block = content.locator(selector)
        assert block.evaluate("e => e.scrollWidth > e.clientWidth")
        block.evaluate("e => e.scrollLeft = 100")
        assert block.evaluate("e => e.scrollLeft") > 0
    page.evaluate("window.bookContent = document.querySelector('#article-content').firstChild")
    page.evaluate("window.bookRow = document.querySelector('.entry')")
    rail = page.locator("#timeline-scroll")
    rail.evaluate("e => e.scrollTop = 420")
    article = page.locator("#article-view")
    article.evaluate("e => e.scrollTop = 640")
    page.locator("#focus-article").click()
    expect(page.locator("body")).to_have_class("reading-active focus-mode")
    expect(page.locator("#timeline-view")).to_be_hidden()
    expect(page.locator("#workflow-navigation")).to_be_hidden()
    paper = page.locator(".reading-paper").bounding_box()
    assert paper["width"] == 660, paper
    assert abs(paper["x"] + 330 - page.viewport_size["width"] / 2) < 1, paper
    assert article.evaluate("e => e.scrollTop") > 0
    assert page.evaluate("bookContent === document.querySelector('#article-content').firstChild")
    refresh_feedback(page)
    before = article.evaluate("e => e.scrollTop")
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    assert article.evaluate("e => e.scrollTop") == before
    assert page.evaluate("bookContent === document.querySelector('#article-content').firstChild")
    theme_colors = []
    for theme in ("light", "dark", "light"):
        page.emulate_media(color_scheme=theme)
        theme_colors.append(page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor"))
        assert page.evaluate("bookContent === document.querySelector('#article-content').firstChild")
    assert theme_colors[0] == theme_colors[2] != theme_colors[1]
    no_overflow(page)
    targets(page, ["#back-to-list", "#share-article", "#refresh", "#next-article", "#original-link"])
    page.evaluate("window.bookRow = document.querySelector('.entry')")
    page.locator("#back-to-list").click()
    expect(page.locator("#timeline-view")).to_be_visible()
    assert rail.evaluate("e => e.scrollTop") == 420
    assert page.evaluate("bookRow === document.querySelector('.entry')")
    page.locator("#focus-article").click()
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text("Small tools, long lives")
    expect(page.locator("body")).to_have_class("reading-active focus-mode")
    assert article.evaluate("e => e.scrollTop") == 0
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_contain_text("SQLite in production")
    page.reload()
    expect(page.locator("body")).to_have_class("reading-active focus-mode")
    focus_breakpoints(page)
    page.locator("#back-to-list").click()
    return {"660px_centered": True, "refresh_keeps_dom_and_scroll": True,
            "focus_return_keeps_queue_dom_and_scroll": True,
            "system_theme_keeps_dom": True, "jk_in_focus": True, "focus_reload": True,
            "responsive_original_link": True,
            "visible_refresh_success_and_failures": True}


def mobile_return(page):
    toggle = page.locator("#toggle-workflows")
    expect(page.locator("#feed-filters")).to_be_hidden()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    page.locator('[data-feed="world"]').click()
    expect(toggle).to_be_focused()
    expect(page.locator("#feed-filters")).to_be_hidden()
    expect(page.locator("#workflow-label")).to_contain_text("世界各地")
    no_overflow(page)
    choose(page, "*")
    row = page.locator(".entry").nth(18)
    row.scroll_into_view_if_needed()
    position = page.evaluate("scrollY")
    row.click()
    expect(page.locator("#timeline-view")).to_be_hidden()
    page.locator("#next-article").click()
    expect(page.locator("#back-to-list")).to_have_accessible_name("返回目录")
    refresh_feedback(page)
    page.locator("#back-to-list").click()
    expect(page.locator("#timeline-view")).to_be_visible()
    assert abs(page.evaluate("scrollY") - position) < 2
    return {"subscription_disclosure_and_focus": True, "long_workflow": True,
            "single_pane": True, "list_scroll_after_next_and_back": True, "named_return_button": True,
            "visible_refresh_success_and_failures": True}


def photography_and_read_sync(page, context, base, output, label):
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(34)
    choose(page, "photography")
    expect(page.locator(".entry-thumbnail")).to_have_count(2)
    assert page.locator(".entry").filter(has_text="摄影师").locator("img").count() == 0
    page.locator(".entry").first.click()
    image = page.locator("#article-content img")
    image.scroll_into_view_if_needed()
    page.wait_for_function("document.querySelector('#article-content img').naturalWidth > 100")
    assert image.evaluate("e => Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)") < .01
    image.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    page.wait_for_function("document.querySelector('#lightbox-image').naturalWidth > 100")
    expect(page.locator("#lightbox-image")).to_be_visible()
    expect(page.locator("#lightbox-status")).to_be_hidden()
    page.screenshot(path=str(output / f"book-lightbox-{label}-loaded.png"))
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).to_be_hidden()
    expect(image).to_be_focused()
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(34)
    unread = page.locator(".entry.unread").first
    key = unread.get_attribute("data-entry")
    count = int(page.locator("#unread-summary").inner_text().split()[0])
    selector = ".entry[data-entry=" + json.dumps(key) + "]"
    second = context.new_page()
    load(second, base)
    second.locator(selector).click()
    expect(page.locator(selector)).to_have_class(re.compile(r"(?:^| )read(?: |$)"))
    expect(page.locator("#unread-summary")).to_have_text(f"{count - 1} 篇未读")
    second.close()
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry.unread")).to_have_count(0)
    expect(page.locator("#mark-workflow-read")).to_be_hidden()
    page.reload()
    expect(page.locator(".entry.read")).to_have_count(34)
    return {"photo_thumbnails_and_avatar_exclusion": True, "natural_image_ratio": True,
            "lightbox_escape_and_focus": True, "real_cross_tab_read_sync": True,
            "all_read_and_reload": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(viewport={"width": width, "height": height},
                                              color_scheme=theme, service_workers="block",
                                              reduced_motion="reduce", has_touch=width == 390)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                load(page, args.base_url)
                page.evaluate("document.fonts.ready")
                expected = "rgb(245, 241, 232)" if theme == "light" else "rgb(37, 40, 33)"
                assert page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor") == expected
                result = desktop_focus(page) if width == 1440 else mobile_return(page)
                if width == 1440:
                    page.emulate_media(color_scheme=theme)
                result.update(photography_and_read_sync(
                    page, context, args.base_url, args.artifacts, f"{width}-{theme}",
                ))
                text = contrast(page, [".entry-title", ".entry-excerpt", ".entry-origin"])
                assert min(c["ratio"] for c in text) >= 4.5, text
                no_overflow(page)
                assert not errors, errors
                results.append({"viewport": width, "theme": theme, **result,
                                "min_contrast": min(c["ratio"] for c in text), "page_errors": errors})
                context.close()
        browser.close()
    (args.artifacts / "book-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
