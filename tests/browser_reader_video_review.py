"""Video-view review regressions using isolated published subscription fixtures.

Run against tests/reader_views_fixture.py with --base-url and --artifacts outside
git. No production origins, credentials, or data are used.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid, install
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def install_video(context, base):
    install(context, base, None)
    context.unroute("**/feeds/continuity-video.xml*")
    now = datetime.now(UTC)
    items = []
    titles = [
        "B 站 · 把一台旧电脑变成工作站",
        "YouTube · A quieter workspace for long evenings",
        "山间行走 · 直链视频",
        "一段没有空格的长标题，用来检查视频卡片在窄屏上换行而不挤出画面边缘" * 2,
    ]
    posters = ["mountain.webp", "coast.webp", "broken-poster.webp", None]
    authors = ["林间来信", "林间来信", "林间来信", "林间来信与夜行者的影像记录 " * 4]
    players = [
        '<media:player url="https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&amp;autoplay=0"/>',
        '<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&amp;playsinline=1"/>',
        f'<enclosure url="{base}/t160/fixture.mp4" type="video/mp4"/>',
        f'<enclosure url="{base}/t160/fixture.mp4" type="video/mp4"/>',
    ]
    durations = [f'<media:content url="{base}/t160/fixture.mp4" duration="1122"/>',
                 '<itunes:duration>1:02:03</itunes:duration>',
                 f'<media:content url="{base}/t160/fixture.mp4" duration="560"/>',
                 '<itunes:duration>1:99:99</itunes:duration>']
    for index, title in enumerate(titles):
        poster = f'<media:thumbnail url="{base}/t160/{posters[index]}"/>' if posters[index] else ""
        date = (now - timedelta(minutes=index * 30 + 18)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        items.append(
            f'<item><guid>{guid("video" + str(index))}</guid><title>{escape(title)}</title>'
            f'<link>https://x.com/fixture/status/{index}</link><author>{escape(authors[index])}</author>'
            f'<pubDate>{date}</pubDate><source id="fixture" url="fixture">测试来源</source>'
            f'<description>&lt;p&gt;保留原始视频内容与阅读位置。&lt;/p&gt;</description>'
            f'{poster}{players[index]}{durations[index]}</item>')
    xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" '
           'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
           '<channel><title>视频视图合成夹具</title>' + "".join(items) + '</channel></rss>')
    context.route("**/feeds/continuity-video.xml*", lambda route: route.fulfill(
        content_type="application/rss+xml", body=xml))
    context.route("**/t160/broken-poster.webp", lambda route: route.fulfill(
        status=404, content_type="image/webp", body=b"missing fixture poster"))
    # Counts and XML are separate APIs; seed the same identities in both.
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    entries = [{"feed_id": "continuity-video", "guid": guid("video" + str(index)), "read": False}
               for index in range(4)]
    views["video"].update(total=4, unread=4, entries=entries)
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))


def capture(page, output, name):
    page.evaluate("document.fonts.ready")
    page.wait_for_function("""() => {
      const viewport = document.querySelector('#timeline-scroll').getBoundingClientRect();
      return [...document.querySelectorAll('.video-preview img')].filter(image => {
        const row = image.closest('.video-entry').getBoundingClientRect();
        return row.bottom >= viewport.top && row.top <= viewport.bottom;
      }).every(image => image.complete && image.naturalWidth > 0);
    }""", timeout=6000)
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".jpg")), type="jpeg", quality=88)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    assert page.locator("#timeline-scroll").evaluate(
        "e=>e.scrollWidth <= e.clientWidth"), name


def geometry(page):
    return page.locator(".video-entry").evaluate_all("""rows => rows.map(row => {
      const box=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      const style=e=>{const s=getComputedStyle(e);return {fontSize:s.fontSize,lineHeight:s.lineHeight,
        fontWeight:s.fontWeight,color:s.color,margin:s.margin,padding:s.padding,gap:s.gap,
        border:s.border,borderRadius:s.borderRadius,boxShadow:s.boxShadow}};
      const selectors=['.video-list-title','.video-list-title button','.video-list-excerpt',
        '.video-list-meta','.entry-time','.video-preview','.video-stage','.video-status'];
      return {row:box(row),elements:Object.fromEntries(selectors.map(selector=>{
        const e=row.querySelector(selector);return [selector,e?{box:box(e),style:style(e)}:null];
      }))};
    })""")


def check_list(page, width):
    first = page.locator(".video-entry").first
    expect(first).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(first).to_have_css("border-width", "0px")
    expect(first.locator(".video-list-copy")).to_have_css("padding", "0px")
    expect(first.locator(".video-list-meta .read-label")).to_be_visible()
    rows = geometry(page)
    card, elements = rows[0]["row"], rows[0]["elements"]
    preview = elements[".video-preview"]["box"]
    title = elements[".video-list-title"]["box"]
    target = elements[".video-list-title button"]["box"]
    meta = elements[".video-list-meta"]["box"]
    second = rows[1]["elements"][".video-list-title"]["box"]
    mobile = width == 390
    column = max(row["row"]["x"] + row["row"]["w"] for row in rows) - card["x"]
    assert abs(column / (354 if mobile else 1052) - 1) <= .02, column
    assert abs(card["w"] / (354 if mobile else 514) - 1) <= .02, card
    assert abs(card["x"] - (18 if mobile else 320)) <= 8, card
    assert abs(card["y"] - (168 if mobile else 247.53)) <= 8, card
    assert abs(card["h"] - (335.11 if mobile else 430.11)) <= 8, card
    assert abs(preview["h"] - (199.13 if mobile else 289.13)) <= 8, preview
    assert abs(title["y"] - (379.13 if mobile else 552.66)) <= 8, title
    assert abs(second["x"] - (18 if mobile else 858)) <= 8, second
    assert abs(second["y"] - (744.23 if mobile else 552.66)) <= 8, second
    assert target["h"] >= 44 and target["y"] >= preview["y"] + preview["h"]
    assert target["y"] + target["h"] <= meta["y"]
    assert meta["y"] + meta["h"] <= elements[".video-list-excerpt"]["box"]["y"]


def typography_and_playback(page, output, label, width, theme):
    title = page.locator(".video-list-title").first
    expect(title).to_have_css("font-size", "18px")
    expect(title).to_have_css("line-height", "24.3px")
    excerpt = page.locator(".video-list-excerpt").first
    expect(excerpt).to_have_css("font-size", "13px")
    expect(excerpt).to_have_css("line-height", "21.45px")
    row = page.locator(".video-entry").first
    # Raw source text and the <time> must share a baseline, including fractional pixels.
    baseline = row.locator(".video-list-meta").evaluate("""e=>{
      const source=new Range();source.selectNodeContents(e.querySelector('.video-list-source'));
      const time=new Range();time.selectNodeContents(e.querySelector('time'));
      return {source:source.getBoundingClientRect().y,time:time.getBoundingClientRect().y};
    }""")
    assert abs(baseline["source"] - baseline["time"]) < .1, baseline
    expect(row.locator(".video-list-source")).to_have_text("测试来源 · B 站")
    expect(row.locator(".video-list-author")).to_have_text("作者 林间来信")
    expect(row.locator(".video-duration")).to_have_text("18:42")
    expect(row.locator(".video-list-meta")).to_have_css("font-size", "13px")
    expect(row.locator("time.entry-time")).to_be_visible()
    expect(page.locator(".video-provider")).to_have_count(0)
    expect(page.locator(".video-entry").nth(1).locator(".video-duration")).to_have_text("1:02:03")
    expect(page.locator(".video-entry").nth(2).locator(".video-duration")).to_have_text("9:20")
    expect(page.locator(".video-entry").nth(3).locator(".video-poster-state")).to_have_text("暂无封面")
    expect(page.locator(".video-entry").nth(3).locator(".video-duration")).to_have_count(0)
    long_row = page.locator(".video-entry").nth(3)
    assert long_row.locator(".video-list-title button").evaluate(
        "e=>e.scrollWidth <= e.clientWidth + 1")
    assert long_row.locator(".video-list-author").evaluate(
        "e=>e.scrollWidth <= e.clientWidth + 1")
    long_row.scroll_into_view_if_needed()
    expect(page.locator(".video-entry").nth(2).locator(".video-preview")) \
        .to_have_class("video-preview poster-failed")
    expect(page.locator(".video-entry").nth(2).locator(".video-poster-state")) \
        .to_have_text("封面未能加载")
    capture(page, output, label + "-poster-failed")
    page.locator("#timeline-scroll").evaluate("e=>e.scrollTo(0,0)")
    expect(page.locator(".video-preview").first).to_have_attribute("aria-label", "播放视频：B 站 · 把一台旧电脑变成工作站")
    result = {"list": geometry(page), "metadata_baseline": baseline}
    no_poster_row = page.locator(".video-entry").nth(3)
    no_poster_row.locator(".video-preview").click()
    expect(no_poster_row.locator(".video-cover-state")).to_have_text("暂无封面")
    expect(no_poster_row.locator(".video-status")).to_be_visible()
    page.get_by_role("button", name="收起播放器", exact=True).click()
    # Enter plays the cover; the following Tab reaches the embedded player.
    row.locator(".video-preview").focus()
    page.keyboard.press("Enter")
    expect(row.locator(".video-inline iframe")).to_be_visible()
    page.keyboard.press("Tab")
    assert row.locator(".video-inline iframe").evaluate("e=>document.activeElement===e")
    stage = row.locator(".video-stage").bounding_box()
    media = row.locator("iframe").bounding_box()
    assert abs(stage["width"] / stage["height"] - 16 / 9) < .01
    assert all(abs(stage[key] - media[key]) < .1 for key in stage), (stage, media)
    page.get_by_role("button", name="全屏播放", exact=True).click()
    page.wait_for_function("() => document.fullscreenElement !== null")
    fullscreen = row.locator(".video-stage")
    expect(fullscreen).to_have_css("border-radius", "0px")
    expect(fullscreen).to_have_css("aspect-ratio", "auto")
    result["fullscreen"] = fullscreen.bounding_box()
    assert result["fullscreen"]["width"] == page.viewport_size["width"]
    assert result["fullscreen"]["height"] == page.viewport_size["height"]
    capture(page, output, label + "-fullscreen")
    page.evaluate("document.exitFullscreen()")
    page.wait_for_function("() => document.fullscreenElement === null")
    expect(fullscreen).to_have_css("border-radius", "14px")
    # The card keeps the single original destination in inline mode.
    expect(row.locator(".video-inline a")).to_have_count(0)
    expect(row.locator(".video-original")).to_be_visible()
    status = row.locator(".video-status")
    expect(status).to_have_css("display", "block")
    expect(status).to_have_css("line-height", "20.8px")
    expect(status).to_have_css("margin-top", "8px")
    assert all(button.bounding_box()["height"] >= 44
               for button in row.locator(".video-controls button").all())
    assert row.get_by_role("button", name="收起播放器", exact=True).bounding_box()["height"] >= 44
    result["inline"] = geometry(page)
    capture(page, output, label + "-inline")
    page.get_by_role("button", name="显示封面", exact=True).click()
    expect(row.locator("iframe")).to_have_count(0)
    expect(row.locator(".video-cover")).to_be_visible()
    expect(status).to_contain_text("已显示封面")
    expect(page.get_by_role("button", name="全屏播放", exact=True)).to_be_disabled()
    expect(page.get_by_role("button", name="全屏播放", exact=True)).to_have_css("opacity", "0.7")
    page.get_by_role("button", name="重新加载播放器", exact=True).click()
    expect(row.locator("iframe")).to_have_count(1)
    page.locator(".video-entry").nth(1).locator(".video-preview").click()
    expect(page.locator(".video-inline")).to_have_count(1)
    expect(row.locator(".video-preview")).to_be_visible()
    collapse = page.get_by_role("button", name="收起播放器", exact=True)
    collapse.click()
    expect(page.locator(".video-inline")).to_have_count(0)
    expect(page.locator(".video-entry").nth(1).locator(".video-preview")).to_be_focused()
    page.context.route("https://x.com/fixture/status/0", lambda route: route.fulfill(
        content_type="text/html", body='<meta charset="utf-8"><h1>隔离视频原站</h1>'))
    with page.expect_popup() as popup:
        row.locator(".video-original").click()
    expect(popup.value.get_by_role("heading")).to_have_text("隔离视频原站")
    popup.value.close()
    # Failure is observed through a real media error, never by changing UI classes.
    page.locator(".video-entry").nth(2).locator(".video-preview").click()
    expect(page.locator(".video-status")).to_contain_text("加载失败")
    expect(page.locator(".video-cover")).to_be_visible()
    expect(page.locator(".video-entry").nth(2).locator(".video-cover-state")) \
        .to_have_text("封面未能加载")
    capture(page, output, label + "-failed")
    page.get_by_role("button", name="收起播放器", exact=True).click()
    # Marking read must change the clickable title itself, preserving the 44px target.
    row.locator(".video-list-title button").click()
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    expect(page.locator("#article-content .reader-video")).to_have_count(1)
    expect(page.locator("#article-content .video-cover-state")).to_have_count(0)
    # Video details are short: chrome remains visible even after wheel input.
    page.mouse.move(width / 2, 500)
    page.mouse.wheel(0, 140)
    page.wait_for_timeout(250)
    expect(page.locator("#reader-bar")).to_have_css("opacity", "1")
    capture(page, output, label + "-details-short")
    page.locator("#back-to-list").click()
    muted = "rgb(176, 190, 181)" if theme == "dark" else "rgb(79, 91, 84)"
    expect(row.locator(".video-list-title button")).to_have_css("color", muted)
    expect(row.locator(".video-list-title button")).to_have_css("font-weight", "500")
    assert row.locator(".video-list-title button").bounding_box()["height"] >= 44
    result["read"] = geometry(page)
    capture(page, output, label + "-read-title")
    return result


def unread_filter(page, output, label):
    rows = page.locator(".video-entry")
    expect(rows).to_have_count(4)
    page.locator('[data-read-filter="unread"]').click()
    # Open/return marks only that entry; the projection must update immediately.
    rows.first.locator(".video-list-title button").click()
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    page.locator("#back-to-list").click()
    expect(rows).to_have_count(3)
    expect(page.locator("#unread-summary")).to_have_text("3 条未读")
    expect(page.locator("#continuity-summary")).to_have_text("3 条未读")
    expect(page.locator("#toggle-workflows")).to_have_attribute("aria-label", "选择来源：全部，3 条未读")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-summary")).to_have_text("1 个来源，3 条未读")
    expect(page.locator(".source-index-detail").first).to_have_text("4 条视频")
    capture(page, output, label + "-source-counts")
    page.locator('.continuity-source-row[data-source="*"]').click()
    rows.first.locator(".video-preview").click()
    expect(page.locator(".video-inline iframe")).to_have_count(1)
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-message")).to_have_text("已将 3 条视频标为已读")
    expect(rows).to_have_count(0)
    expect(page.locator(".video-inline iframe, .video-inline video")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("没有未读视频")
    expect(page.locator("#empty-action")).to_have_text("查看全部视频")
    capture(page, output, label + "-unread-empty")
    page.locator("#undo-read").click()
    expect(rows).to_have_count(3)
    # The recovery action must preserve the video view and show all four rows.
    page.locator("#mark-workflow-read").click()
    expect(rows).to_have_count(0)
    page.locator("#empty-action").click()
    expect(page.locator('[data-read-filter="all"]')).to_have_attribute("aria-checked", "true")
    expect(rows).to_have_count(4)
    expect(page.locator(".video-entry.read")).to_have_count(4)
    page.locator("#undo-read").click()
    expect(page.locator(".video-entry.unread")).to_have_count(3)
    page.locator('[data-read-filter="unread"]').click()
    expect(rows).to_have_count(3)
    page.locator("#mark-workflow-read").click()
    expect(rows).to_have_count(0)
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=8000)
    # Expiry and a real reload keep the filter and read state consistent.
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#unread-summary")).to_have_text("0 条未读")
    expect(rows).to_have_count(0)
    page.locator("#empty-action").click()
    expect(rows).to_have_count(4)
    capture(page, output, label + "-read-list")
    return {"open_return": True, "bulk_undo": True, "empty_recovery": True,
            "expiry_reload": True}


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install_video(context, base)
    # Invalid MP4 bytes produce a media decode error without an HTTP failure.
    context.route("**/t160/fixture.mp4", lambda route: route.fulfill(
        content_type="video/mp4", body=b"invalid video fixture"))
    errors, console_errors, http_failures = [], [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda response: http_failures.append(
        {"url": response.url, "status": response.status}) if response.status >= 400 else None)
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" and "404 (Not Found)" not in message.text else None)
    page.goto(base + "/reader")
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    label = f"{width}-{theme}"
    capture(page, output, label + "-list")
    check_list(page, width)
    result = {"unread": unread_filter(page, output, label)}
    assert not errors, errors
    assert not console_errors, console_errors
    assert http_failures and all("/t160/broken-poster.webp" in failure["url"]
                                 and failure["status"] == 404 for failure in http_failures), http_failures
    result.update(javascript_errors=errors, console_errors=console_errors,
                  expected_poster_failures=http_failures)
    context.close()
    # Separate browser storage keeps unread-state and typography checks independent.
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install_video(context, base)
    context.route("**/t160/fixture.mp4", lambda route: route.fulfill(
        content_type="video/mp4", body=b"invalid video fixture"))
    http_failures = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda response: http_failures.append(
        {"url": response.url, "status": response.status}) if response.status >= 400 else None)
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" and "404 (Not Found)" not in message.text else None)
    page.goto(base + "/reader")
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    result["presentation"] = typography_and_playback(page, output, label, width, theme)
    assert not errors, errors
    assert not console_errors, console_errors
    assert http_failures and all("/t160/broken-poster.webp" in failure["url"]
                                 and failure["status"] == 404 for failure in http_failures), http_failures
    result["presentation"]["expected_poster_failures"] = http_failures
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
        for width, theme in ((1440, "light"), (1440, "dark"),
                             (390, "light"), (390, "dark")):
            print(f"Checking {width}-{theme}", flush=True)
            results[f"{width}-{theme}"] = matrix(
                browser, args.base_url, output, width, theme)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
