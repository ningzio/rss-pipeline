"""Reader presentation regressions in Chromium against isolated RSS fixtures.

Run with ~/agent/browser-venv/bin/python tests/browser_reader_design.py
--base-url http://127.0.0.1:8826 --artifacts /path/outside/the/repository.
Start tests/reader_audit_fixture.py with the project's .venv for the fixture.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from browser_reader_audit import load, no_overflow
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def contrast(page, selectors):
    return page.evaluate("""selectors => {
      const rgb = value => value.match(/[\\d.]+/g).map(Number);
      const background = e => {
        if (!e) return [255, 255, 255];
        const below = background(e.parentElement), c = rgb(getComputedStyle(e).backgroundColor);
        const a = c[3] ?? 1;
        return c.slice(0,3).map((v,i) => v*a + below[i]*(1-a));
      };
      const luminance = c => c.map(v => {
        v /= 255; return v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4;
      }).reduce((s,v,i) => s+v*[.2126,.7152,.0722][i],0);
      return selectors.flatMap(s => [...document.querySelectorAll(s)].map(e => {
        const fg = luminance(rgb(getComputedStyle(e).color)), bg = luminance(background(e));
        return {selector:s, text:e.textContent.slice(0,60), ratio:(Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)};
      }));
    }""", selectors)


def targets(page, selectors):
    for selector in selectors:
        for target in page.locator(selector).all():
            if target.is_visible():
                box = target.bounding_box()
                assert box["width"] >= 44 and box["height"] >= 44, (selector, box)


def focus_inside_scroller(page, selector):
    target = page.locator(selector)
    page.keyboard.press("Tab")
    target.focus()
    expect(target).to_be_focused()
    style = target.evaluate("""e => {
      const s = getComputedStyle(e);
      return {width:parseFloat(s.outlineWidth),offset:parseFloat(s.outlineOffset),style:s.outlineStyle};
    }""")
    assert style["style"] != "none" and style["width"] >= 2, (selector, style)
    # The entire ring fits within the row/tab, so scroll clips cannot hide it.
    assert style["width"] + style["offset"] <= 0, (selector, style)


def check_matrix(browser, base, output):
    results = []
    for width, height in ((1440, 1000), (390, 844)):
        for theme in ("light", "dark"):
            context = browser.new_context(
                viewport={"width": width, "height": height}, color_scheme=theme,
                has_touch=width == 390, service_workers="block", reduced_motion="reduce",
            )
            page = context.new_page()
            errors, requests = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            load(page, base)
            targets(page, [".brand", "#refresh", ".filter-tab"])
            checks = contrast(page, [
                ".entry-title", ".entry-excerpt", ".entry-source", ".source-workflow",
                ".entry-time", ".filter-tab", ".filter-count", ".filter-total", ".intro-copy",
                "#unread-summary", ".sync-status", ".site-footer",
            ])
            focus_inside_scroller(page, ".entry:first-child")
            focus_inside_scroller(page, ".filter-tab:first-child")
            page.locator(".entry").first.click()
            checks += contrast(page, [
                ".entry.read .entry-title", ".reading-meta", ".reading-source",
                ".prose", ".original-link", "#next-article", ".share-button",
            ])
            assert checks and min(c["ratio"] for c in checks) >= 4.5, checks
            targets(page, [
                "#back-to-list", "#previous-article", "#next-article", "#original-link",
                "#share-article",
            ])
            no_overflow(page)
            if width == 390:
                assert page.locator(".prose").bounding_box()["width"] >= 340
            page.screenshot(path=str(output / f"design-{width}-{theme}-article.png"))
            page.locator("#refresh").evaluate("e => e.setAttribute('aria-busy','true')")
            assert page.locator("#refresh svg").evaluate("e => getComputedStyle(e).animationName") == "none"
            page.locator("#refresh").evaluate("e => e.setAttribute('aria-busy','false')")
            assert all(urlsplit(url).netloc == urlsplit(base).netloc for url in requests), requests
            assert not errors, errors
            results.append({"width": width, "theme": theme,
                            "min_text_contrast": min(c["ratio"] for c in checks),
                            "44px_controls": True, "inset_focus": True,
                            "external_requests": 0, "page_errors": errors})
            context.close()
    return results


def check_reflow(browser, base):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    load(page, base)
    page.locator(".entry").first.click()
    widths = (320, 390, 767, 768, 1024, 1199, 1200, 1440)
    for width in widths:
        page.set_viewport_size({"width": width, "height": 900})
        for scale in ("100%", "200%"):
            page.locator("html").evaluate("(e,size) => e.style.fontSize = size", scale)
            no_overflow(page)
            expect(page.locator("#article-title")).to_be_visible()
            expect(page.locator("#next-article")).to_be_visible()
        page.locator("html").evaluate("e => e.style.fontSize = ''")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.evaluate("window.themeMarker = document.querySelector('#article-content').firstChild")
    colors = []
    for theme in ("light", "dark", "light"):
        page.emulate_media(color_scheme=theme)
        colors.append(page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor"))
        assert page.evaluate("themeMarker === document.querySelector('#article-content').firstChild")
    assert colors[0] == colors[2] != colors[1]
    page.emulate_media(forced_colors="active")
    selected = page.locator('.entry[aria-current="true"]')
    assert selected.evaluate("e => parseFloat(getComputedStyle(e).outlineWidth)") >= 2
    focus_inside_scroller(page, '.entry[aria-current="true"]')
    context.close()
    return {"widths": widths, "text_scaling": ["100%", "200%"],
            "system_theme_without_reload": True, "forced_colors": True}


def check_touch(browser, base):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, service_workers="block",
    )
    page = context.new_page()
    load(page, base)
    rail = page.locator("#feed-filters")
    expect(rail).to_have_class("feed-filters has-more")
    rect = rail.bounding_box()
    session = context.new_cdp_session(page)
    def swipe(x, y, dx, dy):
        session.send("Input.dispatchTouchEvent", {
            "type": "touchStart", "touchPoints": [{"x": x, "y": y}],
        })
        for step in range(1, 9):
            session.send("Input.dispatchTouchEvent", {
                "type": "touchMove", "touchPoints": [{
                    "x": x + dx * step / 8, "y": y + dy * step / 8,
                }],
            })
            page.wait_for_timeout(30)
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    swipe(310, rect["y"] + rect["height"] / 2, -250, 0)
    page.wait_for_function("() => document.querySelector('#feed-filters').scrollLeft > 50")
    page.locator('[data-feed="empty"]').tap()
    expect(page.locator("#empty-state")).to_be_visible()
    rail.evaluate("e => e.scrollLeft = e.scrollWidth")
    expect(rail).to_have_class("feed-filters")
    rail.evaluate("e => e.scrollLeft = 0")
    expect(rail).to_have_class("feed-filters has-more")
    page.locator('[data-feed="*"]').tap()
    expect(page.locator(".entry")).to_have_count(34)
    rect = rail.bounding_box()
    swipe(200, rect["y"] + rect["height"] / 2, 0, -120)
    page.wait_for_function("() => scrollY > 50")
    context.close()
    return {"engine": "Chromium CDP synthesized touch", "filter_horizontal_scroll": True,
            "filter_tap": True, "vertical_page_scroll_over_rail": True,
            "physical_devices_and_Safari": "not tested"}


def check_artifact_order(browser, base):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    # The reader consumes published HTML verbatim. Exercise the brief's ordering
    # independently of the database's existing translation-to-lead migration.
    rss = """<rss version="2.0"><channel><title>阅读顺序</title><item>
      <guid>ordered-artifacts</guid><title>摘要、原文与译文</title>
      <description><![CDATA[<p><strong>AI 摘要</strong></p><p>摘要内容。</p><hr>
        <p><strong>原文</strong></p><p>原文内容。</p><hr>
        <p><strong>AI 翻译</strong></p><p>Translated content.</p>]]></description>
      </item></channel></rss>"""
    page.route("**/feeds/engineering.xml", lambda route: route.fulfill(
        body=rss, content_type="application/rss+xml",
    ))
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(7)
    page.locator('[data-feed="engineering"]').click()
    page.locator(".entry").click()
    expect(page.locator("#article-content strong")).to_have_text(["AI 摘要", "原文", "AI 翻译"])
    direct = page.url
    page.reload()
    expect(page.locator("#article-content strong")).to_have_text(["AI 摘要", "原文", "AI 翻译"])
    assert page.url == direct
    context.close()
    return {"summary_original_translation": True, "deep_link_reload": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    base = args.base_url.rstrip("/")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        result = {"matrix": check_matrix(browser, base, args.artifacts),
                  "reflow": check_reflow(browser, base), "touch": check_touch(browser, base),
                  "artifact_order": check_artifact_order(browser, base), "chromium": browser.version}
        browser.close()
    sizes = {str(p.relative_to(ROOT)): p.stat().st_size for p in (
        ROOT / "rss_pipeline/reader_page.html", ROOT / "rss_pipeline/reader_assets/reader.css",
        ROOT / "rss_pipeline/reader_assets/reader.js",
    )}
    # Allow the native share control and clipboard fallback; keep the shell below 54 KB.
    assert sum(sizes.values()) <= 54000, sizes
    result["bootstrap_bytes"] = {"before": 47288, "after": sum(sizes.values()), "files": sizes}
    (args.artifacts / "design-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
