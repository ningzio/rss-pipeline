"""T-160 production UI in Chromium; fixtures only, never a production origin.

Run against tests/reader_views_fixture.py with --base-url and --artifacts outside
git. Optional --photos points at the approved comp's stand-in image directory;
all behavioral assertions also run with the committed mountain photograph.
Audio playback is additionally exercised by browser_reader_audio.py.
"""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = [("social", "社媒"), ("picture", "图片"), ("video", "视频"),
         ("notification", "通知")]


def guid(value):
    return "urn:rss-pipeline:" + hashlib.sha256(value.encode()).hexdigest()


def install(context, base, photos, long_picture_title=False):
    subscriptions = []
    now = datetime.now(UTC)
    for view, label in VIEWS:
        key = "continuity-" + view
        subscriptions.append({"id": key, "workflow_id": key, "title": label,
                              "view": view, "kind": "aggregation", "status": "ready",
                              "url": base + "/feeds/" + key + ".xml", "source_ids": ["fixture"],
                              "source_images": {"fixture": base + "/t160/avatar-a.webp"}})
        entries = []
        for index in range(8 if view == "notification" else 4):
            image = ["mountain", "coast", "forest", "morning"][index % 4]
            title = {"social": "[林间来信] 一点日常观察", "picture": "摄影日记 · " + image,
                     "video": ["B 站 · 把一台旧电脑变成工作站", "YouTube · A quieter workspace",
                               "山间行走 · 直链视频", "另一段影像"][index % 4],
                     "notification": "Visual Studio Code 1.96 · 更新说明 " + str(index + 1)}[view]
            if view == "picture" and long_picture_title and index == 3:
                title = "雨后的城市边缘与春日湿地观察 · " * 4
            body = ("<p>把边界讲清楚，往往比把功能做得更复杂更有帮助。小团队写产品，尤其如此。</p>"
                    if view == "social" else "<p>保留原始内容，清晰呈现来源与时间。</p>")
            if view == "social" and index == 0:
                body += ('<div class="rsshub-quote"><p class="rsshub-quote-author">周以宁</p>'
                         '<p>如果一个地方让你愿意慢下来，它就已经给了你很好的答案。</p></div>')
            if view in {"social", "picture"}:
                body += f'<img src="{base}/t160/{image}.webp" alt="摄影 · {image}">'
            if view == "social" and index == 0:
                body += f'<img src="{base}/t160/morning.webp" alt="晨光">'
            if view == "picture" and index == 0:
                body += f'<img src="{base}/t160/forest.webp" alt="树林">'
            player = ""
            if view == "video":
                player = (f'<media:thumbnail url="{base}/t160/{image}.webp"/>' + (
                    '<media:player url="https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&amp;autoplay=0"/>'
                    if index == 0 else '<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&amp;playsinline=1"/>'
                    if index == 1 else f'<enclosure url="{base}/t160/fixture.mp4" type="video/mp4"/>'))
            date = (now - timedelta(minutes=index * 30 + 18)).strftime("%a, %d %b %Y %H:%M:%S GMT")
            entries.append(f'<item><guid>{guid(view + str(index))}</guid><title>{escape(title)}</title>'
                           f'<link>https://x.com/fixture/status/{index}</link><author>林间来信</author>'
                           f'<pubDate>{date}</pubDate><source id="fixture" url="fixture">测试来源</source>'
                           f'<description>{escape(body)}</description>{player}</item>')
        xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
               '<channel><title>Continuity staging</title>' + "".join(entries) + '</channel></rss>')
        context.route("**/feeds/" + key + ".xml*", lambda route, request, xml=xml: route.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(json={"subscriptions": subscriptions}))

    def photo(route):
        name = urlparse(route.request.url).path.rsplit("/", 1)[-1]
        path = photos / name if photos else ROOT / "tests/fixtures/reader-mountain.jpg"
        route.fulfill(path=str(path), content_type="image/webp" if photos else "image/jpeg")

    context.route("**/t160/*.webp", photo)
    context.route("https://player.bilibili.com/**", lambda route: route.fulfill(
        content_type="text/html", body='<meta charset="utf-8"><body style="margin:0;background:#151718;color:#e0e3e1;font:16px sans-serif;display:grid;place-items:center;height:100vh">B 站 · 隔离播放器外壳</body>'))
    context.route("https://www.youtube.com/embed/**", lambda route: route.fulfill(
        content_type="text/html", body='<meta charset="utf-8"><body style="margin:0;background:#151718;color:#e0e3e1;font:16px sans-serif;display:grid;place-items:center;height:100vh">YouTube · 隔离播放器外壳</body>'))


def choose(page, view):
    if page.viewport_size["width"] < 768:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(f'{nav} [data-view="{view}"]').click()


def capture(page, output, name):
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), name
    assert page.locator("#timeline-scroll").evaluate("e=>e.scrollWidth <= e.clientWidth + 1"), name


def inline_geometry(page):
    stage = page.locator(".video-inline .video-stage").bounding_box()
    media = page.locator(".video-inline iframe").bounding_box()
    assert abs(stage["width"] / stage["height"] - 16 / 9) < .02, stage
    for dimension in ("x", "y", "width", "height"):
        assert abs(stage[dimension] - media[dimension]) <= 1, (stage, media)


def matrix(browser, base, output, width, theme, photos):
    context = browser.new_context(viewport={"width": width, "height": 900 if width >= 768 else 844},
                                  color_scheme=theme, service_workers="block", has_touch=width < 768)
    install(context, base, photos)
    errors = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    prefix = f"{width}-{theme}"
    for view, _ in VIEWS:
        choose(page, view)
        expect(page.locator(".entry")).not_to_have_count(0)
        assert page.locator("body.continuity").count() == 1
        assert page.locator("#shell-root").evaluate("e=>getComputedStyle(e).getPropertyValue('--page').trim()") == ("#1c1e1f" if theme == "dark" else "#f5f5f4")
        if view == "social":
            expect(page.locator(".social-entry").first.locator(".social-quote")).to_contain_text("周以宁")
            expect(page.locator(".social-entry").first.locator(".social-media img")).to_have_count(2)
        if view == "picture":
            for image in page.locator(".picture-preview img").all():
                image.evaluate("e => e.decode()")
                ratio = image.evaluate("e=>Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)")
                assert ratio < .02
        capture(page, output, prefix + "-" + view)
        if view == "picture":
            top = page.locator("#timeline-scroll").evaluate("e=>e.scrollTop")
            page.locator(".picture-preview").first.click()
            expect(page.locator("#lightbox-image")).to_be_visible()
            box = page.locator("#lightbox-image").bounding_box()
            page.mouse.move(width / 2, 450)
            page.mouse.wheel(0, 180)
            expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "0")
            assert page.locator(".lightbox-toolbar").evaluate("e=>e.inert")
            assert page.locator("#lightbox-image").bounding_box() == box
            capture(page, output, prefix + "-viewer-hidden")
            page.locator("#lightbox-image").click()
            expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "1")
            page.mouse.wheel(0, 180)
            expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "0")
            page.keyboard.press("Tab")
            expect(page.locator(".lightbox-toolbar")).to_have_css("opacity", "1")
            page.keyboard.press("ArrowRight")
            expect(page.locator("#lightbox-position")).to_have_text("2 / 2")
            page.keyboard.press("Escape")
            expect(page.locator("#image-lightbox")).not_to_be_visible()
            assert page.locator("#timeline-scroll").evaluate("e=>e.scrollTop") == top
            page.go_forward()
            expect(page.locator("#image-lightbox")).to_be_visible()
            page.keyboard.press("Escape")
        if view == "video":
            expect(page.locator(".video-entry iframe, .video-entry video")).to_have_count(0)
            page.locator(".video-preview").nth(0).click()
            expect(page.locator(".video-entry iframe")).to_have_count(1)
            expect(page.locator(".video-entry iframe")).to_have_attribute("sandbox", "allow-scripts allow-same-origin allow-presentation")
            inline_geometry(page)
            capture(page, output, prefix + "-video-inline")
            page.locator(".video-preview").nth(1).click()
            expect(page.locator(".video-entry iframe")).to_have_count(1)
            expect(page.locator(".video-entry iframe")).to_have_attribute("src", re.compile("youtube"))
            inline_geometry(page)
            page.get_by_role("button", name="收起播放器", exact=True).click()
            expect(page.locator(".video-entry iframe")).to_have_count(0)
    assert not errors, errors
    context.close()
    return {"views": len(VIEWS), "picture_geometry": True, "viewer_history_and_chrome": True,
            "single_inline_player": True, "javascript_errors": errors}


def settings(browser, base, output, width, theme, mode):
    context = browser.new_context(viewport={"width": width, "height": 900 if width >= 768 else 844},
                                  color_scheme=theme, service_workers="block",
                                  extra_http_headers={"Authorization": "Bearer views-fixture-only"} if mode == "admin" else {})
    if mode == "google":
        context.route("**/reader/api/auth/session", lambda route: route.fulfill(json={
            "kind": "user", "authenticated": True, "admin_authenticated": False,
            "user": {"id": "fixture-google", "display_name": "林予安", "role": "reader"}}))
        context.route("**/reader/api/auth/identities", lambda route: route.fulfill(json={
            "identities": [{"provider": "google"}]}))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.goto(base + "/reader/settings")
    expect(page.locator(".settings-account-summary")).to_be_visible()
    heading_geometry = page.evaluate("""() => {
        const back = document.querySelector('.settings-back-reading').getBoundingClientRect();
        const title = document.querySelector('.settings-page-heading h1').getBoundingClientRect();
        return {back:{left:back.left,bottom:back.bottom,width:back.width,height:back.height},
                title:{left:title.left,top:title.top},
                arrow:document.querySelector('.settings-back-reading path').getAttribute('d')};
    }""")
    assert heading_geometry["back"]["left"] <= heading_geometry["title"]["left"] + 1, heading_geometry
    assert heading_geometry["back"]["bottom"] <= heading_geometry["title"]["top"], heading_geometry
    assert min(heading_geometry["back"]["width"], heading_geometry["back"]["height"]) >= 44
    assert heading_geometry["arrow"].startswith("M20 12H4"), heading_geometry
    if mode == "admin":
        expect(page.locator('.settings-nav a[data-route="access"]')).to_be_visible()
        for category in ("subscriptions", "aggregations", "keys"):
            page.locator(f'.settings-nav a[data-route="{category}"]').click()
            expect(page.locator("#settings-root")).to_have_attribute("data-section", category)
            page.mouse.move(0, 0)
            page.screenshot(path=str(output / f"{width}-{theme}-settings-{category}.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert page.locator("#settings-root").evaluate("e=>e.scrollWidth <= e.clientWidth + 1")
    else:
        expect(page.locator('.settings-nav a[data-route="access"]')).to_have_count(0)
        if mode == "google":
            expect(page.locator(".settings-account-summary")).to_contain_text("Google")
        page.screenshot(path=str(output / f"{width}-{theme}-settings-{mode}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.locator("#settings-root").evaluate("e=>e.scrollWidth <= e.clientWidth + 1")
    assert not errors, errors
    context.close()
    return {"role_visibility": True, "return_reading_above_title_on_left": heading_geometry,
            "javascript_errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--photos", type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"localhost", "127.0.0.1"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    result = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1440, 390, 320, 768):
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                result[key] = matrix(browser, args.base_url, output, width, theme, args.photos)
                for mode in ("guest", "google", "admin"):
                    result[key + "-" + mode] = settings(browser, args.base_url, output, width, theme, mode)
                print(key + " passed", flush=True)
        browser.close()
    (output / "media-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
