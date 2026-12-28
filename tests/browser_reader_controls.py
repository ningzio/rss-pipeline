"""Visible Continuity controls and strict browser error accounting for probes."""

from urllib.parse import urlsplit

from playwright.sync_api import expect


def refresh(page):
    button = page.locator("#continuity-refresh")
    expect(button).to_be_visible()
    button.click()
    expect(button).to_be_enabled()
    expect(button).to_have_attribute("aria-busy", "false")


def close_reader(page):
    # Keyboard focus reveals auto-hiding chrome before the ordinary pointer click.
    back = page.locator("#back-to-list")
    back.focus()
    back.click()
    expect(page.locator("#reader-layer")).to_be_hidden()


def open_sources(page):
    expect(page.locator("#reader-layer")).to_be_hidden()
    panel = page.locator("#continuity-source-index")
    if not panel.is_visible():
        toggle = page.locator("#toggle-workflows")
        toggle.focus()
        toggle.click()
    expect(panel).to_be_visible()
    return panel


def choose_source(page, title):
    panel = open_sources(page)
    panel.get_by_role("button").filter(
        has=page.locator(".source-index-name", has_text=title),
    ).click()
    expect(panel).to_be_hidden()


class BrowserErrors:
    """Only named synthetic HTTP/network failures may produce console errors.

    Attach to the context so popups and cross-tab synchronization are covered too.
    Expected failures remain in the result instead of being silently discarded.
    """

    def __init__(self, context, *, http=(), network=()):
        self.http = set(http)
        self.network = set(network)
        self.page_errors = []
        self.console_errors = []
        self.expected_errors = []
        context.on("page", self.watch)
        for page in context.pages:
            self.watch(page)

    def watch(self, page):
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.on("console", self.console)

    def console(self, message):
        if message.type != "error":
            return
        path = urlsplit(message.location.get("url", "")).path
        record = {"url": message.location.get("url"), "text": message.text}
        if any(path == endpoint and str(status) in message.text for endpoint, status in self.http):
            self.expected_errors.append(record)
        elif path in self.network and any(code in message.text for code in (
            "net::ERR_INTERNET_DISCONNECTED", "net::ERR_FAILED", "net::ERR_ABORTED",
        )):
            self.expected_errors.append(record)
        else:
            self.console_errors.append(record)

    def result(self):
        assert not self.page_errors, self.page_errors
        assert not self.console_errors, self.console_errors
        return {"page_errors": self.page_errors, "console_errors": self.console_errors,
                "expected_console_errors": self.expected_errors}


def check_reading_targets(page):
    """Check the actual links/buttons, including the space next to the pin."""
    width = page.viewport_size["width"]
    targets = page.locator("#reader-tools .reader-dock-actions > .reader-tool:visible")
    ids = ["share-article", "reader-ai", "original-link"]
    if page.locator("#back-to-top").is_visible():
        ids.append("back-to-top")
    expect(targets).to_have_count(len(ids))
    boxes = targets.evaluate_all("""nodes => nodes.map(e => {
      const {x, y, width:w, height:h} = e.getBoundingClientRect();
      const points = [[w/2,h/2], [2,h/2], [w-2,h/2], [w/2,2], [w/2,h-2]];
      return {id:e.id, x, y, w, h,
        hit:points.every(([dx,dy]) => e.contains(document.elementFromPoint(x+dx,y+dy)))};
    })""")
    assert [box["id"] for box in boxes] == ids, boxes
    bounds = []
    for selector in ("#back-to-list", "[data-reader-pin]"):
        rect = page.locator(selector).bounding_box()
        bounds.append((rect["x"], rect["y"], rect["width"], rect["height"]))
    approved = {390: (66, 81.34375, 66, 48), 1440: (81, 97.625, 81, 48)}
    for index, box in enumerate(boxes):
        x, y, w, h = (box[k] for k in ("x", "y", "w", "h"))
        assert box["hit"] and min(w, h) >= 48, box
        assert 0 <= x <= width - w and 0 <= y <= page.viewport_size["height"] - h, box
        if width in approved:
            assert abs(w - approved[width][index]) <= 8 and abs(h - 48) <= 8, box
        for left, top, bw, bh in bounds:
            assert x >= left + bw or x + w <= left or y >= top + bh or y + h <= top, box
        bounds.append((x, y, w, h))
        # Check actionability without sharing, opening a new tab or invoking AI.
        target = targets.nth(index)
        if width < 768:
            target.tap(trial=True)
        else:
            target.click(trial=True)
    return boxes


def check_reading_focus(page, output):
    # Enter via Shift+Tab so links in the article do not affect the sequence.
    page.locator("#reader-ai").focus()
    for selector in ("#share-article", "#reader-ai", "#original-link"):
        page.keyboard.press("Shift+Tab" if selector == "#share-article" else "Tab")
        button = page.locator(selector)
        expect(button).to_be_focused()
        expect(page.locator("#reader-tools")).to_have_css("opacity", "1")
        assert button.evaluate("""e => {
          const s = getComputedStyle(e);
          return e.matches(':focus-visible') && s.outlineStyle === 'solid' &&
            parseFloat(s.outlineWidth) >= 2 && s.outlineColor !== s.backgroundColor &&
            s.outlineColor !== 'rgba(0, 0, 0, 0)';
        }"""), selector
        # A pointer-transparent tooltip can still obscure a neighboring control.
        tip = button.get_by_role("tooltip")
        expect(tip).to_be_visible()
        assert tip.evaluate("""tip => {
          const t = tip.getBoundingClientRect();
          return t.left >= 0 && t.right <= innerWidth && t.top >= 0 && t.bottom <= innerHeight &&
            [...document.querySelectorAll('.reader-tool:not([hidden])')].every(node => {
              const r = node.getBoundingClientRect();
              return t.right <= r.left || t.left >= r.right || t.bottom <= r.top || t.top >= r.bottom;
            });
        }"""), selector
        if selector == "#reader-ai":
            page.screenshot(path=output)


def main():
    """Run with --base-url pointing to reader_views_fixture.py and --artifacts outside git."""
    import argparse
    import json
    from pathlib import Path

    from browser_reader_reading_review import fixture
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    assert urlsplit(base).hostname in ("localhost", "127.0.0.1")
    out = args.artifacts.resolve()
    assert not out.is_relative_to(Path(__file__).resolve().parents[1])
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (390, 1440, 320, 767, 768):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": 844 if width < 768 else 900},
                    color_scheme=theme, has_touch=width < 768, service_workers="block",
                )
                errors = BrowserErrors(context)
                page = context.new_page()
                fixture(page, base)
                page.locator(".entry", has_text="正文链接").click()
                expect(page.locator("#reader-ai")).to_be_visible()
                expect(page.locator("#back-to-top")).to_be_hidden()
                page.evaluate("document.fonts.ready")
                initial = check_reading_targets(page)
                label = f"{width}-{theme}"
                check_reading_focus(page, out / f"{label}-focus.png")
                pin = page.locator("[data-reader-pin]")
                pin.click()
                expect(pin).to_have_attribute("aria-pressed", "true")
                page.mouse.move(width / 2, 420)
                page.mouse.wheel(0, 1300)
                expect(page.locator("#back-to-top")).to_be_visible()
                scrolled = check_reading_targets(page)
                assert scrolled[:3] == initial
                page.locator("#back-to-top").click()
                expect(page.locator("#article-view")).to_have_js_property("scrollTop", 0)
                print(json.dumps(dict(label=label, targets=scrolled, **errors.result())))
                context.close()
        browser.close()


if __name__ == "__main__":
    main()
