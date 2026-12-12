"""Video poster request boundaries in real Chromium on reader_views_fixture.py.

Use --base-url localhost and --artifacts outside git. The feeds, images and
embedded players are isolated fixtures. No upstream media or AI calls are made.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
COUNT = 60


def install(context, base):
    key = "video-lazy"
    entries = []
    identities = []
    for index in range(COUNT):
        poster = f"{base}/video-lazy/{index}.jpg"
        # Include the same thumbnail in published HTML: parsing must not load it.
        body = f'<p>隔离视频 {index:02d}</p><img src="{poster}" alt="山景封面">'
        published = (datetime(2026, 12, 12, tzinfo=UTC) - timedelta(minutes=index)).strftime(
            "%a, %d %b %Y %H:%M:%S GMT")
        player = ('https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&amp;autoplay=0'
                  if index == 0 else
                  'https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&amp;playsinline=1')
        entries.append(f'<item><guid>{guid(key + str(index))}</guid>'
                       f'<title>视频 {index:02d}</title><pubDate>{published}</pubDate>'
                       f'<link>https://example.org/watch/{index}</link>'
                       f'<description>{escape(body)}</description>'
                       f'<media:thumbnail url="{poster}"/><media:player url="{player}"/></item>')
        identities.append({"feed_id": key, "guid": guid(key + str(index)), "read": False})
    xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
           '<channel><title>视频夹具</title>' + ''.join(reversed(entries)) + '</channel></rss>')
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={"subscriptions": [{
        "id": key, "workflow_id": key, "title": "影像工作室", "view": "video",
        "status": "ready", "url": base + f"/feeds/{key}.xml",
    }]}))
    views = {view: {"total": 0, "unread": 0, "entries": []} for view in
             ("article", "social", "picture", "video", "notification", "podcast")}
    views["video"].update(total=COUNT, unread=COUNT, entries=identities)
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(json={"subject": None, "views": views}))
    context.route(f"**/feeds/{key}.xml*", lambda r: r.fulfill(
        content_type="application/rss+xml", body=xml))
    context.route("**/video-lazy/*.jpg", lambda r: r.fulfill(
        content_type="image/jpeg", path=str(ROOT / "tests/fixtures/reader-mountain.jpg")))
    for host in ("https://player.bilibili.com/**", "https://www.youtube.com/embed/**"):
        context.route(host, lambda r: r.fulfill(content_type="text/html", body="Fixture player"))


def posters(requests):
    return sorted({url for url in requests if "/video-lazy/" in url})


def snapshot(page, requests):
    return {
        "requests": posters(requests),
        "players": page.locator(".video-entry iframe, .video-entry video").count(),
        "scroll_top": page.locator("#timeline-scroll").evaluate("e=>e.scrollTop"),
        "images": page.locator(".video-preview img").evaluate_all("""es=>es.map(e=>({
          src:e.getAttribute('src'),width:e.naturalWidth,height:e.naturalHeight,
          y:e.getBoundingClientRect().y,referrerPolicy:e.referrerPolicy}))"""),
    }


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 1000 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install(context, base)
    requests, errors, console_errors = [], [], []
    page = context.new_page()
    page.on("request", lambda request: requests.append(request.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(COUNT)
    expect(page.locator("#refresh")).to_be_enabled()
    page.wait_for_timeout(1000)
    label = f"{width}-{theme}"
    initial = snapshot(page, requests)
    assert 0 < len(initial["requests"]) < COUNT // 3, initial
    assert initial["scroll_top"] == 0
    assert initial["players"] == 0
    assert all(image["src"] is None and image["width"] == 0
               for image in initial["images"][-12:])
    assert not any("youtube.com" in url or "player.bilibili.com" in url for url in requests)
    page.screenshot(path=str(output / f"{label}-initial.png"))
    titles = page.locator(".video-list-title button").all_text_contents()
    assert titles == [f"视频 {index:02d}" for index in range(COUNT)], titles

    # A player is created only after real keyboard activation of its cover.
    first = page.locator(".video-entry").first
    first.locator(".video-preview").focus()
    page.keyboard.press("Enter")
    expect(first.locator("iframe")).to_be_visible()
    expect(first.locator(".video-preview")).to_be_hidden()
    page.get_by_role("button", name="收起播放器", exact=True).click()
    expect(first.locator(".video-preview")).to_be_focused()
    expect(page.locator("iframe, video")).to_have_count(0)
    players_after_click = [url for url in requests if "player.bilibili.com" in url]
    assert len(players_after_click) == 1, players_after_click

    # Changing projections disconnects pending previews, without fetching tails.
    choose(page, "picture")
    expect(page.locator(".video-entry")).to_have_count(0)
    page.wait_for_timeout(100)
    count_away = len(posters(requests))
    assert count_away < COUNT // 3
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(COUNT)
    page.wait_for_timeout(150)
    assert len(posters(requests)) < COUNT // 3
    # Trusted wheel input reaches the last item and activates its withheld src.
    page.mouse.move(width / 2, 600)
    for _ in range(160):
        if page.locator("#timeline-scroll").evaluate("e=>e.scrollTop+e.clientHeight>=e.scrollHeight-2"):
            break
        page.mouse.wheel(0, 700)
        page.wait_for_timeout(25)
    tail = page.locator(".video-entry").last.locator(".video-preview img")
    expect(tail).to_be_visible()
    tail.evaluate("e=>e.decode()")
    assert tail.evaluate("e=>e.naturalWidth===1200 && e.naturalHeight===800")
    final = snapshot(page, requests)
    assert len(final["requests"]) == COUNT, final
    assert final["players"] == 0
    assert not errors, errors
    assert not console_errors, console_errors
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=str(output / f"{label}-tail.png"))
    result = {"initial": initial, "final": final, "requests": requests,
              "pageerrors": errors, "console_errors": console_errors}
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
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
                label = f"{width}-{theme}"
                print("Checking " + label, flush=True)
                results[label] = matrix(browser, args.base_url, output, width, theme)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("Video poster matrix passed (4/4)")


if __name__ == "__main__":
    main()
