"""Inline emoji and ordinary small photos in an isolated Chromium reader.

Run with the Playwright Python environment:
  tests/browser_reader_inline_emoji.py --artifacts <scratch directory>
--baseline records/asserts the pre-fix behavior with the same fixture and inputs.
The SVG emoji response is synthetic; no external CDN, account or AI is used.
"""

import argparse
import base64
import hashlib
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
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
EMOJI_URL = "https://s.w.org/images/core/emoji/17.0.2/72x72/1f602.png"
EMOJI_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72" '
             'viewBox="0 0 72 72"><text x="0" y="59" font-size="64">😂</text></svg>')


def serve(state, port):
    import uvicorn
    from fastapi.responses import FileResponse, Response
    from test_image_dimensions import source_feed

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    PriceSync.start = lambda self: None

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({
        "workflows": [{"id": "inline-emoji", "title": "行内表情回归", "interval": "1d",
                       "sources": [{"url": "https://fixtures.example.org/emoji.xml"}]}],
        "subscriptions": [{"id": "inline-emoji", "workflow_id": "inline-emoji",
                           "kind": "aggregation", "view": "article", "title": "行内表情回归"}],
    })
    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "inline-emoji-fixture-only"
    base = f"http://127.0.0.1:{port}"
    body = (
        f'<p><a href="{base}/fixtures/before">表情前链接</a> 句尾保留表情 '
        f'<img class="emoji arbitrary image-preview" src="{base}/fixtures/emoji.svg" '
        'width="72" height="72" alt="😂" style="position:fixed;width:90vw" '
        'onerror="window.unsafeRan=true">，继续阅读 '
        f'<img class="wp-smiley site-header" src="{base}/fixtures/emoji.svg" alt="😂"> '
        f'<a href="{base}/fixtures/after">表情后链接</a></p>'
        f'<p>旧无标记内容也应在句内 <img src="{EMOJI_URL}" alt="😂"> 继续。</p>'
        '<p>下面是 72×72 普通小照片，alt 同样是 😂，仍可查看原图。</p>'
        f'<p><img src="{base}/fixtures/small.jpg" width="72" height="72" alt="😂"></p>'
        f'<figure><img src="{base}/fixtures/mountain.jpg" width="1200" height="800" '
        'alt="正常山景照片"><figcaption>正常 figure：保留自然比例和图片预览。</figcaption></figure>'
        f'<p><a href="{base}/fixtures/emoji.svg"><img class="emoji" '
        f'src="{base}/fixtures/emoji.svg" alt="链接表情"></a> 表情的原有链接仍保留。</p>'
        + '<p>继续阅读正文，表情不增加键盘停靠点。</p>' * 12
    )
    workflow = settings.workflows[0]
    (parsed,) = parse_feed(source_feed(body, link=base + "/post"), workflow.sources[0], base)
    published = datetime(2026, 12, 11, tzinfo=UTC)
    fresh = parsed.model_copy(update={
        "guid": "urn:rss-pipeline:" + hashlib.sha256(b"marked").hexdigest(),
        "title": "行内表情与正常照片", "published": published,
    })
    legacy_body = (
        f'<p><a href="{base}/fixtures/before">表情前链接</a> 旧条目里的表情 '
        f'<img src="{EMOJI_URL}" alt="😂"> '
        f'<a href="{base}/fixtures/after">表情后链接</a></p>'
        f'<p><img class="arbitrary image-preview" style="position:fixed" '
        f'src="{base}/fixtures/small.jpg" width="72" height="72" alt="普通小照片" '
        'onerror="window.unsafeRan=true"></p>'
    )
    legacy = fresh.model_copy(update={
        "guid": "urn:rss-pipeline:" + hashlib.sha256(b"legacy").hexdigest(),
        "title": "旧已发布无标记条目", "content": legacy_body, "summary": "",
        "published": published - timedelta(hours=1),
    })
    store = Store(Database(state / "_pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [fresh, legacy], {}, [], feed_title="行内表情回归")
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/emoji.svg")
    async def emoji():
        return Response(EMOJI_SVG, media_type="image/svg+xml")

    @app.get("/fixtures/{name}")
    async def image(name: str):
        if name == "small.jpg":
            photo = base64.b64encode(
                (Path(__file__).parent / "fixtures/reader-mountain.jpg").read_bytes(),
            ).decode()
            # A square photographic fixture, without requiring an image library.
            return Response(
                '<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72">'
                f'<image href="data:image/jpeg;base64,{photo}" width="72" height="72" '
                'preserveAspectRatio="xMidYMid slice"/></svg>', media_type="image/svg+xml",
            )
        return FileResponse(Path(__file__).parent / "fixtures/reader-mountain.jpg")

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", proxy_headers=True)


def measure(page):
    return page.locator("#article-content").evaluate("""root => {
      const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height}};
      const images=Array.from(root.querySelectorAll('img'),e=>{
        const s=getComputedStyle(e), p=getComputedStyle(e.parentElement);
        const range=document.createRange();range.selectNodeContents(e.parentElement);
        const before=document.createRange();
        if(e.previousSibling) before.selectNodeContents(e.previousSibling);
        return {src:e.src,alt:e.alt,html:e.outerHTML,rect:rect(e),font:s.fontSize,parentFont:p.fontSize,
          display:s.display,margin:[s.marginTop,s.marginRight,s.marginBottom,s.marginLeft],
          verticalAlign:s.verticalAlign,cursor:s.cursor,natural:[e.naturalWidth,e.naturalHeight],
          tabIndex:e.tabIndex,role:e.getAttribute('role'),hasPopup:e.getAttribute('aria-haspopup'),
          precedingTextRects:Array.from(before.getClientRects(),r=>({y:r.y,height:r.height})),
          textRects:Array.from(range.getClientRects(),r=>({x:r.x,y:r.y,width:r.width,height:r.height}))};
      });
      return {images,prose:rect(root),scrollWidth:root.scrollWidth,clientWidth:root.clientWidth,
        viewport:[innerWidth,innerHeight],dpr:devicePixelRatio};
    }""")


def tab_to(page, locator, trace):
    for _ in range(25):
        page.keyboard.press("Tab")
        trace.append(page.evaluate("""() => ({tag:document.activeElement.tagName,
          text:document.activeElement.textContent,html:document.activeElement.outerHTML.slice(0,500)})"""))
        if locator.evaluate("e=>e===document.activeElement"):
            return
    raise AssertionError(trace)


def check_url_boundaries(page, base, artifacts, label):
    cases = [
        (EMOJI_URL, True),
        ("https://s.w.org/images/core/emoji/16.0.1/72x72/1f469-200d-1f4bb.png", True),
        (EMOJI_URL.replace("s.w.org", "s.w.org.evil.example"), False),
        (EMOJI_URL.replace("/core/emoji/", "/photos/"), False),
        (EMOJI_URL.replace("1f602.png", "photo.png"), False),
        (EMOJI_URL + "?redirect=photo", False),
        (EMOJI_URL + "#photograph", False),
        (EMOJI_URL.replace("72x72", "72x48"), False),
        (EMOJI_URL.replace("s.w.org", "s.w.org:8443"), False),
        (EMOJI_URL.replace("72x72/1f602.png", "svg/1f602.svg"), False),
        (EMOJI_URL.replace("s.w.org", "images.example.org"), False),
    ]
    body = ''.join(f'<p><img src="{url}" width="72" height="72" alt="😂" '
                   'class="emoji-like arbitrary" style="width:1em"></p>' for url, _ in cases)
    # Local marked images also follow nested prose fonts and figure CSS.
    body += (f'<h2>标题表情 <img class="emoji" src="{base}/fixtures/emoji.svg" alt="标题"></h2>'
             f'<p><small>小字表情 <img class="wp-smiley" src="{base}/fixtures/emoji.svg" '
             'alt="小字"></small></p>'
             f'<figure><p class="emoji">图内文字 <img class="emoji" '
             f'src="{base}/fixtures/emoji.svg" width="1200" height="800" alt="图内"></p></figure>')
    guid = "urn:rss-pipeline:" + hashlib.sha256(b"boundaries").hexdigest()
    rss = ('<rss version="2.0"><channel><title>URL 边界</title><item>'
           f'<guid>{guid}</guid><title>URL 边界与局部字号</title><link>{base}/post</link>'
           f'<description>{escape(body)}</description></item></channel></rss>')
    page.route('**/reader/api/subscriptions', lambda route: route.fulfill(json={
        'subscriptions': [{'id': 'inline-emoji', 'workflow_id': 'inline-emoji', 'kind': 'aggregation',
                           'view': 'article', 'status': 'ready', 'title': '边界夹具',
                           'url': base + '/fixtures/boundaries.xml'}],
    }))
    page.route('**/fixtures/boundaries.xml', lambda route: route.fulfill(
        body=rss, content_type='application/rss+xml'))
    for pattern in ['https://s.w.org*/**', 'https://images.example.org/**']:
        page.route(pattern, lambda route: route.fulfill(body=EMOJI_SVG, content_type='image/svg+xml'))
    page.goto(base + '/reader')
    page.locator('.entry', has_text='URL 边界与局部字号').click()
    from playwright.sync_api import expect

    expect(page.locator('#article-content img')).to_have_count(len(cases) + 3)
    measured = measure(page)
    for (url, is_emoji), item in zip(cases, measured['images'], strict=False):
        assert item['src'] == url
        assert item['display'] == ('inline' if is_emoji else 'block'), item
        assert item['tabIndex'] == (-1 if is_emoji else 0), item
        assert 'emoji-like' not in item['html'] and 'style=' not in item['html'], item
    for item in measured['images'][-3:]:
        assert item['display'] == 'inline' and item['tabIndex'] == -1, item
        assert abs(item['rect']['width'] - float(item['parentFont'][:-2])) < .05, item
        assert abs(item['rect']['height'] - float(item['parentFont'][:-2])) < .05, item
    assert not page.locator('#article-content p.emoji').count()
    page.locator('#article-content h2').scroll_into_view_if_needed()
    page.screenshot(path=str(artifacts / f'{label}-nested-fonts.png'))
    return measured


def check_browser(base, artifacts, baseline=False):
    from playwright.sync_api import expect, sync_playwright

    results = []
    feed_before = urlopen(base + "/feeds/inline-emoji.xml").read()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("light", "dark"):
                label = f"{width}-{theme}"
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    device_scale_factor=1, is_mobile=width == 390, has_touch=width == 390,
                )
                context.route("https://s.w.org/**", lambda route: route.fulfill(
                    body=EMOJI_SVG, content_type="image/svg+xml"))
                page = context.new_page()
                errors, requests, trace = [], [], []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" else None)
                page.on("request", lambda request: requests.append(request.url))
                page.add_init_script("""window.keyEvidence=[];window.clickEvidence=[];
                  document.addEventListener('keydown',e=>window.keyEvidence.push({key:e.key,
                    trusted:e.isTrusted,target:e.target.outerHTML?.slice(0,500)}),true);
                  document.addEventListener('click',e=>window.clickEvidence.push({trusted:e.isTrusted,
                    target:e.target.outerHTML?.slice(0,500)}),true);""")
                page.goto(base + "/reader")
                expect(page.locator(".entry")).to_have_count(2)
                page.locator(".entry", has_text="行内表情与正常照片").click()
                expect(page.locator("#article-content img")).to_have_count(6)
                page.evaluate("document.fonts.ready")
                images = page.locator("#article-content img")
                for image in images.all():
                    image.scroll_into_view_if_needed()
                    image.evaluate("e=>e.decode()")
                page.locator("#article-content p").first.scroll_into_view_if_needed()
                fresh = measure(page)
                page.screenshot(path=str(artifacts / f"{label}-reading.png"))
                emoji_indexes = (0, 1, 2, 5)
                for index in emoji_indexes:
                    item = fresh["images"][index]
                    assert item["display"] == ("block" if baseline else "inline"), item
                    assert item["role"] == ("button" if baseline and index != 5 else None), item
                    assert item["tabIndex"] == (0 if baseline and index != 5 else -1), item
                    if not baseline:
                        assert abs(item["rect"]["width"] - float(item["font"][:-2])) < .05, item
                        assert abs(item["rect"]["height"] - float(item["font"][:-2])) < .05, item
                        assert item["margin"][0] == item["margin"][2] == "0px", item
                        assert item["hasPopup"] is None and 'image-preview' not in item["html"], item
                        if index != 5:
                            assert any(r['y'] < item['rect']['y'] + item['rect']['height']
                                       and r['y'] + r['height'] > item['rect']['y']
                                       for r in item['precedingTextRects']), item
                # Same-size photo with the same alt is still a block image and a preview.
                small, figure = fresh["images"][3:5]
                assert small["display"] == figure["display"] == "block"
                assert small["rect"]["width"] == 72 and small["rect"]["height"] == 72
                assert small["role"] == figure["role"] == "button"
                assert abs(figure["rect"]["width"] / figure["rect"]["height"] - 1.5) < .001
                assert fresh["scrollWidth"] == fresh["clientWidth"]
                assert page.locator('#article-content [style], #article-content .arbitrary, '
                                    '#article-content .site-header, #article-content [onerror]').count() == 0
                before = page.locator('#article-content a[href$="/before"]')
                after = page.locator('#article-content a[href$="/after"]')
                tab_to(page, before, trace)
                page.keyboard.press("Tab")
                first_tab = page.evaluate("document.activeElement.outerHTML")
                if baseline:
                    expect(images.nth(0)).to_be_focused()
                else:
                    expect(after).to_be_focused()
                    page.screenshot(path=str(artifacts / f"{label}-tab-after-emoji.png"))
                    # Clicking a plain emoji must not open the viewer.
                    images.nth(0).click()
                    expect(page.locator("#image-lightbox")).not_to_be_visible()
                tab_to(page, images.nth(3), trace)
                page.keyboard.press("Enter")
                dialog = page.locator("#image-lightbox")
                expect(dialog).to_be_visible()
                expect(page.locator("#lightbox-image")).to_be_visible()
                expect(page.locator("#lightbox-position")).to_have_text("4 / 6" if baseline else "1 / 2")
                page.keyboard.press("ArrowRight")
                expect(page.locator("#lightbox-image")).to_have_attribute("alt", "正常山景照片")
                page.screenshot(path=str(artifacts / f"{label}-normal-photo-keyboard.png"))
                page.keyboard.press("Escape")
                expect(images.nth(3)).to_be_focused()
                # Linked emoji retains its original anchor, without a viewer handler.
                if not baseline:
                    linked = page.locator('#article-content a:has(img[alt="链接表情"])')
                    assert linked.get_attribute("aria-haspopup") is None
                    with page.expect_popup() as popup:
                        linked.click()
                    popup.value.wait_for_load_state()
                    assert popup.value.url == base + "/fixtures/emoji.svg"
                    popup.value.close()
                page.locator("#back-to-list").click()
                page.locator(".entry", has_text="旧已发布无标记条目").click()
                for image in page.locator("#article-content img").all():
                    image.scroll_into_view_if_needed()
                    image.evaluate("e=>e.decode()")
                legacy = measure(page)
                assert legacy["images"][0]["display"] == ("block" if baseline else "inline")
                assert legacy["images"][1]["display"] == "block"
                assert not page.locator('#article-content [style], #article-content .arbitrary, '
                                        '#article-content [onerror]').count()
                page.screenshot(path=str(artifacts / f"{label}-legacy.png"))
                legacy_trace = []
                tab_to(page, page.locator('#article-content a[href$="/before"]'), legacy_trace)
                page.keyboard.press("Tab")
                if baseline:
                    expect(page.locator("#article-content img").first).to_be_focused()
                else:
                    expect(page.locator('#article-content a[href$="/after"]')).to_be_focused()
                assert page.evaluate("window.unsafeRan") is None
                assert not errors, errors
                assert all(url.startswith(base + "/") or url == EMOJI_URL for url in requests)
                keys = page.evaluate("window.keyEvidence")
                assert keys and all(event["trusted"] for event in keys), keys
                clicks = page.evaluate("window.clickEvidence")
                boundaries = None if baseline else check_url_boundaries(page, base, artifacts, label)
                assert not errors, errors
                results.append({"label": label, "fresh": fresh, "legacy": legacy,
                                "firstTabAfterBeforeLink": first_tab, "focusTrace": trace,
                                "legacyFocusTrace": legacy_trace, "keys": keys,
                                "clicks": clicks, "urlBoundaries": boundaries, "errors": errors})
                context.close()
        version = browser.version
        browser.close()
    feed_after = urlopen(base + "/feeds/inline-emoji.xml").read()
    assert feed_before == feed_after
    output = {"chromium": version, "baseline": baseline, "base": base,
              "publishedFeedUnchanged": True, "feedSha256": hashlib.sha256(feed_before).hexdigest(),
              "results": results}
    (artifacts / "computed-keyboard.json").write_text(json.dumps(output, ensure_ascii=False, indent=2))
    (artifacts / "published-feed.xml").write_bytes(feed_before)
    print(json.dumps({"chromium": version, "baseline": baseline, "cases": len(results),
                      "errors": [], "publishedFeedUnchanged": True}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reader-inline-emoji-") as temporary:
            serve(Path(temporary), args.port)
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
                    time.sleep(.1)
            else:
                raise TimeoutError("Emoji fixture did not start")
            check_browser(base, args.artifacts, args.baseline)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
