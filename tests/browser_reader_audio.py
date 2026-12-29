"""Real Chromium integration against tests/audio_fixture.py (no paid/network calls).

Interaction checks only. Review captures are produced separately by impeccable
shot and stay in AgentTodo scratch/output, never in the repository.
"""

import argparse
import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_views import source
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def nav(page, name):
    if page.viewport_size["width"] < 768 and page.locator("body.continuity").count():
        page.locator("#continuity-views").click()
    rail = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(rail + f' [data-view="{name}"]').click()


def row(page, title):
    return page.locator(".podcast-entry").filter(has=page.get_by_role("button", name=title, exact=True))


def enqueue(target):
    """Secondary queue actions remain available in the row menu."""
    control = target.get_by_role("button", name="入队", exact=True)
    if not control.is_visible():
        target.locator("summary").click()
    control.click()


def geometry(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "horizontal overflow"
    if page.locator("body.continuity").count():
        controls = page.locator('#reader-bar button, #reader-bottom button')
        for control in controls.all():
            if control.is_visible():
                bounds = control.bounding_box()
                assert min(bounds["width"], bounds["height"]) >= 44, bounds
        return
    nav_id = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    buttons = page.locator(nav_id + " [data-view]")
    assert buttons.count() == 6
    for bounds in buttons.evaluate_all("nodes=>nodes.map(n=>{let r=n.getBoundingClientRect();return [r.width,r.height]})"):
        assert min(bounds) >= 44, bounds
    for control in page.locator(".podcast-actions .audio-icon").all():
        bounds = control.bounding_box()
        assert bounds["width"] >= 44 and bounds["height"] >= 44


def wait_media(page, predicate):
    for _ in range(100):
        if page.locator("audio").evaluate(predicate):
            return
        page.wait_for_timeout(100)
    raise AssertionError("Media condition did not settle")


def read_records(page):
    """Read the current IndexedDB store, excluding localStorage wake signals."""
    return page.evaluate("""() => new Promise((resolve, reject) => {
      const request = indexedDB.open('rss-reader:read:v2');
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const db = request.result;
        const rows = db.transaction('read_state').objectStore('read_state').getAll();
        rows.onsuccess = () => { db.close(); resolve(rows.result.map(row => row.id).sort()); };
        rows.onerror = () => { db.close(); reject(rows.error); };
      };
    })""")


def guest_retry_flow(browser, base, width, height):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  has_touch=width < 768, service_workers="block")
    page = context.new_page()
    errors, requests = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("request", lambda req: requests.append(req.url)
            if req.url.endswith(("/retry", "/jobs")) else None)
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    if width < 768:
        page.locator("#mobile-more-trigger").tap()
        page.locator("#mobile-more [data-view=podcast]").tap()
    else:
        nav(page, "podcast")
    failed = page.locator(".podcast-entry").filter(has_text="失败状态夹具")
    retry = failed.get_by_role("button", name="重试", exact=True)
    if width < 768:
        retry.tap()
    else:
        retry.click()
    expect(page.locator(".audio-notice")).to_contain_text("管理员账号登录")
    assert not requests and not errors, (requests, errors)
    context.close()
    return {"viewport": [width, height], "login_notice": True,
            "generation_requests": requests, "javascript_errors": errors}


def lazy_loading_flow(browser, base, output):
    """Article boot/refresh never load the audio catalog, even after a visit."""
    result = {}
    for width, height in ((1440, 1000), (390, 844)):
        context = browser.new_context(viewport={"width": width, "height": height},
                                      service_workers="block", reduced_motion="reduce")
        page = context.new_page()
        requests, errors = [], []
        page.on("request", lambda request: requests.append(urlparse(request.url).path))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/reader")
        expect(page.locator(".entry")).to_have_count(5)
        expect(page.locator("#refresh")).to_be_enabled()
        assert "/reader/api/audio" not in requests
        assert "/feeds/show.xml" not in requests
        requests.clear()
        nav(page, "podcast")
        expect(page.locator(".podcast-entry")).to_have_count(7)
        expect(page.locator("#refresh")).to_be_enabled()
        assert "/feeds/show.xml" in requests and "/reader/api/audio" in requests
        assert "/feeds/essays.xml" not in requests and "/feeds/mixed.xml" not in requests
        native = row(page, "从奉贤到市区：城市是如何连接起来的")
        native.get_by_role("button", name="播放", exact=True).click()
        wait_media(page, "a=>a.currentTime>0.3")
        native.get_by_role("button", name="暂停", exact=True).click()
        native.get_by_role("button", name="从奉贤到市区：城市是如何连接起来的", exact=True).click()
        expect(page.locator("#reader-layer")).to_be_visible()
        expect(page.locator("#article-content")).to_contain_text("合成文章和节目说明")
        page.go_back()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        page.screenshot(path=str(output / f"{width}-lazy-podcast.png"))
        source(page, "文章夹具")
        expect(page.locator(".podcast-entry")).to_have_count(3)
        requests.clear()
        page.reload()
        expect(page.locator(".podcast-entry")).to_have_count(3)
        expect(page.locator("#refresh")).to_be_enabled()
        assert {path for path in requests if path.startswith("/feeds/")} == {"/feeds/essays.xml"}
        assert "/reader/api/audio" in requests
        nav(page, "article")
        expect(page.locator(".entry")).to_have_count(5)
        requests.clear()
        page.locator("#continuity-refresh" if page.locator("body.continuity").count() else "#refresh").click()
        expect(page.locator("#refresh")).to_be_enabled()
        # The fixture contains a generating TTS job. Its timer must stay quiet
        # while the article view is active and playback is paused.
        page.wait_for_timeout(3000)
        assert "/reader/api/audio" not in requests
        assert "/feeds/show.xml" not in requests
        assert not errors, errors
        result[str(width)] = {"no_catalog_on_article_boot_or_refresh": True,
                              "podcast_loads_on_selection": True,
                              "saved_podcast_source_only": True,
                              "playback_and_description": True, "javascript_errors": errors}
        context.close()
    return result


def dismiss_playback(page, output, name):
    errors = []

    def page_error(error):
        errors.append(str(error))

    def console_error(message):
        if message.type == "error":
            errors.append(message.text)

    page.on("pageerror", page_error)
    page.on("console", console_error)
    try:
        page.locator('#audio-bar [data-audio-dismiss]').click()
        expect(page.locator("#audio-bar")).to_be_hidden()
        expect(page.locator("#reader-audio-bar")).to_be_hidden()
        state = page.evaluate("""() => ({
          paused: document.querySelector('audio').paused,
          source: document.querySelector('audio').getAttribute('src'),
          current: JSON.parse(localStorage.getItem('rss-reader:audio:v1:guest:current')),
          playerVisible: document.body.classList.contains('has-audio-player'),
          metadata: 'mediaSession' in navigator ? navigator.mediaSession.metadata : null,
        })""")
        assert state == {"paused": True, "source": None, "current": "",
                         "playerVisible": False, "metadata": None}, state
        page.screenshot(path=str(output / f"{name}.png"))
        assert not errors, errors
        return {"state": state, "javascript_and_console_errors": errors}
    finally:
        page.remove_listener("pageerror", page_error)
        page.remove_listener("console", console_error)


def walk(page, base, output, prefix):
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    assert page.locator(".entry-listen").count() == 0
    expect(page.locator("#listen-article, #reader-ai-slot, #article-audio-state")).to_have_count(0)
    page.screenshot(path=str(output / f"{prefix}-article-row.png"))
    nav(page, "podcast")
    expect(page.locator(".podcast-entry")).to_have_count(7)
    page.evaluate("document.fonts.ready")
    geometry(page)
    page.screenshot(path=str(output / f"{prefix}-podcast.png"))
    expect(page.locator("#mark-workflow-read")).to_be_hidden()
    expect(page.locator("#view-bottom [data-view=podcast] .count")).to_have_text("6")
    filters = page.locator("#podcast-filters")
    filters.locator("#podcast-options > summary").click()
    filters.get_by_role("button", name="原声", exact=True).click()
    expect(page.locator(".podcast-entry")).to_have_count(3)
    filters.get_by_role("button", name="AI 朗读", exact=True).click()
    expect(page.locator(".podcast-entry")).to_have_count(3)
    page.get_by_label("音频状态", exact=True).select_option("generating")
    expect(page.locator(".podcast-entry")).to_have_count(1)
    expect(page.locator(".podcast-entry")).to_contain_text("2/6 段")
    page.get_by_label("音频状态", exact=True).select_option("failed")
    expect(page.locator(".podcast-entry")).to_have_count(1)
    expect(page.locator(".podcast-entry")).to_contain_text("朗读生成失败")
    page.get_by_label("音频状态", exact=True).select_option("all")
    filters.get_by_role("button", name="全部音频", exact=True).click()
    filters.locator("#podcast-options > summary").click()
    native = row(page, "从奉贤到市区：城市是如何连接起来的")
    native.get_by_role("button", name="播放", exact=True).click()
    expect(page.locator("#audio-bar")).to_be_visible()
    wait_media(page, "a=>a.currentTime>0.3")
    geometry(page)
    page.screenshot(path=str(output / f"{prefix}-podcast-playing.png"))
    page.locator("#audio-bar [data-audio-toggle]").click()
    expect(page.locator("audio")).to_have_js_property("paused", True)
    expect(page.locator('#audio-bar [data-audio-dismiss]')).to_have_attribute("aria-label", "关闭播放器")
    page.screenshot(path=str(output / f"{prefix}-podcast-paused.png"))
    dismiss = page.locator('#audio-bar [data-audio-dismiss]')
    bounds = dismiss.bounding_box()
    assert min(bounds["width"], bounds["height"]) >= 44
    assert bounds["x"] + bounds["width"] <= page.viewport_size["width"]
    closed_paused = dismiss_playback(page, output, prefix + "-podcast-closed-paused")
    page.reload()
    expect(page.locator(".podcast-entry").first).to_be_visible()
    expect(page.locator("#audio-bar")).to_be_hidden()
    native = row(page, "从奉贤到市区：城市是如何连接起来的")
    native.get_by_role("button", name="播放", exact=True).click()
    expect(page.locator("#audio-bar")).to_be_visible()
    wait_media(page, "a=>!a.paused")
    closed_playing = dismiss_playback(page, output, prefix + "-podcast-closed-playing")
    native.get_by_role("button", name="播放", exact=True).click()
    wait_media(page, "a=>!a.paused")
    page.evaluate("window.fixtureAudioElement=document.querySelector('audio')")
    assert len(read_records(page)) == 0
    tts = row(page, "慢一点理解复杂系统：从日常细节开始")
    enqueue(tts)
    enqueue(tts)
    other = row(page, "路上的声音：与一位建筑师聊公共空间")
    enqueue(other)
    page.locator('#audio-bar button[title^="播放队列"]').click()
    expect(page.locator(".audio-queue-row")).to_have_count(2)
    page.locator(".audio-queue-row").nth(1).get_by_role("button", name="上移", exact=True).click()
    expect(page.locator(".audio-queue-row").first).to_contain_text("路上的声音")
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()
    nav(page, "article")
    page.wait_for_timeout(250)
    assert page.evaluate("fixtureAudioElement===document.querySelector('audio')&&!fixtureAudioElement.paused")
    page.locator(".entry").filter(has_text="把一段通勤时间").click()
    expect(page.locator("#reader-audio-bar")).to_be_visible()
    expect(page.locator("#audio-bar")).to_be_hidden()
    control = page.locator('#reader-audio-bar [data-audio-toggle]')
    control.click()
    assert page.locator("audio").evaluate("a=>a.paused")
    control.click()
    assert page.locator("audio").evaluate("a=>!a.paused")
    page.locator("#reader-audio-bar .audio-bar-title").click()
    expect(page.locator("#audio-panel")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#audio-panel")).not_to_be_visible()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    assert page.evaluate("fixtureAudioElement===document.querySelector('audio')&&!fixtureAudioElement.paused")
    nav(page, "podcast")
    native = row(page, "从奉贤到市区：城市是如何连接起来的")
    page.locator("#audio-bar .audio-bar-title").click()
    seek = page.locator("#audio-panel [data-audio-seek]")
    seek.evaluate("e=>{e.value=e.max;e.dispatchEvent(new Event('input',{bubbles:true}));}")
    page.wait_for_timeout(350)
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()
    native.locator("summary").click()
    expect(native.get_by_role("button", name="标为已听完", exact=True)).to_be_visible()
    native.get_by_role("button", name="标为已听完", exact=True).click()
    expect(row(page, "从奉贤到市区：城市是如何连接起来的")).to_contain_text("已听完")
    # Opening the article above records one read; audio completion adds none.
    assert len(read_records(page)) == 1
    native.locator("summary").click()
    native.get_by_role("button", name="标为未听完", exact=True).click()
    page.locator("#audio-bar .audio-bar-title").click()
    seek = page.locator("#audio-panel [data-audio-seek]")
    seek.evaluate("e=>{e.value=6;e.dispatchEvent(new Event('input',{bubbles:true}));}")
    page.locator("#audio-panel [data-audio-toggle]").click()
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()
    page.reload()
    expect(page.locator("#audio-bar")).to_be_visible()
    assert page.locator("audio").evaluate("a=>a.paused")
    page.locator("#audio-bar [data-audio-toggle]").click()
    wait_media(page, "a=>a.currentTime>=5.5")
    page.locator("#audio-bar [data-audio-toggle]").click()
    nav(page, "podcast")
    nav(page, "article")
    page.locator(".entry").filter(has_text="把一段通勤时间").click()
    expect(page.locator("#listen-article, #reader-ai-slot, #article-audio-state")).to_have_count(0)
    # TTS remains an authenticated API even after removing the reader entry points.
    feed = page.request.get(base + "/feeds/essays.xml").text()
    entry = next(item.findtext("guid") for item in ET.fromstring(feed).findall(".//item")
                 if "把一段通勤时间" in item.findtext("title", ""))
    response = page.request.post(base + "/reader/api/audio/jobs", data={
        "workflow_id": "essays", "guid": entry,
    })
    assert response.status == 401
    geometry(page)
    return {"six_views": True, "type_status_filters": True, "mixed_queue_dedup_reorder": True,
            "article_rows_without_listen_reader_entry_points_removed": True,
            "close_paused_or_playing_stays_closed_after_reload_and_reopens": True,
            "close_paused": closed_paused, "close_playing": closed_playing,
            "one_audio_across_views_and_reader": True, "mobile_modal_controls": True,
            "playback_does_not_mark_read": True, "seek_end_not_completed": True,
            "position_restored_without_autoplay": True, "anonymous_generation_denied": True}


def owner_flow(browser, base):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block",
                                  extra_http_headers={"Authorization": "Bearer audio-fixture-only"})
    page = context.new_page()
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    page.locator(".entry").filter(has_text="把一段通勤时间").click()
    expect(page.locator("#listen-article, #article-audio-state")).to_have_count(0)
    # Exercise on-demand generation through the retained backend API.
    feed = context.request.get(base + "/feeds/essays.xml").text()
    item = next(item for item in ET.fromstring(feed).findall(".//item")
                if "把一段通勤时间" in item.findtext("title", ""))
    generated = context.request.post(base + "/reader/api/audio/jobs", data={
        "workflow_id": "essays", "guid": item.findtext("guid"),
    })
    assert generated.status == 202, generated.text()
    asset_id = generated.json()["id"]
    for _ in range(150):
        asset = next(asset for asset in context.request.get(base + "/reader/api/audio").json()["assets"]
                     if asset["id"] == asset_id)
        if asset["state"] == "ready":
            break
        page.wait_for_timeout(100)
    else:
        raise AssertionError(asset)
    page.locator("#back-to-list").click()
    nav(page, "podcast")
    page.locator("#podcast-options > summary").click()
    page.locator("#podcast-filters").get_by_role("button", name="私有订阅", exact=True).click()
    page.locator("#audio-panel").get_by_role("button", name="创建私有订阅", exact=True).click()
    expect(page.get_by_label("私有播客订阅链接，仅本次显示")).to_be_visible()
    url = page.get_by_label("私有播客订阅链接，仅本次显示").input_value()
    assert context.request.get(url).status == 200
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()
    page.locator("#podcast-filters").get_by_role("button", name="私有订阅", exact=True).click()
    expect(page.get_by_label("私有播客订阅链接，仅本次显示")).to_have_count(0)
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator("#audio-panel").get_by_role("button", name="停用私有订阅", exact=True).click()
    expect(page.locator("#audio-panel")).to_contain_text("私有订阅未启用")
    assert context.request.get(url).status == 404
    context.close()
    return {"authenticated_on_demand_generation": True, "subscription_one_time_display_and_revoke": True}


def owner_edge_flow(browser, base):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block",
                                  extra_http_headers={"Authorization": "Bearer audio-fixture-only"})
    page = context.new_page()
    page.goto(base + "/reader")
    expect(page.locator(".entry").first).to_be_visible()
    nav(page, "podcast")
    ready = row(page, "慢一点理解复杂系统：从日常细节开始")
    ready.get_by_role("button", name="播放", exact=True).click()
    wait_media(page, "a=>a.currentTime>0.1")
    asset_id = page.locator("audio").get_attribute("src").split("/")[-2]
    page.locator("#audio-bar [data-audio-toggle]").click()
    page.wait_for_timeout(350)
    writes = []

    def delayed_progress(route):
        if route.request.method == "PUT":
            writes.append(route.request.post_data_json)
            if len(writes) == 1:
                time.sleep(0.3)
        response = route.fetch()
        assert response.status == 200
        route.fulfill(response=response)

    page.route("**/reader/api/audio/progress/*", delayed_progress)
    page.locator("#audio-bar .audio-bar-title").click()
    page.locator("[data-audio-seek]").last.evaluate("e=>{for(const value of [7,8,9,10]){e.value=value;e.dispatchEvent(new Event('input',{bubbles:true}));}}")
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()
    for _ in range(40):
        page.wait_for_timeout(100)
        saved = context.request.get(base + "/reader/api/audio/library").json()["progress"].get(asset_id, {})
        if abs(saved.get("position", 0) - 10) < 0.05:
            break
    assert abs(saved.get("position", 0) - 10) < 0.05, saved
    assert len(writes) >= 2 and writes[-1]["position"] == 10
    assert all(b["version"] == a["version"] + 1 for a, b in zip(writes, writes[1:]))
    page.unroute("**/reader/api/audio/progress/*", delayed_progress)
    other = row(page, "路上的声音：与一位建筑师聊公共空间")
    other_id = other.get_attribute("data-audio-asset")
    other.locator("summary").click()
    other.get_by_role("button", name="标为已听完", exact=True).click()
    for _ in range(40):
        page.wait_for_timeout(50)
        completion = context.request.get(base + "/reader/api/audio/library").json()["progress"].get(other_id, {})
        if completion.get("completed"):
            break
    assert completion["completed"] and completion["position"] == 0, completion
    other.locator("summary").click()
    other.get_by_role("button", name="标为未听完", exact=True).click()

    def delayed_library(route):
        response = route.fetch()
        time.sleep(0.3)
        route.fulfill(response=response)

    page.route("**/reader/api/audio/library/*", delayed_library)
    enqueue(other)
    expect(page.locator('#audio-bar [data-audio-queue]')).to_have_attribute("aria-label", "播放队列，1 条")
    page.wait_for_timeout(100)
    assert context.request.get(base + "/reader/api/audio/library").json()["queue"] == [other_id]
    page.unroute("**/reader/api/audio/library/*", delayed_library)
    page.locator('#audio-bar button[title^="播放队列"]').click()
    expect(page.locator("body")).to_have_class(__import__("re").compile("has-docked-audio-queue"))
    assert page.locator("#audio-panel").evaluate("e=>!e.matches(':modal')")
    page.keyboard.press("Escape")
    expect(page.locator("#audio-panel")).not_to_be_visible()
    other.locator("summary").click()
    other.get_by_role("button", name="移出听单", exact=True).click()
    page.locator('#audio-bar button[title^="播放队列"]').click()
    expect(page.locator(".audio-queue-row")).to_have_count(0)
    page.keyboard.press("Escape")
    page.locator("#audio-bar [data-audio-toggle]").click()
    wait_media(page, "a=>!a.paused")
    decisions = [False, True]
    page.on("dialog", lambda dialog: dialog.accept() if decisions.pop(0) else dialog.dismiss())
    ready = row(page, "慢一点理解复杂系统：从日常细节开始")
    ready.locator("summary").click()
    ready.get_by_role("button", name="移出听单", exact=True).click()
    assert page.locator("audio").evaluate("a=>!a.paused")
    ready.get_by_role("button", name="移出听单", exact=True).click()
    expect(row(page, "慢一点理解复杂系统：从日常细节开始")).to_have_count(0)
    assert page.locator("audio").evaluate("a=>a.paused")
    jobs = []
    page.on("request", lambda request: jobs.append(request.url) if request.url.endswith("/audio/jobs") else None)
    nav(page, "article")
    article = page.locator(".entry-with-audio").filter(has_text="慢一点理解复杂系统")
    expect(article.locator(".entry-listen")).to_have_count(0)
    article.locator(".entry").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#listen-article, #reader-ai-slot, #article-audio-state")).to_have_count(0)
    read_state = read_records(page)
    # Rejoin the cached asset through the retained API; reader entry points stay removed.
    response = context.request.put(base + "/reader/api/audio/library/" + asset_id,
                                   data={"present": True})
    assert response.status == 200, response.text()
    page.locator("#back-to-list").click()
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    nav(page, "podcast")
    expect(row(page, "慢一点理解复杂系统：从日常细节开始")).to_be_visible()
    assert not jobs, "Rejoining a ready narration must reuse the cached asset"
    first = row(page, "从奉贤到市区：城市是如何连接起来的")
    first.get_by_role("button", name="播放", exact=True).click()
    working = row(page, "让技术成为日常生活的一部分 · 生成状态夹具")
    enqueue(working)
    enqueue(row(page, "慢一点理解复杂系统：从日常细节开始"))
    current_url = page.locator("audio").get_attribute("src")
    wait_media(page, "a=>Number.isFinite(a.duration)&&a.duration>0")
    page.locator("audio").evaluate("a=>a.currentTime=a.duration-1.5")
    for _ in range(60):
        page.wait_for_timeout(100)
        if page.locator("audio").get_attribute("src") != current_url:
            break
    assert page.locator("audio").get_attribute("src") != current_url
    expect(row(page, "从奉贤到市区：城市是如何连接起来的")).to_contain_text("已听完")
    assert read_records(page) == read_state
    page.locator("#audio-bar [data-audio-toggle]").click()
    row(page, "节目公告：本条只有说明，没有音频").get_by_role("button").click()
    expect(page.locator("#listen-article, #article-audio-state")).to_have_count(0)
    context.close()
    return {"coalesced_final_position_and_versions": True, "desktop_docked_queue": True,
            "manual_completion_without_playback": True, "delayed_library_enqueue_preserves_queue": True,
            "remove_list_removes_queue": True, "remove_current_confirm_pause": True,
            "rejoin_cached_without_generation": True, "natural_end_auto_next_skips_pending": True,
            "show_notes_do_not_offer_tts": True}


def projected_video_flow(browser, base):
    results = {}
    for width, height in ((1440, 1000), (390, 844)):
        for theme in ("light", "dark"):
            context = browser.new_context(viewport={"width": width, "height": height},
                                          color_scheme=theme, service_workers="block")
            context.route("**/feeds/essays.xml", lambda route: route.fulfill(
                content_type="application/rss+xml",
                body='<rss version="2.0"><channel><title>Outside RSS window</title></channel></rss>',
            ))
            loaded = []
            errors = []

            def article_route(route):
                loaded.append(route.request.url)
                response = route.fetch()
                payload = response.json()
                payload["video"] = {
                    "kind": "embed", "provider": "bilibili", "poster": None,
                    "src": "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&autoplay=0",
                }
                route.fulfill(response=response, json=payload)

            context.route("**/reader/api/audio/assets/*/article", article_route)
            context.route("https://player.bilibili.com/**", lambda route: route.fulfill(
                content_type="text/html", body="<title>Isolated player shell</title>",
            ))
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/reader")
            expect(page.locator("#refresh")).to_be_enabled()
            nav(page, "podcast")
            title = "慢一点理解复杂系统：从日常细节开始"
            row(page, title).get_by_role("button", name=title, exact=True).click()
            expect(page.locator("#reader-layer")).to_be_visible()
            expect(page.locator(".reader-video iframe")).to_be_visible()
            expect(page.locator(".reader-video")).to_have_attribute("data-provider", "bilibili")
            assert loaded
            page.reload()
            expect(page.locator(".reader-video iframe")).to_be_visible()
            assert len(loaded) >= 2
            assert not errors, errors
            results[f"{width}-{theme}"] = {"projected_video": True, "reload": True,
                                           "javascript_errors": errors}
            context.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    errors = []
    expected_http_errors = []

    def console_message(message):
        if message.type != "error":
            return
        if (message.text.startswith("Failed to load resource:")
                and " 401 (" in message.text
                and urlparse(message.location["url"]).path == "/reader/api/audio/jobs"):
            expected_http_errors.append(message.text)
        else:
            errors.append(message.text)

    result = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        result["chromium"] = browser.version
        result["guest_retry"] = [guest_retry_flow(browser, args.base_url, width, height)
                                 for width, height in ((1440, 900), (390, 844))]
        result["lazy_loading"] = lazy_loading_flow(browser, args.base_url, out)
        for width, height in ((1440, 1000), (768, 1024), (390, 844), (360, 800), (320, 568)):
            for theme in ("light", "dark"):
                context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme,
                                              service_workers="block", reduced_motion="reduce")
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", console_message)
                print(f"Testing {width}-{theme}", flush=True)
                denied_before = len(expected_http_errors)
                result[f"{width}-{theme}"] = walk(page, args.base_url, out, f"{width}-{theme}")
                assert len(expected_http_errors) == denied_before
                context.close()
        result["owner"] = owner_flow(browser, args.base_url)
        result["owner_edges"] = owner_edge_flow(browser, args.base_url)
        result["projected_video"] = projected_video_flow(browser, args.base_url)
        browser.close()
    assert not errors, errors
    result["javascript_errors"] = errors
    result["expected_http_errors"] = expected_http_errors
    (out / "browser-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
