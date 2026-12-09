"""List gutters and fixed-header alignment using synthetic subscriptions.

Run against tests/reader_views_fixture.py with --base-url and --artifacts outside
the repository. Opens an article and returns, matching the T-188 reproduction.
T-179's scroll-driven chrome is also covered by browser_reader_list_chrome.py.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")


def install(context, base):
    subscriptions, assets = [], []
    now = datetime.now(UTC)
    for view in VIEWS:
        key = "padding-" + view
        subscriptions.append({"id": key, "workflow_id": key, "title": "间距夹具",
                              "view": view, "kind": "aggregation", "status": "ready",
                              "url": base + "/feeds/" + key + ".xml"})
        items = []
        for index in range(3):
            guid = "urn:rss-pipeline:" + hashlib.sha256(f"{view}-{index}".encode()).hexdigest()
            title = ["[间距夹具] 从日常细节理解复杂系统：留出空间，让阅读可以继续",
                     "[间距夹具] 一段安静的阅读时间", "[间距夹具] 再看一篇文章"][index]
            body = "<p>这是隔离环境的合成内容，用于检查列表留白、标题对齐与返回阅读位置。</p>"
            if view in {"social", "picture", "video"}:
                body += f'<img src="{base}/fixtures/mountain.jpg" alt="山脊晨光">'
            media = (f'<media:thumbnail url="{base}/fixtures/mountain.jpg"/>'
                     '<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&amp;playsinline=1"/>'
                     if view == "video" else "")
            date = (now - timedelta(minutes=10 + index * 20)).strftime(
                "%a, %d %b %Y %H:%M:%S GMT")
            items.append(f'<item><guid>{guid}</guid><title>{escape(title)}</title>'
                         f'<link>https://x.com/fixture/status/{index}</link>'
                         '<author>间距夹具</author><source>间距夹具</source>'
                         f'<pubDate>{date}</pubDate><description>{escape(body)}</description>'
                         f'{media}</item>')
            if view == "podcast":
                assets.append({"id": guid.rsplit(":", 1)[-1], "workflow_id": key,
                               "guid": guid, "kind": "native", "state": "available",
                               "title": title, "source": "间距夹具", "duration": 1200,
                               "metadata": {}, "created_at": now.timestamp() - index * 1200})
        xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
               '<channel><title>间距夹具</title>' + "".join(items) + '</channel></rss>')
        context.route("**/feeds/" + key + ".xml*", lambda route, request, xml=xml: route.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": subscriptions}))
    context.route("**/reader/api/audio", lambda route: route.fulfill(
        json={"assets": assets, "authenticated": False}))


def choose(page, view):
    if page.viewport_size["width"] < 768:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(f'{nav} [data-view="{view}"]').click()
    expect(page.locator("#article-list > [data-entry]")).to_have_count(3)


def measure(page, view):
    return page.evaluate("""view => {
      const list = document.querySelector('#article-list');
      const box = e => e.getBoundingClientRect();
      const left = e => box(e).left - box(list).left;
      const right = e => box(list).right - box(e).right;
      const first = list.firstElementChild, last = list.lastElementChild;
      const selector = {article:'.entry-source', notification:'.entry-source',
        social:'.social-avatar', picture:'.picture-preview', video:'.video-preview',
        podcast:'.audio-cover'}[view];
      const tail = {article:'.entry-time', notification:'.entry-time',
        social:'.social-read-state', picture:'.picture-preview', video:'.video-list-copy',
        podcast:'.podcast-actions'}[view];
      const statusPadding = [...document.querySelectorAll('.feed-status, .loading-state')]
        .map(e => [getComputedStyle(e).paddingLeft, getComputedStyle(e).paddingRight]);
      const chrome = document.querySelector('.list-header');
      const scroller = document.querySelector('#timeline-scroll');
      const header = document.querySelector('.header-bottom');
      const controls = [...header.children].filter(e => box(e).width > 0).map(e => box(e));
      const tools = document.querySelector('.header-tools');
      const markRead = document.querySelector('#mark-workflow-read');
      const contentStart = first.querySelector(selector);
      const contentEnd = (view === 'picture' ? list.children[1] : last).querySelector(tail);
      const result = {view, contentLeft:left(first.querySelector(selector)),
        contentRight:right(contentEnd),
        headingLeft:left(document.querySelector('#timeline-heading')),
        summaryLeft:left(document.querySelector('#continuity-summary')),
        sourcePickerLeft:left(document.querySelector('#toggle-workflows')),
        headerRight:right(header),
        toolsRight:box(tools).width ? right(tools) : null,
        markReadRight:box(markRead).width ? right(markRead) : null,
        alignment:{source:box(document.querySelector('#toggle-workflows')).left-box(contentStart).left,
          right:box(header).right-box(contentEnd).right},
        chrome:{position:getComputedStyle(chrome).position,
          top:box(chrome).top, scrollTop:box(scroller).top, height:box(chrome).height,
          reserved:parseFloat(getComputedStyle(scroller).getPropertyValue('--list-header-space')),
          paddingTop:parseFloat(getComputedStyle(scroller).paddingTop)},
        footerLeft:left(document.querySelector('.footer-note > span')),
        statusPadding, emptyPadding:[getComputedStyle(document.querySelector('.empty')).paddingLeft,
          getComputedStyle(document.querySelector('.empty')).paddingRight],
        titleXs:[...list.querySelectorAll('.entry-title')].map(e=>box(e).x),
        noOverflow:document.documentElement.scrollWidth <= innerWidth &&
          document.querySelector('#timeline-scroll').scrollWidth <=
          document.querySelector('#timeline-scroll').clientWidth,
        headerFits:controls.every((r,i) => r.left >= box(header).left - .1 &&
          r.right <= box(header).right + .1 && (!i || r.left >= controls[i-1].right - .1))};
      if (view === 'article') {
        const date = document.querySelector('.date-label');
        result.dateInsets = [left(date.firstElementChild), right(date.lastElementChild)];
      }
      const returned = list.querySelector('.returned');
      if (returned) {
        const entry = returned.querySelector('.entry');
        result.returned = {sourceLeft:box(entry.querySelector('.entry-source')).left-box(returned).left,
          timeRight:box(returned).right-box(entry.querySelector('.entry-time')).right,
          titleX:box(entry.querySelector('.entry-title')).x,
          labelX:box(returned).left+parseFloat(getComputedStyle(returned,'::after').left),
          padding:[getComputedStyle(entry).paddingLeft,getComputedStyle(entry).paddingRight],
          positioned:getComputedStyle(returned).position === 'relative',
          highlighted:getComputedStyle(returned).backgroundColor !== 'rgba(0, 0, 0, 0)'};
      }
      return result;
    }""", view)


def matrix(browser, base, output, width, height, theme, screenshots=True):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  color_scheme=theme, service_workers="block", has_touch=width < 768)
    install(context, base)
    errors = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    inset = 16 if width < 768 else 20
    results = []
    for view in VIEWS:
        choose(page, view)
        if view in {"article", "notification"}:
            page.locator(".entry").nth(1).click()
            expect(page.locator("#reader-loading")).to_be_hidden()
            page.locator(".mobile-return").click()
            expect(page.locator(".returned")).to_have_count(1)
        page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
        expect(page.locator(".list-header")).to_have_attribute("aria-hidden", "false")
        page.evaluate("document.fonts.ready")
        page.locator("#article-list img").evaluate_all(
            "images=>Promise.all(images.map(e=>e.decode().catch(()=>{})))")
        page.mouse.move(0, 0)
        result = measure(page, view)
        for field in ("contentLeft", "contentRight", "headingLeft", "summaryLeft", "footerLeft",
                      "sourcePickerLeft", "headerRight", "toolsRight", "markReadRight"):
            if result[field] is None:
                continue
            assert abs(result[field] - inset) < .1, (width, view, field, result)
        assert all(abs(value) < .1 for value in result["alignment"].values()), result
        chrome = result["chrome"]
        assert chrome["position"] == "fixed", result
        assert abs(chrome["top"] - chrome["scrollTop"]) < .1, result
        assert abs(chrome["reserved"] - chrome["height"]) < .1, result
        assert abs(chrome["paddingTop"] - chrome["height"]) < .1, result
        assert result["noOverflow"] and result["headerFits"], (width, view, result)
        assert all(padding == [f"{inset}px"] * 2 for padding in result["statusPadding"]), result
        assert result["emptyPadding"] == [f"{inset}px"] * 2, result
        assert all(abs(value - inset) < .1 for value in result.get("dateInsets", [])), result
        if result["titleXs"]:
            assert max(result["titleXs"]) - min(result["titleXs"]) < .1, result
            returned = result["returned"]
            assert abs(returned["sourceLeft"] - inset) < .1, result
            assert abs(returned["timeRight"] - inset) < .1, result
            assert abs(returned["labelX"] - returned["titleX"]) < .1, result
            assert returned["padding"] == [f"{inset}px"] * 2, result
            assert returned["positioned"] and returned["highlighted"], result
        if screenshots:
            prefix = f"{width}-{theme}-{view}"
            page.screenshot(path=str(output / (prefix + ".png")))
            if result.get("returned"):
                page.locator(".returned").screenshot(path=str(output / (prefix + "-returned.png")))
        results.append(result)
    choose(page, "article")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    source_insets = page.evaluate("""() => {
      const box = selector => document.querySelector(selector).getBoundingClientRect();
      const scroller = document.querySelector('#timeline-scroll');
      const list = box('#timeline-scroll'), style = getComputedStyle(scroller);
      return [box('#continuity-source-back').left-list.left-parseFloat(style.paddingLeft),
        list.right-parseFloat(style.paddingRight)-box('#continuity-source-search').right];
    }""")
    assert all(abs(value - inset) < .1 for value in source_insets), source_insets
    assert not errors, errors
    context.close()
    return {"width": width, "height": height, "theme": theme, "views": results,
            "sourceIndexInsets": source_insets, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results = [matrix(browser, args.base_url, output, width, height, theme)
                   for width, height in ((1440, 900), (390, 844)) for theme in ("light", "dark")]
        results += [matrix(browser, args.base_url, output, width, height, "light", screenshots=False)
                    for width, height in ((1280, 649), (320, 844), (359, 844), (767, 900), (768, 900))]
        browser.close()
    (output / "measurements.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("PASS: 54 view/viewport/theme cases; fixed header, reservation, gutters, alignment, no JS errors")


if __name__ == "__main__":
    main()
