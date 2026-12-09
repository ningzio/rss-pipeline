"""Unified player checks with isolated staging and optional public source snapshots.

Run with --artifacts outside git and --clip pointing at a playable MP4/WebM.
External player shells are mocked in the deterministic matrix. --live also
captures real official player shells; upstream restrictions are recorded.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MEDIA_NS = "http://search.yahoo.com/mrss/"
PLAYER = "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD"
YOUTUBE = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
X_FILE = "https://video.twimg.com/ext_tw_video/fixture/pu/vid/1280x720/clip.mp4?tag=12"


def serve(args):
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
               ("social", "X 社媒夹具", "social")]
    for key, path in (("weekly", args.bilibili_feed), ("youtube", args.youtube_feed)):
        if path:
            catalog.append((key, key + " 公开源", "video"))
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
    state = args.state
    state.mkdir(parents=True, exist_ok=True)
    config_path = state / "fixture.yaml"
    config_path.write_text(dump_yaml(settings.model_dump(mode="json")))
    os.environ.update({
        "RSS_PIPELINE_CONFIG": str(config_path), "RSS_PIPELINE_EDITABLE_CONFIG": str(config_path),
        "RSS_PIPELINE_STATE_DIR": str(state), "RSS_PIPELINE_ADMIN_TOKEN": "video-fixture-only",
    })
    base = f"http://127.0.0.1:{args.port}"
    cover = f'<img src="{base}/fixtures/cover.jpg" alt="视频封面">'
    cases = [
        ("bilibili", "Bilibili 内嵌视频", f'<iframe src="{PLAYER}"></iframe>' + cover, "https://example.org/bili", None),
        ("youtube", "YouTube 内嵌视频", cover + "<p>公开示例视频。</p>", YOUTUBE, None),
        ("file", "直链 MP4 视频", cover + "<p>原生文件播放器。</p>", "https://example.org/file", base + "/fixtures/clip.mp4"),
        ("x", "[测试作者] X 视频帖子", f'<p>带有直链视频的 X 帖子。</p><video poster="{base}/fixtures/cover.jpg"><source src="{X_FILE}"></video>', "https://x.com/fixture/status/123", None),
        ("empty", "无视频公告", cover + "<p>源属于视频，条目没有视频。</p>", "https://example.org/notice", None),
        ("hls", "不支持 HLS", f'<video poster="{base}/fixtures/cover.jpg" src="https://video.twimg.com/clip.m3u8"></video>', "https://example.org/hls", None),
        ("unsafe", "第三方 iframe", cover + '<iframe src="https://evil.example.org/player"></iframe><script>window.badFeed=true</script>', "https://example.org/unsafe", None),
        ("broken", "加载失败视频", cover, "https://example.org/broken", base + "/fixtures/broken.mp4"),
    ]
    database = Database(state / "_pipeline.sqlite3")
    for workflow in settings.workflows:
        if workflow.id in {"weekly", "youtube"}:
            path = args.bilibili_feed if workflow.id == "weekly" else args.youtube_feed
            body = path.read_bytes()
        else:
            root = ET.Element("rss", version="2.0")
            channel = ET.SubElement(root, "channel")
            ET.SubElement(channel, "title").text = workflow.title
            for key, title, markup, link, enclosure in cases:
                node = ET.SubElement(channel, "item")
                for tag, value in (("guid", key), ("title", title), ("description", markup), ("link", link)):
                    ET.SubElement(node, tag).text = value
                if enclosure:
                    ET.SubElement(node, "enclosure", url=enclosure, type="video/mp4", length=str(args.clip.stat().st_size))
            body = ET.tostring(root)
        source = workflow.sources[0]
        Store(database, workflow.id).ingest(source.key, parse_feed(body, source, str(source.url)), {}, [], feed_title=workflow.title)
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/cover.jpg")
    async def cover_image():
        return FileResponse(ROOT / "tests/fixtures/reader-mountain.jpg")

    @app.get("/fixtures/clip.mp4")
    async def video():
        return FileResponse(args.clip, media_type="video/mp4")

    @app.get("/fixtures/broken.mp4")
    async def broken_video():
        return FileResponse(ROOT / "tests/fixtures/reader-mountain.jpg", media_type="video/mp4")

    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=True, log_level="warning")


def load(page, base):
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).not_to_have_count(0)


def select_view(page, name):
    if page.viewport_size["width"] < 768:
        page.locator("#continuity-views").click()
    nav = "#view-rail" if page.viewport_size["width"] >= 768 else "#view-bottom"
    page.locator(nav + f' [data-view="{name}"]').click()


def open_item(page, base, feed, title):
    with urlopen(base + f"/feeds/{feed}.xml") as response:
        root = ET.fromstring(response.read())
    node = next(item for item in root.findall("channel/item") if title in item.findtext("title"))
    guid = node.findtext("guid").rsplit(":", 1)[1]
    page.goto(base + f"/reader/feeds/{feed}/entries/{guid[:12]}", wait_until="domcontentloaded")
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled()


def geometry(page):
    stage = page.locator(".video-stage")
    box = stage.bounding_box()
    assert abs(box["width"] / box["height"] - 16 / 9) < .02, box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#article-view").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    return {"width": box["width"], "height": box["height"]}


def playback(page):
    video = page.locator(".reader-video video")
    expect(video).to_have_count(1)
    page.wait_for_function("() => document.querySelector('.reader-video video').readyState >= 2")
    video.evaluate("node => node.play()")
    page.wait_for_function("() => document.querySelector('.reader-video video').currentTime > .15")
    assert video.evaluate("node => node.controls && node.playsInline && !node.paused && !node.error")
    return video.evaluate("node => ({time: node.currentTime, duration: node.duration, width: node.videoWidth, height: node.videoHeight})")


def security(page, base):
    return page.evaluate("""async base => {
      const {readVideoDescriptor} = await import('/reader/assets/reader-video.js?v=20261209.197');
      const cases = ['https://www.youtube.com.evil.example/embed/aqz-KE-bpKQ',
        'https://www.youtube.com:443/embed/aqz-KE-bpKQ',
        'https://www.youtube.com/redirect/aqz-KE-bpKQ',
        'https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=1',
        'https://player.bilibili.com/player.html?aid=1&aid=2',
        'https://player.bilibili.com/player.html?aid=1&redirect=bad'];
      for (const url of cases) {
        const item = new DOMParser().parseFromString(`<item xmlns:m="http://search.yahoo.com/mrss/"><m:player/></item>`, 'application/xml').documentElement;
        item.firstElementChild.setAttribute('url', url);
        if (readVideoDescriptor(item, base)) throw Error('unsafe player: ' + url);
      }
      return {rejected: cases.length};
    }""", base)


def matrix(browser, base, out, clip, width, theme):
    errors = []
    context = browser.new_context(viewport={"width": width, "height": 1000 if width > 500 else 844}, color_scheme=theme, has_touch=width < 500)
    context.route("https://player.bilibili.com/**", lambda route: route.fulfill(content_type="text/html", body="<html><meta charset='utf-8'><body style='margin:0;background:#292c25;color:#e2dece;display:grid;place-items:center;height:100vh'>Bilibili · 合成播放器外壳</body></html>"))
    context.route("https://www.youtube.com/embed/**", lambda route: route.fulfill(content_type="text/html", body="<html><meta charset='utf-8'><body style='margin:0;background:#292c25;color:#e2dece;display:grid;place-items:center;height:100vh'>YouTube · 合成播放器外壳</body></html>"))
    context.route("https://video.twimg.com/**", lambda route: route.fulfill(content_type="video/mp4", body=clip.read_bytes()))
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    label = f"{width}-{theme}"
    load(page, base)
    select_view(page, "video")
    assert page.locator(".entry").evaluate_all("nodes => nodes.filter(node => JSON.parse(node.dataset.entry)[0] === 'video').length") == 5
    titles = page.locator(".entry").all_text_contents()
    assert not any(any(text in title for text in ("无视频公告", "不支持 HLS", "第三方 iframe")) for title in titles)
    assert page.locator(".entry iframe, .entry video").count() == 0
    result = {"video_view_pure": True, "security": security(page, base)}
    page.screenshot(path=str(out / f"{label}-video-view.png"))
    for title in ("Bilibili", "YouTube", "直链 MP4"):
        page.locator(".video-entry").filter(has_text=title).locator(".video-preview").click()
        stage = page.locator(".video-inline .video-stage").bounding_box()
        media = page.locator(".video-inline iframe, .video-inline video")
        expect(media).to_be_visible()
        box = media.bounding_box()
        for dimension in ("x", "y", "width", "height"):
            assert abs(stage[dimension] - box[dimension]) <= 1, (stage, box)
        if title == "直链 MP4":
            result["inline_playback"] = playback(page)
            page.screenshot(path=str(out / f"{label}-inline-mp4.png"))
        page.get_by_role("button", name="收起播放器", exact=True).click()
    result["inline_media_fills_stage"] = True
    for provider in ("bilibili", "youtube"):
        open_item(page, base, "video", "Bilibili" if provider == "bilibili" else "YouTube")
        frame = page.locator(".reader-video iframe")
        expect(frame).to_have_count(1)
        expect(frame).to_be_visible()
        expect(page.locator(".reader-video")).to_have_attribute("data-provider", provider)
        expect(frame).to_have_attribute("sandbox", "allow-scripts allow-same-origin allow-presentation")
        expect(frame).to_have_attribute("referrerpolicy", "strict-origin-when-cross-origin")
        assert "fullscreen" in frame.get_attribute("allow")
        expect(page.locator(".video-cover")).to_be_hidden()
        result[provider] = geometry(page)
        page.screenshot(path=str(out / f"{label}-{provider}.png"))
        page.get_by_role("button", name="显示封面", exact=True).click()
        expect(frame).to_have_count(0)
        expect(page.locator(".video-cover img")).to_be_visible()
        page.get_by_role("button", name="重新加载播放器").click()
        expect(frame).to_have_count(1)
    for feed, title in (("video", "直链 MP4"), ("social", "X 视频帖子"), ("article", "YouTube")):
        open_item(page, base, feed, title)
        page.locator("#back-to-list").click()
        open_item(page, base, feed, title)
        expect(page.locator(".reader-video")).to_have_count(1)
        if feed == "article":
            expect(page.locator(".reader-video iframe")).to_have_count(1)
            result["article_embed"] = True
        else:
            result[feed + "_playback"] = playback(page)
            result[feed + "_geometry"] = geometry(page)
            fullscreen = page.get_by_role("button", name="全屏播放")
            if fullscreen.is_visible():
                fullscreen.click()
                page.wait_for_function("() => document.fullscreenElement !== null")
                page.evaluate("document.exitFullscreen()")
                page.wait_for_function("() => document.fullscreenElement === null")
                result[feed + "_fullscreen"] = True
        page.screenshot(path=str(out / f"{label}-{feed}.png"))
    open_item(page, base, "video", "加载失败")
    expect(page.locator(".reader-video video")).to_have_count(0)
    expect(page.locator(".video-status")).to_contain_text("失败")
    expect(page.locator(".video-cover img")).to_be_visible()
    page.screenshot(path=str(out / f"{label}-failed.png"))
    page.clock.install()
    pending = []
    context.route("https://www.youtube.com/embed/**", lambda route: pending.append(route))
    open_item(page, base, "video", "YouTube")
    expect(page.locator(".video-status")).to_contain_text("正在加载")
    page.clock.fast_forward(15001)
    expect(page.locator(".reader-video iframe")).to_have_count(0)
    expect(page.locator(".video-status")).to_contain_text("超时")
    expect(page.locator(".video-cover img")).to_be_visible()
    page.screenshot(path=str(out / f"{label}-timeout.png"))
    for route in pending:
        route.abort()
    context.unroute("https://www.youtube.com/embed/**")
    page.clock.resume()
    result["timeout_cover"] = True
    open_item(page, base, "social", "X 视频帖子")
    playback(page)
    page.evaluate("window.detachedVideo = document.querySelector('.reader-video video')")
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    assert page.evaluate("window.detachedVideo.paused && !window.detachedVideo.hasAttribute('src')")
    expect(page.locator(".reader-video iframe, .reader-video video")).to_have_count(0)
    result["close_stops_playback"] = True
    for title in ("无视频公告", "不支持 HLS", "第三方 iframe"):
        open_item(page, base, "video", title)
        expect(page.locator(".reader-video, #article-content iframe, #article-content video")).to_have_count(0)
        expect(page.locator("#original-link")).to_have_attribute("href", "https://example.org/" + {"无视频公告": "notice", "不支持 HLS": "hls", "第三方 iframe": "unsafe"}[title])
        assert not page.evaluate("Boolean(window.badFeed)")
        page.screenshot(path=str(out / f"{label}-fallback-{title}.png"))
    load(page, base)
    assert any("无视频公告" in title for title in page.locator(".entry").all_text_contents())
    result["nonvideo_visible_in_article"] = True
    assert page.locator(".entry").count() >= 3
    result["article_fallback_stays_reachable"] = True
    assert not errors, errors
    result["javascript_errors"] = errors
    context.close()
    return result


def live(browser, base, out, width, feed):
    context = browser.new_context(viewport={"width": width, "height": 1000 if width > 500 else 844}, has_touch=width < 500)
    page = context.new_page()
    responses = []
    page.on("response", lambda response: responses.append({"url": response.url, "status": response.status}) if response.request.resource_type == "document" else None)
    load(page, base)
    select_view(page, "video")
    rows = page.locator(".entry").all()
    target = next(node for node in rows if json.loads(node.get_attribute("data-entry"))[0] == feed)
    target.click()
    expect(page.locator(".reader-video iframe")).to_have_count(1)
    expect(page.locator(".reader-video iframe")).to_be_visible()
    page.wait_for_timeout(6000)
    result = {"src": page.locator(".reader-video iframe").get_attribute("src"), "documents": responses,
              "frame_urls": [frame.url for frame in page.frames], "geometry": geometry(page)}
    frame = page.locator(".reader-video iframe").element_handle().content_frame()
    result["shell"] = frame.evaluate("({title: document.title, videos: document.querySelectorAll('video').length})")
    if feed == "youtube":
        button = frame.locator(".ytp-large-play-button")
        if button.is_visible():
            button.click()
            page.wait_for_timeout(5000)
        result["playback"] = frame.locator("video").evaluate_all("nodes => nodes.map(node => ({time:node.currentTime, paused:node.paused, readyState:node.readyState, width:node.videoWidth, error:node.error?.code || null}))")
    page.screenshot(path=str(out / f"{width}-live-{feed}.png"))
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--clip", type=Path, required=True)
    parser.add_argument("--bilibili-feed", type=Path)
    parser.add_argument("--youtube-feed", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.serve:
        return serve(args)
    out = args.artifacts.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="rss-video-") as state:
        with (out / "staging.log").open("w") as log:
            command = [sys.executable, __file__, "--serve", "--state", state, "--port", str(port), "--clip", str(args.clip.resolve())]
            for flag, value in (("--bilibili-feed", args.bilibili_feed), ("--youtube-feed", args.youtube_feed)):
                if value:
                    command.extend([flag, str(value.resolve())])
            server = subprocess.Popen(command, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("staging did not start")
                result = {"fixtures": "isolated config/SQLite; public clip bytes substituted at synthetic X CDN URL; embed shells mocked only in matrix", "matrix": {}, "live": {}}
                with sync_playwright() as driver:
                    browser = driver.chromium.launch()
                    result["chromium"] = browser.version
                    for width in (1440, 390):
                        for theme in ("light", "dark"):
                            print(f"Checking {width}-{theme}", flush=True)
                            result["matrix"][f"{width}-{theme}"] = matrix(browser, base, out, args.clip, width, theme)
                        if args.live:
                            for feed in ("weekly" if args.bilibili_feed else "video", "youtube" if args.youtube_feed else "video"):
                                result["live"][f"{width}-{feed}"] = live(browser, base, out, width, feed)
                    browser.close()
                (out / "video-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
