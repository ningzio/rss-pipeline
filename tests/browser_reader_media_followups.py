"""T-408 F05–F09 approved followups in real Chromium, using synthetic feeds.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
No upstream media, credentials or production data are accessed.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")
# Include naturally tall/wide images, partial/invalid dimensions and a true failure.
PHOTOS = ((1200, 900, 'width="1200" height="900"'), (640, 960, ""),
          (1600, 600, 'width="1600"'), (960, 640, 'width="0" height="-1"'),
          (0, 0, ""))
VIDEO_SOURCES = ("B 站", "哔哩哔哩 · 合成频道", "bilibili 合成频道", "yOuTuBe 合成频道",
                 "独立影像工作室", "视频直链")


def install(context, base, held=None):
    subscriptions, counts = [], {}
    for view in VIEWS:
        key = "followup-" + view
        count = 5 if view == "picture" else len(VIDEO_SOURCES) if view == "video" else 3
        subscriptions.append({"id": key, "workflow_id": key, "title": "合成来源",
                              "view": view, "status": "ready",
                              "url": base + "/feeds/" + key + ".xml"})
        counts[view] = {"total": count, "unread": count, "entries": [
            {"feed_id": key, "guid": guid(key + str(i)), "read": False}
            for i in range(count)]}
        items = []
        for index in range(count):
            body = "<p>合成媒体正文与来源，验证阅读和筛选。</p>"
            media, source = "", "合成来源"
            if view == "picture":
                body += (f'<img {PHOTOS[index][2]} src="{base}/followup/{index}.jpg" '
                         'alt="合成照片">')
            if view == "social" and index < 2:
                body += f'<img src="{base}/followup/0.jpg" alt="社媒配图">'
                if index == 1:
                    body += f'<img src="{base}/followup/1.jpg" alt="第二张图">'
            if view == "video":
                source = VIDEO_SOURCES[index]
                media = f'<media:thumbnail url="{base}/followup/0.jpg"/>'
                if index < 3:
                    media += ('<media:player url="https://player.bilibili.com/player.html?'
                              'bvid=BV1xx411c7mD&amp;autoplay=0"/>')
                elif index < 5:
                    media += ('<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ?'
                              'autoplay=0&amp;playsinline=1"/>')
                elif index == 5:
                    media += f'<enclosure url="{base}/followup/video.mp4" type="video/mp4"/>'
            # Deliberately retain a platform in the original title: never rewrite RSS text.
            title = f"YouTube 原始标题 {index}" if view == "video" else f"合成条目 {index}"
            items.append(f'<item><guid>{guid(key + str(index))}</guid><title>{title}</title>'
                         '<link>https://fixtures.example.org/original</link>'
                         f'<pubDate>Fri, 11 Dec 2026 10:{50 - index:02}:00 GMT</pubDate>'
                         f'<source id="fixture">{escape(source)}</source>'
                         f'<description>{escape(body)}</description>{media}</item>')
        xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
               '<channel><title>合成媒体</title>' + "".join(items) + '</channel></rss>')
        context.route("**/feeds/" + key + ".xml", lambda route, request, xml=xml: route.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(
        json={"subscriptions": subscriptions}))
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(
        json={"subject": None, "views": counts}))

    def photo(route):
        if held is not None:
            held.append(route)
        else:
            fulfill_photo(route)

    context.route("**/followup/*.jpg", photo)
    context.route("https://player.bilibili.com/**", lambda r: r.fulfill(
        content_type="text/html", body="<p>Isolated player fixture</p>"))
    context.route("https://www.youtube.com/embed/**", lambda r: r.fulfill(
        content_type="text/html", body="<p>Isolated player fixture</p>"))


def fulfill_photo(route):
    index = int(urlparse(route.request.url).path.rsplit("/", 1)[-1].split(".")[0])
    width, height, _ = PHOTOS[index]
    if not width:
        route.fulfill(status=404, body="synthetic missing image")
    else:
        route.fulfill(content_type="image/svg+xml", body=(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
            f'<rect width="{width}" height="{height}" fill="#606f67"/>'
            f'<circle cx="{width / 2}" cy="{height / 2}" r="{width / 4}" fill="#ced7cf"/>'
            '</svg>'))


def photo_geometry(page):
    return page.locator(".picture-entry").evaluate_all("""rows=>rows.map(row=>{
      const stage=row.querySelector('.picture-preview'), image=stage.querySelector('img');
      const box=stage.getBoundingClientRect(), title=row.querySelector('.picture-title');
      return {width:box.width,height:box.height,
        titleOffset:title.getBoundingClientRect().top-row.getBoundingClientRect().top,
        objectFit:getComputedStyle(image).objectFit,natural:[image.naturalWidth,image.naturalHeight],
        error:!!stage.querySelector('.picture-error')};
    })""")


def picture_stability(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 1000 if width > 768 else 844},
                                  color_scheme=theme, has_touch=width < 768, service_workers="block")
    held, errors, console, http_errors = [], [], [], []
    install(context, base, held)
    page = context.new_page()
    watch(page, errors, console, http_errors)
    page.goto(base + "/reader", wait_until="domcontentloaded")
    choose(page, "picture")
    expect(page.locator(".picture-entry")).to_have_count(5)
    page.evaluate("document.fonts.ready")
    before = photo_geometry(page)
    label = f"picture-{width}-{theme}"
    page.screenshot(path=str(output / (label + "-loading.png")))
    # Replace the hold route before releasing requests triggered by lazy scrolling.
    context.unroute("**/followup/*.jpg")
    context.route("**/followup/*.jpg", fulfill_photo)
    for route in held:
        fulfill_photo(route)
    for stage in page.locator(".picture-preview").all():
        stage.scroll_into_view_if_needed()
        image = stage.locator("img")
        if image.get_attribute("src").endswith("/4.jpg"):
            expect(stage.locator(".picture-error")).to_be_visible()
        else:
            image.evaluate("e=>e.decode()")
    after = photo_geometry(page)
    shifts = [new["titleOffset"] - old["titleOffset"]
              for old, new in zip(before, after, strict=True)]
    assert all(abs(shift) < .1 for shift in shifts), shifts
    for stages in (before, after):
        for index, stage in enumerate(stages):
            ratio = 4 / 3 if index == 0 else 1.5
            assert abs(stage["width"] / stage["height"] - ratio) < .01, stage
    assert after[1]["natural"] == [640, 960]
    assert after[2]["natural"] == [1600, 600]
    assert all(stage["objectFit"] == "contain" for stage in after[1:])
    assert after[4]["error"]
    page.screenshot(path=str(output / (label + "-failed-thumbnail.png")))
    page.locator(".picture-preview").first.scroll_into_view_if_needed()
    page.screenshot(path=str(output / (label + "-loaded.png")))
    # A portrait thumbnail fits a stable box; opening it retains the full natural image.
    trigger = page.locator(".picture-preview").nth(1)
    trigger.click()
    expect(page.locator("#lightbox-image")).to_be_visible()
    page.locator("#lightbox-image").evaluate("e=>e.decode()")
    assert page.locator("#lightbox-image").evaluate("e=>e.naturalWidth/e.naturalHeight") == 2 / 3
    expect(page.locator("#lightbox-position")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    assert not errors, errors
    assert http_errors and len(console) == len(http_errors), (console, http_errors)
    context.close()
    return {"before": before, "after": after, "title_shifts": shifts,
            "viewport": {"width": width, "height": 1000 if width > 768 else 844},
            "page_errors": errors, "expected_404": http_errors, "expected_console": console}


def watch(page, errors, console, http_errors):
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    page.on("response", lambda r: http_errors.append(r.url)
            if r.status >= 400 else None)


def filter_state(page):
    return page.locator("[data-read-filter]").evaluate_all("""buttons=>buttons.map(b=>({
      value:b.dataset.readFilter,checked:b.getAttribute('aria-checked'),tabIndex:b.tabIndex,
      focused:document.activeElement===b,fontWeight:getComputedStyle(b).fontWeight
    }))""")


def keyboard_filter(page, total):
    all_items = page.get_by_role("radio", name="全部", exact=True)
    unread = page.get_by_role("radio", name="未读", exact=True)
    expect(page.get_by_role("radiogroup", name="条目状态")).to_be_visible()
    page.locator("#toggle-workflows").focus()
    page.keyboard.press("Tab")
    expect(all_items).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#mark-workflow-read")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(all_items).to_be_focused()
    states = {}
    for key, selected in (("ArrowRight", "unread"), ("ArrowRight", "all"),
                          ("ArrowLeft", "unread"), ("Home", "all"), ("End", "unread"),
                          ("ArrowDown", "all"), ("ArrowUp", "unread"),
                          ("Space", "unread"), ("Enter", "unread")):
        page.keyboard.press(key)
        button = unread if selected == "unread" else all_items
        expect(button).to_be_focused()
        expect(button).to_be_checked()
        expect(page.locator(".entry")).to_have_count(total - (selected == "unread"))
        measured = filter_state(page)
        assert sum(b["tabIndex"] == 0 for b in measured) == 1, measured
        assert next(b for b in measured if b["checked"] == "true")["fontWeight"] == "600"
        states[str(len(states)) + "-" + key] = measured
    page.keyboard.press("Tab")
    expect(page.locator("#mark-workflow-read")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(unread).to_be_focused()
    all_items.click()
    expect(all_items).to_be_checked()
    expect(unread).to_have_attribute("tabindex", "-1")
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry.read")).to_have_count(total)
    all_items.focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator(".entry")).to_have_count(0)
    expect(unread).to_be_focused()
    expect(page.locator("#empty-action")).to_be_visible()
    page.locator("#empty-action").click()
    expect(all_items).to_be_checked()
    expect(all_items).to_have_attribute("tabindex", "0")
    expect(page.locator(".entry")).to_have_count(total)
    return states


def social_viewer(page, output, label):
    single = page.locator(".social-entry").nth(0).locator(".social-image")
    single.click()
    expect(page.locator("#lightbox-image")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_be_hidden()
    expect(page.locator("#lightbox-navigation")).to_be_hidden()
    expect(page.locator("#lightbox-close")).to_be_visible()
    page.screenshot(path=str(output / (label + "-single.png")))
    page.keyboard.press("Escape")
    expect(single).to_be_focused()
    multi = page.locator(".social-entry").nth(1).locator(".social-image").first
    multi.click()
    expect(page.locator("#lightbox-position")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("1 / 2")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#lightbox-position")).to_have_text("2 / 2")
    page.screenshot(path=str(output / (label + "-multi.png")))
    page.keyboard.press("Escape")
    expect(multi).to_be_focused()


def video_labels(page):
    rows = page.locator(".video-entry")
    expect(rows.locator(".video-provider")).to_have_count(0)
    result = []
    for index, source in enumerate(VIDEO_SOURCES):
        row = rows.nth(index)
        meta = row.locator(".video-list-meta")
        text = meta.evaluate("e=>e.firstChild.textContent")
        assert text == source + (" · YouTube" if index == 4 else "")
        expect(row.locator(".video-list-title")).to_have_text(f"YouTube 原始标题 {index}")
        result.append(text)
    rows.nth(0).locator(".video-preview").click()
    expect(page.locator(".video-inline iframe")).to_be_visible()
    expect(rows.nth(0).locator(".video-original")).to_be_visible()
    page.get_by_role("button", name="收起播放器", exact=True).click()
    expect(rows.nth(0).locator(".video-preview")).to_be_focused()
    return result


def shared_matrix(browser, base, output, width, theme, view):
    context = browser.new_context(viewport={"width": width, "height": 1000 if width > 768 else 844},
                                  color_scheme=theme, has_touch=width < 768, service_workers="block")
    install(context, base)
    errors, console, http_errors = [], [], []
    page = context.new_page()
    watch(page, errors, console, http_errors)
    page.goto(base + "/reader")
    choose(page, view)
    if view == "podcast":
        expect(page.locator(".entry-filters")).to_be_hidden()
        context.close()
        return {"filter_intentionally_hidden": True, "page_errors": errors}
    total = 5 if view == "picture" else len(VIDEO_SOURCES) if view == "video" else 3
    expect(page.locator(".entry")).to_have_count(total)
    page.evaluate("document.fonts.ready")
    result = {"viewport": page.evaluate("""()=>({width:innerWidth,height:innerHeight,
              dpr:devicePixelRatio,coarsePointer:matchMedia('(pointer:coarse)').matches})""")}
    if view in {"social", "video"}:
        borders = page.locator(".entry").evaluate_all(
            "es=>es.map(e=>getComputedStyle(e).borderBottomWidth)")
        assert all(b == "0px" for b in borders), borders
        expect(page.locator(".header-bottom")).to_have_css("border-bottom-width", "1px")
        result["item_borders"] = borders
        page.screenshot(path=str(output / f"{view}-{width}-{theme}-list.png"))
        if view == "video":
            result["metadata"] = video_labels(page)
    # Mark one entry read via the visible reader, so filtering changes actual results.
    if view in {"picture", "video"}:
        page.locator(f".{view}-title button,.video-list-title button").first.click()
    else:
        page.locator(".entry").first.focus()
        page.keyboard.press("Enter")
    expect(page.locator("#reader-layer")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(".entry.read")).to_have_count(1)
    result["keyboard"] = keyboard_filter(page, total)
    if view == "social":
        social_viewer(page, output, f"social-{width}-{theme}")
    page.locator("#toggle-workflows").focus()
    page.keyboard.press("Tab")
    page.screenshot(path=str(output / f"{view}-{width}-{theme}-keyboard.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    assert len(console) == len(http_errors), (console, http_errors)
    assert all(url.endswith("/4.jpg") for url in http_errors), http_errors
    result.update(page_errors=errors, expected_404=http_errors, expected_console=console)
    context.close()
    return result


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
                key = f"picture-stability-{width}-{theme}"
                results[key] = picture_stability(browser, args.base_url, output, width, theme)
                print(key + " passed", flush=True)
                for view in VIEWS:
                    key = f"{view}-{width}-{theme}"
                    results[key] = shared_matrix(browser, args.base_url, output, width, theme, view)
                    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                    print(key + " passed", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
