"""Reader lightbox regressions in real Chromium, using isolated published fixtures.

Run: ~/agent/browser-venv/bin/python tests/browser_reader_lightbox.py --artifacts <output-dir>
The server uses a temporary SQLite database and never fetches feeds or calls AI.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
GUIDS = {name: fixture_guid("lightbox-" + name) for name in ("gallery", "legacy", "single")}


def article_url(base, name):
    return base + "/reader/feeds/lightbox/entries/" + GUIDS[name].rsplit(":", 1)[1][:12]


def serve(state, host, port):
    import uvicorn
    from fastapi.responses import FileResponse, HTMLResponse, Response
    from test_image_dimensions import source_feed

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item, parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    # No background Models.dev traffic in this isolated browser fixture.
    PriceSync.start = lambda self: None

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({
        "workflows": [{
            "id": "lightbox", "title": "山野摄影", "interval": "1d", "keep_latest": 50,
            "sources": [{"url": "https://fixtures.example.org/feed.xml"}],
        }],
        "subscriptions": [{"id": "lightbox", "workflow_id": "lightbox", "kind": "aggregation",
                           "view": "article", "title": "山野摄影"}],
    })
    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "lightbox-fixture-only"
    base = f"http://{host}:{port}"
    body = """
    <p>清晨的山谷，沿着光线继续阅读。点击照片，查看山脊的细节。</p>
    <figure><img src="/fixtures/thumb.jpg" width="1200" height="800" alt="晨光中的山谷"
      srcset="/fixtures/medium.jpg 800w, /fixtures/largest.jpg 2400w, /fixtures/thumb.jpg 400w">
      <figcaption>晨光照亮山谷 / Alpine light</figcaption></figure>
    <p><a href="/fixtures/story?from=photo"><img src="/fixtures/thumb.jpg"
      width="600" height="400" alt="阅读摄影手记"></a></p>
    <p><a href="/fixtures/original.JPG?download=1#photo"><img src="/fixtures/thumb.jpg"
      width="600" height="400" alt="山谷原片"></a></p>
    <p><img src="/fixtures/thumb.jpg" width="600" height="400" alt="高清山谷"
      data-original="/fixtures/data-full.jpg" srcset="/fixtures/medium.jpg 2x"></p>
    <p><img src="/fixtures/thumb.jpg" width="600" height="400" alt="密度候选"
      srcset="/fixtures/medium.jpg 1.5x, /fixtures/density.jpg 3x"></p>
    <p><img src="/fixtures/thumb.jpg" width="600" height="400" alt="备用原图"></p>
    <p><img src="/fixtures/thumb.jpg" width="600" height="400" alt="失效高清源"
      data-large-file="/fixtures/expired.jpg"></p>
    <p><img src="/fixtures/thumb.jpg" width="600" height="400" alt="不安全候选"
      data-original="javascript:alert(1)" srcset="javascript:alert(1) 9000w,
      /fixtures/image,quality.jpg?crop=1,2 2000w" onerror="window.unsafeRan=1"></p>
    <p><img data-src="/fixtures/lazy.jpg" width="600" height="400" alt="延迟源"></p>
    """ + "<p>耐心等待云层散开，才能看到山谷的层次。</p>" * 24
    workflow = settings.workflows[0]
    (parsed,) = parse_feed(source_feed(body, link=base + "/post"), workflow.sources[0], base)
    published = datetime(2026, 12, 7, tzinfo=UTC)
    primary = parsed.model_copy(update={
        "guid": GUIDS["gallery"], "title": "山脊上的第一束光 · Alpine light", "published": published,
    })
    legacy = primary.model_copy(update={
        "guid": GUIDS["legacy"], "title": "旧文章的高清线索", "published": published - timedelta(hours=1),
        "content": body, "summary": "",
    })
    single = Item(
        guid=GUIDS["single"], title="一张照片", link=base + "/single",
        published=published - timedelta(hours=2),
        content='<img src="/fixtures/thumb.jpg" width="1200" height="800" alt="独幅山景">',
        summary="", source="Fixture",
    )
    Store(Database(state / "_pipeline.sqlite3"), workflow.id).ingest(
        workflow.sources[0].key, [primary, legacy, single], {}, [], feed_title="Field Notes",
    )
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/{name}")
    async def fixture(name: str):
        if name == "expired.jpg":
            return Response(status_code=404)
        if name == "story":
            return HTMLResponse("<h1>摄影手记</h1>")
        return FileResponse(Path(__file__).parent / "fixtures/reader-mountain.jpg")

    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=True)


def image(page, alt):
    return page.locator(f'#article-content img[alt="{alt}"]')


def reading_state(page):
    # Read identities now live in IndexedDB. localStorage's wake UUID is only a
    # cross-tab notification and legitimately changes when an article reopens.
    return page.evaluate("""async () => {
        const db = await new Promise((resolve, reject) => {
            const request = indexedDB.open('rss-reader:read:v2', 1);
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });
        const reads = await new Promise((resolve, reject) => {
            const request = db.transaction('read_state').objectStore('read_state').getAll();
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });
        db.close();
        return {
            url:location.href, window:scrollY,
            article:document.getElementById('article-view').scrollTop,
            list:document.getElementById('timeline-scroll').scrollTop,
            reads,
            storage:Object.fromEntries(Object.keys(localStorage).sort()
                .filter(key => key !== 'rss-reader:read:wake')
                .map(key => [key,localStorage.getItem(key)]))
        };
    }""")


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    is_mobile=width == 390, has_touch=width == 390,
                )
                page = context.new_page()
                errors = []
                expected_errors = []
                requests = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                def console(message):
                    if message.type == "error":
                        url = message.location.get("url", "")
                        target = expected_errors if url == base + "/fixtures/expired.jpg" else errors
                        target.append({"text": message.text, "url": message.location.get("url")})

                page.on("console", console)
                page.on("request", lambda request: requests.append(request.url))
                page.goto(base + "/reader")
                expect(page.locator(".entry")).to_have_count(3)
                entry = page.locator(".entry", has_text="山脊上的第一束光 · Alpine light")
                entry.click()
                expect(page).to_have_url(article_url(base, "gallery"))
                expect(page.locator("#reader-layer")).to_be_visible()
                expect(entry.locator(".read-label")).to_have_text("已读")
                expect(page.locator("#article-content img")).to_have_count(9)
                hero = image(page, "晨光中的山谷")
                expect(hero).to_have_attribute("width", "1200")
                expect(hero).to_have_attribute("height", "800")
                expect(hero).to_have_attribute("loading", "lazy")
                hero.scroll_into_view_if_needed()
                page.mouse.move(width / 2, height / 2)
                page.mouse.wheel(0, 160)
                page.wait_for_function("() => document.getElementById('article-view').scrollTop > 0")
                page.screenshot(path=str(artifacts / f"reader-{width}-{theme}.png"))
                before = reading_state(page)
                assert [(row["feed_id"], row["guid"]) for row in before["reads"]] == [
                    ("lightbox", GUIDS["gallery"]),
                ], before
                hero.click()
                dialog = page.locator("#image-lightbox")
                full = page.locator("#lightbox-image")
                position = page.locator("#lightbox-position")
                expect(dialog).to_be_visible()
                expect(full).to_be_visible()
                expect(full).to_have_attribute("src", base + "/fixtures/largest.jpg")
                expect(position).to_have_text("1 / 8")
                expect(page.locator("#lightbox-close")).to_be_focused()
                viewport = dialog.bounding_box()
                assert viewport == {"x": 0, "y": 0, "width": width, "height": height}, viewport
                # Modal focus stays in the image viewer; j/k cannot change articles.
                for key in ["Tab"] * 5 + ["Shift+Tab"] * 5:
                    page.keyboard.press(key)
                    assert page.evaluate("document.activeElement.closest('#image-lightbox') !== null")
                page.keyboard.press("j")
                page.keyboard.press("k")
                assert page.url == before["url"]
                expect(page.locator("#article-title")).to_have_text("山脊上的第一束光 · Alpine light")
                page.screenshot(path=str(artifacts / f"lightbox-{width}-{theme}.png"))
                page.screenshot(path=str(artifacts / f"lightbox-{width}-{theme}.jpg"), quality=80)
                page.locator("#lightbox-next").click()
                expect(position).to_have_text("2 / 8")
                expect(full).to_have_attribute("src", base + "/fixtures/original.JPG?download=1#photo")
                page.keyboard.press("ArrowRight")
                expect(full).to_have_attribute("src", base + "/fixtures/data-full.jpg")
                page.keyboard.press("ArrowLeft")
                expect(position).to_have_text("2 / 8")
                page.locator("#lightbox-previous").click()
                expect(position).to_have_text("1 / 8")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(hero).to_be_focused()
                after = reading_state(page)
                assert before == after, (before, after)
                page.screenshot(path=str(artifacts / f"closed-{width}-{theme}.png"))
                page.screenshot(path=str(artifacts / f"closed-{width}-{theme}.jpg"), quality=80)
                # Background/image taps reveal chrome; explicit close, Escape
                # and browser Back exit without leaving the article.
                hero.press("Enter")
                expect(dialog).to_be_visible()
                page.mouse.click(width / 2, 20)
                expect(dialog).to_be_visible()
                expect(page.locator("#lightbox-close")).to_be_visible()
                page.locator("#lightbox-close").click()
                expect(dialog).not_to_be_visible()
                expect(hero).to_be_focused()
                hero.press("Space")
                expect(dialog).to_be_visible()
                full.click()
                expect(dialog).to_be_visible()
                page.locator("#lightbox-close").click()
                expect(dialog).not_to_be_visible()
                expect(hero).to_be_focused()
                hero.click()
                expect(dialog).to_be_visible()
                page.mouse.click(4, height / 2)
                expect(dialog).to_be_visible()
                page.go_back()
                expect(dialog).not_to_be_visible()
                expect(page).to_have_url(article_url(base, "gallery"))
                expect(hero).to_be_focused()
                # The image link opens the viewer, including Enter on the anchor.
                linked = image(page, "山谷原片")
                linked.locator("..").press("Enter")
                expect(dialog).to_be_visible()
                expect(full).to_have_attribute("src", base + "/fixtures/original.JPG?download=1#photo")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                web = image(page, "阅读摄影手记")
                assert "image-preview" not in (web.get_attribute("class") or "")
                expect(web.locator("..")).to_have_attribute("target", "_blank")
                expect(web.locator("..")).to_have_attribute("rel", "noopener noreferrer")
                with context.expect_page() as opened:
                    web.click()
                popup = opened.value
                popup.wait_for_load_state()
                assert popup.url == base + "/fixtures/story?from=photo"
                expect(popup.locator("h1")).to_have_text("摄影手记")
                popup.close()
                expect(dialog).not_to_be_visible()
                candidates = []
                for alt, path in (
                    ("密度候选", "/fixtures/density.jpg"),
                    ("备用原图", "/fixtures/thumb.jpg"),
                    ("失效高清源", "/fixtures/thumb.jpg"),
                    ("不安全候选", "/fixtures/image,quality.jpg?crop=1,2"),
                    ("延迟源", "/fixtures/lazy.jpg"),
                ):
                    image(page, alt).click()
                    expect(full).to_be_visible()
                    expect(full).to_have_attribute("src", base + path)
                    decoded = full.evaluate("""async e => {
                        await e.decode();
                        return {src:e.currentSrc,width:e.naturalWidth,height:e.naturalHeight};
                    }""")
                    assert decoded["width"] > 0 and decoded["height"] > 0, decoded
                    candidates.append({"alt": alt, **decoded})
                    page.keyboard.press("Escape")
                    expect(dialog).not_to_be_visible()
                assert base + "/fixtures/expired.jpg" in requests, requests
                assert page.evaluate("window.unsafeRan") is None
                # Pinch zoom uses the browser's native page scale, with no canceled touches.
                hero.click()
                expect(full).to_be_visible()
                pinch = None
                if width == 390:
                    assert page.locator('meta[name="viewport"]').get_attribute("content") == (
                        "width=device-width, initial-scale=1, viewport-fit=cover"
                    )
                    assert full.evaluate("e => getComputedStyle(e).touchAction") == "auto"
                    session = context.new_cdp_session(page)
                    page.evaluate("window.canceledTouches = 0; document.addEventListener('touchmove', e => { if (e.defaultPrevented) window.canceledTouches++; })")
                    for spread in (30, 45, 65, 85, 110):
                        session.send("Input.dispatchTouchEvent", {
                            "type": "touchStart" if spread == 30 else "touchMove",
                            "touchPoints": [{"x": width / 2 - spread, "y": height / 2, "id": 0},
                                            {"x": width / 2 + spread, "y": height / 2, "id": 1}],
                        })
                        page.wait_for_timeout(60)
                    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                    page.wait_for_function("() => visualViewport.scale > 1.2")
                    pinch = page.evaluate("({scale:visualViewport.scale,canceled:window.canceledTouches})")
                    assert pinch["canceled"] == 0, pinch
                    page.screenshot(path=str(artifacts / f"pinch-{width}-{theme}.png"))
                    page.screenshot(path=str(artifacts / f"pinch-{width}-{theme}.jpg"), quality=80)
                    session.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                # Gallery is rebuilt for each article; single-image controls disappear.
                if width == 1440:
                    page.keyboard.press("j")
                else:
                    page.go_back()
                    expect(page.locator("#reader-layer")).not_to_be_visible()
                    page.locator(".entry", has_text="旧文章的高清线索").click()
                expect(page.locator("#article-title")).to_have_text("旧文章的高清线索")
                expect(page).to_have_url(article_url(base, "legacy"))
                image(page, "不安全候选").click()
                expect(full).to_be_visible()
                expect(full).to_have_attribute("src", base + "/fixtures/image,quality.jpg?crop=1,2")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                if width == 1440:
                    page.keyboard.press("j")
                else:
                    page.go_back()
                    expect(page.locator("#reader-layer")).not_to_be_visible()
                    page.locator(".entry", has_text="一张照片").click()
                expect(page).to_have_url(article_url(base, "single"))
                image(page, "独幅山景").click()
                expect(position).to_have_text("1 / 1")
                expect(position).to_be_hidden()
                expect(page.locator("#lightbox-navigation")).to_be_hidden()
                page.keyboard.press("ArrowRight")
                expect(position).to_have_text("1 / 1")
                expect(position).to_be_hidden()
                expect(full).to_be_visible()
                expect(page.locator("#lightbox-close")).to_be_visible()
                page.screenshot(path=str(artifacts / f"single-{width}-{theme}.png"))
                # Back exits the viewer before changing the article/list route;
                # neither step leaves a stale image source or modal class.
                page.go_back()
                expect(dialog).not_to_be_visible()
                page.go_back()
                if width == 1440:
                    expect(page.locator("#article-title")).to_have_text("旧文章的高清线索")
                    expect(page).to_have_url(article_url(base, "legacy"))
                else:
                    expect(page).to_have_url(base + "/reader")
                    expect(page.locator("#reader-layer")).not_to_be_visible()
                expect(dialog).not_to_be_visible()
                assert page.evaluate("document.documentElement.classList.contains('image-lightbox-open')") is False
                assert full.get_attribute("src") is None
                page.screenshot(path=str(artifacts / f"route-return-{width}-{theme}.png"))
                assert not errors, errors
                assert all(url.startswith(base + "/") for url in requests), requests
                results.append({"viewport": [width, height], "theme": theme,
                                "console_errors": errors, "pinch": pinch,
                                "scroll_and_read_state_preserved": before == after,
                                "gallery_count": 8, "page_link": popup.url,
                                "before": before, "after": after, "candidates": candidates,
                                "expected_resource_errors": expected_errors,
                                "single_count_hidden": True, "requests": requests})
                context.close()
        results.append({"chromium": browser.version})
        browser.close()
    output = json.dumps(results, ensure_ascii=False, indent=2)
    (artifacts / "results.json").write_text(output)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reader-lightbox-fixture-") as temporary:
            serve(Path(temporary), "127.0.0.1", args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (args.artifacts / "server.log").open("w") as log:
        process = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), __file__, "--serve", "--port", str(port),
             "--artifacts", str(args.artifacts)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError((args.artifacts / "server.log").read_text())
                try:
                    with urlopen(base + "/healthz", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("Lightbox fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
