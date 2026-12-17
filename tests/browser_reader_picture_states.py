"""Picture failure geometry and recovery in real Chromium with synthetic feeds.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
No production data, credentials or upstream media are accessed.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PHOTOS = ((1200, 800, True), (600, 1000, True), (1800, 400, True),
          (1200, 800, False), (1200, 800, False))


def install(context, base, held, serving):
    key = "picture-states"
    items = []
    for index, (width, height, known) in enumerate(PHOTOS):
        dimensions = f'width="{width}" height="{height}"' if known else (
            'width="1200"' if index == 4 else "")
        body = (f'<img src="{base}/picture-states/{index}.jpg" {dimensions} '
                f'alt="合成照片 {index}"><p>图片失败恢复夹具。</p>')
        items.append(f'<item><guid>{guid(key + str(index))}</guid>'
                     f'<title>合成图文 {index}</title>'
                     '<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>'
                     f'<description>{escape(body)}</description></item>')
    xml = ('<rss version="2.0"><channel><title>合成摄影</title>'
           + "".join(items) + '</channel></rss>')
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": [{"id": key, "workflow_id": key, "title": "合成摄影",
                           "view": "picture", "status": "ready",
                           "url": base + "/feeds/" + key + ".xml"}]}))
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    views["picture"] = {"total": len(PHOTOS), "unread": len(PHOTOS), "entries": [
        {"feed_id": key, "guid": guid(key + str(index)), "read": False}
        for index in range(len(PHOTOS))]}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(
        json={"subject": None, "views": views}))

    def feed(route):
        if serving["hold_feed"]:
            held.append((route, xml))
        else:
            route.fulfill(content_type="application/rss+xml", body=xml)

    context.route("**/feeds/" + key + ".xml*", feed)

    def photo(route):
        if serving["hold_images"]:
            held.append((route, None))
        elif serving["images_ok"]:
            index = int(urlparse(route.request.url).path.rsplit("/", 1)[-1].split(".")[0])
            width, height, _ = PHOTOS[index]
            route.fulfill(content_type="image/svg+xml", body=(
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
                '<rect width="100%" height="100%" fill="#64756a"/></svg>'))
        else:
            route.fulfill(status=404, body="synthetic missing image")

    context.route("**/picture-states/*.jpg", photo)


def geometry(page):
    return page.locator(".picture-entry").evaluate_all("""rows=>rows.map(row=>{
      const stage=row.querySelector('.picture-preview'), box=stage.getBoundingClientRect();
      const error=stage.querySelector('.picture-error');
      const range=document.createRange();
      if(error) range.selectNodeContents(error);
      return {width:box.width,height:box.height,
        titleOffset:row.querySelector('.picture-title').getBoundingClientRect().top-row.getBoundingClientRect().top,
        errorText:error?range.getBoundingClientRect().toJSON():null,
        stage:box.toJSON(),meta:row.querySelector('.picture-meta').getBoundingClientRect().toJSON()};
    })""")


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 1000 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, device_scale_factor=2,
        service_workers="block")
    held, errors, http_errors, console = [], [], [], []
    serving = {"hold_feed": False, "hold_images": True, "images_ok": False}
    install(context, base, held, serving)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)
    page.on("response", lambda response: http_errors.append(response.url)
            if response.status == 404 and "/picture-states/" in response.url else None)
    page.goto(base + "/reader")
    choose(page, "picture")
    expect(page.locator(".picture-entry")).to_have_count(len(PHOTOS))
    expect(page.locator("#unread-summary")).to_have_text("5 篇未读")
    page.evaluate("document.fonts.ready")
    before = geometry(page)
    prefix = f"{width}-{theme}"
    page.screenshot(path=str(output / (prefix + "-loading.png")), scale="css")
    serving["hold_images"] = False
    for route, _ in held:
        route.fulfill(status=404, body="synthetic missing image")
    held.clear()
    # Deferred previews outside the observer margin have no request to release.
    # Scroll them into range before expecting every synthetic image to fail.
    for preview in page.locator(".picture-preview").all():
        preview.scroll_into_view_if_needed()
        expect(preview.locator(".picture-error")).to_be_visible()
    expect(page.locator(".picture-error")).to_have_count(len(PHOTOS))
    after = geometry(page)
    for initial, failed in zip(before, after, strict=True):
        assert abs(initial["height"] - failed["height"]) <= .05, (initial, failed)
        assert abs(initial["titleOffset"] - failed["titleOffset"]) <= .05, (initial, failed)
        assert failed["errorText"]["top"] >= failed["stage"]["top"], failed
        assert failed["errorText"]["bottom"] <= failed["stage"]["bottom"], failed
        assert failed["meta"]["top"] >= failed["stage"]["bottom"], failed
    page.screenshot(path=str(output / (prefix + "-failed.png")), scale="css")
    page.locator(".picture-entry").first.screenshot(
        path=str(output / (prefix + "-failed-detail2x.png")), scale="device")
    preview = page.locator(".picture-preview").first
    preview.click()
    expect(page.locator("#lightbox-status")).to_contain_text("图片暂时无法加载")
    page.keyboard.press("Escape")
    expect(preview).to_be_focused()
    serving["images_ok"] = True
    preview.click()
    expect(page.locator("#lightbox-image")).to_be_visible()
    assert page.locator("#lightbox-image").evaluate("e=>e.naturalWidth") == 1200
    expect(page.locator("#lightbox-position")).to_be_hidden()
    page.keyboard.press("Escape")
    serving["hold_feed"] = True
    page.locator("#continuity-refresh").click()
    expect(page.locator("#feed-status")).to_have_text("正在刷新，已显示的图文可以继续阅读。")
    serving["hold_feed"] = False
    for route, xml in held:
        route.fulfill(content_type="application/rss+xml", body=xml)
    held.clear()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#list-keyboard-hint")).to_have_text("Enter 打开图文　J / K 切换图文")
    assert not errors, errors
    assert http_errors and len(http_errors) == len(console), (http_errors, console)
    context.close()
    return {"before": before, "after": after, "retry": True, "page_errors": errors,
            "expected_http_404": http_errors, "expected_console_errors": console}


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
                (output / "results.json").write_text(
                    json.dumps(results, ensure_ascii=False, indent=2))
                print(key + " passed", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
