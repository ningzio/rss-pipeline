"""Video embeds in isolated staging, with optional real RSSHub weekly input.

Run with Playwright's Python and --artifacts outside git. --live-feed accepts
an externally downloaded /bilibili/weekly XML file; live players are never mocked.
The default matrix uses synthetic HTML so failure/security tests are repeatable.
Live acceptance checks the official player shell, per T-102's clarification:
playback must be confirmed later on the user's network, outside datacenter bans.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PLAYER = "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD"
MEDIA_NS = "http://search.yahoo.com/mrss/"


def serve(state, port, live_feed):
    import uvicorn
    from fastapi.responses import FileResponse

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.config_file import dump_yaml
    from rss_pipeline.items import parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    catalog = [("video", "视频夹具", "video"), ("article", "文章夹具", "article"),
               ("social", "社媒夹具", "social")]
    if live_feed:
        catalog.append(("weekly", "B站每周必看", "video"))
    settings = Config.model_validate({
        "workflows": [
            {"id": key, "title": title, "interval": "1d", "keep_latest": 100,
             "sources": [{"url": f"https://fixtures.example.org/{key}.xml"}]}
            for key, title, _ in catalog
        ],
        "subscriptions": [
            {"id": key, "workflow_id": key, "title": title, "view": view, "kind": "aggregation"}
            for key, title, view in catalog
        ],
    })
    config_path = state / "fixture.yaml"
    config_path.write_text(dump_yaml(settings.model_dump(mode="json")))
    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(config_path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "video-fixture-only"
    database = Database(state / "_pipeline.sqlite3")
    base = f"http://127.0.0.1:{port}"
    cover = f'<img src="{base}/fixtures/cover.jpg" alt="测试封面">'
    markup = (f'<iframe src="{PLAYER}" onload="window.badFeed=true"></iframe>'
              '<iframe src="https://evil.example.org/attack"></iframe>'
              '<script>window.badFeed=true</script>' + cover + '<p>完整的视频介绍。</p>')
    for workflow, (_, title, _) in zip(settings.workflows, catalog, strict=True):
        if workflow.id == "weekly":
            body = live_feed.read_bytes()
        else:
            root = ET.Element("rss", version="2.0")
            channel = ET.SubElement(root, "channel")
            ET.SubElement(channel, "title").text = title
            for key, name, html in (
                ("embed", "内嵌视频夹具", markup),
                ("cover", "无内嵌视频夹具", cover + "<p>仅封面和原文。</p>"),
                ("unsafe", "不可信 iframe 夹具", cover + '<iframe src="https://evil.example.org"></iframe>'),
                ("only", "仅播放器夹具", f'<iframe src="{PLAYER}"></iframe>'),
            ):
                node = ET.SubElement(channel, "item")
                for tag, value in (("guid", key), ("title", name), ("description", html),
                                   ("link", f"https://fixtures.example.org/{key}")):
                    ET.SubElement(node, tag).text = value
            body = ET.tostring(root)
        items = parse_feed(body, workflow.sources[0], str(workflow.sources[0].url))
        Store(database, workflow.id).ingest(
            workflow.sources[0].key, items, {}, [], feed_title=title,
        )
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/cover.jpg")
    async def image():
        return FileResponse(ROOT / "tests/fixtures/reader-mountain.jpg")

    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=True, log_level="warning")


def nav(page, name):
    selector = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(selector + f' [data-view="{name}"]').click()


def open_entry(page, name):
    from playwright.sync_api import expect

    row = page.locator(".entry").filter(has=page.get_by_text(name, exact=True))
    # A social card's central image opens the gallery; use its byline to open
    # the reading layer and assert its identity instead of inspecting stale DOM.
    if row.locator(".social-byline").count():
        row.locator(".social-byline").click()
    else:
        row.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    expect(page.locator("#article-title")).to_have_text(name)
    expect(page.locator("#reader-loading")).to_be_hidden()


def close_entry(page):
    page.locator("#article-title").focus()
    page.keyboard.press("Escape")
    from playwright.sync_api import expect
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#article-content iframe")).to_have_count(0)


def geometry(page):
    frame = page.locator(".video-embed iframe")
    box = frame.bounding_box()
    assert abs(box["width"] / box["height"] - 16 / 9) < .01, box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#article-content").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert frame.get_attribute("sandbox") == "allow-scripts allow-same-origin allow-presentation"
    assert frame.get_attribute("referrerpolicy") == "no-referrer"
    assert frame.get_attribute("allow") == "fullscreen; picture-in-picture; encrypted-media"
    assert "autoplay=0" in frame.get_attribute("src")
    assert frame.get_attribute("srcdoc") is None
    return box


def synthetic(browser, base, out, width, height, theme):
    from browser_reader_views import source
    from playwright.sync_api import expect

    context = browser.new_context(viewport={"width": width, "height": height},
                                  color_scheme=theme, has_touch=width < 768,
                                  service_workers="block")
    context.route("https://player.bilibili.com/**", lambda route: route.fulfill(
        content_type="text/html", body='<body><button>播放夹具视频</button></body>',
    ))
    page = context.new_page()
    errors, unsafe = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: unsafe.append(request.url)
            if "evil.example.org" in request.url else None)
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(4)
    nav(page, "video")
    source(page, "视频夹具")
    expect(page.locator("#article-list iframe")).to_have_count(0)
    expect(page.locator("#article-list .entry-thumbnail")).to_have_count(3)
    open_entry(page, "内嵌视频夹具")
    with urlopen(base + "/feeds/video.xml") as response:
        output = next(node for node in ET.fromstring(response.read()).findall("channel/item")
                      if node.findtext("link") == "https://fixtures.example.org/embed")
    assert output.find(f"{{{MEDIA_NS}}}player") is not None
    publication = parsedate_to_datetime(output.findtext("pubDate"))
    expect(page.locator("#article-date")).to_have_attribute(
        "datetime", publication.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    )
    expect(page.frame_locator(".video-embed iframe").get_by_role("button")).to_be_visible()
    geometry(page)
    page.screenshot(path=str(out / f"{width}-{theme}-fixture-player.png"))
    assert not page.evaluate("window.badFeed || false")
    page.get_by_role("button", name="显示封面", exact=True).click()
    expect(page.locator(".video-embed iframe")).to_have_count(0)
    expect(page.locator(".video-embed-cover")).to_be_visible()
    expect(page.locator("#original-link")).to_have_attribute("href", "https://fixtures.example.org/embed")
    page.get_by_role("button", name="重新加载播放器").click()
    expect(page.locator(".video-embed iframe")).to_be_visible()
    close_entry(page)
    open_entry(page, "无内嵌视频夹具")
    expect(page.locator("#article-content iframe")).to_have_count(0)
    expect(page.locator("#article-content img")).to_be_visible()
    expect(page.locator("#original-link")).to_have_attribute("href", "https://fixtures.example.org/cover")
    page.screenshot(path=str(out / f"{width}-{theme}-no-embed.png"))
    close_entry(page)
    open_entry(page, "不可信 iframe 夹具")
    expect(page.locator("#article-content iframe")).to_have_count(0)
    close_entry(page)
    open_entry(page, "仅播放器夹具")
    expect(page.locator(".video-embed iframe")).to_be_visible()
    expect(page.locator("#article-body-empty")).to_be_hidden()
    close_entry(page)
    for view in ("article", "social"):
        nav(page, view)
        open_entry(page, "内嵌视频夹具")
        expect(page.locator("#article-content iframe, #article-content script")).to_have_count(0)
        expect(page.locator("#article-content")).to_contain_text("完整的视频介绍。")
        page.screenshot(path=str(out / f"{width}-{theme}-{view}-sanitized.png"))
        close_entry(page)
    nav(page, "video")
    source(page, "视频夹具")
    # A hung frame has no load event: advance only the timeout after starting it.
    context.unroute("https://player.bilibili.com/**")
    pending = []
    context.route("https://player.bilibili.com/**", lambda route: pending.append(route))
    page.clock.install()
    open_entry(page, "内嵌视频夹具")
    expect(page.get_by_role("status").filter(has_text="播放器加载中…")).to_be_visible()
    page.clock.fast_forward(15001)
    expect(page.locator(".video-embed iframe")).to_have_count(0)
    expect(page.locator(".video-embed-cover")).to_be_visible()
    expect(page.locator(".video-embed-controls")).to_contain_text("播放器加载超时")
    page.screenshot(path=str(out / f"{width}-{theme}-timeout-cover.png"))
    close_entry(page)
    for route in pending:
        route.abort()
    context.unroute("https://player.bilibili.com/**")
    # Chromium deliberately fires load for opaque iframe network failures.
    # The persistent cover control must still recover this case.
    context.route("https://player.bilibili.com/**", lambda route: route.abort())
    open_entry(page, "内嵌视频夹具")
    page.get_by_role("button", name="显示封面", exact=True).click()
    expect(page.locator(".video-embed-cover")).to_be_visible()
    expect(page.locator("#article-content iframe")).to_have_count(0)
    close_entry(page)
    # Exercise the browser boundary too, bypassing the server's validation.
    with urlopen(base + "/feeds/video.xml") as response:
        body = response.read()
    for url in ("https://player.bilibili.com.evil.example.org/player.html?aid=1",
                "https://user@player.bilibili.com/player.html?aid=1", "javascript:alert(1)"):
        root = ET.fromstring(body)
        for node in root.findall(f".//{{{MEDIA_NS}}}player"):
            node.set("url", url)
        # Also assert feed-supplied HTML iframes stay dropped at the client.
        for node in root.findall(".//{http://purl.org/rss/1.0/modules/content/}encoded"):
            node.text = (node.text or "") + '<iframe src="https://evil.example.org"></iframe>'
        context.route("**/feeds/video.xml", lambda route, request, xml=ET.tostring(root): route.fulfill(
            content_type="application/rss+xml", body=xml,
        ))
        page.reload()
        open_entry(page, "内嵌视频夹具")
        expect(page.locator("#article-content iframe")).to_have_count(0)
        close_entry(page)
        context.unroute("**/feeds/video.xml")
    assert not errors, errors
    assert not unsafe, unsafe
    context.close()
    return {"javascript_errors": errors, "unsafe_requests": unsafe,
            "player_and_publication_date": True,
            "player_geometry_and_sandbox": True, "fallbacks_and_cleanup": True,
            "article_social_sanitizing": True, "client_allowlist": True}


def live_shell(browser, base, out, width, height, theme):
    from playwright.sync_api import expect

    context = browser.new_context(viewport={"width": width, "height": height},
                                  color_scheme=theme, has_touch=width < 768,
                                  is_mobile=width < 768, service_workers="block")
    page = context.new_page()
    page_errors = []
    provider_statuses = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on("response", lambda response: provider_statuses.append(response.status)
            if response.url.startswith("https://api.bilibili.com/x/web-interface/wbi/view/detail?")
            else None)
    # Playwright's pageerror includes every child frame and opaque rejections
    # sometimes have no stack. Record top-window errors directly so failures
    # in the real third-party player are reported without misattributing them.
    page.add_init_script("""if (window === window.top) {
      window.videoTestAppErrors = [];
      addEventListener('error', e => window.videoTestAppErrors.push(e.message));
      addEventListener('unhandledrejection', e => window.videoTestAppErrors.push(String(e.reason)));
    }""")
    with urlopen(base + "/feeds/weekly.xml") as response:
        items = ET.fromstring(response.read()).findall("channel/item")
    assert items and all(item.find(f"{{{MEDIA_NS}}}player") is not None for item in items)
    item = items[0]
    guid = item.findtext("guid").rsplit(":", 1)[-1][:12]
    page.goto(base + "/reader/feeds/weekly/entries/" + guid, wait_until="domcontentloaded")
    frame_node = page.locator(".video-embed iframe")
    expect(frame_node).to_be_visible(timeout=30000)
    geometry(page)
    frame = frame_node.element_handle().content_frame()
    frame.wait_for_selector("#shinonome video", state="attached", timeout=30000)
    frame.wait_for_function("Boolean(window.player)", timeout=30000)
    # Let metadata settle for the evidence, without requesting playback or
    # treating decoded frames from Bilibili's error.mp4 as the actual video.
    frame.locator("video").evaluate("""v => new Promise(resolve => {
      if (v.readyState >= 1) { resolve(); return; }
      v.addEventListener('loadedmetadata', () => resolve(), {once: true});
      v.addEventListener('error', () => resolve(), {once: true});
      setTimeout(resolve, 5000);
    })""")
    metrics = frame.locator("video").evaluate("""v => ({
      readyState: v.readyState, width: v.videoWidth, height: v.videoHeight,
      duration: Number.isFinite(v.duration) ? v.duration : null,
      providerErrorClip: /\\/error\\.mp4(?:[?#]|$)/u.test(v.currentSrc)
    })""")
    frame.locator("video").evaluate("v => v.pause()")
    page.evaluate("document.fonts.ready")
    page.screenshot(path=str(out / f"{width}-{theme}-live-shell.png"))
    page.locator(".video-embed-stage").screenshot(path=str(out / f"{width}-{theme}-live-frame.png"))
    app_errors = page.evaluate("window.videoTestAppErrors")
    assert not app_errors, app_errors
    src = frame_node.get_attribute("src")
    page.get_by_role("button", name="显示封面", exact=True).click()
    expect(page.locator(".video-embed-cover")).to_be_visible()
    page.wait_for_function("""() => {
      const img = document.querySelector('.video-embed-cover');
      return img.complete && img.naturalWidth > 0;
    }""")
    page.screenshot(path=str(out / f"{width}-{theme}-live-cover.png"))
    context.close()
    return {"title": item.findtext("title"), "player_url": src, "video": metrics,
            "source_items_with_player": len(items), "official_shell_initialized": True,
            "playback_verified": False,
            "playback_note": "Deferred to the user's network/device per T-102 clarification; "
                             "the provider error clip is never counted as successful playback.",
            "provider_detail_http_statuses": provider_statuses,
            "app_errors": app_errors, "third_party_player_errors": page_errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--live-feed", type=Path)
    parser.add_argument("--serve-state", type=Path)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.serve_state:
        serve(args.serve_state, args.port, args.live_feed)
        return
    from playwright.sync_api import sync_playwright

    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside the repository"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-video-") as temporary:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        command = [str(ROOT / ".venv/bin/python"), str(Path(__file__).resolve()),
                   "--serve-state", temporary, "--port", str(port)]
        if args.live_feed:
            command.extend(["--live-feed", str(args.live_feed.resolve())])
        with (out / "staging.log").open("w") as log:
            server = subprocess.Popen(command, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
                                      stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Staging fixture did not start")
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    result = {"chromium": browser.version, "matrix": {}, "live_shell": {}}
                    for width, height in ((1440, 1000), (390, 844)):
                        for theme in ("light", "dark"):
                            label = f"{width}-{theme}"
                            print("Testing " + label, flush=True)
                            result["matrix"][label] = synthetic(browser, base, out, width, height, theme)
                            if args.live_feed:
                                result["live_shell"][label] = live_shell(browser, base, out, width, height, theme)
                    browser.close()
                (out / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
