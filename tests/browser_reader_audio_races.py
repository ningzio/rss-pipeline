"""Race regression for rapid podcast switches while earlier media requests stall."""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_audio import nav
from browser_reader_podcast_review import install
from playwright.sync_api import expect, sync_playwright


def delayed_media_server(body, delays):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asset_id = urlparse(self.path).path.rsplit("/", 1)[-1]
            time.sleep(delays.get(asset_id, 0))
            start, end = 0, len(body) - 1
            status = 200
            content_range = None
            requested_range = self.headers.get("Range", "")
            if requested_range.startswith("bytes="):
                bounds = requested_range.removeprefix("bytes=").split("-", 1)
                start = int(bounds[0] or 0)
                end = min(int(bounds[1]) if bounds[1] else end, end)
                status = 206
                content_range = f"bytes {start}-{end}/{len(body)}"
            payload = body[start:end + 1]
            try:
                self.send_response(status)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(payload)))
                if content_range:
                    self.send_header("Content-Range", content_range)
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.delay_map = delays
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def run_case(browser, base, output, server, width, height, theme):
    mobile = width < 768
    label = f"{width}-{theme}"
    context = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme=theme,
        device_scale_factor=2,
        is_mobile=mobile,
        has_touch=mobile,
        service_workers="block",
        reduced_motion="reduce",
    )
    _, assets = install(context, base, "normal")
    original = context.request.get(base + "/reader/api/audio").json()["assets"]
    native = next(asset for asset in original if asset["kind"] == "native")
    media_response = context.request.get(base + native["media_url"])
    assert media_response.ok, media_response.status
    body = media_response.body()
    assert body.startswith(b"ID3"), "fixture response must be an MP3"

    # Keep the newest track fast while the first two play() promises are
    # invalidated by changing the media source.
    requested = [asset for asset in assets if asset["kind"] == "native"][:3]
    server.delay_map.clear()
    server.delay_map.update({requested[0]["id"]: 1.0, requested[1]["id"]: 0.7, requested[2]["id"]: 0.05})
    for asset in assets:
        asset["media_url"] = f"http://127.0.0.1:{server.server_port}/media/{asset['id']}"

    page = context.new_page()
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.goto(base + "/reader")
    nav(page, "podcast")
    expect(page.locator(".podcast-entry")).to_have_count(24)

    requested_titles = [asset["title"] for asset in requested]
    for title in requested_titles:
        row = page.locator(".podcast-entry[data-audio-asset]").filter(
            has=page.locator(".podcast-title", has_text=title)
        ).first
        row.locator("[data-audio-row-toggle]").click()

    page.wait_for_function(
        "() => { const audio = document.querySelector('audio'); "
        "return audio && !audio.paused && audio.currentTime > .1; }",
        timeout=10_000,
    )
    # Let the delayed, superseded requests settle before checking player copy.
    page.wait_for_timeout(1_200)
    expect(row.locator("[data-audio-row-toggle]")).to_have_attribute("aria-label", "暂停")
    media = page.locator("audio").evaluate("audio => ({paused:audio.paused, currentTime:audio.currentTime, error:audio.error?.code ?? null})")
    mini_title = page.locator("#audio-bar .audio-bar-name").inner_text()
    page.locator("#audio-bar .audio-bar-title").click()
    panel_title = page.locator(".audio-playing-title").inner_text()
    player_errors = page.locator(".audio-panel .audio-error").all_text_contents()
    assert panel_title == requested_titles[-1], (panel_title, requested_titles)
    assert mini_title == requested_titles[-1], (mini_title, requested_titles)
    assert not media["paused"] and media["error"] is None, media
    assert not player_errors, player_errors
    assert not page_errors, page_errors
    page.screenshot(path=str(output / f"{label}-rapid-switch.png"), scale="css")
    context.close()
    return {
        "viewport": {"width": width, "height": height},
        "theme": theme,
        "requested_titles": requested_titles,
        "current_title": panel_title,
        "media": media,
        "player_errors": player_errors,
        "page_errors": page_errors,
        "screenshot": f"{label}-rapid-switch.png",
    }


def run_pause_case(browser, base, output, server):
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        color_scheme="light",
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        service_workers="block",
        reduced_motion="reduce",
    )
    _, assets = install(context, base, "normal")
    asset = next(asset for asset in assets if asset["kind"] == "native")
    server.delay_map.clear()
    server.delay_map[asset["id"]] = 1.0
    asset["media_url"] = f"http://127.0.0.1:{server.server_port}/media/{asset['id']}"
    page = context.new_page()
    page.goto(base + "/reader")
    nav(page, "podcast")
    expect(page.locator(".podcast-entry")).to_have_count(24)
    row = page.locator(".podcast-entry[data-audio-asset]").filter(
        has=page.locator(".podcast-title", has_text=asset["title"])
    ).first
    row.locator("[data-audio-row-toggle]").click()
    page.wait_for_function("() => document.querySelector('audio') && !document.querySelector('audio').paused")
    page.locator("#audio-bar [data-audio-toggle]").click()
    expect(page.locator("audio")).to_have_js_property("paused", True)
    page.wait_for_timeout(1_200)
    expect(page.locator("audio")).to_have_js_property("paused", True)
    expect(row.locator("[data-audio-row-toggle]")).to_have_attribute("aria-label", "播放")
    page.locator("#audio-bar .audio-bar-title").click()
    player_errors = page.locator(".audio-panel .audio-error").all_text_contents()
    assert not player_errors, player_errors
    assert page.locator(".audio-playing-title").inner_text() == asset["title"]
    page.screenshot(path=str(output / "390-light-pause-pending.png"), scale="css")
    context.close()
    return {"viewport": {"width": 390, "height": 844}, "paused_before_response": True,
            "paused_after_response": True,
            "player_errors": player_errors, "screenshot": "390-light-pause-pending.png"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        original = browser.new_context(service_workers="block")
        original_assets = original.request.get(args.base_url + "/reader/api/audio").json()["assets"]
        native = next(asset for asset in original_assets if asset["kind"] == "native")
        response = original.request.get(args.base_url + native["media_url"])
        assert response.ok, response.status
        body = response.body()
        original.close()

        # Delays are chosen per ID after installing the content routes. The
        # handler reads this map at request time, so it can be updated per case.
        delays = {}
        server = delayed_media_server(body, delays)
        try:
            results = {
                "chromium": browser.version,
                "cases": [],
            }
            for width, height in ((1440, 1000), (390, 844)):
                for theme in ("light", "dark"):
                    # Each case runs in a fresh browser context; media IDs are
                    # deterministic for the fixture and delays stay isolated.
                    result = run_case(browser, args.base_url, output, server, width, height, theme)
                    results["cases"].append(result)
            results["pause_while_loading"] = run_pause_case(browser, args.base_url, output, server)
        finally:
            server.shutdown()
            browser.close()
    (output / "audio-race-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"Passed {len(results['cases'])} delayed rapid-switch cases")


if __name__ == "__main__":
    main()
