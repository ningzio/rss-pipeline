"""Reader resource routes in real Chromium, using isolated synthetic staging data.

Run .venv/bin/python tests/browser_reader_routes.py --artifacts <outside-repo-dir>.
Playwright is a browser verification dependency, separate from the app runtime.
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
from urllib.parse import quote
from urllib.request import urlopen

from browser_reader_views import load, source, wait_reader
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]


def resource(identity="appinn-0", feed="articles-zh", full=False):
    digest = fixture_guid(identity).rsplit(":", 1)[1]
    return f"/reader/feeds/{feed}/entries/{digest if full else digest[:12]}"


def legacy(identity="appinn-0", feed="articles-zh"):
    return "/reader#entry=" + quote(json.dumps([feed, fixture_guid(identity)], separators=(",", ":")))


def route_units(page, base):
    page.goto(base + "/reader")
    return page.evaluate("""async () => {
      const {entryPath, parseReaderRoute: parse, resolveEntry: resolve} =
        await import(document.querySelector('script[src*="reader.js"]').src.replace('reader.js', 'reader-routes.js'));
      const passed = [];
      const check = (name, value) => { if (!value) throw new Error(name); passed.push(name); };
      const prefix = '046290995e62', hash = prefix + 'a'.repeat(52);
      const path = '/reader/feeds/x-subscriptions/entries/';
      const entry = {workflowId:'x-subscriptions', guid:'urn:rss-pipeline:' + hash};
      entry.key = JSON.stringify([entry.workflowId, entry.guid]);
      const otherFeed = {...entry, workflowId:'other-feed'};
      otherFeed.key = JSON.stringify([otherFeed.workflowId, otherFeed.guid]);
      const entries = [otherFeed, entry];
      check('canonical 12 characters', entryPath(entry) === path + prefix);
      check('12 character prefix hit scoped to feed', resolve(entries, parse(path + prefix)) === entry);
      check('prefix miss', resolve(entries, parse(path + 'b'.repeat(12))) === null);
      check('other feed cannot match', resolve(entries, parse(path.replace('x-subscriptions', 'missing') + prefix)) === null);
      check('full 64 character hash', resolve(entries, parse(path + hash)) === entry);
      check('longer prefix', resolve(entries, parse(path + hash.slice(0, 20))) === entry);
      const collision = {...entry, guid:'urn:rss-pipeline:' + prefix + 'b'.repeat(52)};
      check('ambiguous prefix cannot open wrong item', resolve([...entries, collision], parse(path + prefix)) === null);
      check('full hash disambiguates', resolve([...entries, collision], parse(path + hash)) === entry);
      check('unrelated GUIDs cannot match', resolve([{...entry, guid:hash}], parse(path + prefix)) === null);
      check('invalid GUID has no resource path', entryPath({...entry, guid:'invalid'}) === null);
      check('list root', parse('/reader').kind === 'list');
      check('list slash', parse('/reader/').kind === 'list');
      check('non-entry hash is list', parse('/reader', '#other').kind === 'list');
      check('entry fields', JSON.stringify(parse(path + prefix)) === JSON.stringify({kind:'entry', feedId:'x-subscriptions', entryId:prefix}));
      check('optional trailing slash', parse(path + prefix + '/').kind === 'entry');
      check('encoded feed segment', parse(path.replace('x-subscriptions', 'x%2Dsubscriptions') + prefix).feedId === 'x-subscriptions');
      check('pathname takes precedence', parse(path + prefix, '#entry=invalid').kind === 'entry');
      for (const [label, suffix] of [['short', 'a'.repeat(11)], ['long', 'a'.repeat(65)],
          ['nonhex', 'z'.repeat(12)], ['uppercase', 'A'.repeat(12)], ['empty', ''], ['extra segment', prefix + '/extra']]) {
        check('invalid route ' + label, parse(path + suffix).kind === 'invalid');
      }
      for (const feed of ['%invalid', '%2F', '..', 'a'.repeat(65)]) {
        check('invalid feed ' + feed, parse(path.replace('x-subscriptions', feed) + prefix).kind === 'invalid');
      }
      check('incomplete resource', parse('/reader/feeds/x-subscriptions').kind === 'invalid');
      const old = '#entry=' + encodeURIComponent(entry.key);
      check('legacy identity', resolve(entries, parse('/reader', old)) === entry);
      check('legacy JSON whitespace', resolve(entries, parse('/reader/', '#entry=' + encodeURIComponent(JSON.stringify(JSON.parse(entry.key), null, 2)))) === entry);
      check('legacy missing item', resolve(entries, parse('/reader', '#entry=' + encodeURIComponent('["missing","missing"]'))) === null);
      for (const value of ['%invalid', 'null', '{}', '["feed"]', '["feed",1]', '["feed","id","extra"]']) {
        check('invalid legacy ' + value, parse('/reader', '#entry=' + value).kind === 'invalid');
      }
      return passed;
    }""")


def check_history(page, base, out, width):
    load(page, base)
    source(page, "小众软件")
    page.evaluate("document.fonts.ready")
    row = page.locator(".entry").nth(5)
    row.scroll_into_view_if_needed()
    row.focus()
    expect(page.locator("#list-meta")).to_have_attribute("aria-hidden", "true")
    page.wait_for_function("() => document.querySelector('#list-meta').getAnimations().length === 0")
    key = row.get_attribute("data-entry")
    feed, guid = json.loads(key)
    read_key = "rss-reader:read:v1:" + quote(feed, safe="") + ":" + quote(guid, safe="")
    page.evaluate("key => {localStorage.setItem(key, '1'); localStorage.setItem('unrelated-preference', 'keep')}", read_key)
    list_top = page.locator("#timeline-scroll").evaluate("e => e.scrollTop")
    source_top = page.locator("#feed-filters").evaluate("e => e.scrollTop")
    start = page.evaluate("navigation.currentEntry.index")
    row.click()
    wait_reader(page)
    first = page.url
    assert first == base + resource("appinn-5")
    assert page.evaluate("navigation.currentEntry.index") == start + 1
    page.locator("#article-view").evaluate("e => e.scrollTop = 300")
    page.wait_for_function("() => history.state.readTop === 300")
    urls = [first]
    read_top = 300
    if width >= 768:
        # T-78 keeps desktop j/k navigation and removes previous/next buttons.
        page.keyboard.press("j")
        second = base + resource("appinn-6")
        expect(page).to_have_url(second)
        urls.append(second)
        assert page.evaluate("navigation.currentEntry.index") == start + 2
        read_top = 450
        page.locator("#article-view").evaluate("e => e.scrollTop = 450")
        page.wait_for_function("() => history.state.readTop === 450")
        page.go_back()
        expect(page).to_have_url(first)
        expect(page.locator("#article-view")).to_have_js_property("scrollTop", 300)
        page.go_forward()
        expect(page).to_have_url(second)
    else:
        page.go_back()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        expect(page.locator("#timeline-scroll")).to_have_js_property("scrollTop", list_top)
        page.go_forward()
        expect(page).to_have_url(first)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", read_top)
    page.reload()
    wait_reader(page)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", read_top)
    assert page.evaluate("navigation.currentEntry.index") == start + len(urls)
    if width >= 768:
        page.keyboard.press("j")
        third = base + resource("appinn-7")
        expect(page).to_have_url(third)
        urls.append(third)
    page.locator("#close-reader" if width >= 768 else "#back-to-list").click()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page).to_have_url(base + "/reader")
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#timeline-scroll")).to_have_js_property("scrollTop", list_top)
    expect(page.locator("#feed-filters")).to_have_js_property("scrollTop", source_top)
    assert page.evaluate("document.activeElement.dataset.entry") == key
    assert page.evaluate("navigation.currentEntry.index") == start
    for url in urls:
        page.go_forward()
        expect(page).to_have_url(url)
        wait_reader(page)
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page).to_have_url(base + "/reader")
    assert page.evaluate("key => localStorage.getItem(key)", read_key) == "1"
    assert page.evaluate("localStorage.getItem('unrelated-preference')") == "keep"
    keys = page.evaluate("Object.keys(localStorage).filter(k => k.startsWith('rss-reader:read:v1:'))")
    assert len(keys) == len(urls) and all("urn%3Arss-pipeline%3A" in key for key in keys), keys
    page.screenshot(path=str(out / f"{width}-list-restored.png"))
    return {"entry_urls": urls, "list_top": list_top,
            "source_top": source_top, "guid_storage_keys": keys, "refresh_and_history": True}


def check_direct_links(page, base, out, width):
    social = resource("account-0", "x-subscriptions")
    cases = [(social, social), (resource(full=True), resource(full=True)),
             (legacy("account-0", "x-subscriptions"), social), (legacy(), resource())]
    result = []
    for index, (link, target) in enumerate(cases):
        page.goto(base + link)
        wait_reader(page)
        expect(page).to_have_url(base + target)
        title = page.locator("#article-title").text_content()
        # T-70 uses an author-based accessible title for X, never the RSS title.
        assert title == ("作者未提供的帖子" if target == social else "多图阅读验证：文章、图注与原图")
        if target == social:
            expect(page.locator("#article-title")).to_have_class("social-accessible-title")
            expect(page.locator("#social-reading-meta .social-identity")).to_have_text("作者未提供")
            expect(page.locator("#social-reading-meta .social-origin")).to_have_text("X")
        assert page.evaluate("history.state.readerDepth") == 1
        page.reload()
        wait_reader(page)
        expect(page).to_have_url(base + target)
        if index == 2:
            page.evaluate("document.fonts.ready")
            page.screenshot(path=str(out / f"{width}-legacy-migrated.png"))
        page.go_back()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        expect(page).to_have_url(base + "/reader")
        expect(page.locator(".entry")).to_have_count(4 if target == social else 25)
        page.go_forward()
        wait_reader(page)
        expect(page).to_have_url(base + target)
        expect(page.locator("#article-title")).to_have_text(title)
        result.append({"input": link, "resolved": target, "title": title, "refresh_back_forward": True})
    # Viewer history remains on the same resource path and closes one layer at a time.
    page.locator("#article-content img").first.click()
    expect(page.locator("#image-lightbox")).to_be_visible()
    expect(page).to_have_url(base + resource())
    page.go_back()
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    wait_reader(page)
    page.go_forward()
    expect(page.locator("#image-lightbox")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page).to_have_url(base + "/reader")
    return result


def check_recovery(page, base, out, width):
    for index, url in enumerate((resource(), legacy())):
        held = []
        page.route("**/feeds/articles-zh.xml", lambda route: held.append(route))
        page.goto(base + url)
        expect(page.locator("#article-title")).to_have_text("正在打开这篇文章")
        page.locator("#close-reader").click()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        expect(page).to_have_url(base + "/reader")
        for route in held:
            route.continue_()
        page.unroute("**/feeds/articles-zh.xml")
        expect(page.locator("#refresh")).to_be_enabled()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        page.go_forward()
        wait_reader(page)
        expect(page).to_have_url(base + resource())
        page.route("**/feeds/articles-zh.xml", lambda route: route.abort())
        page.goto(base + url)
        expect(page.locator("#article-title")).to_have_text("暂时无法载入这篇文章")
        expect(page).to_have_url(base + url)
        if index == 0:
            page.screenshot(path=str(out / f"{width}-route-retry.png"))
        page.unroute("**/feeds/articles-zh.xml")
        page.locator("#retry-entry").click()
        wait_reader(page)
        expect(page).to_have_url(base + resource())
    for url in ("/reader/feeds/articles-zh/entries/" + "f" * 12,
                resource("account-0"), "/reader/feeds/unknown/entries/" + "a" * 12,
                "/reader/feeds/articles-zh/entries/invalid", "/reader#entry=%invalid",
                "/reader#entry=" + quote('["articles-zh","missing"]')):
        page.goto(base + url)
        expect(page.locator("#reader-notice")).to_be_visible()
        expect(page.locator("#reader-layer")).not_to_be_visible()
        expect(page).to_have_url(base + "/reader")
    return {"slow_close_does_not_reopen": True, "new_and_legacy_retry": True,
            "missing_malformed_wrong_feed": True}


def check_offline(page, context, base):
    load(page, base)
    page.evaluate("navigator.serviceWorker.ready")
    page.wait_for_function("() => navigator.serviceWorker.controller !== null")
    context.set_offline(True)
    try:
        page.goto(base + resource())
        expect(page.locator("#article-title")).to_have_text("暂时无法载入这篇文章")
        expect(page).to_have_url(base + resource())
        page.reload()
        expect(page.locator("#retry-entry")).to_be_visible()
    finally:
        context.set_offline(False)
    page.locator("#retry-entry").click()
    wait_reader(page)
    expect(page).to_have_url(base + resource())
    cached = page.evaluate("""async () => {
      const keys = await caches.keys();
      return (await (await caches.open(keys.find(key => key.startsWith('rss-reader-shell-')))).keys()).map(r => new URL(r.url).pathname);
    }""")
    assert "/reader/assets/reader-routes.js" in cached
    assert not any("/api/" in path or path.startswith(("/feeds/", "/reader/feeds/")) for path in cached), cached
    return {"offline_resource_startup_refresh_retry": True, "shared_shell_only": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside the repository"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reader-routes-") as temporary:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (out / "staging.log").open("w") as log:
            server = subprocess.Popen([str(ROOT / ".venv/bin/python"), str(ROOT / "tests/reader_views_fixture.py"), "--state", temporary, "--port", str(port)], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except (URLError, TimeoutError):
                        time.sleep(.1)
                else:
                    raise RuntimeError("Staging fixture did not start")
                result = {"fixture": "isolated temporary SQLite/config; synthetic GUIDs; no production requests", "matrix": {}}
                errors = []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    result["chromium"] = browser.version
                    for width, height in ((1440, 1000), (390, 844)):
                        print(f"Testing resource routes at {width}", flush=True)
                        context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width == 390)
                        page = context.new_page()
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        matrix = {}
                        if width == 1440:
                            result["route_and_prefix_units"] = route_units(page, base)
                        matrix["history_storage_list"] = check_history(page, base, out, width)
                        matrix["direct_and_legacy_links"] = check_direct_links(page, base, out, width)
                        matrix["recovery"] = check_recovery(page, base, out, width)
                        matrix["pwa"] = check_offline(page, context, base)
                        result["asset_version"] = page.locator('script[src*="reader.js"]').get_attribute("src").rsplit("?v=", 1)[1]
                        result["matrix"][str(width)] = matrix
                        context.close()
                    browser.close()
                assert not errors, errors
                result["javascript_errors"] = errors
                (out / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
                print(json.dumps(result, indent=2, ensure_ascii=False))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
