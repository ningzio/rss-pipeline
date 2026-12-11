"""Continuity source selection in Chromium, using synthetic subscriptions only.

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
Each view has two aggregations and mixed read state; browser routes supply all
feed/audio data without changing server configuration or making external calls.
"""

import argparse
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = {"article": "文章", "social": "社媒", "picture": "图片", "video": "视频",
         "notification": "通知", "podcast": "播客"}


def install(context, base):
    subscriptions, assets, read_keys = [], [], []
    counts = {view: {"total": 0, "unread": 0, "entries": []} for view in VIEWS}
    for view, title in VIEWS.items():
        for source, count in (("Alpha", 2), ("Beta", 1)):
            identity = f"source-index-{view}-{source}"
            subscriptions.append({"id": identity, "workflow_id": identity,
                                  "title": f"{title}聚合 {source}", "view": view,
                                  "kind": "aggregation", "status": "ready",
                                  "url": f"{base}/feeds/{identity}.xml"})
            items = []
            for index in range(count):
                guid = f"{identity}-{index}"
                counts[view]["entries"].append({"feed_id": identity, "guid": guid, "read": False})
                body = "<p>隔离来源筛选夹具。</p>"
                if view == "picture":
                    body += f'<img src="{base}/fixtures/mountain.jpg" alt="山脊">'
                enclosure = (f'<enclosure url="{base}/fixtures/clip.mp4" type="video/mp4"/>'
                             if view == "video" else "")
                items.append(f"<item><guid>{guid}</guid><title>{title} {source} {index}</title>"
                             f"<pubDate>Wed, 09 Dec 2026 10:0{index}:00 GMT</pubDate>"
                             f"<source>测试来源</source><description>{escape(body)}</description>"
                             f"{enclosure}</item>")
                if source == "Alpha" and index == 0:
                    read_keys.append([identity, guid])
                if view == "podcast":
                    counts[view]["entries"][-1].update(
                        audio_id=guid, audio_kind="native", podcast_item=True)
                    assets.append({"id": guid, "workflow_id": identity, "guid": guid,
                                   "kind": "native", "state": "available", "metadata": {},
                                   "source": title, "duration": 60})
            xml = '<rss version="2.0"><channel><title>Fixture</title>' + "".join(items)
            xml += "</channel></rss>"
            context.route(f"**/feeds/{identity}.xml*", lambda route, request, body=xml: route.fulfill(
                content_type="application/rss+xml", body=body))
    for value in counts.values():
        value["total"] = value["unread"] = len(value["entries"])
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": subscriptions}))
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": counts}))
    context.route("**/reader/api/audio", lambda route: route.fulfill(
        json={"assets": assets, "authenticated": False}))
    context.add_init_script("""(() => {
      for (const [workflow, guid] of READ_KEYS) localStorage.setItem(
        'rss-reader:read:v1:' + encodeURIComponent(workflow) + ':' + encodeURIComponent(guid), '1');
    })()""".replace("READ_KEYS", json.dumps(read_keys)))


def choose_view(page, view):
    mobile = page.viewport_size["width"] < 768
    if mobile:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if mobile else "#view-rail"
    page.locator(f'{nav} [data-view="{view}"]').click()


def title_picker(page, output, label):
    """Tap each part of the same native button, then exercise keyboard dismissal."""
    trigger = page.locator("#continuity-views")
    bounds = trigger.bounding_box()
    assert bounds["height"] >= 48, bounds
    page.screenshot(path=str(output / f"{label}-title-closed.png"))
    result = {"bounds": bounds, "taps": []}
    for selector in ("#timeline-title", "#continuity-summary", "#continuity-views svg"):
        target = page.locator(selector).bounding_box()
        point = {"x": target["x"] + target["width"] / 2,
                 "y": target["y"] + target["height"] / 2}
        hit = page.evaluate("""point => {
          const node = document.elementFromPoint(point.x, point.y);
          return {target: node.id || node.tagName, button: node.closest('button')?.id};
        }""", point)
        assert hit["button"] == "continuity-views", hit
        if page.viewport_size["width"] < 768:
            page.touchscreen.tap(**point)
        else:
            page.mouse.click(**point)
        expect(trigger).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#view-bottom")).to_be_visible()
        expect(page.locator("#view-bottom .active")).to_be_focused()
        expect(page.locator('#view-bottom [data-view="article"] .count')).to_have_text("2 / 3")
        result["taps"].append({"part": selector, "point": point, "hit": hit, "opened": True})
        page.screenshot(path=str(output / f"{label}-title-{len(result['taps'])}-opened.png"))
        page.keyboard.press("Tab")
        expect(page.locator("#view-bottom button").nth(1)).to_be_focused()
        page.keyboard.press("Escape")
        expect(trigger).to_have_attribute("aria-expanded", "false")
        expect(trigger).to_be_focused()
    # Focus reaches the native trigger by Tab; Enter and Space both activate it.
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(trigger).to_be_focused()
    for key in ("Enter", "Space"):
        page.keyboard.press(key)
        expect(trigger).to_have_attribute("aria-expanded", "true")
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
    result["keyboard"] = ["Tab", "Enter", "Space", "Escape"]
    return result


def source_row(page, source="*"):
    return page.locator(f".continuity-source-row[data-source='{source}']")


def assert_current(page, source):
    expect(source_row(page, source)).to_have_class(re.compile(r"\bcurrent\b"))
    expect(source_row(page, source)).to_have_attribute("aria-pressed", "true")
    expect(page.locator('.continuity-source-row.current')).to_have_count(1)
    expect(page.locator('.continuity-source-row[aria-pressed="true"]')).to_have_count(1)


def round_trip(page, output, label, view, unread_only=False):
    title = VIEWS[view]
    identity = f"source-index-{view}-Alpha"
    selected = json.dumps([identity, "subscription:" + identity], separators=(",", ":"))
    total, filtered = (2, 1) if unread_only else (3, 2)
    entries = page.locator("#article-list > [data-entry]")
    expect(entries).to_have_count(total)
    original_keys = entries.evaluate_all("rows => rows.map(row => row.dataset.entry)")
    summary = "3 条未听完" if view == "podcast" else "2 条未读" if view in {"social", "video", "notification"} else "2 篇未读"
    # Feed rows can render before the asynchronous read-state migration settles.
    expect(page.locator("#continuity-summary")).to_have_text(summary)
    expect(page.locator("#source-picker-name")).to_have_text("全部来源")
    expect(page.locator("#source-picker-count")).to_have_text("2")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    expect(page.locator("#continuity-source-search")).not_to_be_focused()
    expect(page.locator("#continuity-source-back")).to_be_focused()
    opening_focus = page.evaluate("({tag: document.activeElement.tagName, id: document.activeElement.id})")
    expect(page.locator(".continuity-source-row")).to_have_count(3)
    expect(page.locator(".continuity-source-row").first).to_have_attribute("data-source", "*")
    expect(source_row(page).locator(".source-index-name")).to_contain_text("全部来源")
    expect(source_row(page).locator(".source-index-detail")).to_have_text(
        "3 条节目" if view == "podcast" else "3 条视频" if view == "video"
        else "3 条通知" if view == "notification" else "3 条帖子" if view == "social" else "3 篇文章")
    expect(source_row(page).locator(".source-index-count b")).to_have_text(
        "3" if view == "podcast" else "2")
    source_summary = "2 个来源，" + summary
    expect(page.locator("#continuity-source-summary")).to_have_text(source_summary)
    assert_current(page, "*")
    page.screenshot(path=str(output / f"{label}-{view}-all-sources.png"))

    # Search treats the all-source row exactly like the real source titles.
    search = page.locator("#continuity-source-search")
    for query, expected in (("全部", "*"), ("alpha", selected)):
        search.fill(query)
        expect(page.locator(".continuity-source-row")).to_have_count(1)
        expect(page.locator(".continuity-source-row")).to_have_attribute("data-source", expected)
        expect(page.locator("#continuity-source-empty")).to_be_hidden()
        expect(page.locator("#continuity-source-summary")).to_have_text(source_summary)
    search.fill("不存在的来源")
    expect(page.locator(".continuity-source-row")).to_have_count(0)
    expect(page.locator("#continuity-source-empty")).to_be_visible()
    search.fill("")
    expect(page.locator(".continuity-source-row")).to_have_count(3)
    assert_current(page, "*")
    source_row(page, selected).click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    expect(entries).to_have_count(filtered)
    expect(page.locator("#timeline-title")).to_have_text(f"{title}聚合 Alpha")
    expect(page.locator("#continuity-summary")).to_have_text(
        "2 条未听完" if view == "podcast" else "1 条未读" if view in {"social", "video", "notification"} else "1 篇未读")
    assert page.evaluate("history.state.list.source") == selected
    page.screenshot(path=str(output / f"{label}-{view}-selected.png"))

    # Use the actual picker entry to return, including after searching for it.
    page.locator("#toggle-workflows").click()
    expect(search).not_to_be_focused()
    assert_current(page, selected)
    expect(source_row(page)).to_have_attribute("aria-pressed", "false")
    expect(source_row(page).locator(".source-index-count b")).to_have_text(
        "3" if view == "podcast" else "2")
    page.screenshot(path=str(output / f"{label}-{view}-return-picker.png"))
    search.fill("全部来源")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    source_row(page).click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    expect(entries).to_have_count(total)
    expect(page.locator("#continuity-summary")).to_have_text(summary)
    expect(page.locator("#source-picker-name")).to_have_text("全部来源")
    expect(page.locator("#source-picker-count")).to_have_text("2")
    assert entries.evaluate_all("rows => rows.map(row => row.dataset.entry)") == original_keys
    assert page.evaluate("history.state.list.source") == "*"
    assert page.evaluate("history.state.list.sourceQuery") == ""
    assert page.evaluate("history.state.list.unreadOnly") == unread_only
    # The existing desktop source navigation receives the same selection/counts.
    expect(page.locator('.source-row[data-source="*"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('.source-row[data-source="*"] .filter-count')).to_have_text(
        "3" if view == "podcast" else "2")
    page.screenshot(path=str(output / f"{label}-{view}-restored.png"))
    return {"before": total, "selected": filtered, "restored": total,
            "summary": summary, "source_count": 2,
            "all_row_unread": 3 if view == "podcast" else 2,
            "same_entry_keys": True, "search": True, "unread_only": unread_only,
            "opening_focus": opening_focus}


def matrix(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 844},
                                  has_touch=width < 768, color_scheme=theme, service_workers="block")
    install(context, base)
    errors, console_errors = [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    results = {"title_picker": title_picker(page, output, f"{width}-{theme}")}
    for view in VIEWS:
        choose_view(page, view)
        results[view] = round_trip(page, output, f"{width}-{theme}", view)
    choose_view(page, "article")
    page.locator('[data-read-filter="unread"]').click()
    results["unread_filter"] = round_trip(page, output, f"{width}-{theme}-unread", "article", True)
    # An empty view still has an explicit route back to its unfiltered list.
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": []}))
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": {
            view: {"total": 0, "unread": 0, "entries": []} for view in VIEWS}}))
    context.route("**/reader/api/audio", lambda route: route.fulfill(
        json={"assets": [], "authenticated": False}))
    page.reload()
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator("#toggle-workflows").click()
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    assert_current(page, "*")
    expect(source_row(page).locator(".source-index-count b")).to_have_text("0")
    expect(page.locator("#continuity-source-summary")).to_have_text("0 个来源，0 篇未读")
    source_row(page).click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    expect(page.locator("#article-list > [data-entry]")).to_have_count(0)
    assert not errors, errors
    assert not console_errors, console_errors
    results.update({"empty_view": True, "page_errors": errors, "console_errors": console_errors})
    context.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        for width in (320, 390, 1440):
            for theme in ("light", "dark"):
                label = f"{width}-{theme}"
                results[label] = matrix(browser, args.base_url, output, width, theme)
                print(label + " passed", flush=True)
        browser.close()
    (output / "source-index-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2))
    print("Source index browser checks passed", flush=True)


if __name__ == "__main__":
    main()
