"""Read changes refresh navigation snapshots on the isolated HTTPS account fixture.

The first count response represents an older RSS window. The current XML has
new identities, so applying local reads to that snapshot alone cannot repair it.
Use --base and --artifacts outside the repository with Playwright's Python.
"""

import argparse
import json
from contextlib import nullcontext
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def login(page, base, account):
    page.goto(base + '/reader/settings?tab=account')
    page.locator('.settings-account-panel').get_by_role('button', name='登录', exact=True).click()
    assert page.request.post(base + '/fixtures/reset-limits', headers={
        'Origin': base, 'Authorization': 'Bearer settings-fixture-only',
    }).ok
    page.locator('dialog.account-dialog').last.get_by_role(
        'button', name='使用 Google 登录', exact=True,
    ).click()
    page.get_by_role('link', name=account, exact=True).click()
    expect(page.locator('.settings-account-panel')).to_contain_text('已绑定')


def verify(page, base, output, label, action, personal=False):
    requests, snapshots = [], []
    phase = {'before': True, 'hold': False}
    held = []
    page.on('request', lambda request: requests.append({
        'url': request.url, 'method': request.method,
    }))

    def directory(route):
        response = route.fetch()
        data = response.json()
        data['subscriptions'] = [item for item in data['subscriptions']
                                 if item['workflow_id'] == 'articles-en']
        route.fulfill(response=response, json=data)

    def counts(route):
        response = route.fetch()
        data = response.json()
        entries = [item for item in data['views']['article']['entries']
                   if item['feed_id'] == 'articles-en']
        if phase['before']:
            entries = [{**item, 'guid': 'previous-window:' + item['guid']} for item in entries]
        data['views']['article'] = {
            'entries': entries, 'total': len(entries),
            'unread': sum(not item['read'] for item in entries),
        }
        snapshots.append(data)
        if phase['hold']:
            phase['hold'] = False
            held.append((route, response, data))
        else:
            route.fulfill(response=response, json=data)

    page.route('**/reader/api/subscriptions', directory)
    page.route('**/reader/api/view-counts', counts)
    page.goto(base + '/reader')
    expect(page.locator('.entry').first).to_be_visible()
    expect(page.locator('#refresh')).to_be_enabled()
    total = page.locator('.entry').count()
    assert total > 1
    expect(page.locator('.entry.unread')).to_have_count(total)
    tab = page.locator('#view-rail [data-view="article"]')
    expect(tab.locator('.count')).to_have_text(f'{total} / {total}')
    if personal:
        # Wait for the account namespace through a read-only state probe. All
        # authentication and read mutations still use the visible controls.
        page.wait_for_function("""async () => {
          const version = new URL(document.querySelector('script[src*="/reader.js"]').src)
            .searchParams.get('v');
          const {readState} = await import('/reader/assets/read-state.js?v=' + version);
          return readState.subject && !readState.pendingSubject;
        }""")
    if action == 'inflight':
        phase['hold'] = True
        page.locator('#continuity-refresh').click()
        expect(page.locator('#refresh')).to_be_enabled()
        assert len(held) == 1, 'Directory refresh must start the controlled stale request'
    before = len(snapshots)
    directory_before = sum('/reader/api/subscriptions' in item['url'] for item in requests)
    page.screenshot(path=str(output / f'{label}-{action}-before.png'))
    expected = total - 1 if action == 'single' else 0
    phase['before'] = False
    # Personal counts must refresh again after the server accepts the write,
    # even if the optimistic local read has already corrected the menu.
    server_count = page.expect_response(lambda response:
        response.url.endswith('/reader/api/view-counts') and response.ok
        and response.json().get('subject') is not None
        and response.json()['views']['article']['unread'] == expected,
        timeout=15000,
    ) if personal else nullcontext()
    with server_count:
        if action != 'single':
            page.locator('#mark-workflow-read').click()
            expect(page.locator('#read-undo-toast')).to_be_visible()
            expect(page.locator('.entry.read')).to_have_count(total)
            expect(page.locator('#unread-summary')).to_have_text('0 篇未读')
            # The six-second window is real; this assertion follows its completion.
            expect(page.locator('#read-undo-toast')).to_be_hidden(timeout=7500)
        else:
            page.locator('.entry').first.click()
            expect(page.locator('#reader-layer')).to_be_visible()
            page.locator('#back-to-list').click()
            expect(page.locator('#reader-layer')).to_be_hidden()
    expect(page.locator('#unread-summary')).to_have_text(f'{expected} 篇未读')
    expect(tab.locator('.count')).to_have_text(f'{expected} / {total}')
    expect(tab).to_have_attribute('data-count-unread', str(expected))
    assert len(snapshots) > before, 'Read changes must fetch a fresh count snapshot'
    assert sum('/reader/api/subscriptions' in item['url'] for item in requests) == directory_before
    if held:
        route, response, data = held.pop()
        route.fulfill(response=response, json=data)
        page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        expect(tab.locator('.count')).to_have_text(f'{expected} / {total}')
        assert any('/reader/api/view-counts' in item['url'] for item in requests[before:])
    if page.viewport_size['width'] < 768:
        page.locator('#continuity-views').click()
        expect(page.locator('#view-bottom [data-view="article"] .count')).to_have_text(
            f'{expected} / {total}',
        )
    page.screenshot(path=str(output / f'{label}-{action}-after.png'))
    return {'before_snapshot_count': before, 'after_snapshot_count': len(snapshots),
            'total': total, 'unread': expected, 'snapshots': snapshots, 'requests': requests,
            'no_directory_refresh': True, 'late_snapshot_ignored': action == 'inflight',
            'server_ack_count_refetched': personal}


def main(base, output):
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {'checks': {}, 'js_errors': [], 'console_errors': []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results['chromium'] = browser.version
        try:
            scenarios = [(width, theme, action, None) for width in (1440, 390)
                         for theme in ('light', 'dark') for action in ('bulk', 'single')]
            scenarios += [(1440, 'light', 'inflight', None),
                          (1440, 'dark', 'bulk', '受邀读者'),
                          (390, 'light', 'single', '另一位读者')]
            for width, theme, action, account in scenarios:
                label = f'{width}-{theme}'
                if account:
                    label += '-personal'
                context = browser.new_context(
                    ignore_https_errors=True, service_workers='block', color_scheme=theme,
                    viewport={'width': width, 'height': 1000 if width == 1440 else 844},
                )
                page = context.new_page()
                page.on('pageerror', lambda error: results['js_errors'].append(str(error)))
                page.on('console', lambda message: results['console_errors'].append(message.text)
                        if message.type == 'error' else None)
                try:
                    if account:
                        login(page, base, account)
                    results['checks'][f'{label}-{action}'] = verify(
                        page, base, output, label, action, personal=bool(account),
                    )
                except Exception as error:
                    results['failure'] = str(error)
                    page.screenshot(path=str(output / f'{label}-{action}-failure.png'))
                    raise
                finally:
                    context.close()
        finally:
            browser.close()
            (output / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    assert not results['js_errors'], results
    assert not results['console_errors'], results
    print(json.dumps({'checks': len(results['checks']), 'js_errors': results['js_errors'],
                      'console_errors': results['console_errors']}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    main(args.base.rstrip('/'), args.artifacts.resolve())
