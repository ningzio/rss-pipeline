"""Book reading interactions in Chromium, using reader_audit_fixture.py only.

Start the fixture with .venv/bin/python tests/reader_audit_fixture.py --port 8848.
Run with the browser venv: python tests/browser_reader_book.py --base-url
http://127.0.0.1:8848 --artifacts /path/outside/the/repository.
"""

import argparse
import json
import re
from pathlib import Path

from browser_reader_audit import choose_workflow, load, no_overflow
from browser_reader_controls import BrowserErrors, close_reader, refresh
from browser_reader_design import contrast, targets
from playwright.sync_api import expect, sync_playwright


def choose(page, feed):
    choose_workflow(page, feed)


def refresh_feedback(page):
    # Refresh is a list action. Its background button is inert in the modal reader.
    expect(page.locator("#reader-layer")).to_be_hidden()
    for pattern, message in (("**/feeds/engineering.xml", "已保留可阅读的内容"),
                             ("**/reader/api/subscriptions", "已保留可阅读的内容")):
        anchor = page.locator(".entry").nth(3)
        before = anchor.bounding_box()["y"]
        requests = []

        def fail(route):
            requests.append(route.request.url)
            route.fulfill(status=503, body="fixture failure")

        page.route(pattern, fail)
        refresh(page)
        assert requests, pattern
        expect(page.locator("#feed-status")).to_be_visible()
        expect(page.locator("#feed-status")).to_contain_text(message)
        expect(page.locator("#feed-status")).to_contain_text("刷新重试")
        # The warning adds height; scroll anchoring keeps the same row in place.
        assert abs(anchor.bounding_box()["y"] - before) < 1
        page.unroute(pattern)
    refresh(page)
    expect(page.locator("#feed-status")).to_be_hidden()
    expect(page.locator("#continuity-refresh")).to_have_accessible_name("刷新订阅")


def focus_breakpoints(page):
    # Continuity always fills the viewport; its title and original-link tool never intersect.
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
        paper = page.locator(".reader-article").bounding_box()
        assert paper["width"] <= 720
        assert abs(paper["x"] + paper["width"] / 2 - width / 2) < 1
        expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", "true")
        targets(page, ["#original-link"])
        no_overflow(page)
    page.keyboard.press("k")
    page.keyboard.press("k")


def desktop_focus(page):
    choose(page, "engineering")
    rail = page.locator("#timeline-scroll")
    row = page.locator(".entry").first
    row.click()
    page.evaluate("document.fonts.ready")
    content = page.locator("#article-content")
    # RSS carries the original body; supplemental AI artifacts are separate.
    expect(content.locator(".content-label")).to_have_count(0)
    expect(content.locator("h2")).to_have_text("写入队列与背压")
    expect(content).not_to_contain_text("本次排障从写入队列开始")
    for selector in ("pre", "table"):
        block = content.locator(selector)
        assert block.evaluate("e => e.scrollWidth > e.clientWidth")
        block.evaluate("e => e.scrollLeft = 100")
        assert block.evaluate("e => e.scrollLeft") > 0
    page.evaluate("window.bookContent = document.querySelector('#article-content').firstChild")
    article = page.locator("#article-view")
    article.evaluate("e => e.scrollTop = 640")
    expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", "true")
    expect(page.locator("#shell-root")).to_have_js_property("inert", True)
    expect(page.locator("#workflow-navigation")).to_be_hidden()
    paper = page.locator(".reader-article").bounding_box()
    assert paper["width"] == 720, paper
    assert abs(paper["x"] + 360 - page.viewport_size["width"] / 2) < 1, paper
    theme_colors = []
    for theme in ("light", "dark", "light"):
        page.emulate_media(color_scheme=theme)
        theme_colors.append(page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor"))
        assert page.evaluate("bookContent === document.querySelector('#article-content').firstChild")
    assert theme_colors[0] == theme_colors[2] != theme_colors[1]
    assert article.evaluate("e => e.scrollTop") == 640
    page.wait_for_function("() => history.state.readTop === 640")
    page.reload()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(article).to_have_js_property("scrollTop", 640)
    close_reader(page)
    rail.evaluate("e => e.scrollTop = 420")
    before_key = row.get_attribute("data-entry")
    refresh_feedback(page)
    assert rail.evaluate("e => e.scrollTop") == 420
    expect(row).to_have_attribute("data-entry", before_key)
    expect(row).to_have_class(re.compile(r"\bread\b"))
    row.click()
    expect(article).to_have_js_property("scrollTop", 0)
    page.keyboard.press("j")
    expect(page.locator("#article-title")).to_have_text("Small tools, long lives")
    page.keyboard.press("k")
    expect(page.locator("#article-title")).to_contain_text("SQLite in production")
    page.reload()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", "true")
    focus_breakpoints(page)
    targets(page, ["#back-to-list", "#share-article", "#original-link"])
    no_overflow(page)
    close_reader(page)
    return {"720px_centered_modal": True, "refresh_keeps_list_identity_and_scroll": True,
            "system_theme_keeps_article_dom_and_scroll": True, "jk_in_reader": True,
            "reload_restores_reading_position": True, "responsive_original_link": True,
            "visible_refresh_success_and_failures": True}


def mobile_return(page):
    choose(page, "world")
    expect(page.locator("#toggle-workflows")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    expect(page.locator("#timeline-title")).to_contain_text("世界各地")
    no_overflow(page)
    choose(page, "*")
    row = page.locator(".entry").nth(18)
    row.scroll_into_view_if_needed()
    rail = page.locator("#timeline-scroll")
    position = rail.evaluate("e => e.scrollTop")
    assert position > 0
    row.click()
    expect(page.locator("#reader-layer")).to_have_attribute("aria-modal", "true")
    expect(page.locator("#shell-root")).to_have_js_property("inert", True)
    expect(page.locator("#back-to-list")).to_have_accessible_name(re.compile("返回"))
    close_reader(page)
    assert abs(rail.evaluate("e => e.scrollTop") - position) < 2
    expect(row).to_be_focused()
    refresh_feedback(page)
    assert abs(rail.evaluate("e => e.scrollTop") - position) < 2
    return {"subscription_disclosure": True, "long_workflow": True,
            "modal_reader": True, "list_scroll_after_return": True, "named_return_button": True,
            "visible_refresh_success_and_failures": True}


def photography_and_read_sync(page, context, base, output, label):
    load(page, base)
    choose(page, "photography")
    # Article lists omit thumbnails; the picture view owns image cards.
    expect(page.locator(".entry-thumbnail")).to_have_count(0)
    assert page.locator(".entry").filter(has_text="摄影师").locator("img").count() == 0
    page.locator(".entry").first.click()
    image = page.locator("#article-content img")
    image.scroll_into_view_if_needed()
    page.wait_for_function("() => document.querySelector('#article-content img').naturalWidth > 100")
    assert image.evaluate("e => Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)") < .01
    image.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    page.wait_for_function("() => document.querySelector('#lightbox-image').naturalWidth > 100")
    expect(page.locator("#lightbox-image")).to_be_visible()
    expect(page.locator("#lightbox-status")).to_be_hidden()
    page.screenshot(path=str(output / f"book-lightbox-{label}-loaded.png"))
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).to_be_hidden()
    expect(image).to_be_focused()
    load(page, base)
    unread = page.locator(".entry.unread").first
    key = unread.get_attribute("data-entry")
    # A loaded RSS list can precede the independent view-count response.
    expect(page.locator("#unread-summary")).to_have_text(re.compile(r"^\d+ 篇未读$"))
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
    return {"article_list_omits_thumbnails_and_avatars": True, "natural_image_ratio": True,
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
                errors = BrowserErrors(context, http=(("/feeds/engineering.xml", 503),
                    ("/reader/api/subscriptions", 503)))
                load(page, args.base_url)
                page.evaluate("document.fonts.ready")
                expected = "rgb(245, 245, 244)" if theme == "light" else "rgb(28, 30, 31)"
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
                browser_errors = errors.result()
                results.append({"viewport": width, "theme": theme, **result,
                                "min_contrast": min(c["ratio"] for c in text), **browser_errors})
                context.close()
        browser.close()
    (args.artifacts / "book-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
