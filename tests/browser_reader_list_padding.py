"""Measure list gutters in Chromium against the isolated reader_views_fixture.

Run with --base-url http://127.0.0.1:8186 --artifacts <directory outside git>.
Subscriptions, feeds, media and audio assets are synthetic; no external calls.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from browser_reader_continuity_media import install as install_media
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "social", "picture", "video", "notification", "podcast")


def install(context, base):
    install_media(context, base, None)
    subscriptions = [{
        "id": "continuity-" + view, "workflow_id": "continuity-" + view,
        "title": "测试来源", "view": view, "kind": "aggregation", "status": "ready",
        "url": base + "/feeds/continuity-" + view + ".xml", "source_ids": ["fixture"],
    } for view in VIEWS]
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": subscriptions}))
    assets = []
    for view in ("article", "podcast"):
        items = []
        for index in range(3):
            identity = guid(view + str(index))
            published = datetime.now(UTC) - timedelta(hours=index + 1)
            title = "从日常细节理解复杂系统" if index != 2 else "长标题：" + "中文与 English 混排 " * 8
            body = "<p>在列表中核对来源、时间和标题的对齐，打开后返回同一位置。</p>" * 4
            items.append(
                f'<item><guid>{identity}</guid><title>{escape(title)}</title>'
                f'<link>https://fixtures.example.org/{view}/{index}</link>'
                f'<pubDate>{published.strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>'
                '<source id="fixture" url="fixture">测试来源</source>'
                f'<description>{escape(body)}</description></item>')
            if view == "podcast":
                assets.append({
                    "id": identity, "workflow_id": "continuity-podcast", "guid": identity,
                    "kind": "native", "state": "available", "source": "测试来源",
                    "title": title, "published": published.isoformat(), "duration": 120,
                    "created_at": published.timestamp(), "metadata": {},
                })
        xml = '<rss version="2.0"><channel><title>列表夹具</title>' + "".join(items) + '</channel></rss>'
        context.route("**/feeds/continuity-" + view + ".xml*",
                      lambda route, request, xml=xml: route.fulfill(
                          content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/audio", lambda route: route.fulfill(
        json={"assets": assets, "authenticated": False}))


def measure(page):
    return page.evaluate("""() => {
      const list = document.querySelector('#article-list'), bounds = e => {
        const r = e.getBoundingClientRect(); return {x:r.x, right:r.right, width:r.width};
      };
      const content = e => {
        const r = bounds(e), s = getComputedStyle(e);
        return {left:r.x + parseFloat(s.paddingLeft), right:r.right - parseFloat(s.paddingRight)};
      };
      const gutter = e => ({left:parseFloat(getComputedStyle(e).paddingLeft),
                           right:parseFloat(getComputedStyle(e).paddingRight)});
      const returned = list.querySelector('.returned');
      const rows = [...list.children].map(row => {
        const entry = row.querySelector('.entry') || row;
        const title = row.querySelector('.entry-title,.social-post-content,.picture-preview,.video-list-title,.podcast-title');
        return {row:bounds(row), title:bounds(title), gutter:gutter(entry)};
      });
      const aligned = ['.list-header','.feed-status','.loading-state','.footer-note','.empty','.date-label']
        .map(selector => ({selector, ...content(document.querySelector(selector))}));
      return {list:bounds(list), rows, aligned, pictureGutter:gutter(list),
        returned:returned ? {
          sourceInset:bounds(returned.querySelector('.entry-source')).x - bounds(returned).x,
          timeInset:bounds(returned).right - bounds(returned.querySelector('.entry-end')).right,
          labelX:bounds(returned).x + parseFloat(getComputedStyle(returned,'::after').left),
          position:getComputedStyle(returned).position,
          background:getComputedStyle(returned).backgroundColor,
          selected:getComputedStyle(returned).getPropertyValue('--selected').trim(),
        } : null};
    }""")


def check(data, view, width):
    gutter = 16 if width < 768 else 20
    expected = {"left": gutter, "right": gutter}
    for row in data["rows"]:
        assert row["gutter"] == (dict.fromkeys(expected, 0) if view == "picture" else expected), data
        assert row["title"]["x"] >= data["list"]["x"] + gutter, data
        assert row["title"]["right"] <= data["list"]["right"] - gutter + 1, data
    if view == "picture":
        assert data["pictureGutter"] == expected, data
    for aligned in data["aligned"]:
        assert aligned["left"] == data["list"]["x"] + gutter, data
        assert aligned["right"] == data["list"]["right"] - gutter, data
    if data["returned"]:
        assert len({row["title"]["x"] for row in data["rows"]}) == 1, data
        returned = data["returned"]
        assert returned["sourceInset"] == gutter and returned["timeInset"] == gutter, data
        assert returned["labelX"] == data["rows"][0]["title"]["x"], data
        assert returned["position"] == "relative", data
    assert data["rows"], data


def matrix(browser, base, output, width, theme):
    context = browser.new_context(
        viewport={"width": width, "height": 900 if width >= 768 else 844},
        color_scheme=theme, service_workers="block", has_touch=width < 768)
    install(context, base)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    result = {}
    for view in VIEWS:
        choose(page, view)
        expect(page.locator("#article-list > *").first).to_be_visible()
        if view in {"article", "notification"}:
            before = page.locator(".entry-title").evaluate_all(
                "nodes => nodes.map(e => e.getBoundingClientRect().x)")
            page.locator(".entry").nth(1).click()
            expect(page.locator("#reader-loading")).to_be_hidden()
            page.locator("#back-to-list").click()
            expect(page.locator("#article-list > .returned")).to_have_count(1)
            assert before == page.locator(".entry-title").evaluate_all(
                "nodes => nodes.map(e => e.getBoundingClientRect().x)")
        page.evaluate("document.fonts.ready")
        for image in page.locator(".picture-preview img").all():
            image.evaluate("e => e.decode()")
            assert image.evaluate("e => Math.abs(e.width/e.height-e.naturalWidth/e.naturalHeight)") < .02
        page.mouse.move(0, 0)
        prefix = f"{width}-{theme}-{view}"
        page.screenshot(path=str(output / (prefix + ".png")))
        data = measure(page)
        (output / (prefix + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2))
        check(data, view, width)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), prefix
        assert page.locator("#timeline-scroll").evaluate("e => e.scrollWidth <= e.clientWidth"), prefix
        for row in page.locator("#article-list > *").all():
            assert row.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), prefix
        result[view] = data
    assert not errors, errors
    context.close()
    return {"views": result, "javascript_errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--widths", type=int, nargs="+", default=[1440, 390, 402, 768, 320])
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"localhost", "127.0.0.1"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    result = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in args.widths:
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                result[key] = matrix(browser, args.base_url, output, width, theme)
                print(key + ": all six views passed", flush=True)
        browser.close()
    (output / "list-padding-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
