"""Podcast list/playback review on isolated audio_fixture.py, never production.

Run with --base-url and --artifacts outside git. Uses real Chromium media,
keyboard, mouse and synthesized touch; request fixtures supply edge cases.
"""

import argparse
import copy
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_audio import row, wait_media
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TOTAL = 24
FIRST = "城市声音 1：在路上慢慢听"
LONG = "城市声音 2：很长的节目标题 " + "LongUnbrokenPodcastTitle" * 8
NOTES = "节目公告：只有说明"


def install(context, base, mode):
    original = context.request.get(base + "/reader/api/audio").json()["assets"]
    native = next(asset for asset in original if asset["kind"] == "native")
    assets, items, counts, held = [], [], [], []
    for index in range(TOTAL if mode != "empty" else 0):
        identity = hashlib.sha256(f"podcast-review-{index}".encode()).hexdigest()
        guid = "urn:rss-pipeline:" + identity
        title = NOTES if index == TOTAL - 1 else LONG if index == 1 else f"城市声音 {index + 1}：在路上慢慢听"
        counts.append({"feed_id": "show", "guid": guid, "read": False,
                       "podcast_item": True, "audio_kind": "native",
                       "audio_id": identity if index < TOTAL - 1 else None,
                       "audio_completed": False})
        items.append(f"<item><guid>{guid}</guid><title>{escape(title)}</title>"
                     f"<link>https://fixture.invalid/{index}</link><source>城市声音</source>"
                     "<description>合成节目说明。</description></item>")
        if index == TOTAL - 1:
            continue
        asset = copy.deepcopy(native)
        asset.update(id=identity, workflow_id="show", guid=guid, title=title,
                     source="城市声音", published=None, created_at=1000 - index,
                     artwork_url=base + ("/fixtures/podcast-broken.jpg" if index == 2
                                         else "/fixtures/podcast-cover.jpg"))
        asset["metadata"].update(season=2, episode=index + 1)
        assets.append(asset)
    feed = '<rss version="2.0"><channel><title>城市声音</title>' + "".join(items) + "</channel></rss>"
    subscriptions = [{"id": "podcast-review", "workflow_id": "show", "title": "城市声音",
                      "view": "podcast", "kind": "aggregation", "status": "ready",
                      "url": base + "/fixtures/podcast-review.xml", "source_images": {}}]
    views = {name: {"total": 0, "unread": 0, "entries": []}
             for name in ("article", "social", "picture", "video", "notification", "podcast")}
    views["podcast"] = {"total": len(counts), "unread": len(assets), "entries": counts}
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(json={"subscriptions": subscriptions}))
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(json={"subject": None, "views": views}))
    context.route("**/fixtures/podcast-review.xml*", lambda route: route.fulfill(
        status=503 if mode == "feed-error" else 200, content_type="application/rss+xml", body=feed))
    context.route("**/fixtures/podcast-cover.jpg", lambda route: route.fulfill(
        path=str(ROOT / "tests/fixtures/reader-mountain.jpg"), content_type="image/jpeg"))
    context.route("**/fixtures/podcast-broken.jpg", lambda route: route.fulfill(status=404, body="fixture"))

    def catalog(route):
        if mode == "loading":
            held.append(route)
        elif mode == "audio-error":
            route.fulfill(status=503, json={"detail": "合成音频服务暂不可用"})
        else:
            route.fulfill(json={"assets": assets, "authenticated": False})

    context.route("**/reader/api/audio", catalog)
    return held, assets


def capture(page, output, name, detail=None):
    for notice in (page.locator("#share-toast"), page.locator(".audio-notice"), page.locator("#read-undo-toast")):
        if notice.is_visible():
            notice.wait_for(state="hidden", timeout=7000)
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")), scale="css")
    if detail:
        page.locator(detail).first.screenshot(path=str(output / (name + "-detail-2x.png")), scale="device")


def navigate(page, name):
    selector = f'[data-view="{name}"]'
    if page.viewport_size["width"] < 768:
        pinned = page.locator("#view-bottom " + selector)
        if pinned.is_visible():
            pinned.click()
        else:
            page.locator("#mobile-more-trigger").click()
            page.locator("#mobile-more-views " + selector).click()
    else:
        page.locator("#view-rail " + selector).click()
    expect(page.locator("body")).to_have_attribute("data-view", name)


def signal_layout(page, mobile):
    result = page.evaluate("""() => {
      const row=document.querySelector('.podcast-entry'),cover=document.querySelector('#article-list .audio-cover');
      const title=document.querySelector('.podcast-title'),play=document.querySelector('.podcast-actions .audio-icon');
      const more=document.querySelector('.podcast-actions .audio-more > summary');
      if(!row||!cover||!title||!play||!more)return null;
      const bounds=e=>{const r=e.getBoundingClientRect();return {width:r.width,height:r.height}};
      const rect=e=>{const r=e.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height}};
      const style=getComputedStyle(row),coverStyle=getComputedStyle(cover),titleStyle=getComputedStyle(title);
      return {row:rect(row),cover:bounds(cover),play:bounds(play),more:rect(more),border:style.borderLeftWidth,radius:style.borderRadius,
        titleSize:titleStyle.fontSize,overflow:document.documentElement.scrollWidth-innerWidth,
        menuHidden:!document.querySelector('.podcast-options-content').checkVisibility()};
    }""")
    assert result, "podcast Signal rows should be present"
    assert result["overflow"] == 0, result
    assert result["border"] == "1px" and result["radius"] == "9px", result
    assert result["cover"]["width"] == (56 if mobile else 64), result
    assert result["titleSize"] == "16px", result
    assert min(result["play"]["width"], result["play"]["height"]) >= 44, result
    assert result["more"]["left"] >= result["row"]["left"] and result["more"]["right"] <= result["row"]["right"], result
    assert result["menuHidden"], result
    return result


def measure(page):
    return page.evaluate("""() => {
      const box=e=>e.getBoundingClientRect().toJSON();
      const css=e=>{const s=getComputedStyle(e);return Object.fromEntries(
        ['fontSize','fontWeight','lineHeight','fontFamily','color','backgroundColor','padding','margin',
         'gap','border','borderBottom','borderRadius','boxShadow','overflow','overflowWrap',
         'objectFit','width','height','minWidth','minHeight','zIndex','outlineColor','outlineWidth']
         .map(k=>[k,s[k]]))};
      const selectors=['.podcast-entry','.podcast-title','.podcast-meta','.audio-listen-state',
        '.podcast-availability','.audio-cover','.audio-cover img','.podcast-actions',
        '.audio-more > summary','.audio-row-progress','.audio-bar','.audio-bar-title',
        '.audio-seek','.audio-panel','.audio-cover-large','.audio-controls','.audio-times',
        '.audio-playing-title','.audio-panel-head','.audio-panel-head .audio-icon','.podcast-filters'];
      const elements=Object.fromEntries(selectors.map(sel=>[sel,[...document.querySelectorAll(sel)]
        .filter(e=>e.checkVisibility()).map(e=>({text:e.textContent.slice(0,160),box:box(e),css:css(e),
          scrollWidth:e.scrollWidth,clientWidth:e.clientWidth,
          image:e.tagName==='IMG'?{naturalWidth:e.naturalWidth,naturalHeight:e.naturalHeight,complete:e.complete}:null}))]));
      const baseline=[...document.querySelectorAll('.podcast-meta')].slice(0,3).map(e=>
        [...e.children].map(child=>{const r=new Range();r.selectNodeContents(child);return box(r)}));
      return {viewport:{width:innerWidth,height:innerHeight,dpr:devicePixelRatio},elements,baseline,
        pageOverflow:document.documentElement.scrollWidth-innerWidth,
        listOverflow:document.querySelector('#timeline-scroll').scrollWidth-document.querySelector('#timeline-scroll').clientWidth};
    }""")


def close_queue(page):
    close = page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True)
    hit = close.evaluate("""e=>{const r=e.getBoundingClientRect();return {box:r.toJSON(),
      modal:e.closest('dialog').matches(':modal'),z:getComputedStyle(e.closest('dialog')).zIndex,
      points:[[.5,.5],[.1,.1],[.9,.1],[.1,.9],[.9,.9]].map(([x,y])=>
        e.contains(document.elementFromPoint(r.x+r.width*x,r.y+r.height*y)))}}""")
    assert all(hit["points"]), hit
    if page.viewport_size["width"] < 768:
        close.tap()
    else:
        close.click()
    expect(page.locator("#audio-panel")).not_to_be_visible()
    expect(page.locator("#audio-bar [data-audio-queue]")).to_be_focused()
    return hit


def menus(page, output, label, mobile):
    def activate(control):
        control.tap() if mobile else control.click()

    first = row(page, FIRST).locator("details")
    summary = first.locator("summary")
    activate(summary)
    page.keyboard.press("Tab")
    expect(first.get_by_role("button", name="入队", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(first).not_to_have_attribute("open", "")
    expect(summary).to_be_focused()
    activate(summary)
    page.keyboard.press("Shift+Tab")
    expect(first).not_to_have_attribute("open", "")
    expect(row(page, FIRST).get_by_role("button", name="播放", exact=True)).to_be_focused()
    activate(summary)
    activate(page.locator("#reader-account"))
    expect(first).not_to_have_attribute("open", "")
    expect(page.locator("dialog.ac-menu")).to_be_visible()
    page.keyboard.press("Escape")
    second = row(page, LONG).locator("details")
    activate(second.locator("summary"))
    activate(summary)
    expect(page.locator(".audio-more[open]")).to_have_count(1)
    expect(first).to_have_attribute("open", "")
    options = page.locator("#podcast-options")
    activate(options.locator("summary"))
    expect(first).not_to_have_attribute("open", "")
    expect(options).to_have_attribute("open", "")
    expect(page.locator(".audio-status-filter option").filter(has_text="未听完")).to_have_count(0)
    page.locator(".audio-status-filter").select_option("generating")
    expect(options).to_have_attribute("open", "")
    page.locator(".audio-status-filter").select_option("all")
    page.keyboard.press("Escape")
    expect(options).not_to_have_attribute("open", "")
    expect(options.locator("summary")).to_be_focused()
    activate(options.locator("summary"))
    recent_order = page.locator(".podcast-entry .podcast-title").all_text_contents()
    recent = options.get_by_role("button", name="最近可听", exact=True)
    activate(recent)
    expect(options).to_have_attribute("open", "")
    oldest = options.get_by_role("button", name="最早可听", exact=True)
    expect(oldest).to_have_text("最早可听")
    oldest_order = page.locator(".podcast-entry .podcast-title").all_text_contents()
    assert oldest_order != recent_order, {"recent": recent_order, "oldest": oldest_order}
    activate(oldest)
    expect(options.get_by_role("button", name="最近可听", exact=True)).to_have_text("最近可听")
    assert page.locator(".podcast-entry .podcast-title").all_text_contents() == recent_order
    page.keyboard.press("Escape")
    expect(options).not_to_have_attribute("open", "")
    expect(options.locator("summary")).to_be_focused()
    activate(options.locator("summary"))
    # The filter popover covers the first row; use the next visible summary.
    activate(second.locator("summary"))
    expect(options).not_to_have_attribute("open", "")
    activate(summary)
    activate(first.get_by_role("button", name="入队", exact=True))
    expect(first).not_to_have_attribute("open", "")
    expect(summary).to_be_focused()
    capture(page, output, label + "-menus-dismissed")
    return {"escape_focus": True, "tab_outside_closes": True, "outside_account_action": True, "exclusive": True,
            "filter_inside_stays_open": True, "action_closes": True, "touch": mobile}


def normal(page, base, output, label, mobile):
    page.goto(base + "/reader")
    navigate(page, "podcast")
    expect(page.locator(".podcast-entry")).to_have_count(TOTAL)
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#list-keyboard-hint")).to_be_hidden()
    expect(page.locator("#today-filter")).to_be_visible()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    layout = signal_layout(page, mobile)
    all_count = page.locator(".podcast-entry").count()
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    unfinished = page.locator("#podcast-filters").get_by_role("button", name="未听完", exact=True)
    unfinished.click()
    expect(unfinished).to_have_attribute("aria-pressed", "true")
    assert page.locator(".podcast-entry").count() <= all_count
    if mobile:
        capture(page, output, label + "-today-unfinished")
    page.locator("#podcast-filters").get_by_role("button", name="全部节目", exact=True).click()
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    expect(page.locator(".podcast-entry")).to_have_count(TOTAL)
    notes = row(page, NOTES)
    expect(notes.locator(".podcast-availability")).to_be_visible()
    expect(notes).to_contain_text("本条没有音频")
    expect(row(page, "城市声音 3：在路上慢慢听").locator(".audio-cover img")).to_have_count(0)
    expect(row(page, "城市声音 3：在路上慢慢听").locator(".audio-cover")).to_have_text("城市")
    # Keep source/long titles within the information column; cover crops without stretch.
    title = row(page, LONG).locator(".podcast-title")
    expect(title).to_have_css("-webkit-line-clamp", "2")
    assert title.evaluate("""e=>e.scrollWidth<=e.clientWidth &&
        e.getBoundingClientRect().height<=parseFloat(getComputedStyle(e).lineHeight)*2+.1""")
    expect(title).to_have_accessible_name(LONG)
    expect(row(page, LONG)).to_have_css("border-bottom-width", "1px")
    expect(page.locator("#podcast-filters")).to_have_css("border-bottom-width", "1px")
    for image in page.locator(".podcast-entry .audio-cover img").all()[:2]:
        image.evaluate("e=>e.decode()")
        expect(image).to_have_css("object-fit", "cover")
    menu_checks = menus(page, output, label, mobile)
    first = row(page, FIRST)
    first.get_by_role("button", name="播放", exact=True).focus()
    page.keyboard.press("Space")
    wait_media(page, "a=>!a.paused&&a.currentTime>.2")
    expect(first.get_by_role("button", name="暂停", exact=True)).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator("audio")).to_have_js_property("paused", True)
    expect(first.get_by_role("button", name="播放", exact=True)).to_be_focused()
    first.locator("summary").click()
    first.get_by_role("button", name="标为已听完", exact=True).click()
    expect(row(page, FIRST)).to_contain_text("已听完")
    page.get_by_role("button", name="未听完", exact=True).click()
    expect(row(page, FIRST)).to_have_count(0)
    page.reload()
    expect(page.get_by_role("button", name="未听完", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".podcast-entry")).to_have_count(TOTAL - 2)
    expect(row(page, FIRST)).to_have_count(0)
    page.locator("#podcast-options summary").click()
    expect(page.locator(".audio-status-filter")).to_have_value("all")
    page.keyboard.press("Escape")
    capture(page, output, label + "-unfinished-reloaded")
    page.get_by_role("button", name="全部节目", exact=True).click()
    page.reload()
    expect(page.get_by_role("button", name="全部节目", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".podcast-entry")).to_have_count(TOTAL)
    expect(row(page, FIRST)).to_be_visible()
    expect(page.locator("#audio-bar")).to_be_visible()
    # Reload restores the mini player without fetching media until play.
    first.get_by_role("button", name="播放", exact=True).click()
    wait_media(page, "a=>!a.paused&&Number.isFinite(a.duration)")
    first.get_by_role("button", name="暂停", exact=True).click()
    second = row(page, LONG)
    second.locator("summary").click()
    second.get_by_role("button", name="入队", exact=True).click()
    page.locator("#audio-bar [data-audio-queue]").click()
    expect(page.locator(".audio-queue-row")).to_have_count(1)
    capture(page, output, label + "-queue", "#audio-panel")
    queue_hit = close_queue(page)
    page.locator("#audio-bar .audio-bar-title").click()
    expect(page.locator(".audio-cover-large")).to_have_css("width", "168px" if mobile else "200px")
    if mobile:
        expect(page.locator("#audio-panel")).to_have_css("border-radius", "0px")
    seek = page.locator("#audio-panel [data-audio-seek]")
    seek.focus()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    wait_media(page, "a=>a.currentTime>=1.9&&a.currentTime<2.1")
    seek.press("End")
    page.locator("#audio-panel").get_by_role("button", name="后退 15 秒", exact=True).click()
    wait_media(page, "a=>a.currentTime>=4.9&&a.currentTime<5.1")
    page.locator("#audio-panel [data-audio-speed]").click()
    expect(page.locator("audio")).to_have_js_property("playbackRate", 1.25)
    if mobile:
        bounds = seek.bounding_box()
        session = page.context.new_cdp_session(page)
        start_x, y = bounds["x"] + 5, bounds["y"] + bounds["height"] / 2
        end_x = bounds["x"] + bounds["width"] * .65
        session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": start_x, "y": y}]})
        session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": end_x, "y": y}]})
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        wait_media(page, "a=>a.currentTime>10&&a.currentTime<16")
        session.detach()
    capture(page, output, label + "-player", ".audio-panel-player")
    player_geometry = measure(page)
    page.keyboard.press("Escape")
    expect(page.locator("#audio-bar .audio-bar-title")).to_be_focused()
    if mobile:
        bar, nav_bar = page.locator("#audio-bar").bounding_box(), page.locator("#view-bottom").bounding_box()
        assert bar["y"] + bar["height"] <= nav_bar["y"] + 1, {"player": bar, "navigation": nav_bar}
    capture(page, output, label + "-list", ".podcast-entry")
    geometry = measure(page)
    assert geometry["pageOverflow"] == geometry["listOverflow"] == 0, geometry
    for bounds in page.locator(".audio-more > summary").evaluate_all("es=>es.map(e=>e.getBoundingClientRect().toJSON())"):
        assert min(bounds["width"], bounds["height"]) >= 44, bounds
    assert first.locator(".audio-row-progress").evaluate("e=>e.getBoundingClientRect().right<=e.parentElement.getBoundingClientRect().right+.1")
    page.locator("#audio-bar [data-audio-toggle]").click()
    wait_media(page, "a=>!a.paused")
    # Only traverse another view to prove playback continuity; do not audit it.
    media_handle = page.locator("audio").element_handle()
    navigate(page, "article")
    navigate(page, "podcast")
    assert media_handle.evaluate("e=>e===document.querySelector('audio')&&!e.paused")
    page.locator("#audio-bar .audio-bar-title").click()
    page.locator("#audio-panel").get_by_role("button", name="播放下一条", exact=True).click()
    expect(page.locator(".audio-playing-title")).to_have_text(LONG)
    page.keyboard.press("Escape")
    mini_title = page.locator("#audio-bar .audio-bar-title")
    expect(mini_title).to_have_attribute("aria-label", LONG)
    expect(mini_title.locator(".audio-bar-name")).to_have_css("text-overflow", "ellipsis")
    assert mini_title.evaluate("e=>e.scrollHeight<=e.clientHeight+1")
    capture(page, output, label + "-long-mini", "#audio-bar")
    title_box = mini_title.bounding_box()
    assert min(title_box["width"], title_box["height"]) >= 44, title_box
    if mobile:
        page.touchscreen.tap(title_box["x"] + title_box["width"] / 2,
                             title_box["y"] + title_box["height"] - 2)
        expect(page.locator("#audio-panel")).to_be_visible()
        expect(page.locator(".audio-playing-title")).to_have_text(LONG)
        page.keyboard.press("Escape")
        expect(mini_title).to_be_focused()
    page.locator("#audio-bar [data-audio-toggle]").click()
    bar_before = page.locator("#audio-bar").bounding_box()
    list_before = first.bounding_box()
    page.mouse.move(180 if mobile else 700, 500)
    page.mouse.wheel(0, 400)
    page.wait_for_timeout(120)
    scroll = page.locator("#timeline-scroll").evaluate("e=>e.scrollTop")
    list_after = first.bounding_box()
    assert abs(list_before["y"] - list_after["y"] - scroll) < .1
    assert page.locator("#audio-bar").bounding_box() == bar_before
    hidden_chrome = page.locator(".list-header").evaluate("e=>({opacity:getComputedStyle(e).opacity,inert:e.inert,transform:getComputedStyle(e).transform})")
    capture(page, output, label + "-scroll")
    page.mouse.wheel(0, -80)
    page.wait_for_timeout(350)
    expect(page.locator(".list-header")).not_to_have_attribute("inert", "")
    page.reload()
    expect(page.locator("#audio-bar")).to_be_visible()
    expect(page.locator("audio")).to_have_js_property("paused", True)
    return {"list": geometry, "signal_layout": layout, "player": player_geometry, "queue_close": queue_hit,
            "menus": menu_checks, "filter_reload_and_reset": True, "title_two_lines": True,
            "scroll": {"scrollTop": scroll, "header": hidden_chrome, "zero_reflow": True},
            "keyboard_toggle_focus": True, "keyboard_seek_skip_speed": True,
            "synthesized_touch_seek": mobile, "queue_next_view_continuity_resume": True}


def edge(page, base, output, label, mode, held, assets):
    page.goto(base + "/reader")
    navigate(page, "podcast")
    if mode == "loading":
        expect(page.locator("#article-list")).to_have_attribute("aria-busy", "true")
        expect(page.locator(".podcast-availability").first).to_contain_text("读取中")
        expect(page.locator("#feed-status")).to_contain_text("播客")
        capture(page, output, label)
        for route in held:
            route.fulfill(json={"assets": assets, "authenticated": False})
        expect(page.locator("#refresh")).to_be_enabled()
    else:
        expect(page.locator("#refresh")).to_be_enabled()
        if mode == "empty":
            expect(page.locator("#empty-state")).to_be_visible()
            expect(page.locator("#empty-copy")).not_to_contain_text("生成朗读")
        elif mode == "audio-error":
            expect(page.locator("#feed-status")).to_contain_text("音频信息读取失败")
            page.wait_for_timeout(6200)
            expect(page.locator("#feed-status")).to_be_visible()
            expect(page.locator(".podcast-availability").first).to_contain_text("刷新重试")
            page.context.unroute("**/reader/api/audio")
            page.context.route("**/reader/api/audio", lambda route: route.fulfill(json={"assets": assets, "authenticated": False}))
        elif mode == "feed-error":
            expect(page.locator("#feed-status")).to_contain_text("可收听的节目")
        capture(page, output, label)
        if mode == "audio-error":
            page.locator("#continuity-refresh").click()
            expect(page.locator("[data-audio-row-toggle]").first).to_be_visible()
            expect(page.locator("#feed-status")).to_be_hidden()
    return {"mode": mode, "persistent_error_and_retry": mode == "audio-error", "geometry": measure(page)}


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
        results["chromium"] = browser.version
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                for mode in ("normal", "empty", "loading", "audio-error", "feed-error"):
                    label = f"{width}-{theme}-{mode}"
                    print("Testing", label, flush=True)
                    context = browser.new_context(viewport={"width": width, "height": height},
                        color_scheme=theme, device_scale_factor=2, is_mobile=width < 768,
                        has_touch=width < 768, service_workers="block", reduced_motion="reduce")
                    held, assets = install(context, args.base_url, mode)
                    page = context.new_page()
                    errors, expected_http = [], []
                    page.on("pageerror", lambda e: errors.append(str(e)))

                    def console(message):
                        if message.type != "error":
                            return
                        if message.text.startswith("Failed to load resource:") and any(
                            name in message.location.get("url", "")
                            for name in ("podcast-broken.jpg", "podcast-review.xml", "/reader/api/audio")
                        ):
                            expected_http.append(message.text)
                        else:
                            errors.append(message.text)

                    page.on("console", console)
                    result = normal(page, args.base_url, output, label, width < 768) if mode == "normal" else edge(
                        page, args.base_url, output, label, mode, held, assets)
                    assert not errors, errors
                    results[label] = {**result, "javascript_errors": errors, "expected_http_errors": expected_http}
                    context.close()
        browser.close()
    (output / "podcast-review-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("Passed", len(results) - 1, "podcast scenarios")


if __name__ == "__main__":
    main()
