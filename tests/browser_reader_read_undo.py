"""Bulk read/undo regressions in Chromium, using reader_audit_fixture.py only.

Start the isolated fixture with PYTHONPATH=. .venv/bin/python
tests/reader_audit_fixture.py --port 8857, then run this script with Playwright:
python tests/browser_reader_read_undo.py --base-url http://127.0.0.1:8857
--artifacts /path/outside/the/repository.
"""

import argparse
import json
from pathlib import Path

from browser_reader_audit import load, no_overflow
from browser_reader_book import choose
from browser_reader_design import contrast, targets
from playwright.sync_api import expect, sync_playwright

PREFIX = "rss-reader:read:v1:"
TOAST = "#read-undo-toast"
BULK = "#mark-workflow-read"
UNDO = "#undo-read"
CIRCLE = "#undo-read-countdown"
SEED = {
    **{PREFIX + f"engineering:engineering-{n}": "1" for n in (0, 5, 7)},
    PREFIX + "photography:photography-1": "1",
    PREFIX + "engineering:engineering-1": "0",
    "reader-unrelated-preference": "keep-me",
}


def activate(page, selector):
    target = page.locator(selector)
    if page.viewport_size["width"] < 768:
        target.tap()
    else:
        target.click()


def storage(page):
    return page.evaluate("Object.fromEntries(Object.entries(localStorage))")


def reset(page, base):
    page.goto(base + "/reader")
    page.evaluate("seed => { localStorage.clear(); Object.entries(seed).forEach(([k,v]) => localStorage.setItem(k,v)); }", SEED)
    load(page, base)
    expect(page.locator(".entry.unread")).to_have_count(30)
    expect(page.locator(TOAST)).to_be_hidden()


def assert_counts(page, unread):
    expect(page.locator(".entry.unread")).to_have_count(unread)
    expect(page.locator("#unread-summary")).to_have_text(f"{unread} 篇未读")
    expect(page.locator("#queue-unread")).to_have_text(f"{unread} 篇未读")
    # Every rendered row and every subscription count agree with persisted keys.
    assert page.evaluate("""prefix => {
      const read = key => localStorage.getItem(key) === '1';
      const key = (feed, guid) => prefix + encodeURIComponent(feed) + ':' + encodeURIComponent(guid);
      return [...document.querySelectorAll('.entry')].every(row => {
        const [feed, guid] = JSON.parse(row.dataset.entry);
        return row.classList.contains('read') === read(key(feed, guid))
          && row.getAttribute('aria-label').startsWith(read(key(feed, guid)) ? '已读：' : '未读：');
      }) && [...document.querySelectorAll('[data-feed]')].every(tab => {
        const counts = {engineering:28, photography:3, world:3, empty:0};
        let unread = 0;
        for (const [feed, count] of Object.entries(counts)) {
          if (tab.dataset.feed !== '*' && tab.dataset.feed !== feed) continue;
          for (let i=0; i<count; i++) unread += !read(key(feed, feed + '-' + i));
        }
        return Number(tab.querySelector('.filter-count').textContent) === unread;
      });
    }""", PREFIX)


def capture(page, output, label, step):
    page.screenshot(path=str(output / f"{label}-{step}.png"))


def roundtrip_and_expiry(page, base, output, label):
    reset(page, base)
    page.evaluate("document.fonts.ready")
    before = storage(page)
    assert_counts(page, 30)
    capture(page, output, label, "01-before-30-unread")
    activate(page, BULK)
    expect(page.locator(TOAST)).to_be_visible()
    expect(page.locator("#read-undo-message")).to_have_text("已将 30 篇文章标为已读")
    assert_counts(page, 0)
    targets(page, [CIRCLE, UNDO])
    no_overflow(page)
    colors = contrast(page, ["#read-undo-message", UNDO, "#read-undo-seconds"])
    assert min(c["ratio"] for c in colors) >= 4.5, colors
    ring_start = page.locator("#read-undo-progress").evaluate("e => parseFloat(getComputedStyle(e).strokeDashoffset)")
    capture(page, output, label, "02-marked-countdown-6")
    page.wait_for_timeout(2100)
    ring_middle = page.locator("#read-undo-progress").evaluate("e => parseFloat(getComputedStyle(e).strokeDashoffset)")
    assert ring_middle > ring_start + .2, (ring_start, ring_middle)
    expect(page.locator("#read-undo-seconds")).to_have_text("4")
    capture(page, output, label, "03-countdown-4")
    activate(page, UNDO)
    expect(page.locator(TOAST)).to_be_hidden()
    assert storage(page) == before
    assert_counts(page, 30)
    capture(page, output, label, "04-undone-30-unread")
    load(page, base)
    assert storage(page) == before
    assert_counts(page, 30)

    activate(page, BULK)
    marked = storage(page)
    # Real elapsed time proves the production six-second timeout, with no fake clock.
    expect(page.locator(TOAST)).to_be_hidden(timeout=7500)
    assert_counts(page, 0)
    assert page.get_by_role("button", name="撤销", exact=True).count() == 0
    # Even a stale queued activation after expiry cannot restore anything.
    page.locator(UNDO).evaluate("e => e.click()")
    page.locator(CIRCLE).evaluate("e => e.click()")
    assert storage(page) == marked
    capture(page, output, label, "05-expired-no-undo")
    load(page, base)
    assert_counts(page, 0)
    expect(page.locator(TOAST)).to_be_hidden()
    return {"exact_snapshot_and_reload": True, "real_6s_expiry": True,
            "ring_offsets": [ring_start, ring_middle], "min_contrast": min(c["ratio"] for c in colors)}


def scope_and_replacement(page, base):
    reset(page, base)
    choose(page, "photography")
    expect(page.locator(BULK)).to_have_text("此订阅全部已读")
    activate(page, BULK)
    expect(page.locator("#read-undo-message")).to_have_text("已将 2 篇文章标为已读")
    photo_marked = storage(page)
    page.wait_for_timeout(3300)
    choose(page, "engineering")
    activate(page, BULK)
    expect(page.locator("#read-undo-message")).to_have_text("已将 25 篇文章标为已读")
    page.wait_for_timeout(2900)  # The superseded toast's deadline has passed.
    expect(page.locator(TOAST)).to_be_visible()
    activate(page, CIRCLE)
    assert storage(page) == photo_marked
    assert_counts(page, 25)
    activate(page, BULK)
    activate(page, UNDO)
    assert storage(page) == photo_marked
    assert_counts(page, 25)
    choose(page, "photography")
    assert_counts(page, 0)


def intervening_reads(page, context, base, output, label):
    reset(page, base)
    before = storage(page)
    activate(page, BULK)
    page.locator('.entry[data-entry=\'["engineering","engineering-1"]\']').click()
    # A genuinely new key and an unrelated setting written during the countdown survive.
    page.evaluate("""prefix => {
      localStorage.setItem(prefix + 'engineering:arrived-after-bulk', '1');
      localStorage.setItem('reader-unrelated-preference', 'changed-during-undo');
    }""", PREFIX)
    capture(page, output, label, "06-reading-with-undo")
    no_overflow(page)
    if page.viewport_size["width"] < 768:
        toast = page.locator(TOAST).bounding_box()
        nav = page.locator(".article-navigation").bounding_box()
        assert nav["y"] >= toast["y"] + toast["height"] - 1, (toast, nav)
    else:
        page.locator("#focus-article").click()
        toast = page.locator(TOAST).bounding_box()
        nav = page.locator(".article-switcher").bounding_box()
        assert nav["y"] + nav["height"] <= toast["y"] + 1, (toast, nav)
    activate(page, UNDO)
    assert storage(page) == {
        **before, PREFIX + "engineering:engineering-1": "1",
        PREFIX + "engineering:arrived-after-bulk": "1",
        "reader-unrelated-preference": "changed-during-undo",
    }
    assert_counts(page, 29)

    reset(page, base)
    second = context.new_page()
    load(second, base)
    page.evaluate("""() => {
      window.openedElsewhere = [];
      window.fixtureReadChannel = new BroadcastChannel('rss-reader:opened');
      fixtureReadChannel.onmessage = e => openedElsewhere.push(e.data);
    }""")
    activate(page, BULK)
    second.locator('.entry[data-entry=\'["engineering","engineering-1"]\']').click()
    page.wait_for_function("openedElsewhere.includes('rss-reader:read:v1:engineering:engineering-1')")
    # Ordinary cross-tab storage edits to affected keys also supersede the snapshot.
    second.evaluate("localStorage.setItem('rss-reader:read:v1:engineering:engineering-2', 'externally-unread')")
    expect(page.locator(".entry.unread")).to_have_count(1)
    activate(page, UNDO)
    assert storage(page) == {**SEED, PREFIX + "engineering:engineering-1": "1",
                             PREFIX + "engineering:engineering-2": "externally-unread"}
    assert_counts(page, 29)
    second.close()


def keyboard_and_deadline(page, base):
    reset(page, base)
    page.locator(BULK).focus()
    page.keyboard.press("Enter")
    expect(page.locator(UNDO)).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator(CIRCLE)).to_be_focused()
    assert page.locator(CIRCLE).evaluate("e => getComputedStyle(e).outlineStyle !== 'none'")
    page.keyboard.press("Space")
    assert storage(page) == SEED
    expect(page.locator(BULK)).to_be_focused()
    page.keyboard.press("Enter")
    marked = storage(page)
    # Simulate a delayed timeout callback in a suspended/background tab.
    page.evaluate("{ const now = Date.now(); Date.now = () => now + 7000; }")
    page.keyboard.press("Enter")
    expect(page.locator(TOAST)).to_be_hidden()
    assert storage(page) == marked
    assert_counts(page, 0)
    assert page.evaluate("document.activeElement !== document.body && !document.activeElement.closest('[hidden]')")


def unavailable_storage(browser, base):
    context = browser.new_context(service_workers="block")
    context.add_init_script("""Storage.prototype.setItem = function() { throw new DOMException('Fixture write denied', 'QuotaExceededError'); };""")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    load(page, base)
    activate(page, BULK)
    assert_counts(page, 34)
    expect(page.locator(TOAST)).to_be_hidden()
    assert not errors, errors
    context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--viewport", type=int, choices=(1440, 390))
    parser.add_argument("--theme", choices=("light", "dark"))
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            if args.viewport and width != args.viewport:
                continue
            for theme in ("light", "dark"):
                if args.theme and theme != args.theme:
                    continue
                motion = "reduce" if theme == "dark" else "no-preference"
                context = browser.new_context(viewport={"width": width, "height": height},
                                              color_scheme=theme, has_touch=width == 390,
                                              service_workers="block", reduced_motion=motion)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                label = f"{width}-{theme}"
                result = roundtrip_and_expiry(page, args.base_url, args.artifacts, label)
                scope_and_replacement(page, args.base_url)
                intervening_reads(page, context, args.base_url, args.artifacts, label)
                keyboard_and_deadline(page, args.base_url)
                assert not errors, errors
                results.append({"width": width, "theme": theme, "motion": motion, **result,
                                "scoped_and_latest_snapshot_only": True, "undo_then_remark": True,
                                "same_tab_and_cross_tab_reads_preserved": True,
                                "unrelated_and_new_keys_preserved": True,
                                "44px_targets_and_no_reading_controls_overlap": True,
                                "keyboard_and_hard_deadline": True, "console_errors": errors})
                context.close()
        unavailable_storage(browser, args.base_url)
        results.append({"unavailable_storage_no_false_undo": True, "chromium": browser.version})
        browser.close()
    suffix = f"-{args.viewport or 'all'}-{args.theme or 'all'}" if args.viewport or args.theme else ""
    (args.artifacts / f"read-undo-results{suffix}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
