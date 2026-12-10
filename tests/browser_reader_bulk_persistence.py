"""Bulk-read feedback and durability against the isolated HTTPS settings fixture.

Run with Playwright's Python, --base and --artifacts outside the repository.
A native IndexedDB transaction holds writes to reproduce slow local storage;
all reader actions use visible controls and the real six-second undo window.
"""

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def storage(page):
    return page.evaluate("""async () => {
      const db = await new Promise((resolve, reject) => {
        const request = indexedDB.open('rss-reader:read:v2', 1);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      try {
        const names = ['read_state', 'bulk_pending'];
        const tx = db.transaction(names, 'readonly');
        const rows = await Promise.all(names.map(name => new Promise((resolve, reject) => {
          const request = tx.objectStore(name).getAll();
          request.onsuccess = () => resolve(request.result);
          request.onerror = () => reject(request.error);
        })));
        return Object.fromEntries(names.map((name, i) => [name, rows[i]]));
      } finally { db.close(); }
    }""")


def hold_storage(page):
    page.evaluate("""async () => {
      const db = await new Promise((resolve, reject) => {
        const request = indexedDB.open('rss-reader:read:v2', 1);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      const tx = db.transaction([...db.objectStoreNames], 'readwrite');
      let held = true;
      const done = new Promise((resolve, reject) => {
        tx.oncomplete = () => { db.close(); resolve(); };
        tx.onabort = () => { db.close(); reject(tx.error); };
      });
      const keepAlive = () => {
        tx.objectStore('sync_meta').get('instance').onsuccess = () => {
          if (held) keepAlive();
        };
      };
      keepAlive();
      window.releaseBulkStorage = () => { held = false; return done; };
    }""")


def verify(page, base, output, label):
    page.goto(base + '/reader')
    expect(page.locator('.entry').first).to_be_visible()
    expect(page.locator('#refresh')).to_be_enabled()
    page.locator('#toggle-workflows').click()
    page.locator('#continuity-source-index').get_by_role(
        'button', name=re.compile('^英文文章'),
    ).click()
    expect(page.locator('#refresh')).to_be_enabled()
    expect(page.locator('.entry.unread')).to_have_count(8)
    selected = page.evaluate('history.state.list.source')
    keys = page.locator('.entry').evaluate_all('rows => rows.map(row => row.dataset.entry)')

    hold_storage(page)
    try:
        page.locator('#mark-workflow-read').click()
        # Check the immediate feedback while the database is still locked. An
        # initially hidden toast must never look like an expired operation.
        assert page.locator('#read-undo-toast').is_visible()
        expect(page.locator('#read-undo-toast')).to_have_attribute('aria-busy', 'true')
        expect(page.locator('#read-undo-message')).to_have_text('正在标记已读…')
        for control in ('#mark-workflow-read', '#undo-read', '#undo-read-countdown'):
            expect(page.locator(control)).to_be_disabled()
        page.screenshot(path=str(output / f'{label}-saving.png'))
    finally:
        page.evaluate('releaseBulkStorage()')

    expect(page.locator('#undo-read')).to_be_enabled()
    expect(page.locator('#read-undo-seconds')).to_have_text('6')
    expect(page.locator('.entry.read')).to_have_count(8)
    page.locator('#undo-read').click()
    expect(page.locator('.entry.unread')).to_have_count(8)
    expect(page.locator('#read-undo-toast')).to_be_hidden()
    undone = storage(page)
    assert undone == {'read_state': [], 'bulk_pending': []}, undone

    # Reload during the durable undo window, then let its original deadline
    # expire. Reloading must neither restart the timer nor lose the batch.
    page.locator('#mark-workflow-read').click()
    expect(page.locator('.entry.read')).to_have_count(8)
    pending = storage(page)
    assert len(pending['bulk_pending']) == 1 and not pending['read_state'], pending
    batch = pending['bulk_pending'][0]
    assert sorted(json.dumps([row['feed_id'], row['guid']], separators=(',', ':'))
                  for row in batch['keys']) == sorted(keys)
    page.reload()
    expect(page.locator('#refresh')).to_be_enabled()
    expect(page.locator('.entry.read')).to_have_count(8)
    assert storage(page)['bulk_pending'][0]['deadline_wall'] == batch['deadline_wall']
    expect(page.locator('#read-undo-toast')).to_be_hidden(timeout=7500)
    expired = storage(page)
    assert not expired['bulk_pending'] and len(expired['read_state']) == 8, expired
    assert {row['feed_id'] for row in expired['read_state']} == {'articles-en'}
    page.reload()
    expect(page.locator('#refresh')).to_be_enabled()
    expect(page.locator('.entry.unread')).to_have_count(0)
    expect(page.locator('.entry.read')).to_have_count(8)
    expect(page.locator('#unread-summary')).to_have_text('0 篇未读')
    assert page.evaluate('history.state.list.source') == selected
    assert storage(page) == expired
    page.screenshot(path=str(output / f'{label}-expired-reloaded.png'))
    return {'slow_storage_feedback': True, 'undo_after_save': undone,
            'reload_preserves_deadline': batch['deadline_wall'],
            'expired_storage': expired, 'unread_after_reload': 0}


def main(base, output):
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {'checks': {}, 'js_errors': [], 'console_errors': []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        results['chromium'] = browser.version
        for width in (1440, 390):
            for theme in ('light', 'dark'):
                label = f'{width}-{theme}'
                context = browser.new_context(
                    ignore_https_errors=True, service_workers='block', color_scheme=theme,
                    viewport={'width': width, 'height': 1000 if width == 1440 else 844},
                )
                page = context.new_page()
                page.on('pageerror', lambda error: results['js_errors'].append(str(error)))
                page.on('console', lambda message: results['console_errors'].append(message.text)
                        if message.type == 'error' else None)
                results['checks'][label] = verify(page, base, output, label)
                context.close()
        browser.close()
    assert not results['js_errors'], results
    assert not results['console_errors'], results
    (output / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    main(args.base.rstrip('/'), args.artifacts.resolve())
