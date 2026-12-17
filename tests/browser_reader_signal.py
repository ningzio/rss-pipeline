"""Signal reader visual regression in Chromium with isolated RSS fixtures.

Run against tests/reader_audit_fixture.py and save evidence outside the repository.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def check(base_url: str, output: Path) -> list[dict]:
    output.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=theme,
                    service_workers="block",
                    reduced_motion="reduce",
                    has_touch=width == 390,
                )
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base_url.rstrip("/") + "/reader", wait_until="networkidle")
                expect(page.locator(".entry").first).to_be_visible()
                page.wait_for_timeout(300)
                values = page.evaluate("""() => {
                  const root = getComputedStyle(document.body);
                  const title = getComputedStyle(document.querySelector('#timeline-heading'));
                  return {
                    canvas: root.getPropertyValue('--signal-canvas').trim(),
                    coral: root.getPropertyValue('--signal-coral').trim(),
                    headingSize: parseFloat(title.fontSize),
                    dark: matchMedia('(prefers-color-scheme: dark)').matches,
                    width: document.documentElement.scrollWidth
                  };
                }""")
                assert values["canvas"] and values["coral"], values
                assert values["dark"] == (theme == "dark"), values
                assert values["width"] <= width, values
                if width == 390:
                    visible = sum(
                        1 for title in page.locator(".entry-title").all()
                        if title.is_visible() and title.bounding_box()["y"] < height
                    )
                    assert visible >= 3, (theme, visible)
                page.screenshot(
                    path=str(output / f"signal-home-{width}-{theme}.jpg"),
                    type="jpeg", quality=88, full_page=False,
                )
                page.locator(".entry").first.click()
                expect(page.locator("#reader-layer")).to_be_visible()
                expect(page.locator("#article-title")).to_be_visible()
                reading = page.evaluate("""() => {
                  const title = getComputedStyle(document.querySelector('#article-title'));
                  const body = getComputedStyle(document.querySelector('#article-content'));
                  return {
                    titleSize: parseFloat(title.fontSize),
                    titleWeight: title.fontWeight,
                    bodySize: parseFloat(body.fontSize),
                    bodyLineHeight: parseFloat(body.lineHeight),
                    bodyFont: body.fontFamily,
                    width: document.documentElement.scrollWidth
                  };
                }""")
                assert reading["titleSize"] >= (32 if width == 390 else 42), reading
                assert reading["bodySize"] >= 16 and reading["width"] <= width, reading
                assert "Literata" in reading["bodyFont"], reading
                page.screenshot(
                    path=str(output / f"signal-reading-{width}-{theme}.jpg"),
                    type="jpeg", quality=88, full_page=False,
                )
                page.locator("#back-to-list").click()
                expect(page.locator(".entry").first).to_be_visible()
                assert not errors, errors
                results.append({
                    "width": width, "height": height, "theme": theme,
                    "home_visible_titles": visible if width == 390 else None,
                    "reading": reading, "page_errors": errors,
                })
                context.close()
        browser.close()
    (output / "signal-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.base_url, args.artifacts), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
