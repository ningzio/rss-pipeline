"""Local-calendar-day reader filters against isolated synthetic subscriptions.

Run with .venv/bin/python tests/browser_reader_today_filter.py --artifacts
/home/ubuntu/.agent-todo/scratch/T-554/today-filter. No production data or
external feed requests are used.
"""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "podcast", "notification")
READING_TITLE = "把复杂的工具，留给真正需要的人"
READING_LEAD = "不是每个功能都需要出现在眼前。让重要的事更容易发生，才是工具的意义。"
PST = timezone(timedelta(hours=-8))
FETCHED_AT = datetime.fromisoformat("2026-12-17T04:00:00-08:00")
PUBLICATIONS = (
    ("before", datetime(2026, 12, 16, 23, 59, 59, tzinfo=PST)),
    ("after", datetime(2026, 12, 17, 0, 0, 1, tzinfo=PST)),
    ("offset", datetime.fromisoformat("2026-12-17T00:30:00-08:00")),
    ("old", datetime(2026, 12, 15, 12, 0, tzinfo=PST)),
)


def fixture_guid(workflow_id, variant):
    digest = hashlib.sha256(f"{workflow_id}:{variant}".encode()).hexdigest()
    return "urn:rss-pipeline:" + digest


def build_app(state, port, *, midnight=False):
    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item, parse_source_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store
    from rss_pipeline.video_embeds import VideoDescriptor

    PriceSync.start = lambda self: None
    workflows, subscriptions = [], []
    for view in VIEWS:
        for suffix in ("a", "b"):
            identifier = f"{view}-{suffix}"
            title = f"{view} 来源 {'A' if suffix == 'a' else 'B'}"
            workflows.append({
                "id": identifier, "title": title, "view": view, "interval": "1d",
                "keep_latest": 100,
                "sources": [{"id": identifier, "label": title,
                             "url": f"https://fixtures.example.invalid/{identifier}.xml",
                             "view": view}],
            })
            subscriptions.append({"id": identifier, "workflow_id": identifier,
                                  "title": title, "view": view, "kind": "aggregation"})
    settings = Config.model_validate({"workflows": workflows, "subscriptions": subscriptions})
    state.mkdir(parents=True, exist_ok=True)
    config_path = state / "fixture.json"
    config_path.write_text(settings.model_dump_json(indent=2))
    os.environ.update({
        "RSS_PIPELINE_CONFIG": str(config_path),
        "RSS_PIPELINE_EDITABLE_CONFIG": str(config_path),
        "RSS_PIPELINE_CONFIG_BACKEND": "db",
        "RSS_PIPELINE_STATE_DIR": str(state),
        "RSS_PIPELINE_ADMIN_TOKEN": "today-fixture-only",
    })
    database = Database(state / "_pipeline.sqlite3")
    source_lookup = {
        workflow.id: workflow.sources[0]
        for workflow in settings.workflows
    }
    for workflow in settings.workflows:
        source = source_lookup[workflow.id]
        label = workflow.title or workflow.id
        items = [Item(
            guid=fixture_guid(workflow.id, variant),
            title=f"{workflow.id}-{variant}",
            link=f"https://fixtures.example.invalid/{workflow.id}/{variant}",
            published=published,
            source=label,
            content="<p>隔离的日期筛选条目。</p>",
            summary="日期夹具",
            video=VideoDescriptor(kind="file", provider="file",
                                  src="https://fixtures.example.invalid/clip.mp4")
            if workflow.view == "video" else None,
        ) for variant, published in PUBLICATIONS]
        if workflow.id == "article-a":
            # Keep the calendar cases intact and use the approved two-line heading.
            items = [
                item.model_copy(update={"title": READING_TITLE, "content": f"<p>{READING_LEAD}</p>"})
                if item.title == "article-a-old" else item for item in items
            ]
        items.append(Item(
            guid=fixture_guid(workflow.id, "missing"),
            title=f"{workflow.id}-missing",
            link=f"https://fixtures.example.invalid/{workflow.id}/missing",
            published=None, source=label, content="<p>缺少发布时间。</p>", summary="",
            video=VideoDescriptor(kind="file", provider="file",
                                  src="https://fixtures.example.invalid/clip.mp4")
            if workflow.view == "video" else None,
        ))
        invalid_xml = (
            "<rss version='2.0'><channel><title>无效日期夹具</title><item>"
            f"<guid>{workflow.id}-invalid</guid><title>{workflow.id}-invalid</title>"
            f"<link>https://fixtures.example.invalid/{workflow.id}/invalid</link>"
            "<pubDate>not a publication date</pubDate><description>无效发布时间。</description>"
            "</item></channel></rss>"
        ).encode()
        invalid = parse_source_feed(invalid_xml, source, str(source.url)).items[0]
        assert invalid.published is None
        invalid = invalid.model_copy(update={"title": f"{workflow.id}-invalid"})
        if workflow.view == "video":
            invalid = invalid.model_copy(update={"video": VideoDescriptor(
                kind="file", provider="file", src="https://fixtures.example.invalid/clip.mp4",
            )})
        items.append(invalid)
        if workflow.id.endswith("-b"):
            items = [item for item in items if item.title.endswith(("-after", "-old"))]
        if midnight:
            source_name = workflow.id[-1].upper()
            boundary = datetime.fromisoformat("2026-12-29T00:00:00+08:00")
            items = [items[0].model_copy(update={
                "guid": fixture_guid(workflow.id, variant),
                "title": f"{source_name}-{variant}",
                "published": boundary - timedelta(seconds=variant == "old"),
            }) for variant in (("old", "new") if source_name == "A" else ("new",))]
        Store(database, workflow.id).ingest(
            source.key, items, {}, [], feed_title=label, fetched_at=boundary if midnight else FETCHED_AT,
        )

    class NotModified:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    return create_app(settings, state, fetcher=NotModified())


def freeze_clock(context, instant):
    context.add_init_script(f"""
      (() => {{
        const NativeDate = Date;
        const fixed = new NativeDate({json.dumps(instant)}).valueOf();
        class FixedDate extends NativeDate {{
          constructor(...args) {{ super(...(args.length ? args : [fixed])); }}
          static now() {{ return fixed; }}
        }}
        window.Date = FixedDate;
      }})();
    """)


def select_view(page, view):
    if page.viewport_size["width"] >= 768:
        page.locator("#view-rail [data-view=" + json.dumps(view) + "]").click()
    else:
        target = page.locator("#view-bottom [data-view=" + json.dumps(view) + "]")
        if target.is_visible():
            target.click()
        else:
            page.locator("#mobile-more-trigger").click()
            page.locator("#mobile-more-views [data-view=" + json.dumps(view) + "]").click()
    expect(page.locator("#timeline-title")).to_have_text({
        "article": "文章", "social": "社媒", "picture": "图片", "video": "视频",
        "podcast": "播客", "notification": "通知",
    }[view])


def pick_source(page, title):
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    page.locator(".continuity-source-row").filter(has_text=title).click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()


def assert_filter_geometry(page):
    result = page.evaluate("""() => {
      const selectors=['#toggle-workflows','#today-filter','.entry-filters [data-read-filter]',
                       '.podcast-quick-filter button', '#podcast-options summary'];
      const values=selectors.flatMap(s=>[...document.querySelectorAll(s)]
        .filter(e=>!e.hidden && e.getClientRects().length && getComputedStyle(e).display!=='none').map(e=>{
          const r=e.getBoundingClientRect();return {selector:s,x:r.x,y:r.y,w:r.width,h:r.height,right:r.right};
        }));
      return {width:innerWidth,scrollWidth:document.documentElement.scrollWidth,values};
    }""")
    assert result["scrollWidth"] <= result["width"], result
    for item in result["values"]:
        assert item["x"] >= -1 and item["right"] <= result["width"] + 1, result
        assert item["h"] >= 43.9, result
    return result


def assert_today_position(box, width, view):
    # Notifications follow the same two read-status buttons as articles.
    x, y, size = (113, 103.5, 59) if width == 390 else (472.25, 181.53125, 72)
    if view == "podcast":
        x += 36  # 全部节目 / 未听完
    expected = {"x": x, "y": y, "width": size, "height": 44}
    for key, value in expected.items():
        assert abs(box[key] - value) <= 2, (view, width, key, expected, box)
    return expected


def assert_desktop_list_geometry(cards, toolbar, view):
    # Approved T-704 frame at 1440x900. Measure the rendered cards rather
    # than the outer list box, whose padding can hide a narrow column.
    expected_x, expected_span = {
        "article": (321, 1050),
        "social": (320, 820),
        "picture": (320, 1052),
        "video": (320, 1052),
        "podcast": (321, 898),
        "notification": (321, 1050),
    }[view]
    boxes = cards.evaluate_all("""cards => cards.map(card => {
      const {x, y, right} = card.getBoundingClientRect();
      return {x, y, right};
    })""")
    first = boxes[0]
    span = max(box["right"] for box in boxes) - min(box["x"] for box in boxes)
    assert abs(first["x"] - expected_x) <= 8, (view, first, expected_x)
    assert abs(span - expected_span) <= expected_span * .02, (view, span, expected_span)
    # The approved podcast state includes listening history. The seeded
    # feed does not, so its episode row has a different vertical anchor.
    if view != "podcast":
        expected_y = 248.53 if view in ("article", "notification") else 247.53
        assert abs(first["y"] - expected_y) <= 8, (view, first, expected_y)
    assert first["y"] >= toolbar, (view, first, toolbar)
    return {"first": first, "span": span}


def check_reading_layout(page, width):
    page.locator(".entry").filter(has_text=READING_TITLE).click()
    expect(page.locator("#article-title")).to_have_text(READING_TITLE)
    expect(page.locator("#article-content p").first).to_have_text(READING_LEAD)
    page.evaluate("document.fonts.ready")
    title = page.locator("#article-title").bounding_box()
    body = page.locator("#article-content").bounding_box()
    header = page.locator("#reader-bar").bounding_box()
    expect(page.locator("#article-author")).to_be_hidden()
    meta = page.locator("#reading-meta").bounding_box()
    origin = page.locator("#article-origin").bounding_box()
    date = page.locator("#article-date").bounding_box()
    # Measure rendered text as well as the boxes. Centered or indented text can
    # otherwise pass even when its first line no longer shares the column edge.
    lines = page.evaluate("""() => {
        const first = selector => {
            const range = document.createRange();
            range.selectNodeContents(document.querySelector(selector));
            const {x, y} = [...range.getClientRects()].find(r => r.width && r.height);
            return {x, y};
        };
        const style = getComputedStyle(document.querySelector('#article-title'));
        return {title: first('#article-title'), body: first('#article-content p'),
                weight: style.fontWeight, synthesis: style.fontSynthesisWeight,
                lineHeight: parseFloat(style.lineHeight)};
    }""")
    mobile = width == 390
    x, title_y, body_y = (18, 76, 238.03125) if mobile else (400, 106, 342.03125)
    title_width, body_width = (354, 354) if mobile else (892, 720)
    assert title["y"] >= header["y"] + header["height"], (header, title)
    for box in (title, body, meta, lines["title"], lines["body"]):
        assert abs(box["x"] - x) <= 8, box
    for box, expected in ((title, title_width), (body, body_width)):
        assert abs(box["width"] - expected) <= expected * .02, box
    assert abs(title["y"] - title_y) <= 8, title
    assert abs(title["height"] - (87.03125 if mobile else 151.03125)) <= 8, title
    assert lines["weight"] == "700" and lines["synthesis"] == "auto", lines
    assert abs(lines["lineHeight"] - (43.52 if mobile else 75.52)) < .1, lines
    assert abs(lines["title"]["y"] - (78 if mobile else 107)) <= 8, lines
    assert abs(meta["height"] - 33) <= 8, meta
    assert abs(origin["y"] + origin["height"] / 2 - date["y"] - date["height"] / 2) <= 1, (origin, date)
    gap = body["y"] - title["y"] - title["height"]
    assert abs(gap - (75 if mobile else 85)) <= 8, gap
    assert abs(body["y"] - body_y) <= 8, body
    assert abs(lines["body"]["y"] - (body_y + 7)) <= 8, lines
    if mobile:
        tools = page.locator("#reader-tools").bounding_box()
        scroller = page.locator("#article-view").bounding_box()
        assert tools["y"] + tools["height"] <= scroller["y"], (tools, scroller)
        for selector in ("#back-to-list", "[data-reader-pin]", "#share-article",
                         "#reader-ai", "#original-link"):
            control = page.locator(selector)
            control.click(trial=True)
            box = control.bounding_box()
            assert min(box["width"], box["height"]) >= 44, (selector, box)
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    return {"title": title, "body": body, "meta": meta, "lines": lines, "gap": gap}


def capture_view_layout(page, output, width, theme):
    results = {}
    for view in VIEWS:
        select_view(page, view)
        cards = page.locator(".podcast-entry" if view == "podcast" else ".entry")
        expect(cards).to_have_count(8)
        expect(page.locator("#article-list")).to_have_attribute("aria-busy", "false")
        expect(page.locator("#feed-status")).to_be_hidden()
        page.evaluate("document.fonts.ready")
        geometry = page.evaluate("""() => {
          const box = el => {
            const {x, y, width, height} = el.getBoundingClientRect();
            return {x, y, width, height};
          };
          const title = document.querySelector('#timeline-title');
          const brand = document.querySelector('.reader-brand-mark');
          const today = document.querySelector('#today-filter');
          const nav = [...document.querySelectorAll('#view-rail button')].map(el => ({
            ...box(el), axis: getComputedStyle(el).flexDirection,
            active: el.matches('[aria-pressed="true"]'),
            background: getComputedStyle(el).backgroundColor,
            icon: box(el.children[0]), label: box(el.children[1]), count: box(el.children[2]),
          }));
          return {title: box(title), today: box(today),
                  settings: box(document.querySelector('.rail-settings')),
                  toolbar: box(document.querySelector('.header-bottom')),
                  toolbarBottom: document.querySelector('.header-bottom').getBoundingClientRect().bottom,
                  heading: box(document.querySelector('.list-heading')),
                  font: getComputedStyle(title).fontFamily,
                  firstRow: box(document.querySelector('#article-list > :first-child')),
                  batchRead: box(document.querySelector('#mark-workflow-read')),
                  batchReadLabel: document.querySelector('#mark-workflow-read').getAttribute('aria-label'),
                  batchReadIconVisible: getComputedStyle(document.querySelector('.batch-read-icon')).display !== 'none',
                  brand: {...box(brand), color: getComputedStyle(brand).backgroundColor,
                          book: brand.querySelector('path').getAttribute('d')},
                  rail: box(document.querySelector('.rail')),
                  sources: box(document.querySelector('.sources')), nav,
                  listOverflow: document.querySelector('#timeline-scroll').scrollWidth
                      - document.querySelector('#timeline-scroll').clientWidth,
                  overflow: document.documentElement.scrollWidth > innerWidth};
        }""")
        assert not geometry["overflow"] and geometry["listOverflow"] <= 0, geometry
        geometry["expectedToday"] = assert_today_position(geometry["today"], width, view)
        title_x, title_y = (18, 61.59375) if width == 390 else (320, 94)
        assert abs(geometry["title"]["x"] - title_x) <= 2, geometry
        assert abs(geometry["title"]["y"] - title_y) <= 2, geometry
        assert geometry["brand"]["book"].startswith("M4 4h6a2"), geometry
        assert geometry["brand"]["color"] == ("rgb(184, 50, 36)" if theme == "light"
                                                 else "rgb(255, 114, 95)"), geometry
        geometry["controls"] = assert_filter_geometry(page)
        if width == 1440:
            assert geometry["rail"]["y"] + geometry["rail"]["height"] <= 900, geometry
            assert len(geometry["nav"]) == 6, geometry
            for item in geometry["nav"]:
                assert item["axis"] == "row" and item["height"] >= 44, geometry
                assert item["icon"]["x"] < item["label"]["x"] < item["count"]["x"], geometry
                for child in (item["icon"], item["label"], item["count"]):
                    assert item["x"] <= child["x"], geometry
                    assert child["x"] + child["width"] <= item["x"] + item["width"], geometry
                    assert item["y"] <= child["y"], geometry
                    assert child["y"] + child["height"] <= item["y"] + item["height"], geometry
            assert geometry["sources"]["y"] >= geometry["nav"][-1]["y"] + 44, geometry
            selected, = [item for item in geometry["nav"] if item["active"]]
            assert selected["background"] != "rgba(0, 0, 0, 0)", geometry
            assert selected["y"] == 98 + 48 * VIEWS.index(view), geometry
            assert geometry["settings"] == {"x": 1360, "y": 9.5, "width": 44, "height": 44}
            batch = geometry["batchRead"]
            if view == "podcast":
                assert batch["width"] == batch["height"] == 0, geometry
            else:
                assert abs(batch["x"] - 1226) <= 8 and abs(batch["y"] - 103.77) <= 8, geometry
                assert abs(batch["width"] - 146) <= 8 and batch["height"] == 44, geometry
        else:
            assert geometry["rail"]["height"] == 52, geometry
            assert geometry["toolbar"]["x"] == 0 and geometry["toolbar"]["width"] == 390
            assert geometry["settings"] == {"x": 332, "y": 3.5, "width": 44, "height": 44}
            active = page.locator("#view-bottom .active:visible")
            if view in ("podcast", "notification"):
                expect(active).to_have_id("mobile-more-trigger")
            else:
                expect(active).to_have_attribute("data-view", view)
            expect(active).to_have_css("background-color", "rgb(249, 234, 230)" if theme == "light"
                                       else "rgb(64, 44, 36)")
        geometry["cards"] = cards.count()
        geometry["first_card"] = cards.first.bounding_box()
        if width == 390:
            assert geometry["heading"]["height"] == 48, geometry
            assert geometry["toolbar"]["height"] == 52 and geometry["toolbarBottom"] == 152, geometry
            assert geometry["firstRow"]["y"] >= geometry["toolbarBottom"], geometry
            # Card grids have a gutter below the toolbar in the approved mobile frame.
            first_y = geometry["first_card"]["y"]
            if view in ("social", "picture", "video"):
                expected_y = 164 if view == "social" else 168
                assert abs(first_y - expected_y) <= 8, (view, first_y, expected_y)
            else:
                assert 152 <= first_y <= 153, geometry
            # Both the row and its clickable card must reach the approved edges.
            if view in ("article", "notification", "social", "podcast"):
                gutter = 0 if view in ("article", "notification") else 12
                for box in (geometry["firstRow"], geometry["first_card"]):
                    assert box["x"] == gutter and box["width"] == width - 2 * gutter, geometry
            assert geometry["batchReadLabel"] == "将当前结果标为已读", geometry
            if view == "podcast":
                assert geometry["batchRead"]["width"] == geometry["batchRead"]["height"] == 0, geometry
            else:
                assert geometry["batchRead"]["width"] == geometry["batchRead"]["height"] == 44, geometry
                assert geometry["batchReadIconVisible"], geometry
            action = "#podcast-options summary" if view == "podcast" else "#mark-workflow-read"
            rect = page.locator(action).bounding_box()
            assert 52 <= rect["y"] and rect["y"] + rect["height"] <= 100, geometry
        else:
            assert abs(geometry["toolbarBottom"] - 229.53125) <= 1, geometry
            geometry["desktopColumn"] = assert_desktop_list_geometry(
                cards, geometry["toolbarBottom"], view,
            )
        results[view] = geometry
        page.mouse.move(0, 0)
        page.screenshot(path=str(output / f"{view}-{width}-{theme}-layout.jpg"),
                        type="jpeg", quality=75)
        date = page.locator("#today-filter")
        date.click()
        expect(date).to_have_attribute("aria-pressed", "true")
        expect(cards).to_have_count(3)
        geometry["pressedToday"] = date.bounding_box()
        assert_today_position(geometry["pressedToday"], width, view)
        date.click()
        expect(date).to_have_attribute("aria-pressed", "false")
        expect(cards).to_have_count(8)
        if view == "video":
            # Removing the batch action used to send Today to the opposite edge.
            batch = page.locator("#mark-workflow-read")
            batch.click()
            expect(batch).to_be_hidden()
            geometry["allReadToday"] = date.bounding_box()
            assert_today_position(geometry["allReadToday"], width, view)
            page.locator("#undo-read").click()
            expect(batch).to_be_visible()
        if view == "podcast":
            page.locator("#podcast-options summary").click()
            menu = page.locator(".podcast-options-content")
            expect(menu).to_be_in_viewport(ratio=1)
            page.keyboard.press("Escape")
            expect(menu).to_be_hidden()
    select_view(page, "article")
    results["article"]["reading"] = check_reading_layout(page, width)
    return results


def visible_titles(page):
    return page.locator(".entry, .podcast-entry").all_text_contents()


def verify_content_views(page, base, output, width, theme):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(8)
    expect(page.locator("#unread-summary")).to_have_text("8 篇未读")

    layout = capture_view_layout(page, output, width, theme)
    date = page.locator("#today-filter")
    expect(date).to_be_visible()
    date.click()
    expect(date).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry")).to_have_count(3)
    titles = visible_titles(page)
    assert any("article-a-after" in title for title in titles), titles
    assert any("article-a-offset" in title for title in titles), titles
    assert any("article-b-after" in title for title in titles), titles
    assert not any("missing" in title or "invalid" in title or "before" in title for title in titles), titles
    assert_filter_geometry(page)

    select_view(page, "social")
    expect(page.locator("#today-filter")).to_be_visible()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry")).to_have_count(3)
    titles = visible_titles(page)
    assert all(any(f"social-{source}-{variant}" in title for title in titles)
               for source, variant in (("a", "after"), ("a", "offset"), ("b", "after"))), titles
    assert not any("missing" in title or "invalid" in title or "before" in title for title in titles), titles
    assert_filter_geometry(page)
    if width == 390:
        page.screenshot(path=str(output / f"social-390-{theme}-today.jpg"), type="jpeg", quality=90)

    for view in ("picture", "video", "podcast"):
        select_view(page, view)
        expect(page.locator("#today-filter")).to_be_visible()
        expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
        entry_selector = ".podcast-entry" if view == "podcast" else ".entry"
        try:
            expect(page.locator(entry_selector)).to_have_count(3)
        except AssertionError as error:
            raise AssertionError(f"{view} view entries: {visible_titles(page)}") from error
        titles = visible_titles(page)
        expected = ((f"{view}-a-after", f"{view}-a-offset", f"{view}-b-after"))
        assert all(any(item in title for title in titles) for item in expected), (view, titles)
        assert not any("missing" in title or "invalid" in title or "before" in title for title in titles), (view, titles)
        assert_filter_geometry(page)
        if view == "podcast":
            expect(page.locator("#podcast-filters")).to_be_visible()
            expect(page.locator(".entry-filters [role=radiogroup]")).to_be_hidden()
            pick_source(page, "podcast 来源 A")
            expect(page.locator(".podcast-entry")).to_have_count(2)
            page.locator("#podcast-filters").get_by_role("button", name="未听完", exact=True).click()
            expect(page.locator(".podcast-entry")).to_have_count(0)
            expect(page.locator("#empty-title")).to_have_text("今天没有符合筛选的播客节目")
            page.locator("#podcast-filters").get_by_role("button", name="全部节目", exact=True).click()
            expect(page.locator(".podcast-entry")).to_have_count(2)
        if width == 390:
            page.screenshot(path=str(output / f"{view}-390-{theme}-today.jpg"), type="jpeg", quality=90)

    # Notifications use the same local-calendar-day predicate as the other five
    # content views. Their all/unread counters and source intersection remain
    # independent of the date predicate.
    select_view(page, "notification")
    expect(page.locator("#today-filter")).to_be_visible()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry")).to_have_count(3)
    notification_titles = visible_titles(page)
    assert all(any(f"notification-{source}-{variant}" in title for title in notification_titles)
               for source, variant in (("a", "after"), ("a", "offset"), ("b", "after"))), notification_titles
    assert not any("missing" in title or "invalid" in title or "before" in title for title in notification_titles), notification_titles
    expect(page.locator("#unread-summary")).to_have_text("3 条通知 · 3 条未读")
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    expect(page.locator(".entry")).to_have_count(8)
    expect(page.locator("#unread-summary")).to_have_text("8 条通知 · 8 条未读")
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    pick_source(page, "notification 来源 A")
    expect(page.locator(".entry")).to_have_count(2)
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator(".entry")).to_have_count(2)
    page.locator(".entry").filter(has_text="notification-a-after").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    page.locator(".entry").filter(has_text="notification-a-offset").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator("#empty-title")).to_have_text("今天没有符合条件的未读通知")
    expect(page.locator("#empty-action")).to_have_text("查看全部历史通知")
    page.locator("#empty-action").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    expect(page.locator(".entry")).to_have_count(6)
    select_view(page, "social")
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    pick_source(page, "social 来源 A")
    expect(page.locator(".entry")).to_have_count(2)
    page.locator(".entry").filter(has_text="social-a-after").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    expect(page.locator(".entry")).to_have_count(2)
    page.locator('[data-read-filter="unread"]').click()
    expect(page.locator(".entry")).to_have_count(1)
    expect(page.locator(".entry")).to_contain_text("social-a-offset")
    expect(page.locator("#unread-summary")).to_have_text("1 条未读")
    page.locator(".entry").filter(has_text="social-a-offset").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("今天没有符合条件的未读帖子")
    expect(page.locator("#empty-action")).to_have_text("查看全部历史帖子")
    page.locator("#empty-action").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "false")
    expect(page.locator('[data-read-filter="all"]')).to_have_attribute("aria-checked", "true")
    expect(page.locator(".entry")).to_have_count(6)
    assert not errors, errors
    return {"viewport": [width, 844 if width == 390 else 900], "theme": theme,
            "today_filter_views": list(VIEWS),
            "notification_today_filter": True,
            "unread_source_today_intersection": True, "empty_state_action": True,
            "filter_geometry": assert_filter_geometry(page), "javascript_errors": errors,
            "populated_layout": layout}


def verify_before_midnight(browser, base):
    context = browser.new_context(viewport={"width": 390, "height": 844},
                                  color_scheme="light", timezone_id="America/Los_Angeles",
                                  service_workers="block", has_touch=True)
    freeze_clock(context, "2026-12-17T07:59:59Z")
    page = context.new_page()
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(8)
    page.locator("#today-filter").click()
    expect(page.locator(".entry")).to_have_count(1)
    expect(page.locator(".entry")).to_contain_text("article-a-before")
    for view in ("social", "picture", "video", "podcast", "notification"):
        select_view(page, view)
        entry_selector = ".podcast-entry" if view == "podcast" else ".entry"
        expect(page.locator(entry_selector)).to_have_count(1)
        expect(page.locator(entry_selector)).to_contain_text(f"{view}-a-before")
    result = {"local_time": "2026-12-16 23:59:59 America/Los_Angeles",
              "all_content_views_include_last_second_of_local_day": True}
    context.close()
    return result


def serve(state, port, *, midnight=False):
    import uvicorn

    uvicorn.run(build_app(state, port, midnight=midnight), host="127.0.0.1", port=port,
                log_level="warning", proxy_headers=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--midnight", action="store_true", help="Serve the Shanghai rollover fixture")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    if args.serve:
        serve(args.state, args.port, midnight=args.midnight)
        return
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside the repository"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-today-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (output / "staging.log").open("w") as log:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()),
                 "--serve", "--state", temporary, "--port", str(port), "--artifacts", str(output)],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": os.pathsep.join(
                    filter(None, (str(ROOT), os.environ.get("PYTHONPATH", ""))))},
                stdout=log, stderr=log,
            )
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Today-filter fixture did not start")
                result = {"fixture": "12 isolated subscriptions, synthetic dates, no production data",
                          "timezone": "America/Los_Angeles", "matrix": {}}
                errors = []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    result["chromium"] = browser.version
                    for width, theme in ((1440, "light"), (1440, "dark"),
                                         (390, "light"), (390, "dark")):
                        context = browser.new_context(
                            viewport={"width": width, "height": 900 if width >= 768 else 844},
                            color_scheme=theme, timezone_id="America/Los_Angeles",
                            service_workers="block", has_touch=width == 390, device_scale_factor=1,
                        )
                        outside = []

                        def local_only(route):
                            if route.request.url.startswith(base + "/"):
                                route.continue_()
                            else:
                                outside.append(route.request.url)
                                route.abort()

                        context.route("**/*", local_only)
                        freeze_clock(context, "2026-12-17T08:00:01Z")
                        page = context.new_page()
                        result["matrix"][f"{width}-{theme}"] = verify_content_views(
                            page, base, output, width, theme,
                        )
                        assert not outside, outside
                        result["matrix"][f"{width}-{theme}"]["outside_requests"] = outside
                        context.close()
                    result["before_midnight"] = verify_before_midnight(browser, base)
                    browser.close()
                result["javascript_errors"] = errors
                (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
