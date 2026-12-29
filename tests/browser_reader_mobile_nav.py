"""Approved mobile navigation and device-local date filter in Chromium.

Run with Playwright installed and --artifacts pointing outside the repository.
The fixture is a local SQLite database with synthetic RSS items.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ["article", "social", "picture", "video", "podcast", "notification"]


def verify_mobile(browser, base, output, theme):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, color_scheme=theme,
        has_touch=True, service_workers="block",
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(25)
    nav = page.locator("#view-bottom")
    expect(nav).to_be_visible()
    assert nav.locator("[data-view]:visible").evaluate_all("nodes => nodes.map(node => node.dataset.view)") == DEFAULTS[:4]
    expect(nav).to_have_css("height", "72px")
    active = nav.locator(".active:visible")
    expect(active).to_have_attribute("data-view", "article")
    expect(active.locator(".count")).to_have_text("25")
    expect(active.locator(".count")).to_be_hidden()
    expect(nav.locator(".count:visible")).to_have_count(0)
    color = "rgb(249, 234, 230)" if theme == "light" else "rgb(64, 44, 36)"
    expect(active).to_have_css("background-color", color)
    expect(active).to_have_css("border-radius", "9px")
    assert active.evaluate("el => getComputedStyle(el, '::before').content") == "none"
    bounds = active.bounding_box()
    assert abs(bounds["x"] - 9) < 1 and abs(bounds["y"] - 778) < 1, bounds
    assert abs(bounds["width"] - 71.2) < 1 and bounds["height"] == 57, bounds
    more = nav.locator("#mobile-more-trigger")
    more.click()
    expect(page.locator("#mobile-more")).to_be_visible()
    expect(more).to_have_attribute("aria-expanded", "true")
    assert page.locator("#mobile-more .mobile-more-view").evaluate_all(
        "nodes => nodes.map(node => node.dataset.view)"
    ) == DEFAULTS[4:]
    page.keyboard.press("Escape")
    expect(page.locator("#mobile-more")).to_be_hidden()
    expect(more).to_have_attribute("aria-expanded", "false")
    expect(more).to_be_focused()
    first_screen_titles = page.evaluate("""() => {
      const bottom = document.querySelector('#view-bottom').getBoundingClientRect().top;
      return [...document.querySelectorAll('#article-list .entry-title')].filter(node => {
        const rect = node.getBoundingClientRect();
        return rect.top >= 0 && rect.bottom <= bottom;
      }).length;
    }""")
    assert first_screen_titles >= 3, first_screen_titles
    page.screenshot(path=str(output / f"mobile-home-{theme}.jpg"), type="jpeg", quality=78)

    # Switching views keeps unread counts accessible without adding a third dock row.
    nav.locator('[data-view="social"]').click()
    expect(active).to_have_attribute("data-view", "social")
    expect(active).to_have_accessible_name("社媒，4 条未读")
    expect(nav.locator(".count:visible")).to_have_count(0)
    nav.locator('[data-view="article"]').click()
    expect(active).to_have_attribute("data-view", "article")
    expect(page.locator(".entry")).to_have_count(25)

    more.click()
    page.locator("#edit-mobile-nav").click()
    expect(page.locator("#mobile-nav-editor")).to_be_visible()
    page.locator('#mobile-nav-order button[aria-label="下移文章"]').click()
    page.locator("#mobile-nav-save").click()
    ordered = ["social", "article", "picture", "video", "podcast", "notification"]
    assert page.evaluate("JSON.parse(localStorage.getItem('rss-reader:mobile-nav:v1')).views") == ordered
    assert nav.locator("[data-view]:visible").evaluate_all("nodes => nodes.map(node => node.dataset.view)") == ordered[:4]
    expect(more).to_have_attribute("aria-expanded", "false")

    more.click()
    page.locator("#edit-mobile-nav").click()
    page.locator('#mobile-nav-order button[aria-label="下移社媒"]').click()
    page.locator("#mobile-nav-cancel").click()
    assert page.evaluate("JSON.parse(localStorage.getItem('rss-reader:mobile-nav:v1')).views") == ordered
    page.locator("#mobile-more-close").click()
    expect(page.locator("#mobile-more")).to_be_hidden()
    more.click()
    page.locator("#edit-mobile-nav").click()
    page.locator("#mobile-nav-reset").click()
    page.locator("#mobile-nav-save").click()
    assert page.evaluate("JSON.parse(localStorage.getItem('rss-reader:mobile-nav:v1')).views") == DEFAULTS

    # The source picker and all three filters share a single control row.
    boxes = page.evaluate("""() => ['[data-read-filter="all"]','[data-read-filter="unread"]',
      '#today-filter','#toggle-workflows'].map(selector => {
        const rect = document.querySelector(selector).getBoundingClientRect();
        return {selector, x:rect.x, right:rect.right, center:rect.top + rect.height / 2,
          width:rect.width, height:rect.height};
      })""")
    assert max(box["center"] for box in boxes) - min(box["center"] for box in boxes) <= 2, boxes
    assert all(box["width"] >= 44 and box["height"] >= 44 for box in boxes), boxes
    assert all(boxes[index]["right"] <= boxes[index + 1]["x"] for index in range(len(boxes) - 1)), boxes

    assert boxes[0]["x"] == 18 and boxes[-1]["right"] == 374, boxes
    settings = page.locator(".rail-settings")
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(page.locator(".reader-topbar-tools .rail-settings")).to_be_visible()
    expect(page.locator("#view-rail .count:visible")).to_have_count(6)
    expect(page.locator("#view-rail .active .count")).to_have_text("25")
    assert settings.bounding_box()["x"] == 1360
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".rail .rail-settings")).to_be_visible()
    expect(nav.locator(".count:visible")).to_have_count(0)
    assert settings.bounding_box()["x"] == 332

    total = page.locator(".entry").count()
    page.locator("#today-filter").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    times = page.locator(".entry time[datetime]").evaluate_all("nodes => nodes.map(node => node.dateTime)")
    assert 0 < len(times) <= total
    local_dates = {
        page.evaluate("""value => { const date = new Date(value);
          return `${date.getFullYear()}-${date.getMonth()+1}-${date.getDate()}`; }""", value)
        for value in times
    }
    assert len(local_dates) == 1, local_dates
    page.screenshot(path=str(output / f"mobile-today-{theme}.jpg"), type="jpeg", quality=78)
    count = len(times)
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#back-to-list").click()
    expect(page.locator("#today-filter")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".entry")).to_have_count(count)
    assert not errors, errors
    context.close()
    return {"theme": theme, "pinned_four_and_more": True, "aria_expanded_and_focus": True,
            "reorder_save_cancel_reset": True, "one_row_44px_filters": boxes,
            "complete_titles_before_bottom_nav": first_screen_titles,
            "today_uses_local_date_and_survives_return": True, "today_entries": count,
            "javascript_errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Browser evidence must stay outside the repository"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-mobile-nav-") as state:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (output / "fixture.log").open("w") as log:
            server = subprocess.Popen(
                ["uv", "run", "--no-sync", "python", str(ROOT / "tests/reader_views_fixture.py"),
                 "--state", state, "--port", str(port)],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
            )
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Synthetic reader fixture did not start")
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    desktop_context = browser.new_context(viewport={"width": 1440, "height": 900},
                                                          service_workers="block")
                    desktop = desktop_context.new_page()
                    desktop.goto(base + "/reader")
                    expect(desktop.locator(".entry")).to_have_count(25)
                    assert desktop.locator("#view-rail [data-view]:visible").evaluate_all(
                        "nodes => nodes.map(node => node.dataset.view)"
                    ) == DEFAULTS
                    desktop_context.close()
                    results = {"chromium": browser.version, "desktop_six_views": True,
                               "mobile": [verify_mobile(browser, base, output, theme)
                                          for theme in ("light", "dark")]}
                    browser.close()
                (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                print(json.dumps(results, ensure_ascii=False, indent=2))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
