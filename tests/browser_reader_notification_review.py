"""Notification review in real Chromium, with synthetic subscription fixtures.

Run against reader_views_fixture.py using --base-url and --artifacts outside git.
Anonymous reads use the real IndexedDB store. No production origins are allowed.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TOTAL = 24


def identity(value):
    return "urn:rss-pipeline:" + hashlib.sha256(value.encode()).hexdigest()


def install(context, base, mode="normal"):
    subscriptions, entries, feeds, held = [], [], {}, []
    now = datetime.now(UTC)
    for key, source_title, count in [
        ("updates-a", "更新通知", 16),
        ("updates-b", "非常长的更新来源名称用于核查省略号与头像对齐", 8),
        ("updates-empty", "尚无更新", 0),
    ]:
        if mode == "single-source" and key != "updates-a":
            continue
        subscriptions.append({"id": key, "workflow_id": key, "title": source_title,
                              "view": "notification", "kind": "aggregation", "status": "ready",
                              "url": base + "/fixtures/" + key + ".xml",
                              "source_images": {"fixture": base + "/fixtures/avatar.jpg"}})
        items = []
        for index in range(count if mode != "empty" else 0):
            guid = identity(key + str(index))
            entries.append({"feed_id": key, "guid": guid, "read": False})
            title = ("很长的更新标题：保留换行与完整可访问名称 " + "LongUnbrokenReleaseTitle" * 6
                     if index == 0 else f"更新说明 {index + 1}.0")
            body = "" if index == 1 else "<p>更新内容与变更说明，保留通知的完整正文。</p>" * 90
            if index == 2:
                body = "<p>更新内容与变更说明。</p>"
            if index == 0:
                body += f'<img src="{base}/fixtures/notification-body.jpg?feed={key}" alt="通知正文插图">'
            source_offset = 60 if key == "updates-b" else 0
            date = (now - timedelta(minutes=index * 30 + 10 + source_offset)).strftime(
                "%a, %d %b %Y %H:%M:%S GMT")
            items.append(f"<item><guid>{guid}</guid><title>{escape(title)}</title>"
                         f"<link>https://fixtures.example.org/{key}/{index}</link>"
                         f"<pubDate>{date}</pubDate><source id=\"fixture\">{escape(source_title)}</source>"
                         f"<description>{escape(body)}</description></item>")
        feeds[key] = '<rss version="2.0"><channel><title>通知夹具</title>' + "".join(items) + "</channel></rss>"

    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    if mode != "no-sources":
        views["notification"].update(total=len(entries), unread=len(entries), entries=entries)
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": [] if mode == "no-sources" else subscriptions}))
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))

    def xml(route):
        key = urlparse(route.request.url).path.rsplit("/", 1)[-1].removesuffix(".xml")
        if mode == "loading":
            held.append((route, feeds[key]))
        elif mode == "failure":
            route.fulfill(status=503, body="staging fixture unavailable")
        else:
            route.fulfill(content_type="application/rss+xml", body=feeds[key])

    context.route("**/fixtures/updates-*.xml*", xml)
    context.route("**/fixtures/avatar.jpg", lambda route: route.fulfill(
        path=str(ROOT / "tests/fixtures/reader-mountain.jpg"), content_type="image/jpeg"))
    context.route("**/fixtures/notification-body.jpg*", lambda route: route.fulfill(
        path=str(ROOT / "tests/fixtures/reader-mountain.jpg"), content_type="image/jpeg"))
    return {"subscriptions": subscriptions, "view_counts": views, "held": held}


def geometry(page):
    return page.locator(".notification-list .entry").evaluate_all("""rows => rows.map(row => {
      const box=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      const style=e=>{const s=getComputedStyle(e);return Object.fromEntries(
        ['fontSize','lineHeight','fontWeight','color','backgroundColor','padding','margin','gap',
         'border','borderBottom','borderRadius','boxShadow','alignItems','overflow','textOverflow',
         'whiteSpace','webkitLineClamp','objectFit'].map(k=>[k,s[k]]))};
      const selectors=['.entry-source','.source-monogram','.source-monogram img',
        '.entry-source-label','.entry-content','.entry-title','.entry-excerpt','.entry-title > span',
        '.entry-time','.read-label','.entry-meta','.entry-event','.entry-read-mark'];
      const range=e=>{const r=new Range();r.selectNodeContents(e);return box(r)};
      return {key:row.dataset.entry,box:box(row),style:style(row),
        border:style(row.parentElement),baseline:{source:range(row.querySelector('.entry-source-label')),
        time:range(row.querySelector('time'))},elements:Object.fromEntries(selectors.map(sel=>{
          const e=row.querySelector(sel);return [sel,e?{box:box(e),style:style(e),
            scrollWidth:e.scrollWidth,clientWidth:e.clientWidth}:null];}))};
    })""")


def capture(page, output, name, detail=False):
    page.evaluate("document.fonts.ready")
    page.mouse.move(0, 0)
    page.screenshot(path=str(output / (name + ".png")))
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), name
    assert page.locator("#timeline-scroll").evaluate("e=>e.scrollWidth===e.clientWidth"), name
    if detail:
        page.screenshot(path=str(output / (name + "-detail-2x.png")),
                        clip=page.locator(".entry").first.bounding_box(), scale="device")


def presentation(page, output, label, width):
    rows = page.locator(".entry")
    title = rows.first.locator(".entry-title")
    expect(title).to_have_css("font-size", "15px" if width < 768 else "18px")
    expect(title).to_have_css("font-weight", "620")
    for image in page.locator(".source-monogram img").all():
        image.evaluate("e=>e.decode()")
    measured = geometry(page)
    bell = page.locator('#view-rail [data-view="notification"] svg path').first.get_attribute("d")
    assert rows.locator(".entry-event[aria-hidden=true] svg path").evaluate_all(
        "paths=>paths.map(p=>p.getAttribute('d'))") == [bell] * TOTAL
    for row in measured:
        assert row["elements"][".entry-time"]["style"]["fontSize"] == "11px", row
        assert row["border"]["borderBottom"].startswith("1px solid"), row
        assert row["style"]["border"].startswith("0px none"), row
        assert row["style"]["boxShadow"] == "none", row
        event = row["elements"][".entry-event"]["box"]
        assert event["w"] == event["h"] == (32 if width < 768 else 38), row
        meta = row["elements"][".entry-meta"]["box"]
        badge = row["elements"][".read-label"]["box"]
        assert badge["w"] > 0 and badge["x"] + badge["w"] <= meta["x"] + meta["w"] + .1
        content = row["elements"][".entry-content"]["box"]
        title_box = row["elements"][".entry-title"]["box"]
        title_style = row["elements"][".entry-title"]["style"]
        assert row["elements"][".entry-title > span"]["style"]["webkitLineClamp"] == "2", row
        assert 44 <= title_box["h"] <= float(title_style["lineHeight"].removesuffix("px")) * 2 + .1, row
        assert title_box["x"] == content["x"] == meta["x"] and title_box["w"] == content["w"]
        assert abs(title_box["x"] - (62 if width < 768 else 407)) <= 8, row
        assert event["x"] + event["w"] < meta["x"] and meta["y"] + meta["h"] < title_box["y"]
        assert abs(row["baseline"]["time"]["y"] - row["baseline"]["source"]["y"]) <= 1
        excerpt = row["elements"][".entry-excerpt"]
        if excerpt:
            assert excerpt["box"]["y"] >= title_box["y"] + title_box["h"] + 3.9, row
            assert excerpt["style"]["webkitLineClamp"] == ("2" if width < 768 else "1"), row
        assert row["elements"][".source-monogram img"]["style"]["objectFit"] == "cover", row
    # Short one-line title and excerpt match the approved first notice.
    short = next(row for row in measured if json.loads(row["key"])[1] == identity("updates-a2"))
    assert short["elements"][".entry-excerpt"]
    assert abs(short["box"]["h"] - (135.30 if width < 768 else 141.94)) <= 8, short
    expect(rows.first.locator(".read-label")).to_have_text("未读")
    capture(page, output, label + "-list", detail=True)
    expect(page.locator("#list-keyboard-hint")).to_have_text("Enter 打开通知　J / K 切换通知")
    # Native button and complete accessible label keep wrapped titles operable.
    rows.first.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#article-title")).to_have_text(title.text_content())
    assert "/reader/" in page.url
    expect(page.locator("#original-link")).to_have_attribute(
        "href", "https://fixtures.example.org/updates-a/0")
    expect(page.locator('#article-content img[alt="通知正文插图"]')).to_be_attached()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator(".entry.read")).to_have_count(1)
    expect(page.locator(".entry.read .read-label")).to_be_hidden()
    expect(page.locator(".entry.read .entry-read-mark svg")).to_be_visible()
    expect(page.locator(".entry.read .entry-title")).to_have_css("font-weight", "450")
    expect(page.locator("#unread-summary")).to_have_text("24 条通知 · 23 条未读")
    expect(page.locator('#view-rail [data-view="notification"] .count')).to_have_text("23")
    capture(page, output, label + "-read", detail=True)
    return measured


def read_projection(page, output, label):
    assert page.locator("#toggle-workflows").get_attribute("aria-haspopup") is None
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    expect(page.locator("#continuity-source-back")).to_be_focused()
    expect(page.locator("#continuity-source-summary")).to_have_text("3 个来源，23 条未读")
    expect(page.locator("#continuity-source-search-field")).to_be_visible()
    page.locator("#continuity-source-search").fill("更新通知")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    expect(page.locator(".continuity-source-row").first).to_contain_text("更新通知")
    page.locator("#continuity-source-search").fill("")
    expect(page.locator(".continuity-source-row")).to_have_count(4)
    expect(page.locator(".source-index-detail").first).to_have_text("24 条通知")
    capture(page, output, label + "-sources")
    page.locator(".continuity-source-row").filter(has_text="更新通知").click()
    expect(page.locator(".entry")).to_have_count(16)
    expect(page.locator("#unread-summary")).to_have_text("16 条通知 · 15 条未读")
    page.locator("#toggle-workflows").click()
    page.locator('.continuity-source-row[data-source="*"]').click()
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator(".entry")).to_have_count(23)
    filter_box = page.locator(".entry-filters").bounding_box()
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#undo-read")).to_be_enabled()
    expect(page.locator("#read-undo-message")).to_have_text("已将 23 条通知标为已读")
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("没有未读通知")
    expect(page.locator("#empty-copy")).to_contain_text("所有通知仍在这里")
    expect(page.locator("#empty-action")).to_have_text("查看全部通知")
    expect(page.locator("#unread-summary")).to_have_text("0 条通知 · 0 条未读")
    expect(page.locator('#view-rail [data-view="notification"] .count')).to_have_text("0")
    assert page.locator(".entry-filters").bounding_box() == filter_box
    capture(page, output, label + "-unread-empty")
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(23)
    expect(page.locator("#unread-summary")).to_have_text("23 条通知 · 23 条未读")
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#undo-read")).to_be_enabled()
    expect(page.locator("#read-undo-toast")).to_be_hidden(timeout=8000)
    page.reload()
    expect(page.locator("#unread-summary")).to_have_text("0 条通知 · 0 条未读")
    expect(page.locator(".entry")).to_have_count(0)
    page.locator("#empty-action").click()
    expect(page.locator(".entry.read")).to_have_count(24)
    expect(page.locator("body")).to_have_attribute("data-view", "notification")
    capture(page, output, label + "-all-read")
    # An empty source is different from a source whose entries are all read.
    # Its recovery must change source in one click while keeping the filter.
    page.locator('[data-read-filter="unread"]').click()
    page.locator("#toggle-workflows").click()
    page.locator(".continuity-source-row").filter(has_text="尚无更新").click()
    expect(page.locator("#empty-action")).to_have_text("查看全部通知")
    page.locator("#empty-action").click()
    expect(page.locator("#source-picker-name")).to_have_text("全部来源")
    expect(page.locator('[data-read-filter="unread"]')).to_have_attribute("aria-checked", "true")
    expect(page.locator("#empty-title")).to_have_text("没有未读通知")
    capture(page, output, label + "-empty-source-recovered")
    return {"open_return_counts": True, "source_counts": True,
            "bulk_undo": True, "expiry_reload": True, "empty_recovery": True,
            "unread_empty_source_recovers_in_one_click": True}


def case(browser, base, output, width, theme, mode="normal"):
    context = browser.new_context(viewport={"width": width, "height": 900 if width >= 768 else 844},
                                  color_scheme=theme, has_touch=width < 768,
                                  service_workers="block", device_scale_factor=2)
    fixture = install(context, base, mode)
    errors, consoles, requests = [], [], []
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: consoles.append(m.text) if m.type == "error" else None)
    page.on("request", lambda r: requests.append({"method": r.method, "url": r.url,
                                                 "body": r.post_data}))
    page.goto(base + "/reader")
    if width < 768:
        page.locator("#mobile-more-trigger").click()
        page.locator('#mobile-more [data-view="notification"]').click()
    else:
        choose(page, "notification")
    label = f"{width}-{theme}-{mode}"
    result = {"fixture": {key: value for key, value in fixture.items() if key != "held"}}
    if mode == "loading":
        expect(page.locator("#loading-state")).to_be_visible()
        expect(page.locator("#article-list")).to_have_attribute("aria-busy", "true")
        capture(page, output, label)
        for route, xml in fixture["held"]:
            route.fulfill(content_type="application/rss+xml", body=xml)
        expect(page.locator(".entry")).to_have_count(TOTAL)
        expect(page.locator("#loading-state")).to_be_hidden()
    elif mode in {"normal", "single-source"}:
        expected_total = 16 if mode == "single-source" else TOTAL
        expect(page.locator(".entry")).to_have_count(expected_total)
        expect(page.locator("#refresh")).to_be_enabled()
        expect(page.locator(".notification-list .entry-thumbnail")).to_have_count(0)
        assert not any("/fixtures/notification-body.jpg" in item["url"] for item in requests)
        if width >= 768:
            if mode == "single-source":
                expect(page.locator("#source-picker-count")).to_be_hidden()
            else:
                expect(page.locator("#source-picker-count")).to_be_visible()
        if mode == "normal":
            result["geometry"] = presentation(page, output, label, width)
            result["read_states"] = read_projection(page, output, label)
        else:
            page.locator("#toggle-workflows").click()
            expect(page.locator("#continuity-source-index")).to_be_visible()
            expect(page.locator("#continuity-source-summary")).to_have_text("1 个来源")
            expect(page.locator("#continuity-source-search-field")).to_be_hidden()
            expect(page.locator(".continuity-source-row")).to_have_count(2)
            page.keyboard.press("Tab")
            expect(page.locator(".continuity-source-row").nth(0)).to_be_focused()
            page.keyboard.press("Tab")
            expect(page.locator(".continuity-source-row").nth(1)).to_be_focused()
            capture(page, output, label + "-sources")
            page.keyboard.press("Enter")
            expect(page.locator(".entry")).to_have_count(16)
            expect(page.locator("#unread-summary")).to_have_text("16 条通知 · 16 条未读")
            result["single_source_search_removed_without_affecting_selection"] = True
    else:
        expect(page.locator("#empty-state")).to_be_visible()
        expect(page.locator(".entry")).to_have_count(0)
        expected = {"empty": "暂时没有条目", "no-sources": "这里还没有订阅源",
                    "failure": "订阅暂时不可用"}[mode]
        expect(page.locator("#empty-title")).to_have_text(expected)
        capture(page, output, label)
        if mode == "no-sources":
            if width >= 768:
                expect(page.locator("#source-picker-count")).to_be_hidden()
            page.locator("#toggle-workflows").click()
            expect(page.locator("#continuity-source-index")).to_be_visible()
            expect(page.locator("#continuity-source-summary")).to_have_text("0 个来源")
            expect(page.locator("#continuity-source-search-field")).to_be_hidden()
            expect(page.locator(".continuity-source-row")).to_have_count(1)
            capture(page, output, label + "-sources")
            page.locator("#continuity-source-back").click()
            expect(page.locator("#continuity-source-index")).to_be_hidden()
            page.locator('[data-read-filter="unread"]').click()
            expect(page.locator("#empty-action")).to_have_text("查看文章")
            page.locator("#empty-action").click()
            expect(page.locator("body")).to_have_attribute("data-view", "article")
            capture(page, output, label + "-recovered")
            result["unread_no_sources_recovers_in_one_click"] = True
    assert not errors, errors
    if mode != "failure":
        assert not consoles, consoles
    else:
        assert all("503" in message for message in consoles), consoles
    assert all(request["method"] in {"GET", "HEAD"} for request in requests), requests
    result.update(js_errors=errors, console_errors=consoles, requests=requests)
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
    result = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["browser"] = browser.version
        for width, theme in ((1440, "light"), (1440, "dark"), (390, "light"), (390, "dark")):
            print(f"Checking {width}-{theme}", flush=True)
            result[f"{width}-{theme}"] = case(browser, args.base_url, output, width, theme)
        for width, theme in ((390, "light"), (1440, "light"), (390, "dark"), (1440, "dark")):
            result[f"{width}-{theme}-single-source"] = case(
                browser, args.base_url, output, width, theme, "single-source")
        for mode in ("loading", "empty", "no-sources", "failure"):
            for width, theme in ((390, "light"), (1440, "dark")):
                result[f"{width}-{theme}-{mode}"] = case(
                    browser, args.base_url, output, width, theme, mode)
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print("All notification checks passed.")


if __name__ == "__main__":
    main()
