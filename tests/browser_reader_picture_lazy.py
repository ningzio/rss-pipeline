"""Picture network boundaries in Chromium against reader_views_fixture.py.

Run with --base-url localhost and --artifacts outside git. --baseline-assets
may point at a scratch directory holding baseline-reader{,-media}.js for the
same-fixture before measurement. All media and feeds are synthetic and local.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from browser_reader_views import source
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
COUNT = 80
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")


def install(context, base):
    subscriptions, entries = [], []
    for key, title, indices in (("lazy-a", "山间摄影", range(60)),
                                ("lazy-b", "城市影像", range(60, COUNT))):
        subscriptions.append({"id": key, "workflow_id": key, "title": title,
                              "view": "picture", "status": "ready",
                              "url": f"{base}/feeds/{key}.xml"})
        items = []
        for index in indices:
            media = f"{base}/t428/{index}"
            dimensions = '' if index == 2 else 'width="1200" height="800"'
            body = (f'<p>图文正文 {index:02d}。</p>'
                    f'<figure><img src="{media}/thumb.jpg" {dimensions} '
                    f'srcset="{media}/medium.jpg 800w, {media}/full.jpg 2400w" '
                    'alt="山脊晨光" class="arbitrary" style="position:fixed" '
                    'onerror="window.unsafeRan=true">'
                    f'<figcaption>合成山景图注 {index:02d}</figcaption></figure>'
                    f'<img src="{media}/second.jpg" width="1200" height="800" '
                    f'data-original="{media}/expired.jpg" alt="第二张山景">'
                    f'<img data-src="{media}/third.jpg" width="1200" height="800" alt="第三张山景">'
                    f'<p>行内表情<img class="emoji arbitrary" src="{media}/emoji.jpg" '
                    'alt="😂" width="72" height="72"></p>'
                    f'<iframe src="{media}/unsafe-frame"></iframe><script>window.unsafeRan=true</script>')
            if index == COUNT - 1:
                body = '<p>这条图文没有照片。</p>'
            date = (datetime(2026, 12, 11, tzinfo=UTC) - timedelta(hours=index)).strftime(
                "%a, %d %b %Y %H:%M:%S GMT")
            items.append(f'<item><guid>{guid(str(index))}</guid><title>合成图文 {index:02d}</title>'
                         f'<link>{base}/original/{index}</link><pubDate>{date}</pubDate>'
                         f'<description>{escape(body)}</description></item>')
            entries.append({"feed_id": key, "guid": guid(str(index)), "read": False})
        xml = '<rss version="2.0"><channel><title>懒加载夹具</title>' + ''.join(items) + '</channel></rss>'
        context.route(f"**/feeds/{key}.xml*", lambda r, request, xml=xml: r.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": subscriptions}))
    counts = {view: {"total": 0, "unread": 0, "entries": []} for view in VIEWS}
    counts["picture"] = {"total": COUNT, "unread": COUNT, "entries": entries}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(json={
        "subject": None, "views": counts}))

    def media(route):
        path = urlparse(route.request.url).path
        if path.endswith("expired.jpg"):
            route.fulfill(status=404, body="synthetic expired original")
        else:
            # A real 1200x800 JPEG gives decode() the same raster workload for
            # every unique synthetic URL, without fetching an upstream origin.
            route.fulfill(content_type="image/jpeg", path=str(ROOT / "tests/fixtures/reader-mountain.jpg"))

    context.route("**/t428/**", media)
    context.route("**/original/*", lambda r: r.fulfill(
        content_type="text/html", body='<meta charset="utf-8"><h1>合成原文</h1>'))


def network(page):
    session = page.context.new_cdp_session(page)
    session.send("Network.enable")
    session.send("Performance.enable")
    requests, responses = [], []

    def request(event):
        if "/t428/" not in event["request"]["url"]:
            return
        headers = {k: v for k, v in event["request"].get("headers", {}).items()
                   if k.lower() in {"referer", "accept", "accept-encoding"}}
        requests.append({"id": event["requestId"], "url": event["request"]["url"],
                         "headers": headers, "type": event.get("type"),
                         "initiator": event["initiator"], "time": event["timestamp"]})

    def response(event):
        value = event["response"]
        if "/t428/" in value["url"]:
            responses.append({"id": event["requestId"], "url": value["url"],
                              "status": value["status"], "mime": value["mimeType"],
                              "disk_cache": value.get("fromDiskCache", False)})

    session.on("Network.requestWillBeSent", request)
    session.on("Network.responseReceived", response)
    return session, requests, responses


def snapshot(page, session, requests):
    result = page.locator(".picture-preview img").evaluate_all("""async images=>{
      const root=document.querySelector('#timeline-scroll'), box=root.getBoundingClientRect();
      const data=await Promise.all(images.map(async image=>{
        const r=image.getBoundingClientRect();let decode=null;
        if(image.complete && image.naturalWidth) {
          try { await image.decode();decode=true; } catch { decode=false; }
        }
        return {src:image.getAttribute('src'),current:image.currentSrc,
          natural:[image.naturalWidth,image.naturalHeight],decode,
          y:r.y,height:r.height,inView:r.bottom>box.top&&r.top<box.bottom};
      }));
      return {scrollTop:root.scrollTop,scrollHeight:root.scrollHeight,viewport:box.toJSON(),
        images:data,lastCard:document.querySelector('.picture-entry:last-child').getBoundingClientRect().toJSON(),
        domImages:document.images.length,unsafe:!!window.unsafeRan};
    }""")
    result["unique_urls"] = sorted({request["url"] for request in requests})
    result["request_count"] = len(requests)
    result["dom_counters"] = session.send("Memory.getDOMCounters")
    metrics = session.send("Performance.getMetrics")["metrics"]
    result["heap_used"] = next(m["value"] for m in metrics if m["name"] == "JSHeapUsedSize")
    return result


def viewer(page):
    image = page.locator("#lightbox-image")
    expect(image).to_be_visible()
    return image.evaluate("""async image=>{await image.decode();return {src:image.src,
      natural:[image.naturalWidth,image.naturalHeight],decode:true}}""")


def image_census(session):
    # queryObjects collects garbage first, unlike raw DOM counters/heap size.
    # Release its object group immediately so the measurement retains no nodes.
    prototype = session.send("Runtime.evaluate", {
        "expression": "HTMLImageElement.prototype", "objectGroup": "image-census"})
    objects = session.send("Runtime.queryObjects", {
        "prototypeObjectId": prototype["result"]["objectId"], "objectGroup": "image-census"})
    result = session.send("Runtime.callFunctionOn", {
        "objectId": objects["objects"]["objectId"], "returnByValue": True,
        "functionDeclaration": """function(){return {total:this.length,
          detached:this.filter(e=>!e.isConnected).length,
          detachedPixels:this.filter(e=>!e.isConnected)
            .reduce((n,e)=>n+e.naturalWidth*e.naturalHeight,0)}}"""})
    session.send("Runtime.releaseObjectGroup", {"objectGroup": "image-census"})
    return result["result"]["value"]


def matrix(browser, base, output, width, theme, baseline_assets):
    context = browser.new_context(
        viewport={"width": width, "height": 1000 if width == 1440 else 844},
        color_scheme=theme, has_touch=width == 390, device_scale_factor=2,
        service_workers="block")
    install(context, base)
    if baseline_assets:
        for name in ("reader", "reader-media"):
            code = (baseline_assets / f"baseline-{name}.js").read_text()
            context.route(f"**/reader/assets/{name}.js*", lambda r, request, code=code: r.fulfill(
                content_type="text/javascript", body=code))
    page = context.new_page()
    errors, console = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: console.append({"text": m.text, "location": m.location})
            if m.type == "error" else None)
    session, requests, responses = network(page)
    prefix = f"{width}-{theme}"
    result = {"viewport": [width, page.viewport_size["height"]], "dpr": 2,
              "count": COUNT, "baseline": bool(baseline_assets)}
    page.goto(base + "/reader")
    choose(page, "picture")
    expect(page.locator(".picture-entry")).to_have_count(COUNT)
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    result["enter"] = snapshot(page, session, requests)
    # A real idle period distinguishes delayed scheduling from deferred fetching.
    page.wait_for_timeout(1000)
    result["idle"] = snapshot(page, session, requests)
    result["idle"]["retained_images"] = image_census(session)
    page.screenshot(path=str(output / f"{prefix}-idle.png"))
    idle = result["idle"]
    assert idle["scrollTop"] == 0 and idle["lastCard"]["y"] > 5000, idle
    assert not idle["unsafe"]
    if not baseline_assets:
        assert 0 < len(idle["unique_urls"]) < COUNT // 2, idle["unique_urls"]
        assert all(url.endswith("/thumb.jpg") for url in idle["unique_urls"])
        assert all(image["src"] is None and image["natural"] == [0, 0]
                   for image in idle["images"][-12:])
        assert all(image["decode"] for image in idle["images"] if image["inView"])
        # Unknown-size card reserves space before loading, no zero-height target.
        assert idle["images"][2]["height"] > 90
        assert idle["retained_images"]["detached"] == 0, idle["retained_images"]
        assert idle["retained_images"]["detachedPixels"] == 0, idle["retained_images"]
    titles = page.locator(".picture-title button").all_text_contents()
    assert titles == [f"合成图文 {i:02d}" for i in range(COUNT)]
    preview = page.locator(".picture-preview").first
    preview.click()
    expect(page.locator("#lightbox-position")).to_have_text("1 / " + ("4" if baseline_assets else "3"))
    result["viewer_first"] = viewer(page)
    assert result["viewer_first"]["src"] == base + "/t428/0/full.jpg"
    result["open"] = snapshot(page, session, requests)
    page.keyboard.press("ArrowRight")
    result["viewer_fallback"] = viewer(page)
    assert result["viewer_fallback"]["src"] == base + "/t428/0/second.jpg"
    page.keyboard.press("ArrowRight")
    result["viewer_third"] = viewer(page)
    assert result["viewer_third"]["src"] == base + "/t428/0/third.jpg"
    result["multi"] = snapshot(page, session, requests)
    page.screenshot(path=str(output / f"{prefix}-multi.png"))
    page.keyboard.press("Escape")
    expect(preview).to_be_focused()
    expect(page.locator("#lightbox-image")).not_to_have_attribute("src")
    # Reopening reloads the original first; failed-original fallback is scoped
    # to the selected image, rather than sticking to a previous selection.
    preview.click()
    assert viewer(page)["src"] == result["viewer_first"]["src"]
    page.keyboard.press("Escape")
    expect(preview).to_be_focused()
    # Trusted wheel input traverses the complete grid; no decode() call on an
    # unrequested image is allowed to activate media during this measurement.
    scroller = page.locator("#timeline-scroll")
    box = scroller.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(130):
        if scroller.evaluate("e=>e.scrollTop+e.clientHeight>=e.scrollHeight-2"):
            break
        page.mouse.wheel(0, 650)
        page.wait_for_timeout(60)
    assert scroller.evaluate("e=>e.scrollTop+e.clientHeight>=e.scrollHeight-2")
    page.wait_for_timeout(200)
    result["bottom"] = snapshot(page, session, requests)
    page.screenshot(path=str(output / f"{prefix}-bottom.png"))
    if not baseline_assets:
        assert all(image["natural"] == [1200, 800] and image["decode"]
                   for image in result["bottom"]["images"])
        assert {url for url in result["bottom"]["unique_urls"] if not url.endswith('/thumb.jpg')} == {
            base + "/t428/0/" + name for name in ("full.jpg", "expired.jpg", "second.jpg", "third.jpg")}
    before = scroller.evaluate("e=>e.scrollTop")
    page.locator(".picture-title button").last.click()
    expect(page.locator("#article-content")).to_have_text("这条图文没有照片。")
    with page.expect_popup() as popup:
        page.locator("#original-link").click()
    expect(popup.value.get_by_role("heading")).to_have_text("合成原文")
    popup.value.close()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).to_be_hidden()
    assert abs(scroller.evaluate("e=>e.scrollTop") - before) < 1
    # Return to the multi-photo article through its title, checking sanitization
    # and inline emoji semantics at the shared parser's mounted consumer.
    page.locator(".picture-title button").first.click()
    expect(page.locator("#article-content img")).to_have_count(4)
    assert not page.locator("#article-content iframe, #article-content script").count()
    assert not page.locator("#article-content [onerror], #article-content [style], #article-content .arbitrary").count()
    emoji = page.locator("#article-content img.emoji")
    expect(emoji).to_have_css("display", "inline")
    assert emoji.evaluate("e=>e.tabIndex") == -1
    expect(page.locator("#article-content img.image-preview")).to_have_count(3)
    assert not page.evaluate("!!window.unsafeRan")
    page.keyboard.press("Escape")
    source(page, "城市影像")
    expect(page.locator(".picture-entry")).to_have_count(20)
    page.locator("#toggle-workflows").click()
    page.locator("#continuity-source-search").fill("山间")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    page.locator(".continuity-source-row").click()
    expect(page.locator(".picture-entry")).to_have_count(60)
    # Native observer/image tasks can briefly retain removed nodes. Record each
    # collection and bound settling to 500ms, rather than treating them as a leak.
    result["source_change_collections"] = []
    for _ in range(10):
        page.wait_for_timeout(50)
        result["after_source_change"] = image_census(session)
        result["source_change_collections"].append(result["after_source_change"])
        if baseline_assets or not result["after_source_change"]["detached"]:
            break
    if not baseline_assets:
        assert result["after_source_change"]["detached"] == 0, result["after_source_change"]
    source(page, "全部")
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator(".picture-entry")).to_have_count(COUNT - 2)
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".picture-entry")).to_have_count(0)
    page.locator("#undo-read").click()
    expect(page.locator(".picture-entry")).to_have_count(COUNT - 2)
    page.reload()
    expect(page.locator(".picture-entry")).to_have_count(COUNT - 2)
    assert not errors, errors
    assert all("404" in message["text"] for message in console), console
    result.update(requests=requests, responses=responses, page_errors=errors,
                  expected_http_console=console, source_search=True, read_undo_reload=True,
                  order=True, article_safety_and_emoji=True, scroll_return=True)
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--baseline-assets", type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        results["browser"] = browser.version
        for width in (1440, 390):
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                print("Testing " + key, flush=True)
                results[key] = matrix(browser, args.base_url, output, width, theme, args.baseline_assets)
                (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        browser.close()
    print("4 picture lazy-loading scenarios passed", flush=True)


if __name__ == "__main__":
    main()
