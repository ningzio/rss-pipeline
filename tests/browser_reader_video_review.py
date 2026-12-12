"""Video-view review regressions using isolated published subscription fixtures.

Run against tests/reader_views_fixture.py with --base-url and --artifacts outside
git. No production origins, credentials, or data are used.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_continuity_media import choose, guid, install
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def install_video(context, base):
    install(context, base, None)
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
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")))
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


def typography_and_playback(page, output, label, width, theme):
    title = page.locator(".video-list-title").first
    expect(title).to_have_css("font-size", "18px" if width >= 768 else "16px")
    expect(title).to_have_css("line-height", "27px" if width >= 768 else "24px")
    excerpt = page.locator(".video-list-excerpt").first
    expect(excerpt).to_have_css("font-size", "14px" if width >= 768 else "13px")
    expect(excerpt).to_have_css("line-height", "23.8px" if width >= 768 else "22.1px")
    row = page.locator(".video-entry").first
    # Raw source text and the <time> must share a baseline, including fractional pixels.
    baseline = row.locator(".video-list-meta").evaluate("""e=>{
      const source=new Range();source.selectNodeContents(e.firstChild);
      const time=new Range();time.selectNodeContents(e.querySelector('time'));
      return {source:source.getBoundingClientRect().y,time:time.getBoundingClientRect().y};
    }""")
    assert abs(baseline["source"] - baseline["time"]) < .1, baseline
    result = {"list": geometry(page), "metadata_baseline": baseline}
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
    expect(fullscreen).to_have_css("border-radius", "6px")
    # The card keeps the single original destination in inline mode.
    expect(row.locator(".video-inline a")).to_have_count(0)
    expect(row.locator(".video-original")).to_be_visible()
    status = row.locator(".video-status")
    expect(status).to_have_css("display", "block")
    expect(status).to_have_css("line-height", "19.2px")
    expect(status).to_have_css("margin-top", "8px")
    result["inline"] = geometry(page)
    capture(page, output, label + "-inline")
    page.get_by_role("button", name="显示封面", exact=True).click()
    expect(row.locator("iframe")).to_have_count(0)
    expect(row.locator(".video-cover")).to_be_visible()
    expect(status).to_contain_text("已显示封面")
    expect(page.get_by_role("button", name="全屏播放", exact=True)).to_be_disabled()
    expect(page.get_by_role("button", name="全屏播放", exact=True)).to_have_css("opacity", "0.5")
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
    capture(page, output, label + "-failed")
    page.get_by_role("button", name="收起播放器", exact=True).click()
    # Marking read must change the clickable title itself, preserving the 44px target.
    row.locator(".video-list-title button").click()
    expect(page.locator("#reader-layer[open]")).to_have_count(1)
    # Video details are short: chrome remains visible even after wheel input.
    page.mouse.move(width / 2, 500)
    page.mouse.wheel(0, 140)
    page.wait_for_timeout(250)
    expect(page.locator("#reader-bar")).to_have_css("opacity", "1")
    capture(page, output, label + "-details-short")
    page.locator("#back-to-list").click()
    muted = "rgb(175, 181, 177)" if theme == "dark" else "rgb(94, 99, 97)"
    expect(row.locator(".video-list-title button")).to_have_css("color", muted)
    expect(row.locator(".video-list-title button")).to_have_css("font-weight", "400")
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
    errors, console_errors = [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    label = f"{width}-{theme}"
    capture(page, output, label + "-list")
    result = {"unread": unread_filter(page, output, label)}
    assert not errors, errors
    assert not console_errors, console_errors
    result.update(javascript_errors=errors, console_errors=console_errors)
    context.close()
    # Separate browser storage keeps unread-state and typography checks independent.
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, has_touch=width < 768, service_workers="block",
    )
    install_video(context, base)
    context.route("**/t160/fixture.mp4", lambda route: route.fulfill(
        content_type="video/mp4", body=b"invalid video fixture"))
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    choose(page, "video")
    expect(page.locator(".video-entry")).to_have_count(4)
    result["presentation"] = typography_and_playback(page, output, label, width, theme)
    assert not errors, errors
    assert not console_errors, console_errors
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
