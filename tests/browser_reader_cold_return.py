"""Cold article return/history regressions on the isolated two-pane fixture.

Run .venv/bin/python tests/browser_reader_cold_return.py --artifacts <outside-repo-dir>.
Uses real Chromium clicks/history and local synthetic RSS only. No production data.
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
from urllib.parse import urlsplit
from urllib.request import urlopen

from browser_reader_controls import BrowserErrors, close_reader
from browser_reader_two_pane import expect_list, expect_reader
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
EMPTY_RSS = '<rss version="2.0"><channel><title>Protected empty control</title></channel></rss>'


def measure(page, key):
    return page.evaluate("""key => {
      const scroller = document.querySelector('#timeline-scroll');
      const row = Array.from(document.querySelectorAll('.entry')).find(e => e.dataset.entry === key);
      const rect = row.getBoundingClientRect(), status = document.querySelector('#feed-status');
      return {top: scroller.scrollTop, y: rect.y, height: rect.height,
        max: scroller.scrollHeight - scroller.clientHeight,
        focus: document.activeElement.dataset.entry, read: row.classList.contains('read'),
        history: history.state.list, status: {hidden: status.hidden, height: status.getBoundingClientRect().height},
        count: document.querySelectorAll('.entry').length};
    }""", key)


def settled(page):
    expect(page.locator('#continuity-refresh')).to_be_enabled()
    expect(page.locator('#continuity-refresh')).to_have_attribute('aria-busy', 'false')
    page.evaluate("""() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))""")


def scenario(browser, base, output, width, height, theme, outcome, action):
    context = browser.new_context(
        viewport={"width": width, "height": height}, color_scheme=theme,
        has_touch=width == 390, service_workers="block", reduced_motion="reduce",
    )
    errors = BrowserErrors(context, http=(("/feeds/reader-private.xml", 404),))
    phase = "initial"
    held = {}
    requests = []

    def feed(route):
        name = urlsplit(route.request.url).path.rsplit('/', 1)[-1]
        requests.append({"phase": phase, "feed": name})
        if phase == "return" and name != 'reader-fixture.xml':
            held[name] = route
        elif name == 'reader-private.xml' and outcome not in ('failure', 'legacy', 'interrupt'):
            route.fulfill(content_type='application/rss+xml', body=EMPTY_RSS)
        else:
            route.continue_()

    context.route('**/feeds/*.xml', feed)
    page = context.new_page()
    # Observe trusted user navigation; no internal handler or JS click is invoked.
    page.add_init_script("""document.addEventListener('click', event => {
      if (event.target.closest('#back-to-list')) window.returnClickTrusted = event.isTrusted;
    }, true);""")
    page.goto(base + '/reader')
    expect(page.locator('.entry')).to_have_count(27)
    settled(page)
    page.evaluate('document.fonts.ready')
    scroller = page.locator('#timeline-scroll')
    scroller.evaluate('e => e.scrollTop = 410')
    target = page.locator('.entry').nth(3)
    target.scroll_into_view_if_needed()
    key = target.get_attribute('data-entry')
    target = page.locator('.entry').filter(has=page.locator('.entry-title', has_text='阅读札记 04'))
    before = measure(page, key)
    assert before['top'] > 0 and before['max'] > before['top'] + 500, before
    label = f'{width}-{theme}-{outcome}-{action}'
    page.screenshot(path=str(output / f'{label}-before.png'))
    target.click()
    expect_reader(page)
    bookmark = page.evaluate('history.state.list')
    assert bookmark['listTop'] == before['top']
    assert bookmark['focusKey'] == key
    assert bookmark['anchor']['key'] == key
    if outcome == 'legacy':
        # Existing browser history predates the optional anchor. Keep its exact
        # numeric bookmark usable, including after a cold reload.
        page.evaluate("""() => {
          const list = {...history.state.list}; delete list.anchor;
          history.replaceState({...history.state, list}, '');
        }""")
        bookmark = page.evaluate('history.state.list')
    article = page.locator('#article-view')
    article.evaluate('e => e.scrollTop = 500')
    page.wait_for_function('() => history.state.readTop === 500')
    article_url = page.url
    phase = 'cold'
    page.reload()
    expect_reader(page)
    expect(article).to_have_js_property('scrollTop', 500)
    expect(page.locator('#article-title')).to_be_focused()
    expect(page.locator('.entry')).to_have_count(24)
    settled(page)
    assert [r['feed'] for r in requests if r['phase'] == 'cold'] == ['reader-fixture.xml']
    assert page.evaluate('history.state.list') == bookmark
    phase = 'return'
    if action == 'button':
        close_reader(page)
        assert page.evaluate('window.returnClickTrusted') is True
    else:
        page.go_back()
    expect_list(page)
    for _ in range(100):
        if len(held) == 3:
            break
        page.wait_for_timeout(20)
    assert set(held) == {'reader-other.xml', 'reader-private.xml', 'reader-empty.xml'}, held
    loading = measure(page, key)
    if outcome != 'legacy':
        assert abs(loading['y'] - before['y']) < 1, (before, loading)
    assert loading['history'] == bookmark, loading
    expect(target).to_be_focused()
    user_top = None
    if outcome == 'interrupt':
        box = scroller.bounding_box()
        page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] - 80)
        page.mouse.wheel(0, 240)
        page.wait_for_function("""top => document.querySelector('#timeline-scroll').scrollTop > top + 150""",
                               arg=loading['top'])
        user_top = scroller.evaluate('e => e.scrollTop')
    # Each independent response can change the banner or rebuild the list. Check
    # before the next response, including both failure-first and failure-last.
    order = ['reader-private.xml', 'reader-other.xml', 'reader-empty.xml']
    if action == 'back':
        order.reverse()
    steps = []
    for name in order:
        route = held.pop(name)
        if name == 'reader-private.xml':
            if outcome in ('failure', 'changed', 'legacy', 'interrupt'):
                route.fulfill(status=404, body='synthetic protected feed')
            else:
                route.fulfill(content_type='application/rss+xml', body=EMPTY_RSS)
        elif name == 'reader-other.xml' and outcome == 'prepend':
            response = route.fetch()
            # Newly published rows sort ahead of the saved anchor on return.
            body = re.sub(r'<pubDate>.*?</pubDate>',
                          '<pubDate>Sun, 06 Dec 2037 12:00:00 GMT</pubDate>', response.text())
            route.fulfill(response=response, body=body)
        else:
            route.continue_()
        if name == 'reader-other.xml':
            expect(page.locator('.entry')).to_have_count(27)
        page.evaluate("""() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
        state = measure(page, key)
        if outcome not in ('legacy', 'interrupt'):
            assert abs(state['y'] - before['y']) < 1, (label, name, before, state)
        expect(target).to_be_focused()
        steps.append({'response': name, **state})
    settled(page)
    after = measure(page, key)
    assert after['read'] and after['focus'] == key, after
    if outcome == 'interrupt':
        assert after['top'] >= user_top - 1, (user_top, after)
        assert after['top'] > before['top'] + 100, (before, after)
        result = {"viewport": [width, height], "theme": theme, "outcome": outcome, "action": action,
                  "before": before, "user_top": user_top, "after": after, **errors.result()}
        context.close()
        return result
    assert after['history']['listTop'] == after['top'], after
    assert after['history']['focusKey'] == key, after
    if outcome != 'legacy':
        assert after['history']['anchor']['key'] == key, after
    if outcome in ('changed', 'prepend'):
        # A newly appearing warning needs a different numeric offset to retain
        # the same visible row; only the settled history may adopt that offset.
        assert after['top'] > before['top'] + 40, (before, after)
    else:
        assert after['top'] == before['top'], (before, after)
    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
    page.screenshot(path=str(output / f'{label}-after.png'))
    # Revisit the same article with Forward: its body read position survives.
    phase = 'history'
    page.go_forward()
    expect_reader(page)
    expect(page).to_have_url(article_url)
    expect(article).to_have_js_property('scrollTop', 500)
    expect(page.locator('#article-title')).to_be_focused()
    page.go_back()
    expect_list(page)
    settled(page)
    repeated = measure(page, key)
    assert abs(repeated['y'] - before['y']) < 1, repeated
    assert repeated['top'] == after['top'], repeated
    expect(target).to_be_focused()
    expect(target).to_have_class(re.compile(r'\bread\b'))
    result = {"viewport": [width, height], "theme": theme, "outcome": outcome, "action": action,
              "before": before, "bookmark": bookmark, "loading": loading, "responses": steps,
              "after": after, "repeated_back": repeated, "requests": requests,
              "forward_body_position": 500, **errors.result()}
    context.close()
    return result


def check_browser(base, output):
    results = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for width, height in ((1440, 1000), (390, 844)):
                for theme in ('light', 'dark'):
                    for outcome in ('failure', 'success', 'changed', 'prepend', 'legacy', 'interrupt'):
                        for action in ('button', 'back'):
                            result = scenario(browser, base, output, width, height, theme, outcome, action)
                            results.append(result)
                            print(f"PASS {width} {theme} {outcome} {action}", flush=True)
            results.append({'chromium': browser.version})
            browser.close()
    finally:
        (output / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url')
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    assert not args.artifacts.resolve().is_relative_to(ROOT), 'Evidence must stay outside the repository'
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip('/'), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with (args.artifacts / 'server.log').open('w') as log, tempfile.TemporaryDirectory() as temporary:
        # The fixture itself owns a fresh temporary SQLite/config directory.
        process = subprocess.Popen(
            [str(ROOT / '.venv/bin/python'), str(ROOT / 'tests/browser_reader_two_pane.py'),
             '--serve', '--port', str(port)], cwd=ROOT,
            env={**os.environ, 'PYTHONPATH': str(ROOT), 'TMPDIR': temporary}, stdout=log, stderr=log,
        )
        try:
            base = f'http://127.0.0.1:{port}'
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError((args.artifacts / 'server.log').read_text())
                try:
                    with urlopen(base + '/healthz', timeout=1):
                        break
                except URLError:
                    time.sleep(.1)
            else:
                raise TimeoutError('Reader fixture did not start')
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == '__main__':
    main()
