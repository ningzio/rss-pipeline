"""Social line budgets, media stability and responsive quotes in real Chromium.

Run against reader_views_fixture.py; artifacts must be outside the repository.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_social import feed_xml, install_routes, item, row
from browser_reader_today_filter import select_view
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]


def counts(context, entries, feed="x-subscriptions"):
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    views["social"] = {"total": len(entries), "unread": len(entries), "entries": [
        {"feed_id": feed, "guid": fixture_guid(entry["id"]), "read": False}
        for entry in entries]}
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))


def card_layout(browser, base, output, width, height, theme):
    context = browser.new_context(
        viewport={"width": width, "height": height}, color_scheme=theme,
        has_touch=width < 768, service_workers="block")
    install_routes(context, base)
    body = ('<p>清早的山间还笼罩着薄雾，太阳升起时，远处的雪峰和树影都渐渐清晰了。</p>'
            '<div class="rsshub-quote"><p class="rsshub-quote-author">同行者</p>'
            '<p>在这里停一停，听一会儿林间的鸟鸣。</p></div>'
            f'<img src="{base}/fixtures/mountain.jpg" width="1050" height="700" alt="山谷">')
    entries = [item("photo", "清晨从山谷出发，沿着林间小路向前走。", body,
                    author="旅人", link="https://example.org/photo"),
               item("no-link", "下一段路", "<p>午后穿过一片松林。</p>")]
    entries[1]["link"] = ""
    counts(context, entries, "community")
    for name, values in (("community", entries), ("x-subscriptions", [])):
        context.route(f"**/feeds/{name}.xml", lambda route, _request,
                      xml=feed_xml(values): route.fulfill(content_type="application/rss+xml", body=xml))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    select_view(page, "social")
    expect(page.locator(".social-entry")).to_have_count(2)
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    card = row(page, "photo", "community")
    card.locator(".social-media img").evaluate("img => img.decode()")
    mobile = width < 768
    for selector in (".social-title", ".social-body"):
        expect(card.locator(selector)).to_have_css("font-size", "15px" if mobile else "16px")
        expect(card.locator(selector)).to_have_css("font-weight", "400")
    boxes = {name: card.locator(".social-" + name).bounding_box()
             for name in ("title", "body", "quote", "media", "post-footer")}
    assert all(box["width"] == (330 if mobile else 774) for box in boxes.values()), boxes
    assert abs(boxes["title"]["height"] - (27 if mobile else 29.6)) < .02, boxes
    assert boxes["post-footer"]["height"] == 44, boxes
    for before, after, gap in (("title", "body", 9), ("body", "quote", 12),
                               ("quote", "media", 16), ("media", "post-footer", 15)):
        assert abs(boxes[after]["y"] - boxes[before]["y"] - boxes[before]["height"] - gap) < .02, boxes
    assert abs(card.bounding_box()["height"] - (520.92 if mobile else 550.16)) <= 8, boxes
    expect(row(page, "no-link", "community").locator(".social-post-link")).to_have_count(0)
    page.screenshot(path=output / f"{width}-{theme}-card.png")
    assert not errors, errors
    context.unroute_all(behavior="wait")
    context.close()
    return boxes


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
    select_view(page, "social")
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
    footer = row(page, "seven-lines").locator(".social-post-footer")
    original = footer.get_by_role("link", name="查看原帖")
    expect(original).to_have_attribute("rel", "noopener noreferrer")
    context.route("https://x.com/fixture/status/*", lambda route: route.fulfill(
        content_type="text/html", body="<title>Fixture original</title>"))
    with page.expect_popup() as popup:
        original.tap() if width < 768 else original.click()
    popup.value.wait_for_load_state()
    assert popup.value.url == "https://x.com/fixture/status/seven-lines"
    popup.value.close()
    expect(page.locator("#reader-layer")).to_be_hidden()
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
    context.unroute_all(behavior="wait")
    context.close()
    return {"geometry": measured, "resize_reclamp": True, "full_post": True,
            "pageerrors": errors}



def media_stability(browser, base, output, width, height, theme):
    results = {}
    for label, dims, natural, fail in (
        ("landscape", (1200, 800), (1200, 800), False),
        ("portrait", (800, 1200), (800, 1200), False),
        ("small", (40, 20), (40, 20), False),
        ("failure", (1200, 800), (1200, 800), True),
        ("partial", (1200, None), (1200, 800), False),
        ("invalid", (-1, 800), (1200, 800), False),
        ("unknown-landscape", (None, None), (1200, 800), False),
        ("unknown-portrait", (None, None), (800, 1200), False),
        ("unknown-small", (None, None), (40, 20), False),
        ("unknown-failure", (None, None), (1200, 800), True),
    ):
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
        select_view(page, "social")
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
        assert ("known-size" in button.get_attribute("class")) == known

        def geometry():
            return page.evaluate("""()=>{const s=document.querySelector('#timeline-scroll');
              return [...document.querySelectorAll('.social-entry,.social-image')].map(e=>({
                y:e.getBoundingClientRect().y+s.scrollTop,h:e.getBoundingClientRect().height,
                w:e.getBoundingClientRect().width}));}""")

        before = geometry()
        stem = f"{width}-{theme}-{label}"
        capture = label in {"landscape", "failure", "unknown-landscape", "unknown-failure"}
        if capture:
            page.screenshot(path=str(output / (stem + "-loading.png")), scale="css")
        natural_width, natural_height = natural
        # The lightbox may request the original again after preview decoding.
        image_data = (f'<svg xmlns="http://www.w3.org/2000/svg" '
                      f'width="{natural_width}" height="{natural_height}">'
                      '<rect width="100%" height="100%" fill="#38556b"/></svg>')

        def release(route):
            route.fulfill(status=404 if fail else 200, content_type="image/svg+xml",
                          body="synthetic missing image" if fail else image_data)

        context.route("**/fixtures/held.svg", release)
        for route in held:
            release(route)
        if fail:
            expect(entry.locator(".social-image-error")).to_be_visible()
            assert http == [404], http
        else:
            entry.locator(".social-image img").evaluate("e=>e.decode()")
        after = geometry()
        assert before == after, {"before": before, "after": after}
        # The preview occupies the same space before and after decoding.
        # Missing or invalid dimensions retain the uncropped 3:2 fallback.
        box = button.bounding_box()
        if known:
            expected_width, expected_height = (774, 208) if width >= 768 else (330, 178)
        else:
            expected_width = 540 if width >= 768 else 330
            expected_height = expected_width * 2 / 3
        assert abs(box["width"] - expected_width) < 0.02, box
        assert abs(box["height"] - expected_height) < 0.02, box
        fit = button.locator("img").evaluate("e=>getComputedStyle(e).objectFit")
        assert fit == ("cover" if known else "scale-down"), fit
        if capture:
            page.screenshot(path=str(output / (stem + "-settled.png")), scale="css")
            button.screenshot(path=str(output / (stem + "-2x.png")), scale="device")
        if label == "landscape":
            button.click()
            expect(page.locator("#image-lightbox")).to_be_visible()
            assert page.locator("#image-lightbox img").first.evaluate(
                "async img => { await img.decode(); return [img.naturalWidth, img.naturalHeight] }"
            ) == list(natural)
            page.keyboard.press("Escape")
            expect(button).to_be_focused()
        assert not errors, errors
        results[label] = {"before": before, "after": after, "known": known,
                          "pageerrors": errors, "http": http}
        context.unroute_all(behavior="wait")
        context.close()
    return results


def quote_layout(browser, base, output, width, height, theme):
    context = browser.new_context(
        viewport={"width": width, "height": height}, color_scheme=theme,
        has_touch=width < 768, device_scale_factor=2, service_workers="block")
    install_routes(context, base)
    long = "这是一段长引用，文字应当充分利用卡片宽度，媒体在手机上放到文字下方。" * 12
    long += "引用末尾标记"
    data = []
    for kind, media in (
        ("video", f'<video poster="{base}/fixtures/mountain.jpg"></video>'),
        ("image", f'<img src="{base}/fixtures/quote-portrait.svg" '
                  'width="800" height="1200" alt="引用竖图">'),
    ):
        data.append(item(f"quote-{kind}", "[测试作者] 引用卡",
                         '<div class="rsshub-quote"><p class="rsshub-quote-author">引用作者</p>'
                         f'<p>{long}</p>{media}</div>'))
    data.append(item("video", "[测试作者] 视频封面",
                     f'<video poster="{base}/fixtures/mountain.jpg"></video>'))
    counts(context, data)
    for name, entries in (("x-subscriptions", data), ("community", [])):
        context.route(f"**/feeds/{name}.xml", lambda route, _request,
                      body=feed_xml(entries): route.fulfill(
                          content_type="application/rss+xml", body=body))
    context.route("**/fixtures/quote-portrait.svg", lambda route: route.fulfill(
        content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" '
        'width="800" height="1200"><rect width="800" height="1200" fill="#38556b"/></svg>'))
    # Verify the real popup destination without depending on a third-party site.
    context.route("https://x.com/fixture/status/*", lambda route: route.fulfill(
        content_type="text/html", body="<title>Synthetic original post</title>"))
    page = context.new_page()
    errors, console, http = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console.append(message.text) if message.type == "error" else None)
    page.on("response", lambda response: http.append(response.status) if response.status >= 400 else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    select_view(page, "social")
    expect(page.locator(".social-entry")).to_have_count(len(data))
    # Other source workers can still replace the timeline after the first
    # social feed arrives. Measure only after the whole refresh has finished.
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    measured = {}
    for kind in ("video", "image"):
        entry = row(page, "quote-" + kind)
        quote = entry.locator(".social-quote")
        quote.scroll_into_view_if_needed()
        quote.locator("img").evaluate("e=>e.decode()")
        parts = quote.locator(
            ".social-quote-layout,.social-quote-copy,.social-quote-body,"
            ".social-quote-layout > .social-cover,.social-quote-layout > .social-image,"
            ".social-quote-layout img").evaluate_all("""es=>es.map(e=>({
              cls:e.className,tag:e.tagName,rect:e.getBoundingClientRect().toJSON(),
              fit:getComputedStyle(e).objectFit,scroll:e.scrollHeight,
              natural:e.tagName==='IMG'?[e.naturalWidth,e.naturalHeight]:null}))""")
        layout, copy, body, media, image = parts
        if width < 768:
            assert abs(copy["rect"]["width"] - layout["rect"]["width"]) < 0.02, parts
            assert abs(copy["rect"]["x"] - layout["rect"]["x"]) < 0.02, parts
            assert media["rect"]["top"] >= copy["rect"]["bottom"] + 9.9, parts
            assert 44 <= image["rect"]["height"] <= 180, parts
            assert image["fit"] == "scale-down", parts
            if width == 390:
                assert copy["rect"]["width"] == 304, parts
        else:
            assert abs(copy["rect"]["width"] - (layout["rect"]["width"] - 102)) < 0.02, parts
            assert media["rect"]["top"] == copy["rect"]["top"], parts
            assert (image["rect"]["width"], image["rect"]["height"]) == (86, 108), parts
        assert body["scroll"] > body["rect"]["height"], parts
        more = quote.locator(".social-more-quote")
        expect(more).to_be_visible()
        stem = f"{width}-{theme}-quote-{kind}"
        page.screenshot(path=str(output / (stem + ".png")), scale="css")
        quote.screenshot(path=str(output / (stem + "-2x.png")), scale="device")
        more.tap() if width < 768 else more.click()
        expect(page.locator("#reader-layer")).to_be_visible()
        expect(page.locator("#article-content .social-reader-quote")).to_contain_text("引用末尾标记")
        page.keyboard.press("Escape")
        expect(page.locator("#reader-layer")).to_be_hidden()
        if kind == "image":
            image_button = quote.locator(".social-image")
            image_button.tap() if width < 768 else image_button.click()
            expect(page.locator("#image-lightbox")).to_be_visible()
            page.keyboard.press("Escape")
            expect(image_button).to_be_focused()
        measured[kind] = parts
    cover_radii = {}
    for identity, selector in (("quote-video", ".social-poster-link"), ("video", ".social-cover")):
        link = row(page, identity).locator(selector)
        expect(link.locator(".social-cover-caption")).to_have_text("前往原文")
        expect(link).to_have_attribute("aria-label", "视频封面，前往原文（新窗口）")
        expect(link).to_have_attribute("rel", "noopener noreferrer")
        cover = (row(page, identity).locator(".social-quote-layout > .social-cover")
                 if identity == "quote-video" else link)
        cover_image = cover.locator("img")
        cover.scroll_into_view_if_needed()
        cover_image.evaluate("e=>e.decode()")
        expect(cover_image).to_have_css("border-radius", "6px")
        cover_radii[identity] = cover_image.evaluate("""e=>({
          radius:getComputedStyle(e).borderRadius,
          natural:[e.naturalWidth,e.naturalHeight],
          rect:e.getBoundingClientRect().toJSON()
        })""")
        stem = f"{width}-{theme}-social-cover-{identity}"
        page.screenshot(path=str(output / f"{stem}.png"), scale="css")
        cover.screenshot(path=str(output / f"{stem}-detail2x.png"), scale="device")
        with page.expect_popup() as popup:
            link.tap() if width < 768 else link.click()
        popup.value.wait_for_load_state()
        assert popup.value.url == "https://x.com/fixture/status/" + identity
        popup.value.close()
        expect(page.locator("#reader-layer")).to_be_hidden()
    assert not errors and not console and not http, (errors, console, http)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    context.unroute_all(behavior="wait")
    context.close()
    return {"geometry": measured, "cover_radii": cover_radii,
            "expand": True, "original_popups": True,
            "image_lightbox": True, "pageerrors": errors, "consoleerrors": console, "http": http}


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
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("light", "dark"):
                results[f"{width}-{theme}"] = line_budget(
                    browser, args.base_url, output, width, height, theme)
                results[f"{width}-{theme}"]["card"] = card_layout(
                    browser, args.base_url, output, width, height, theme)
                results[f"{width}-{theme}"]["media_stability"] = media_stability(
                    browser, args.base_url, output, width, height, theme)
                results[f"{width}-{theme}"]["quote_layout"] = quote_layout(
                    browser, args.base_url, output, width, height, theme)
                print(f"Passed {width}-{theme}", flush=True)
        for width, theme in ((320, "light"), (767, "dark"), (768, "light")):
            results[f"{width}-{theme}-quote"] = quote_layout(
                browser, args.base_url, output, width, 900, theme)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
