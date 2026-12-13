"""Homepage geometry and list behavior with isolated article subscriptions (T-402).

Run against reader_views_fixture.py with --base-url and --artifacts outside git.
Only article-list controls are exercised; no article or other view is opened.
--before-css can replay the original stylesheet for comparable defect evidence.
"""

import argparse
import json
from pathlib import Path
from xml.sax.saxutils import escape

from browser_reader_design import contrast
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
LONG_SOURCE = "LongUnbrokenSourceIdentifier" * 6
LONG_TITLE = "LongUnbrokenArticleTitleForResponsiveReading" * 5


def install(context, base):
    subscriptions, entries = [], []
    for identity, title, size in (("home-long", LONG_SOURCE, 18), ("home-short", "短来源", 2)):
        subscriptions.append({"id": identity, "workflow_id": identity, "title": title,
                              "view": "article", "kind": "aggregation", "status": "ready",
                              "url": f"{base}/feeds/{identity}.xml"})
        items = []
        for index in range(size):
            guid = f"{identity}-{index}"
            entries.append({"feed_id": identity, "guid": guid, "read": False})
            heading = LONG_TITLE if identity == "home-long" and not index else "隔离文章 " + str(index)
            items.append(f"<item><guid>{guid}</guid><title>{heading}</title>"
                         f"<pubDate>Fri, 11 Dec 2026 10:{index:02d}:00 GMT</pubDate>"
                         "<source>图标与文字</source><description>"
                         f"{escape('<p>用于验证列表换行与摘要间距的合成内容。</p>')}"
                         "</description></item>")
        xml = '<rss version="2.0"><channel><title>Fixture</title>' + "".join(items)
        xml += "</channel></rss>"
        context.route(f"**/feeds/{identity}.xml*", lambda r, request, body=xml: r.fulfill(
            content_type="application/rss+xml", body=body))
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(
        json={"subscriptions": subscriptions}))
    counts = {view: {"total": 0, "unread": 0, "entries": []}
              for view in ("article", "social", "picture", "video", "notification", "podcast")}
    counts["article"] = {"total": 20, "unread": 20, "entries": entries}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(json={
        "subject": None, "views": counts,
    }))


def geometry(page):
    return page.evaluate("""() => {
      const box=e=>e.getBoundingClientRect().toJSON();
      const rail=document.querySelector('.rail'), menu=document.querySelector('#view-bottom');
      return {rail:box(rail), menu:box(menu), width:innerWidth,
        listWidth:document.querySelector('#timeline-scroll').scrollWidth,
        listClient:document.querySelector('#timeline-scroll').clientWidth,
        sources:[...document.querySelectorAll('.continuity-source-row')].map(row=>{
          const mark=row.querySelector('.source-monogram'),name=row.querySelector('.source-index-name');
          const count=row.querySelector('.source-index-count'),style=getComputedStyle(row);
          const range=document.createRange();range.selectNodeContents(name);
          return {row:box(row),mark:box(mark),name:box(name),count:box(count),
            gap:parseFloat(style.columnGap),columns:style.gridTemplateColumns,
            overflow:name.scrollWidth-name.clientWidth,
            textRight:Math.max(...[...range.getClientRects()].map(r=>r.right))};
        }),
        rows:[...document.querySelectorAll('#article-list .entry')].map(row=>{
          const title=row.querySelector('.entry-title'),excerpt=row.querySelector('.entry-excerpt');
          return {title:box(title),excerpt:box(excerpt),overflow:title.scrollWidth-title.clientWidth};
        })};
    }""")


def placeholder_contrast(page):
    return page.locator("#continuity-source-search").evaluate("""e => {
      const rgb=value=>value.match(/[\\d.]+/g).map(Number);
      const lum=c=>c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4})
        .reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
      const style=getComputedStyle(e,'::placeholder'), fg=lum(rgb(style.color));
      const bg=lum(rgb(getComputedStyle(e).backgroundColor));
      return {color:style.color,opacity:style.opacity,ratio:(Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)};
    }""")


def capture(page, output, label, clip=None):
    page.evaluate("document.fonts.ready")
    page.screenshot(path=str(output / f"{label}.png"), clip=clip)


def verify_no_article_subscriptions(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 844},
                                  color_scheme=theme, service_workers="block")
    # A valid empty directory differs from an empty feed or a failed request.
    # With no article subscription, "查看文章" would select this same view.
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(
        json={"subscriptions": []}))
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(json={
        "subject": None, "views": {},
    }))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/reader")
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    expect(page.locator("#empty-title")).to_have_text("这里还没有订阅源")
    expect(page.locator("#empty-copy")).to_contain_text("文章视图尚未分配订阅源")
    expect(page.locator(".entry")).to_have_count(0)
    capture(page, output, f"{width}-{theme}-no-article-subscriptions")
    expect(page.locator("#empty-action")).to_be_hidden()
    expect(page.locator("#continuity-refresh")).to_be_visible()
    expect(page.locator("#reader-account")).to_be_visible()
    assert not errors, errors
    context.close()
    return {"same_view_action_hidden": True, "refresh_and_account_available": True,
            "pageerrors": errors}


def verify(browser, base, output, width, theme, before_css=None):
    context = browser.new_context(viewport={"width": width, "height": 844},
                                  color_scheme=theme, has_touch=width < 768,
                                  device_scale_factor=2, service_workers="block")
    install(context, base)
    if before_css:
        context.route("**/reader/assets/continuity.css*", lambda r: r.fulfill(
            path=str(before_css), content_type="text/css"))
    page = context.new_page()
    errors, console = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(20)
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    expect(page.locator("#continuity-summary")).to_have_text("20 篇未读")
    page.evaluate("document.fonts.ready")
    page.wait_for_timeout(250)
    label = f"{width}-{theme}"
    capture(page, output, label + "-home")
    home = geometry(page)
    for row in home["rows"]:
        assert row["title"]["bottom"] <= row["excerpt"]["top"], row
        assert row["overflow"] <= 1, row
    long_row = page.locator(".entry").filter(has_text=LONG_TITLE)
    long_row.scroll_into_view_if_needed()
    capture(page, output, label + "-long-title")
    page.locator("#timeline-scroll").evaluate("e => e.scrollTop = 0")
    page.wait_for_timeout(250)
    page.locator("#continuity-views").click()
    expect(page.locator("#view-bottom")).to_be_visible()
    menu = geometry(page)
    capture(page, output, label + "-view-menu")
    if width < 768:
        capture(page, output, label + "-menu-seam-2x",
                {"x": 0, "y": 52, "width": width, "height": 62})
    page.keyboard.press("Escape")
    expect(page.locator("#continuity-views")).to_be_focused()
    page.locator("#toggle-workflows").click()
    expect(page.locator(".continuity-source-row")).to_have_count(3)
    expect(page.locator("#continuity-source-back")).to_be_focused()
    index = geometry(page)
    placeholder = placeholder_contrast(page)
    capture(page, output, label + "-source-index")
    page.locator("#continuity-source-search").fill("不存在的来源")
    expect(page.locator("#continuity-source-empty")).to_be_visible()
    expect(page.locator(".continuity-source-row")).to_have_count(0)
    capture(page, output, label + "-source-empty")
    page.locator("#continuity-source-search").fill("短来源")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    page.locator(".continuity-source-row").click()
    expect(page.locator(".entry")).to_have_count(2)
    expect(page.locator("#continuity-summary")).to_have_text("2 篇未读")
    page.locator('[data-read-filter="unread"]').click()
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("未读已经读完")
    expect(page.locator("#undo-read")).to_be_visible()
    capture(page, output, label + "-read-empty-undo")
    page.locator("#undo-read").click()
    expect(page.locator(".entry.unread")).to_have_count(2)
    expect(page.locator("#continuity-summary")).to_have_text("2 篇未读")
    page.locator('[data-read-filter="all"]').click()
    page.locator("#toggle-workflows").click()
    page.locator(".continuity-source-row").first.click()
    expect(page.locator(".entry")).to_have_count(20)
    page.locator("#continuity-refresh").click()
    expect(page.locator("#continuity-refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(20)
    colors = contrast(page, ["#continuity-summary", ".date-label", ".entry-title",
                             ".entry-excerpt", ".entry-source-label", ".read-label"])
    assert min(c["ratio"] for c in colors) >= 4.5, colors
    problems = []
    if placeholder["ratio"] < 4.5:
        problems.append("source search placeholder has insufficient contrast")
    if width < 768 and abs(menu["rail"]["bottom"] - menu["menu"]["y"]) > .1:
        problems.append("mobile menu leaves a seam below the rail")
    for row in index["sources"]:
        if abs(row["name"]["x"] - row["mark"]["right"] - row["gap"]) > .1:
            problems.append("source monogram does not fit its grid column")
        if row["overflow"] > 1 or row["textRight"] > row["name"]["right"] + 1:
            problems.append("source title overflows into the unread count")
    assert not errors and not console, (errors, console)
    context.close()
    return {"home": home, "menu": menu, "index": index, "contrast": colors,
            "placeholder": placeholder,
            "problems": problems, "pageerrors": errors, "console_errors": console,
            "search_selection_bulk_undo_refresh": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--before-css", type=Path)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        results = {"chromium": browser.version}
        for width in (1440, 390):
            for theme in ("light", "dark"):
                results[f"{width}-{theme}"] = verify(
                    browser, args.base_url, output, width, theme, args.before_css)
                results[f"{width}-{theme}"]["no_article_subscriptions"] = (
                    verify_no_article_subscriptions(browser, args.base_url, output, width, theme))
        browser.close()
    (output / "home-review.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    problems = {key: value["problems"] for key, value in results.items()
                if isinstance(value, dict) and value["problems"]}
    assert not problems, problems
    print("4 homepage viewport/theme cases passed; zero JavaScript or console errors")


if __name__ == "__main__":
    main()
