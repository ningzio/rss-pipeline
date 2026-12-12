"""Social preview line budgets in real Chromium, including fractional line heights.

Run against reader_views_fixture.py; artifacts must be outside the repository.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_social import feed_xml, install_routes, item, row
from browser_reader_social_review import choose
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]


def counts(context, entries):
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    views["social"] = {"total": len(entries), "unread": len(entries), "entries": [
        {"feed_id": "x-subscriptions", "guid": fixture_guid(entry["id"]), "read": False}
        for entry in entries]}
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))


def line_budget(browser, base, output, width, height, theme):
    context = browser.new_context(
        viewport={"width": width, "height": height}, color_scheme=theme,
        device_scale_factor=2, has_touch=width < 768, service_workers="block")
    install_routes(context, base)
    data = []
    for identity, count in (("six-lines", 6), ("seven-lines", 7)):
        # Media boundaries create separate text blocks without paragraph gaps.
        body = "".join(
            f'<p>Line {number} <a href="https://example.org/{number}">link</a></p>'
            f'<img src="{base}/fixtures/precision.svg?{number}" alt="分段配图">'
            for number in range(1, count + 1))
        data.append(item(identity, "[测试作者] 预览行数", body))
    counts(context, data)
    context.route("**/feeds/x-subscriptions.xml", lambda route: route.fulfill(
        content_type="application/rss+xml", body=feed_xml(data)))
    context.route("**/feeds/community.xml", lambda route: route.fulfill(
        content_type="application/rss+xml", body=feed_xml([])))
    context.route("**/fixtures/precision.svg?*", lambda route: route.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg" width="44" height="44">'
             '<rect width="44" height="44" fill="#38556b"/></svg>'))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    choose(page)
    expect(page.locator(".social-entry")).to_have_count(2)
    expect(page.locator("#refresh")).to_be_enabled()
    label = f"{width}-{theme}"
    measured = {}
    for identity, total in (("six-lines", 6), ("seven-lines", 7)):
        entry = row(page, identity)
        bodies = entry.locator(".social-body")
        expect(bodies).to_have_count(total)
        for number in range(6):
            expect(bodies.nth(number)).to_be_visible()
        more = entry.locator(".social-more")
        if total == 6:
            expect(more).to_be_hidden()
        else:
            expect(bodies.nth(6)).to_be_hidden()
            expect(bodies.nth(6).locator("a")).to_have_attribute("tabindex", "-1")
            expect(more).to_be_visible()
        measured[identity] = bodies.evaluate_all("""es=>es.map(e=>({
          text:e.textContent,hidden:e.hidden,height:e.getBoundingClientRect().height,
          clientHeight:e.clientHeight,lineHeight:getComputedStyle(e).lineHeight}))""")
        entry.screenshot(path=str(output / f"{label}-{identity}.png"), scale="css")
        entry.locator(".social-post-content").screenshot(
            path=str(output / f"{label}-{identity}-2x.png"), scale="device")
    # Re-clamp the same nodes after crossing the responsive line-height boundary.
    page.set_viewport_size({"width": 390 if width >= 768 else 1440, "height": height})
    for identity in ("six-lines", "seven-lines"):
        for body in row(page, identity).locator(".social-body").all()[:6]:
            expect(body).to_be_visible()
    expect(row(page, "six-lines").locator(".social-more")).to_be_hidden()
    expect(row(page, "seven-lines").locator(".social-more")).to_be_visible()
    # The complete post remains available through its ordinary reading entry.
    more = row(page, "seven-lines").locator(".social-more")
    more.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#article-content")).to_contain_text("Line 7")
    page.keyboard.press("Escape")
    assert not errors, errors
    context.close()
    return {"geometry": measured, "resize_reclamp": True, "full_post": True,
            "pageerrors": errors}



def media_stability(browser, base, output, width, height, theme):
    results = {}
    for label, dims, fail in (("landscape", (1200, 800), False),
                              ("portrait", (800, 1200), False),
                              ("small", (40, 20), False),
                              ("failure", (1200, 800), True),
                              ("partial", (1200, None), False),
                              ("invalid", (-1, 800), False)):
        context = browser.new_context(
            viewport={"width": width, "height": height}, color_scheme=theme,
            has_touch=width < 768, device_scale_factor=2, service_workers="block")
        install_routes(context, base)
        attrs = " ".join(f'{key}="{value}"' for key, value in zip(
            ("width", "height"), dims, strict=True) if value is not None)
        data = [item("media", "[测试作者] 媒体尺寸", '<p>媒体尺寸夹具。</p>'
                     f'<img src="{base}/fixtures/held.svg" {attrs} alt="尺寸配图">'),
                item("next", "[测试作者] 下一帖", "<p>后续帖子。</p>")]
        counts(context, data)
        for name, entries in (("x-subscriptions", data), ("community", [])):
            context.route(f"**/feeds/{name}.xml", lambda route, _request,
                          body=feed_xml(entries): route.fulfill(
                              content_type="application/rss+xml", body=body))
        held, errors, http = [], [], []
        context.route("**/fixtures/held.svg", lambda route: held.append(route))
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", lambda response: http.append(response.status)
                if response.status >= 400 else None)
        page.goto(base + "/reader")
        expect(page.locator("#refresh")).to_be_enabled()
        choose(page)
        expect(page.locator(".social-entry")).to_have_count(2)
        expect(page.locator("#refresh")).to_be_enabled()
        entry = row(page, "media")
        button = entry.locator(".social-image")
        expect(button).to_be_visible()
        button.scroll_into_view_if_needed()
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(20)
        assert held, "The visible preview must request its image before release"
        known = all(value is not None and value > 0 for value in dims)
        if not known:
            assert button.evaluate("e=>getComputedStyle(e).aspectRatio") == "auto"

        def geometry():
            return page.evaluate("""()=>{const s=document.querySelector('#timeline-scroll');
              return [...document.querySelectorAll('.social-entry,.social-image')].map(e=>({
                y:e.getBoundingClientRect().y+s.scrollTop,h:e.getBoundingClientRect().height,
                w:e.getBoundingClientRect().width}));}""")

        before = geometry()
        stem = f"{width}-{theme}-{label}"
        if label in {"landscape", "failure"}:
            page.screenshot(path=str(output / (stem + "-loading.png")), scale="css")
        natural_width = dims[0] if known else 1200
        natural_height = dims[1] if known else 800
        for route in held:
            route.fulfill(status=404 if fail else 200, content_type="image/svg+xml",
                          body="synthetic missing image" if fail else
                               f'<svg xmlns="http://www.w3.org/2000/svg" '
                               f'width="{natural_width}" height="{natural_height}">'
                               '<rect width="100%" height="100%" fill="#38556b"/></svg>')
        if fail:
            expect(entry.locator(".social-image-error")).to_be_visible()
            assert http == [404], http
        else:
            entry.locator(".social-image img").evaluate("e=>e.decode()")
        after = geometry()
        if known:
            assert before == after, {"before": before, "after": after}
        if label in {"landscape", "failure"}:
            page.screenshot(path=str(output / (stem + "-settled.png")), scale="css")
            button.screenshot(path=str(output / (stem + "-2x.png")), scale="device")
        if label == "landscape":
            button.click()
            expect(page.locator("#image-lightbox")).to_be_visible()
            page.keyboard.press("Escape")
            expect(button).to_be_focused()
        assert not errors, errors
        results[label] = {"before": before, "after": after, "known": known,
                          "pageerrors": errors, "http": http}
        context.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"localhost", "127.0.0.1"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results["chromium"] = browser.version
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                results[f"{width}-{theme}"] = line_budget(
                    browser, args.base_url, output, width, height, theme)
                results[f"{width}-{theme}"]["media_stability"] = media_stability(
                    browser, args.base_url, output, width, height, theme)
                print(f"Passed {width}-{theme}", flush=True)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
