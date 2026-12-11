"""UI Notes media regressions: source bounds and known image dimensions.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
All subscriptions, counts, text, images and players are isolated fixtures.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from browser_reader_design import contrast
from browser_reader_social import install_routes, row
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
LONG_SOURCE = "SourceWithoutBreak" + "LongSourceName0123456789" * 8
LONG_TITLE = "UnbrokenTitle0123456789" * 4
DIMENSIONS = ('width="1200" height="800"', "", 'width="0" height="800"',
              'width="1200" height="-1"')


def install(context, base, view, held):
    key = "media-notes-" + view
    count = len(DIMENSIONS) if view == "picture" else 2
    subscriptions = [{"id": key, "workflow_id": key, "view": view, "title": LONG_SOURCE,
                      "url": base + "/feeds/" + key + ".xml", "status": "ready"}]
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(
        json={"subscriptions": subscriptions}))
    views = {v: {"total": 0, "unread": 0, "entries": []}
             for v in ("article", "social", "picture", "video", "notification", "podcast")}
    views[view] = {"total": count, "unread": count, "entries": [
        {"feed_id": key, "guid": guid(key + str(i)), "read": False} for i in range(count)]}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(
        json={"subject": None, "views": views}))
    items = []
    for index in range(count):
        body = ('<p>合成媒体正文，来源全文应保留在内容列内。</p>'
                f'<img {DIMENSIONS[index]} src="{base}/media-notes/image.jpg" alt="合成山景">')
        player = ('<media:player url="https://www.youtube.com/embed/'
                  'aqz-KE-bpKQ?autoplay=0&amp;playsinline=1"/>') if view == "video" else ""
        items.append(f'<item><guid>{guid(key + str(index))}</guid><title>{LONG_TITLE}</title>'
                     '<link>https://example.org/media-fixture</link>'
                     '<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>'
                     f'<source id="fixture">{LONG_SOURCE}</source>'
                     f'<description>{escape(body)}</description>{player}</item>')
    xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
           '<channel><title>Isolated media fixture</title>' + "".join(items) + '</channel></rss>')
    context.route("**/feeds/" + key + ".xml", lambda r: r.fulfill(
        content_type="application/rss+xml", body=xml))
    context.route("**/media-notes/image.jpg", lambda r: held.append(r))


def geometry(page, view):
    return page.locator("." + view + "-entry").evaluate_all("""rows => rows.map(row => {
      const box=e=>e.getBoundingClientRect().toJSON();
      const meta=row.querySelector('.picture-meta,.video-list-meta');
      return {row:box(row),meta:{box:box(meta),scrollWidth:meta.scrollWidth,
        clientWidth:meta.clientWidth,text:meta.textContent,
        overflowWrap:getComputedStyle(meta).overflowWrap},
        title:box(row.querySelector('.picture-title,.video-list-title'))};
    })""")


def unread_filter(page, output, label):
    page.locator('[data-read-filter="unread"]').click()
    page.locator(".picture-title button").first.click()
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    page.locator("#back-to-list").click()
    expect(page.locator(".picture-entry")).to_have_count(3)
    expect(page.locator(".picture-entry.read")).to_have_count(0)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".picture-entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("没有未读图文")
    expect(page.locator("#empty-action")).to_have_text("查看全部图文")
    page.screenshot(path=str(output / (label + "-unread-empty.png")))
    page.locator("#undo-read").click()
    expect(page.locator(".picture-entry")).to_have_count(3)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".picture-entry")).to_have_count(0)
    page.locator("#empty-action").click()
    expect(page.locator(".picture-entry")).to_have_count(4)
    expect(page.locator(".picture-entry.read")).to_have_count(4)
    page.screenshot(path=str(output / (label + "-all-read.png")))
    page.reload()
    expect(page.locator(".picture-entry.read")).to_have_count(4)
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator("#empty-title")).to_have_text("没有未读图文")
    page.locator("#empty-action").click()
    expect(page.locator(".picture-entry")).to_have_count(4)
    return {"read_removed": True, "bulk_undo": True, "empty_recovery": True,
            "reload_persistence": True}


def matrix(browser, base, output, width, theme, view):
    context = browser.new_context(viewport={"width": width, "height": 1000 if width >= 768 else 844},
                                  color_scheme=theme, has_touch=width < 768, service_workers="block")
    held, errors, console_errors = [], [], []
    install(context, base, view, held)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader", wait_until="domcontentloaded")
    choose(page, view)
    expect(page.locator("." + view + "-entry")).to_have_count(4 if view == "picture" else 2)
    page.evaluate("document.fonts.ready")
    label = f"{view}-{width}-{theme}"
    before = geometry(page, view)
    page.screenshot(path=str(output / (label + "-loading.png")))
    for route in held:
        route.fulfill(path=str(ROOT / "tests/fixtures/reader-mountain.jpg"),
                      content_type="image/jpeg")
    # Later lazy images must also complete when ordinary scrolling reveals them.
    context.unroute("**/media-notes/image.jpg")
    context.route("**/media-notes/image.jpg", lambda r: r.fulfill(
        path=str(ROOT / "tests/fixtures/reader-mountain.jpg"), content_type="image/jpeg"))
    if view == "picture":
        for image in page.locator(".picture-preview img").all():
            image.scroll_into_view_if_needed()
            image.evaluate("e=>e.decode()")
        page.locator(".picture-preview").first.scroll_into_view_if_needed()
    after = geometry(page, view)
    page.screenshot(path=str(output / (label + "-loaded.png")))
    result = {"before": before, "after": after, "javascript_errors": errors,
              "console_errors": console_errors}
    (output / (label + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2))
    for entry in after:
        assert entry["meta"]["scrollWidth"] <= entry["meta"]["clientWidth"] + 1, entry
        assert LONG_SOURCE in entry["meta"]["text"], entry
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if view == "picture":
        image = page.locator(".picture-preview img").first
        expect(image).to_have_attribute("width", "1200")
        expect(image).to_have_attribute("height", "800")
        # Known, missing and invalid dimensions must all reserve a stable stage.
        # Compare local offsets because scrolling lazy rows changes viewport positions.
        result["title_shifts"] = [
            (new["title"]["y"] - new["row"]["y"]) - (old["title"]["y"] - old["row"]["y"])
            for old, new in zip(before, after, strict=True)]
        assert all(abs(shift) < .1 for shift in result["title_shifts"]), result["title_shifts"]
        for image in page.locator(".picture-preview img").all()[1:]:
            assert image.get_attribute("width") is None
            assert image.get_attribute("height") is None
            box = image.bounding_box()
            assert abs(box["width"] / box["height"] - 1.5) < .02, box
        result["unread"] = unread_filter(page, output, label)
    assert not errors, errors
    assert not console_errors, console_errors
    context.close()
    return result


def social_status(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 1000 if width >= 768 else 844},
                                  color_scheme=theme, has_touch=width < 768, service_workers="block")
    install_routes(context, base)
    errors, console_errors, expected_http = [], [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.on("response", lambda response: expected_http.append(response.url)
            if response.status == 404 and "/fixtures/missing.jpg" in response.url else None)
    page.goto(base + "/reader")
    choose(page, "social")
    trigger = row(page, "broken", "community").locator(".social-image")
    trigger.click()
    expect(page.locator("#lightbox-status")).to_contain_text("图片暂时无法加载")
    measured = contrast(page, ["#lightbox-status"])
    page.screenshot(path=str(output / f"social-{width}-{theme}-image-failure.png"))
    assert measured[0]["ratio"] >= 4.5, measured
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    assert not errors, errors
    assert expected_http
    assert len(console_errors) == len(expected_http), (console_errors, expected_http)
    context.close()
    return {"contrast": measured, "javascript_errors": errors,
            "expected_http": expected_http, "expected_console_errors": console_errors,
            "return_focus": True}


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
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                for view in ("picture", "video"):
                    label = f"{view}-{width}-{theme}"
                    results[label] = matrix(browser, args.base_url, output, width, theme, view)
                    print(label + " passed", flush=True)
                label = f"social-{width}-{theme}"
                results[label] = social_status(browser, args.base_url, output, width, theme)
                print(label + " passed", flush=True)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
