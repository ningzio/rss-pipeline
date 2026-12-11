"""UI Notes regressions for long reading sources and stable summary copy controls.

Run with Playwright, --base-url pointing at reader_views_fixture.py and
--artifacts outside the repository. All feed content and AI output are synthetic.
"""

import argparse
import hashlib
import json
from pathlib import Path
from xml.sax.saxutils import escape

from browser_reader_ai import authenticated_context, cached_summary, set_mock
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
LONG_SOURCE = "LongUnbrokenSourceIdentifier" * 6


def install(context, base):
    body = escape("<p>原文保持完整；复制操作只处理单独的总结。</p>" * 10)
    guid = "urn:rss-pipeline:" + hashlib.sha256(b"ui-notes").hexdigest()
    xml = ('<rss version="2.0"><channel><title>Reading fixture</title>'
           f'<item><guid>{guid}</guid><title>长来源名称阅读验证</title>'
           f'<source>{LONG_SOURCE}</source><description>{body}</description>'
           '<pubDate>Fri, 11 Dec 2026 12:00:00 GMT</pubDate>'
           '<link>https://fixtures.example.org/ui-notes</link></item></channel></rss>')
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": [{"id": "ui-notes", "workflow_id": "ui-notes", "view": "article",
                           "kind": "aggregation", "status": "ready", "title": "Reading fixture",
                           "url": base + "/fixtures/ui-notes.xml"}],
    }))
    context.route("**/fixtures/ui-notes.xml", lambda r: r.fulfill(
        body=xml, content_type="application/rss+xml"))


def copy_geometry(page):
    return page.locator(".reader-ai-panel-actions").evaluate("""e =>
      [...e.children].map(button => {
        const {x,y,width,height} = button.getBoundingClientRect();
        return {x,y,width,height};
      })""")


def verify(browser, base, output, width, theme):
    context = authenticated_context(browser, width, 844 if width == 390 else 900, theme)
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    install(context, base)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda e: errors.append(e.text) if e.type == "error" else None)
    page.goto(base + "/reader")
    page.locator(".entry").click()
    expect(page.locator("#reader-loading")).to_be_hidden()
    expect(page.locator("#reader-ai")).to_be_visible()
    page.evaluate("document.fonts.ready")
    origin = page.locator(".article-origin").evaluate("""e => {
      const text = document.createRange();
      text.selectNodeContents(e.lastChild);
      return {text:e.textContent, bounds:e.getBoundingClientRect().toJSON(),
        lines:[...text.getClientRects()].map(r=>r.toJSON()),
        client:e.clientWidth, scroll:e.scrollWidth,
        icon:e.firstElementChild.getBoundingClientRect().toJSON()};
    }""")
    assert origin["text"].endswith(LONG_SOURCE), origin
    assert origin["scroll"] <= origin["client"] + 1, origin
    assert origin["icon"]["width"] == (24 if width == 390 else 28), origin
    assert len(origin["lines"]) > 1, origin
    for line in origin["lines"]:
        assert line["right"] <= origin["bounds"]["right"] + 1, origin
        assert line["left"] >= origin["icon"]["right"] + (8 if width == 390 else 12) - 1
    assert page.locator("#article-view").evaluate("e=>e.scrollWidth<=e.clientWidth"), origin
    page.screenshot(path=str(output / f"{width}-{theme}-source.png"))

    original = page.locator("#article-content").text_content()
    set_mock(page, cached_summary())
    page.locator("#reader-ai").click()
    page.locator("#reader-ai-summary").click()
    button = page.locator("#reader-ai-copy")
    expect(button).to_have_accessible_name("复制要点")
    expect(button).to_be_visible()
    before = copy_geometry(page)
    button.click()
    expect(button).to_have_accessible_name("已复制")
    after = copy_geometry(page)
    assert after == before, (before, after)
    assert page.evaluate("navigator.clipboard.readText()") == page.locator(
        "#reader-ai-summary-copy").inner_text()
    assert page.locator("#article-content").text_content() == original
    page.screenshot(path=str(output / f"{width}-{theme}-copied.png"))
    expect(button).to_have_accessible_name("复制要点")
    assert copy_geometry(page) == before
    assert not errors, errors
    context.close()
    return {"width": width, "theme": theme, "source": origin, "copy_before": before,
            "copy_after": after, "copy_reset": before, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1440, 390):
            for theme in ("light", "dark"):
                results.append(verify(browser, args.base_url, output, width, theme))
                print(f"{width} {theme} passed", flush=True)
        (output / "results.json").write_text(json.dumps(
            {"chromium": browser.version, "results": results}, ensure_ascii=False, indent=2))
        browser.close()


if __name__ == "__main__":
    main()
