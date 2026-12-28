"""Run under xvfb-run against browser_reader_today_filter.py --serve --midnight.

Use a fresh --state for the local fixture and pass --base and --artifacts here.
The resume case dispatches the visibilitychange event while browser timers pause.
"""

import argparse
import json
from pathlib import Path

from browser_reader_bulk_persistence import storage
from browser_reader_today_filter import ROOT, VIEWS, fixture_guid, pick_source, select_view
from playwright.sync_api import expect, sync_playwright

AFTER = "2026-12-28T16:00:01Z"


def identities(view):
    return {(f"{view}-{source}", fixture_guid(f"{view}-{source}", variant)):
            f"{source.upper()}-{variant}"
            for source, variant in (("a", "old"), ("a", "new"), ("b", "new"))}


def visible(page, view="notification"):
    rows = page.locator("#article-list > [data-entry]:visible")
    keys = rows.evaluate_all("rows => rows.map(row => JSON.parse(row.dataset.entry))")
    return sorted(identities(view)[tuple(key)] for key in keys)


def snapshot(page):
    data = storage(page)
    lookup = identities("notification")

    def ids(rows):
        return sorted(lookup[row["feed_id"], row["guid"]] for row in rows)

    return {
        "instant": page.evaluate("new Date().toISOString()"),
        "visible": visible(page),
        "pending": ids([row for batch in data["bulk_pending"] for row in batch["keys"]]),
        "read": ids(data["read_state"]),
    }


def open_reader(browser, base, width, theme, errors):
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width == 390 else 900},
        color_scheme=theme, timezone_id="Asia/Shanghai", service_workers="block",
    )

    def local_only(route):
        url = route.request.url
        if url.startswith(base + "/") and "/api/ai/" not in url:
            route.continue_()
        else:
            errors.append(url)
            route.abort()

    context.route("**/*", local_only)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.clock.install(time="2026-12-28T15:59:00Z")
    page.clock.pause_at("2026-12-28T15:59:58Z")
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(3)
    expect(page.locator("#refresh")).to_be_enabled()
    page.clock.run_for(1000)  # Let the idle callback request publication dates.
    expect(page.locator("#unread-summary")).to_have_text("3 篇未读")
    return page


def measure(browser, base, output, mode, width, errors):
    page = open_reader(browser, base, width, "light", errors)
    select_view(page, "notification")
    expect(page.locator(".entry")).to_have_count(3)
    page.locator("#today-filter").click()
    page.locator('[data-read-filter="unread"]').click()
    pick_source(page, "notification 来源 A")
    expect(page.locator(".entry")).to_contain_text("A-old")
    expect(page.locator("#article-list")).to_have_attribute("aria-busy", "false")
    page.evaluate("""() => {
      window.transitions = [];
      document.addEventListener('visibilitychange', e =>
        transitions.push([document.visibilityState, e.isTrusted]));
    }""")
    label = f"{width}-{mode}"

    def capture(step):
        data = snapshot(page)
        page.screenshot(path=output / f"{label}-{step}.png")
        return data

    result = {"before": capture("before")}
    if mode == "visible":
        page.clock.fast_forward(2000)
    elif mode == "resume":
        # A synthetic trusted status cannot be created by the browser harness.
        # Dispatch the actual event type after advancing wall time with timers
        # paused to exercise the same resume handler deterministically.
        page.clock.set_system_time(AFTER)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    elif mode == "stale":
        page.clock.set_system_time(AFTER)
        assert visible(page) == ["A-old"]
        page.locator("#mark-workflow-read").click()
        expect(page.locator(".entry")).to_contain_text("A-new")
        expect(page.locator("#read-undo-toast")).to_be_hidden()
        result["guard"] = snapshot(page)
        assert not result["guard"]["pending"] and not result["guard"]["read"]
    elif mode == "same-day":
        page.locator("#today-filter").click()
        expect(page.locator(".entry")).to_have_count(2)

    result["events"] = page.evaluate("transitions")
    result["click"] = capture("click")
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#undo-read")).to_be_visible()
    expect(page.locator("#undo-read")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(0)
    result["bulk"] = capture("bulk")
    page.locator("#undo-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    expect(page.locator(".entry").first).to_be_visible()
    result["undo"] = capture("undo")
    page.context.close()
    return result


def verify(result, mode):
    expected = ["A-new", "A-old"] if mode == "same-day" else ["A-new"]
    events = [["visible", False]] if mode == "resume" else []
    assert result["events"] == events, result
    assert result["before"]["visible"] == ["A-old"], result
    assert result["click"]["visible"] == result["bulk"]["pending"] == expected, result
    assert result["bulk"]["visible"] == [], result
    assert result["undo"] == result["click"], result
    for key in ("before", "click", "bulk", "undo"):
        assert not result[key]["read"], result
        if key != "bulk":
            assert not result[key]["pending"], result


def matrix(browser, base, errors):
    results = {}
    for width in (390, 1440):
        for theme in ("light", "dark"):
            page = open_reader(browser, base, width, theme, errors)
            for view in VIEWS:
                select_view(page, view)
                cards = page.locator("#article-list > [data-entry]")
                expect(cards).to_have_count(3)
                before = visible(page, view)
                page.locator("#today-filter").click()
                expect(cards).to_have_count(1)
                today = visible(page, view)
                page.locator("#today-filter").click()
                expect(cards).to_have_count(3)
                restored = visible(page, view)
                assert before == restored == ["A-new", "A-old", "B-new"]
                assert today == ["A-old"]
                results[f"{width}-{theme}-{view}"] = [before, today, restored]
            page.context.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=False)
        report = {"chromium": browser.version, "timezone": "Asia/Shanghai", "errors": errors}
        for width in (1440, 390):
            for mode in ("visible", "resume", "stale", "same-day"):
                result = measure(browser, args.base, output, mode, width, errors)
                print(width, mode, result, flush=True)
                verify(result, mode)
                report[f"{width}-{mode}"] = result
        report["matrix"] = matrix(browser, args.base, errors)
        browser.close()
    assert not errors, errors
    print("Today on/off:", len(report["matrix"]), "cases passed")
    (output / "results.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
