"""Reader UX regressions in real Chromium, using isolated published RSS data.

Run: ~/agent/browser-venv/bin/python tests/browser_reader_audit.py
Uses .venv for the fixture server and Playwright's Chromium for the walkthrough.
No production data/config, remote feeds, AI keys, or external image requests.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261208.134"
REPRESENTATIVE = {
    "R02": {"390-light"}, "R03": {"1440-light", "390-dark"},
    "R04": {"1440-dark"}, "R05": {"390-light"}, "R06": {"1440-light"},
    "R07": {"1440-light"}, "R08": {"390-light"}, "R09": {"1440-light"},
    "R10": {"390-dark"}, "R11": {"1440-light"}, "R12": {"1440-light"},
    "R13": {"390-light"}, "R14": {"1440-light"}, "R15": {"1440-light", "390-dark"},
}


def shot(page, output, name):
    parts = name.split("-")
    if parts[0] not in {"R00", "R01"} and "-".join(parts[2:4]) not in REPRESENTATIVE[parts[0]]:
        return
    page.screenshot(path=str(output / f"{name}.png"))


def load(page, base, query=""):
    page.goto(base + "/reader" + query)
    expect(page.locator(".entry")).to_have_count(34)
    expect(page.locator("#refresh")).to_be_enabled()


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for selector in ("#article-view", "#timeline-view"):
        pane = page.locator(selector)
        if pane.is_visible():
            assert pane.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), selector



def choose_workflow(page, feed):
    if page.locator("#toggle-workflows").is_visible():
        page.locator("#toggle-workflows").click()
    page.locator(f'[data-feed="{feed}"]').click()

def walk(page, context, base, output, width, theme):
    label = f"{width}-{theme}"
    load(page, base)
    rows = page.locator(".entry")
    shot(page, output, f"R00-after-{label}-list")
    expect(page.locator("#unread-summary")).to_have_text("30 篇未读")

    # R08: a long workflow title must leave the unread count legible.
    choose_workflow(page, "world")
    summary = "#queue-unread" if width == 390 else "#unread-summary"
    assert page.locator(summary).bounding_box()["height"] < 24
    no_overflow(page)
    shot(page, output, f"R08-after-{label}-long-workflow")

    # R07: keyboard selection follows the desktop rail / phone disclosure.
    if width == 390:
        page.locator("#toggle-workflows").click()
    tab = page.locator('[data-feed="engineering"]')
    tab.focus()
    page.keyboard.press("Enter")
    if width == 390:
        expect(page.locator("#toggle-workflows")).to_be_focused()
        expect(page.locator("#feed-filters")).to_be_hidden()
    else:
        expect(tab).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.locator('[data-feed="photography"]')).to_be_focused()
    shot(page, output, f"R07-after-{label}-filter-focus")

    # R09/R10: preserve HTML word boundaries and long unbroken titles.
    expect(rows.filter(has_text="Small tools").locator(".entry-excerpt")).to_have_text(
        "A small beginning First paragraph. Second paragraph.",
    )
    shot(page, output, f"R09-after-{label}-excerpt")
    title = page.locator(".entry-title").filter(has_text="ReleaseNotes")
    assert title.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.clientHeight > 40")
    shot(page, output, f"R10-after-{label}-long-title")

    # R01: mobile and desktop have the same ordered article controls.
    rows.first.click()
    expect(page.locator("#article-content strong")).to_have_text(["AI 摘要", "AI 翻译", "原文"])
    expect(page.locator("#article-body-empty")).to_be_hidden()
    expect(page.locator("#previous-article")).to_be_disabled()
    expect(page.locator("#next-article")).to_be_visible()
    shot(page, output, f"R01-after-{label}-article")
    # R03: refresh keeps the content DOM and both scroll positions intact.
    content = page.locator("#article-content")
    content.evaluate("e => window.auditContent = e.firstChild")
    if width == 1440:
        page.locator("#timeline-scroll").evaluate("e => e.scrollTop = 250")
        page.locator("#article-view").evaluate("e => e.scrollTop = 920")
        before = page.locator("#article-view").evaluate("e => e.scrollTop")
    else:
        page.evaluate("scrollTo(0, 920)")
        before = page.evaluate("scrollY")
    assert before == 920
    expect(page.locator("#next-article")).to_be_in_viewport()
    shot(page, output, f"R03-after-{label}-reading-position")
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    after = (page.locator("#article-view").evaluate("e => e.scrollTop")
             if width == 1440 else page.evaluate("scrollY"))
    assert after == before
    assert content.evaluate("e => e.firstChild === window.auditContent")
    if width == 1440:
        assert page.locator("#timeline-scroll").evaluate("e => e.scrollTop") == 250
    shot(page, output, f"R03-after-{label}-refresh-reset")
    # Code and wide tables scroll within their own blocks, never the document.
    for selector in ("pre", "table"):
        block = content.locator(selector)
        assert block.evaluate("e => e.scrollWidth > e.clientWidth")
        block.evaluate("e => e.scrollLeft = 150")
        assert block.evaluate("e => e.scrollLeft") > 0
    no_overflow(page)
    page.locator("#next-article").click()
    expect(page.locator("#article-title")).to_have_text("Small tools, long lives")
    page.locator("#previous-article").click()
    expect(page.locator("#article-title")).to_contain_text("SQLite in production")
    if width == 1440:
        page.keyboard.press("j")
        expect(page.locator("#article-title")).to_have_text("Small tools, long lives")
        page.keyboard.press("k")
        expect(page.locator("#article-title")).to_contain_text("SQLite in production")
    else:
        # Switching replaces article history, so one Back still means list.
        page.locator("#back-to-list").click()
        expect(page.locator("#timeline-view")).to_be_visible()
        expect(page.locator("#article-view")).to_be_hidden()
        assert "#entry=" not in page.url

    # R11: small images keep their intrinsic size; photos retain their ratio.
    load(page, base, "?audit=photo")
    choose_workflow(page, "photography")
    rows.filter(has_text="摄影师").click()
    image = content.locator("img")
    expect(image).to_be_visible()
    page.wait_for_function("() => document.querySelector('#article-content img').naturalWidth === 64")
    assert image.bounding_box()["width"] == 64
    shot(page, output, f"R11-after-{label}-small-image")
    if width == 390:
        page.locator("#back-to-list").click()
    choose_workflow(page, "photography")
    rows.first.click()
    image = content.locator("img")
    image.scroll_into_view_if_needed()
    page.wait_for_function("() => document.querySelector('#article-content img').naturalWidth > 100")
    ratio_error = image.evaluate("e => Math.abs(e.width/e.height - e.naturalWidth/e.naturalHeight)")
    assert ratio_error < 0.01
    shot(page, output, f"R00-after-{label}-photo")
    no_overflow(page)

    # R02 is a passing baseline scenario, retained as a regression safeguard.
    load(page, base, "?audit=return")
    if width == 390:
        row = rows.nth(17)
        row.scroll_into_view_if_needed()
        list_y = page.evaluate("scrollY")
        row.click()
        page.locator("#next-article").click()
        page.locator("#back-to-list").click()
        expect(page.locator("#timeline-view")).to_be_visible()
        assert abs(page.evaluate("scrollY") - list_y) < 2
        shot(page, output, f"R02-after-{label}-return-list")

    # R12: a different real tab reads an item; this list updates without refresh.
    unread = page.locator(".entry.unread").first
    key = unread.get_attribute("data-entry")
    count_before = int(page.locator("#unread-summary").inner_text().split()[0])
    selector = ".entry[data-entry=" + json.dumps(key) + "]"
    other = context.new_page()
    load(other, base)
    other.locator(selector).click()
    expect(page.locator(selector)).to_have_class(re.compile(r"(?:^| )read(?: |$)"))
    expect(page.locator("#unread-summary")).to_have_text(f"{count_before - 1} 篇未读")
    page.bring_to_front()
    shot(page, output, f"R12-after-{label}-other-tab")
    other.close()

    # R04: failed refresh preserves cached-in-memory articles and the active one.
    rows.first.click()
    current_title = page.locator("#article-title").inner_text()
    page.route("**/feeds/engineering.xml", lambda route: route.fulfill(status=503, body="fixture"))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(rows).to_have_count(34)
    expect(page.locator("#article-title")).to_have_text(current_title)
    expect(page.locator("#feed-status")).to_contain_text("已保留上次读取的文章")
    shot(page, output, f"R04-after-{label}-failed-refresh")
    # A failed directory fetch also preserves data; recovery removes the warning.
    page.route("**/reader/api/feeds", lambda route: route.fulfill(status=503, body="fixture"))
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(rows).to_have_count(34)
    page.unroute("**/reader/api/feeds")

    # R05: first-load failure is different from an honestly empty workflow.
    page.goto(base + "/reader?audit=first-failure")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(rows).to_have_count(6)
    expect(page.locator("#feed-status")).to_contain_text("其他文章仍可阅读")
    choose_workflow(page, "engineering")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    expect(page.locator("#empty-copy")).to_contain_text("刷新重试")
    shot(page, output, f"R05-after-{label}-failed-feed")
    choose_workflow(page, "empty")
    expect(page.locator("#empty-title")).to_have_text("暂时没有文章")
    expect(page.locator("#feed-status")).to_be_hidden()
    shot(page, output, f"R00-after-{label}-empty-workflow")
    page.unroute("**/feeds/engineering.xml")
    page.locator("#refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    choose_workflow(page, "engineering")
    expect(rows).to_have_count(28)
    expect(page.locator("#feed-status")).to_be_hidden()

    # R15: a valid title-only feed item offers a way to keep reading.
    rows.filter(has_text="只提供标题").click()
    expect(page.locator("#article-body-empty")).to_contain_text("未提供正文")
    expect(page.locator("#original-link")).to_have_attribute(
        "href", "https://fixtures.example.org/engineering/27",
    )
    shot(page, output, f"R15-after-{label}-empty-body")
    # Responsive switches and direct links keep the selected article reachable.
    direct = page.url
    for breakpoint in (1024, 1023, 390, 1440):
        page.set_viewport_size({"width": breakpoint, "height": 844})
        expect(page.locator("#article-view")).to_be_visible()
        no_overflow(page)
    page.set_viewport_size({"width": width, "height": 1000 if width == 1440 else 844})
    page.goto(direct.replace("?audit=first-failure", "?audit=deep-link"))
    expect(page.locator("#article-title")).to_have_text("只提供标题的行业快讯")
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#back-to-list").click()
    expect(page.locator("#timeline-view")).to_be_visible()
    assert "#entry=" not in page.url
    page.set_viewport_size({"width": width, "height": 1000 if width == 1440 else 844})

    # R13: a missing article tells the reader what happened and how to recover.
    missing = quote(json.dumps(["engineering", "no-longer-published"], separators=(",", ":")))
    load(page, base, "?audit=missing#entry=" + missing)
    expect(page.locator("#reader-notice")).to_contain_text("这篇文章暂时无法打开")
    expect(page.locator("#timeline-view")).to_be_visible()
    shot(page, output, f"R13-after-{label}-missing-link")
    page.evaluate("location.hash = ''")
    expect(page.locator("#reader-notice")).to_be_hidden()
    page.evaluate("location.hash = '#entry=%E0%A4%A'")
    expect(page.locator("#reader-notice")).to_be_visible()
    no_overflow(page)
    return {"viewport": width, "theme": theme, "refresh_scroll": [before, after],
            "no_horizontal_overflow": True, "interactions": "passed"}


def slow_feed(browser, base, output):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    held = []
    page.route("**/reader/api/feeds", lambda route: held.append(route))
    page.goto(base + "/reader")
    expect(page.locator("#loading-state")).to_be_visible()
    expect(page.locator("#empty-state")).to_be_hidden()
    shot(page, output, "R06-after-1440-light-loading")
    stalled = []
    page.route("**/feeds/engineering.xml", lambda route: stalled.append(route))
    for route in held:
        route.continue_()
    page.unroute("**/reader/api/feeds")
    expect(page.locator(".entry")).to_have_count(6)
    expect(page.locator("#refresh")).to_be_disabled()
    shot(page, output, "R06-after-1440-light-pending-feed")
    page.locator(".entry").first.click()
    expect(page.locator("#article-view")).to_be_visible()
    # Use the real deadline: this catches a hanging request with no release.
    expect(page.locator("#refresh")).to_be_enabled(timeout=15000)
    expect(page.locator("#sync-status")).to_have_text("部分订阅未能读取，可点击刷新重试")
    assert stalled and not errors
    for route in stalled:
        route.abort()
    context.close()
    return {"healthy_rows_before_timeout": 6, "actual_request_timeout": "passed"}


def pwa(browser, base, output):
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    load(page, base)
    # Seed an older cache before reinstallation to verify activation cleanup.
    page.evaluate("""async () => {
      const registration = await navigator.serviceWorker.ready;
      await registration.unregister();
      await caches.open('rss-reader-shell-20261206.7');
    }""")
    page.reload()
    page.wait_for_function("() => navigator.serviceWorker.controller !== null")
    page.wait_for_function("""async () =>
      !(await caches.keys()).includes('rss-reader-shell-20261206.7')""")
    page.evaluate("""async version => {
      const cache = await caches.open('rss-reader-shell-' + version);
      const response = await cache.match('/reader');
      const stale = (await response.text()).replace('class="brand-name">RSS 阅读',
        'class="brand-name">RSS 阅读（旧版缓存）');
      await cache.put('/reader', new Response(stale, {headers:{'Content-Type':'text/html'}}));
      const cssURL = '/reader/assets/reader.css?v=' + version;
      const css = await cache.match(cssURL).then(r => r.text());
      await cache.put(cssURL, new Response(css + '/* cached-version-sentinel */',
        {headers:{'Content-Type':'text/css'}}));
    }""", VERSION)
    page.reload()
    expect(page.locator(".brand-name")).to_have_text("RSS 阅读")
    result = page.evaluate("""async () => {
      const registration = await navigator.serviceWorker.ready;
      const css = await fetch('/reader/assets/reader.css?v=future-audit-version').then(r=>r.text());
      return {worker: registration.active.scriptURL, caches: await caches.keys(),
        exact_asset_version: !css.includes('cached-version-sentinel')};
    }""")
    assert result["worker"].endswith("/reader/sw.js?v=" + VERSION)
    assert result["caches"] == ["rss-reader-shell-" + VERSION]
    assert result["exact_asset_version"]
    shot(page, output, "R14-after-1440-light-fresh-shell")
    context.set_offline(True)
    page.reload()
    expect(page.locator(".brand-name")).to_have_text("RSS 阅读")
    expect(page.locator("#empty-title")).to_have_text("订阅暂时不可用")
    assert not errors, errors
    result["offline_shell_with_honest_data_error"] = True
    context.close()
    return result


def check_browser(base, output):
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    has_touch=width == 390, reduced_motion="reduce", service_workers="block",
                )
                context.add_init_script("""if (!localStorage.getItem('audit-seeded')) {
                  for (let n=5;n<9;n++) localStorage.setItem('rss-reader:read:v1:engineering:engineering-'+n,'1');
                  localStorage.setItem('audit-seeded','1');
                }""")
                page = context.new_page()
                errors, console_errors, expected_errors = [], [], []
                page.on("pageerror", lambda error: errors.append(str(error)))

                def console(message):
                    if message.type != "error":
                        return
                    if (message.location.get("url") in (
                            base + "/feeds/engineering.xml", base + "/reader/api/feeds")
                            and "503" in message.text):
                        expected_errors.append(message.text)
                    else:
                        console_errors.append(message.text)

                page.on("console", console)
                result = walk(page, context, base, output, width, theme)
                assert not errors and not console_errors, (errors, console_errors)
                results.append({**result, "page_errors": errors, "console_errors": console_errors,
                                "intentional_503_responses": len(expected_errors)})
                context.close()
        results.append({"slow_feed": slow_feed(browser, base, output)})
        results.append({"pwa": pwa(browser, base, output)})
        results.append({"chromium": browser.version})
        browser.close()
    (output / "T-15-regression-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path, default=ROOT / "docs/screenshots")
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryFile(mode="w+") as log:
        process = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), str(ROOT / "tests/reader_audit_fixture.py"),
             "--port", str(port)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                try:
                    with urlopen(base + "/healthz", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("Reader audit fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
