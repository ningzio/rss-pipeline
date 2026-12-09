"""Chromium evidence against fixture_rsshub_quote.py, including a pre-fix mode.

Run with ~/agent/browser-venv/bin/python, --base-url and --artifacts outside git.
"""

import argparse
import json
from pathlib import Path
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from browser_reader_design import contrast
from playwright.sync_api import expect, sync_playwright


def audited_markup(page, base):
    """Exercise the browser sanitizer independently of ingestion's allowlist."""
    markup = (
        '<div class="rsshub-reply-context site-header" style="position:fixed">'
        '<blockquote><a href="https://example.org/reply">Reply author</a>'
        '<p>First reply line\nSecond reply line</p></blockquote></div>'
        '<div class="quoted focus-mode"><a href="https://example.org/post">Post author</a></div>'
        '<p class="image-caption brand" onclick="alert(1)">Image caption</p>'
        '<span class="rsshub-quote brand">Plain inline text</span>'
    )
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "guid").text = "audit"
    ET.SubElement(item, "title").text = "Structural class audit"
    ET.SubElement(item, "description").text = markup
    page.route("**/feeds/x-subscriptions.xml", lambda r: r.fulfill(
        content_type="application/rss+xml", body=ET.tostring(root),
    ))
    page.goto(base + "/reader")
    page.locator(".entry").first.click()
    content = page.locator("#article-content")
    expect(content.locator(".rsshub-reply-context")).to_have_count(1)
    expect(content.locator(".quoted")).to_have_count(1)
    expect(content.locator("p.image-caption")).to_have_count(1)
    expect(content.locator("span[class], [style], [onclick], .site-header, .focus-mode, .brand")).to_have_count(0)
    assert content.locator(".rsshub-reply-context p").evaluate(
        "e => getComputedStyle(e).whiteSpace === 'pre-line'",
    )
    assert content.locator(".image-caption").evaluate(
        "e => getComputedStyle(e).textAlign === 'center'",
    )
    return content.inner_html()


def verify(base, output, phase, poster=None):
    output.mkdir(parents=True, exist_ok=True)
    with urlopen(base + "/feeds/x-subscriptions.xml") as response:
        (output / "feed.xml").write_bytes(response.read())
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440, 390):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": 1000 if width == 1440 else 844},
                    color_scheme=theme, reduced_motion="reduce", service_workers="block",
                )
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                # Keep evidence independent of external media availability. The
                # public sample video and poster URLs stay intact in the DOM.
                page.route("https://video.twimg.com/**", lambda r: r.fulfill(status=204))
                if poster:
                    page.route("https://pbs.twimg.com/**", lambda r: r.fulfill(
                        content_type="image/jpeg", body=poster.read_bytes(),
                    ))
                page.goto(base + "/reader")
                expect(page.locator(".entry")).to_have_count(3)
                page.evaluate("document.fonts.ready")
                page.screenshot(path=str(output / f"{width}-{theme}-list.png"))
                for index, kind in ((0, "original"), (1, "bilingual"), (2, "legacy")):
                    page.locator(".entry").nth(index).click()
                    content = page.locator("#article-content")
                    if kind == "original":
                        expect(page.locator("#article-title")).to_contain_text("You can even")
                    elif kind == "legacy":
                        expect(page.locator("#article-title")).to_contain_text("旧条目")
                    page.evaluate("document.fonts.ready")
                    quotes = content.locator("blockquote.rsshub-quote")
                    count = 2 if kind == "bilingual" else 1
                    if phase == "after":
                        expect(quotes).to_have_count(count)
                        expect(content.locator(".rsshub-quote-author")).to_have_count(count)
                        expect(content).not_to_contain_text("Link:")
                        for quote in quotes.all():
                            expect(quote.locator(".rsshub-quote-author a")).to_have_attribute(
                                "href", "https://x.com/JustinBleuel/status/2129819359799345514",
                            )
                            assert quote.evaluate("""e => {
                                const s = getComputedStyle(e);
                                return s.borderTopWidth === '1px' && s.backgroundColor !==
                                  getComputedStyle(document.querySelector('.reading-paper')).backgroundColor
                                  && parseFloat(s.fontSize) < parseFloat(getComputedStyle(e.parentElement).fontSize);
                            }""")
                        ratios = contrast(page, [".rsshub-quote", ".rsshub-quote-author a"])
                        assert all(row["ratio"] >= 4.5 for row in ratios), ratios
                    else:
                        expect(quotes).to_have_count(0)
                    expect(content).to_contain_text("Justin")
                    if kind != "legacy":
                        expect(content).to_contain_text("9000")
                    if kind == "bilingual":
                        expect(content.locator(".content-label")).to_have_text(["AI 翻译", "原文"])
                        if phase == "after":
                            expect(quotes.first).to_contain_text("移动端")
                            expect(quotes.last).to_contain_text("We removed")
                    dom = content.inner_html()
                    (output / f"{width}-{theme}-{kind}.html").write_text(dom)
                    if kind != "legacy":
                        page.screenshot(path=str(output / f"{width}-{theme}-{kind}.png"))
                        if width == 1440 and phase == "after" and kind == "original":
                            page.set_viewport_size({"width": width, "height": 1800})
                            page.screenshot(path=str(output / f"{width}-{theme}-original-full.png"))
                            page.set_viewport_size({"width": width, "height": 1000})
                        if width < 768 and phase == "after":
                            quotes.first.locator(".rsshub-quote-author").scroll_into_view_if_needed()
                            page.screenshot(path=str(output / f"{width}-{theme}-{kind}-quote.png"))
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    results.append({"width": width, "theme": theme, "kind": kind,
                                    "quote_count": quotes.count(), "console_errors": errors.copy(),
                                    "text_contrast": ratios if phase == "after" else None})
                    if width < 768:
                        page.locator("#back-to-list").click()
                if phase == "after":
                    dom = audited_markup(page, base)
                    (output / f"{width}-{theme}-audit.html").write_text(dom)
                    # The admin shares the versioned reader favicon.
                    page.goto(base + "/admin")
                    expect(page.locator('link[rel="icon"]')).to_have_attribute(
                        "href", "/reader/assets/icon.svg?v=20261209.166",
                    )
                assert not errors, errors
                context.close()
        results.append({"chromium": browser.version, "phase": phase})
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--phase", choices=("before", "after"), default="after")
    parser.add_argument("--poster-fixture", type=Path)
    args = parser.parse_args()
    verify(args.base_url.rstrip("/"), args.artifacts, args.phase, args.poster_fixture)
