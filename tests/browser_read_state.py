"""T-81 real Chromium contract tests against the synthetic HTTPS account fixture.

Start tests/account_fixture.py, then use --base and --artifacts outside the repo.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

VERSION = "20261211.003"
MODULE = f"/reader/assets/read-state.js?v={VERSION}"


def load(page, base, path="/reader"):
    page.goto(base + path)
    page.evaluate(f"""async () => {{window.rs=(await import('{MODULE}')).readState;
      window.ident=await import('/reader/assets/identity.js?v={VERSION}'); await rs.ready;}}""")
    if path == "/reader":
        expect(page.locator("#refresh")).to_be_enabled()
        expect(page.locator(".entry").first).to_be_visible()


def login(page, base, code="reader"):
    response = page.request.post(
        base + "/reader/api/auth/oauth/google/start",
        headers={"Origin": base},
        data={"intent": "login", "return_to": "/reader"},
    )
    assert response.ok, response.text()
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    page.goto(base + "/reader/api/auth/oauth/google/callback?state=" + state + "&code=" + code)
    load(page, base)
    page.wait_for_function("() => rs.subject || rs.pendingSubject")


def snapshot(page):
    return page.evaluate(
        "({namespace:rs.namespace, subject:rs.subject, status:rs.status(), data:rs.data})"
    )


def sampler(page):
    return page.evaluate(f"""async () => {{
      const {{ReadScrollSampler:S}}=await import('/reader/assets/read-scroll.js?v={VERSION}');
      const bounds={{t:100,b:900}};
      const row=(bottom,anchor=500)=>({{id:'a',top:bottom-160,bottom,height:160,anchor}});
      const sample=(s,now,top,bottom,mode='scroll_past',authorized=true,anchor=500)=>
        s.sample({{now,top,bounds,rows:[row(bottom,anchor)],mode,authorized}});
      const assert=(value,name)=>{{if(!value) throw new Error(name);}};
      let s=new S();
      sample(s,0,0,300); sample(s,120,0,300);
      assert(!sample(s,200,150,150).length,'row top alone is not past');
      sample(s,220,204,96); assert(!sample(s,339,204,96).length,'119ms');
      assert(sample(s,340,204,96).length===1,'120ms past');
      s=new S();sample(s,0,0,300);sample(s,120,0,300);sample(s,200,204,96);
      assert(!sample(s,280,190,110).length && !sample(s,500,190,110).length,'rollback cancels');
      s=new S();sample(s,0,0,300);sample(s,20,400,-100);
      assert(!sample(s,500,400,-100).length,'fast unseen skip');
      s=new S();sample(s,0,0,600,'scroll_center');sample(s,5000,0,600,'scroll_center');
      assert(!sample(s,5100,7,593,'scroll_center').length,'less than 8px');
      sample(s,5200,8,592,'scroll_center');
      assert(!sample(s,5499,8,592,'scroll_center').length,'299ms');
      assert(sample(s,5500,8,592,'scroll_center').length===1,'300ms');
      s.reset(0);sample(s,0,8,600,'scroll_center',true,650);
      assert(!sample(s,400,300,300,'scroll_center',true,200).length,'no interpolation');
      s.reset(0);sample(s,0,8,600,'scroll_center');sample(s,100,0,608,'scroll_center');
      assert(!sample(s,500,0,608,'scroll_center').length,'8px upward cancels');
      s.reset(0);sample(s,0,0,300,'open');sample(s,120,0,300,'open');
      assert(!sample(s,500,300,0,'open').length,'open never scroll marks');
      return {{past120:true,center300:true,direction8:true,fastSkip:true,rollback:true,openOnly:true}};
    }}""")


def local_contract(page, context, base):
    load(page, base)
    migrated = page.evaluate("""async()=>{
      const entries=rs.entries, unique=entries.filter(e=>entries.filter(x=>x.workflowId===e.workflowId && x.link===e.link).length===1), a=entries[0], b=unique[1]; window.testEntry=a;
      const prefix='rss-reader:read:v1:', key=(f,g)=>prefix+encodeURIComponent(f)+':'+encodeURIComponent(g);
      localStorage.setItem(key(a.workflowId,a.guid),'1');
      localStorage.setItem(key(b.workflowId,b.guid),'0');
      localStorage.setItem(key(b.workflowId,b.link),'1');
      localStorage.setItem(prefix+'bad:%E0%A4%A','1');
      localStorage.setItem('unrelated-preference','keep');
      await rs.configure(entries,new Set(entries.map(e=>e.workflowId)));
      const namespace=rs.namespace; const count=rs.status().count;
      await rs.configure(entries,new Set(entries.map(e=>e.workflowId)));
      if(rs.status().count!==count || !rs.isRead(a) || !rs.isRead(b)) throw Error('migration:'+JSON.stringify({count,after:rs.status().count,a:rs.isRead(a),b:rs.isRead(b),records:rs.data.legacy}));
      if(rs.data.outbox.length || !rs.data.legacy.some(x=>x.malformed)) throw Error('migration queue');
      return {namespace,count,a:a.key,b:b.key,backups:Object.keys(localStorage).filter(k=>k.startsWith(prefix))};
    }""")
    page.evaluate("""async()=>{
      const entries=rs.entries.filter(e=>!rs.isRead(e)); window.bulkEntries=entries.slice(0,3);
      await rs.bulk(bulkEntries); if(!rs.pending || rs.data.outbox.length) throw Error('bulk not deferred');
      await rs.mark(bulkEntries[0]); await rs.undo();
      if(!rs.isRead(bulkEntries[0]) || rs.isRead(bulkEntries[1])) throw Error('explicit read lost');
      await rs.bulk(bulkEntries.slice(1));
    }""")
    deadline = page.evaluate("rs.pending.deadline_wall")
    page.reload()
    load_after_reload(page)
    assert page.evaluate("rs.pending.deadline_wall") == deadline
    second = context.new_page()
    load(second, base)
    second.evaluate(
        "async()=>{const batch=rs.pending; await rs.mark(rs.entries.find(e=>e.workflowId===batch.keys[0].feed_id && e.guid===batch.keys[0].guid));}"
    )
    page.wait_for_function("() => rs.data.read_state.some(r=>r.guid===rs.pending?.keys[0].guid)")
    page.evaluate("async()=>{window.preserved=rs.pending.keys[0]; await rs.undo();}")
    assert page.evaluate("rs.data.read_state.some(r=>r.guid===preserved.guid)")
    assert page.evaluate("localStorage.getItem('unrelated-preference')") == "keep"
    second.close()
    page.evaluate("async()=>{await rs.bulk(rs.entries.filter(e=>!rs.isRead(e)).slice(0,2));}")
    page.wait_for_function("() => !rs.pending", timeout=7500)
    before = page.evaluate("rs.status().count")
    page.reload()
    load_after_reload(page)
    assert page.evaluate("rs.status().count") == before
    return {
        "migration": migrated,
        "bulkReloadDeadline": True,
        "bulkReal6s": True,
        "undoPreservesExplicitAndOtherTab": True,
        "legacyBackupUntouched": True,
    }


def load_after_reload(page):
    page.evaluate(
        f"async()=>{{window.rs=(await import('{MODULE}')).readState; window.ident=await import('/reader/assets/identity.js?v={VERSION}'); await rs.ready;}}"
    )
    if page.locator("#refresh").count():
        expect(page.locator("#refresh")).to_be_enabled()


def sync_contract(browser, base, output):
    context = browser.new_context(ignore_https_errors=True, service_workers="block")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    load(page, base)
    page.evaluate(
        "async()=>{window.syncGuest={...rs.entries[0],guid:'sync-fixture:'+crypto.randomUUID()};await rs.mark(syncGuest);}"
    )
    guest = page.evaluate("syncGuest.guid")
    posts = []
    page.on(
        "request",
        lambda r: (
            posts.append(r.post_data_json)
            if r.url.endswith("/read-state/operations") and r.method == "POST"
            else None
        ),
    )
    login(page, base)
    expect(page.locator(".read-merge-dialog")).to_be_visible()
    assert not posts, posts
    page.screenshot(path=str(output / "first-merge-desktop.png"))
    page.get_by_role("button", name="仅使用账号记录", exact=True).click()
    page.wait_for_function("() => !!rs.subject && !rs.pendingSubject")
    subject = page.evaluate("rs.subject")
    assert page.evaluate(
        "g=>!rs.data.read_state.some(r=>r.namespace===rs.namespace && r.guid===g)", guest
    )
    page.goto(base + "/reader/settings/preferences")
    load_after_reload_preferences(page)
    load_after_reload(page)
    page.get_by_role("button", name="合并此浏览器记录", exact=True).click()
    expect(page.locator(".read-merge-dialog")).to_be_visible()
    page.get_by_role("button", name="合并并同步", exact=True).click()
    page.wait_for_function(
        "() => rs.data.outbox.length===0 && rs.data.read_state.some(r=>r.claimedBy)"
    )
    assert page.evaluate(
        "g=>rs.data.read_state.some(r=>r.namespace===rs.namespace && r.guid===g)", guest
    )
    load(page, base)
    offline_item = page.evaluate("""()=>{const e=rs.entries.find(item=>!rs.isRead(item));
      return e && {workflowId:e.workflowId,guid:e.guid,link:e.link,title:e.title,published:e.published,view:e.view};}""")
    assert offline_item, "fixture must provide an unread item for offline replay"
    load(page, base, "/reader/settings/preferences")
    page.wait_for_timeout(300)
    context.set_offline(True)
    page.evaluate("async entry=>{window.offlineItem=entry; await rs.mark(offlineItem);}", offline_item)
    assert page.evaluate("rs.status().pending") > 0
    offline_guid = page.evaluate("offlineItem.guid")
    offline_state = page.evaluate(
        "rs.data.outbox.filter(r=>r.namespace===rs.namespace).map(r=>r.op_id)"
    )
    expect(page.locator(".read-sync-status")).to_contain_text("离线")
    page.screenshot(path=str(output / "offline-preferences-desktop.png"))
    context.set_offline(False)
    page.goto(base + "/reader")
    load_after_reload(page)
    page.wait_for_function("() => !!rs.subject && rs.status().pending===0")
    assert any(op["op_id"] in offline_state for batch in posts for op in batch["operations"])
    device2 = browser.new_context(ignore_https_errors=True, service_workers="block")
    two = device2.new_page()
    login(two, base)
    two.wait_for_function("() => !!rs.subject")
    assert two.evaluate(
        "g=>rs.data.read_state.some(r=>r.namespace===rs.namespace && r.guid===g)", offline_guid
    )
    device2.set_offline(True)
    two.evaluate(
        "async()=>{window.remote=rs.entries.find(e=>!rs.isRead(e));await rs.mark(remote);}"
    )
    remote_guid = two.evaluate("remote.guid")
    page.evaluate("async()=>{await rs.mark(rs.entries.find(e=>!rs.isRead(e)));}")
    page.wait_for_function("() => rs.status().pending===0")
    device2.set_offline(False)
    two.evaluate("rs.wake(true)")
    two.wait_for_function("() => rs.status().pending===0")
    page.evaluate("rs.wake(true)")
    page.wait_for_function(
        "g=>rs.data.read_state.some(r=>r.namespace===rs.namespace && r.guid===g)", arg=remote_guid
    )

    # 429 backoff respects a floor, including an explicit focus/retry.
    def limited(route):
        route.fulfill(status=429, headers={"Retry-After": "2"}, json={"code": "rate_limited"})

    page.route("**/reader/api/read-state/operations", limited)
    page.evaluate("async()=>{await rs.mark(rs.entries.find(e=>!rs.isRead(e)));rs.wake(true);}")
    page.wait_for_function("() => rs.error==='rate_limited'")
    retry_count = len(posts)
    page.evaluate("rs.wake(true)")
    page.wait_for_timeout(400)
    assert len(posts) == retry_count
    page.unroute("**/reader/api/read-state/operations", limited)
    page.wait_for_function("() => rs.status().pending===0", timeout=8000)

    # A permanent rejection stays visible; a user retry can recover after access is fixed.
    def rejected(route):
        operations = route.request.post_data_json["operations"]
        route.fulfill(
            json={
                "results": [
                    {"op_id": op["op_id"], "status": "rejected", "code": "feed_forbidden"}
                    for op in operations
                ],
                "server_watermark": 0,
            }
        )

    page.route("**/reader/api/read-state/operations", rejected)
    page.evaluate("async()=>{await rs.mark(rs.entries.find(e=>!rs.isRead(e)));rs.wake(true);}")
    page.wait_for_function("() => rs.status().failed>0")
    rejected_ids = page.evaluate("rs.data.outbox.filter(r=>r.status==='failed').map(r=>r.op_id)")
    page.unroute("**/reader/api/read-state/operations", rejected)
    page.evaluate("rs.retry()")
    page.wait_for_function("() => rs.status().failed===0 && rs.status().pending===0")
    assert all(op["op_id"] not in rejected_ids for op in posts[-1]["operations"])
    # Active expiration holds account view and queues, explicit logout starts empty guest.
    page.evaluate("async()=>{ident.expire();await rs.mark(rs.entries.find(e=>!rs.isRead(e)));}")
    assert page.evaluate("rs.subject") == subject and page.evaluate("rs.status().expired")
    pending_ids = page.evaluate(
        "rs.data.outbox.filter(r=>r.namespace===rs.namespace).map(r=>r.op_id)"
    )
    assert page.request.post(base + "/reader/api/auth/logout", headers={"Origin": base}).ok
    page.evaluate("async()=>{await ident.identityChanged(true);}")
    page.wait_for_function("() => !rs.subject && !rs.pendingSubject")
    assert page.evaluate("rs.status().count") == 0
    login(page, base, "other")
    page.wait_for_function("() => !!rs.subject && !rs.pendingSubject")
    assert page.evaluate("rs.subject") != subject
    assert page.evaluate("rs.status().count") == 0
    assert page.evaluate(
        "ids=>ids.every(id=>rs.data.outbox.some(r=>r.op_id===id && r.namespace!==rs.namespace))",
        pending_ids,
    )
    assert not errors, errors
    device2.close()
    context.close()
    return {
        "noImplicitUpload": True,
        "explicitLaterMerge": True,
        "offlineReloadReplay": True,
        "twoDeviceUnion": True,
        "retryAfter": True,
        "rejectedRetryRecovers": True,
        "expiredQueueRetained": True,
        "logoutAndAccountIsolation": True,
        "javascript_errors": errors,
    }


def scroll_contract(browser, base, output):
    results = []
    for width in (1440, 390):
        for mode in ("open", "scroll_past", "scroll_center"):
            context = browser.new_context(
                ignore_https_errors=True,
                service_workers="block",
                viewport={"width": width, "height": 1000 if width == 1440 else 844},
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            load(page, base)
            page.evaluate("m=>rs.setMode(m)", mode)
            page.wait_for_timeout(700)
            assert page.evaluate("rs.status().count") == 0
            # Programmatic restoration never starts a scroll segment.
            page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=250")
            page.wait_for_timeout(500)
            assert page.evaluate("rs.status().count") == 0
            box = page.locator("#timeline-scroll").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.8, box["y"] + box["height"] * 0.8)
            for _ in range(14):
                page.mouse.wheel(0, 80)
                page.wait_for_timeout(420)
            count = page.evaluate("rs.status().count")
            if mode == "open":
                assert count == 0
            else:
                assert count > 0, (width, mode)
            page.screenshot(path=str(output / f"list-{width}-{mode}.png"))
            # Backwards scrolling cannot undo canonical reads or add more.
            for _ in range(3):
                page.mouse.wheel(0, -100)
                page.wait_for_timeout(450)
            assert page.evaluate("rs.status().count") == count
            # Bulk pauses automatic work, including continued trusted scrolling.
            page.evaluate(
                "async()=>{await rs.bulk(rs.entries.filter(e=>e.view==='article' && !rs.isRead(e)).slice(0,2));}"
            )
            canonical = page.evaluate("rs.reads.size")
            for _ in range(2):
                page.mouse.wheel(0, 100)
                page.wait_for_timeout(400)
            assert page.evaluate("rs.reads.size") == canonical
            page.evaluate("async()=>{await rs.undo();}")
            assert not errors, errors
            results.append(
                {
                    "width": width,
                    "mode": mode,
                    "count": count,
                    "noRetroactiveRestore": True,
                    "noUpwardMarks": True,
                    "bulkPause": True,
                    "errors": errors,
                }
            )
            context.close()
    return results


def mobile_merge(browser, base, output):
    context = browser.new_context(
        ignore_https_errors=True,
        service_workers="block",
        viewport={"width": 390, "height": 844},
        color_scheme="dark",
    )
    page = context.new_page()
    load(page, base)
    page.evaluate(
        "async()=>{await rs.mark({...rs.entries[0],guid:'mobile-merge:'+crypto.randomUUID()});}"
    )
    login(page, base)
    expect(page.locator(".read-merge-dialog")).to_be_visible()
    page.screenshot(path=str(output / "first-merge-mobile-dark.png"))
    assert page.locator(".read-merge-dialog").evaluate(
        "e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth"
    )
    page.get_by_role("button", name="返回公开阅读", exact=True).click()
    assert page.evaluate("!rs.subject && !rs.pendingSubject")
    context.close()
    return {"mobileMergeNoOverflow": True, "cancelKeepsGuest": True}


def failure_contract(browser, base):
    context = browser.new_context(ignore_https_errors=True, service_workers="block")
    context.add_init_script(
        "Object.defineProperty(window,'indexedDB',{value:{open(){throw Error('fixture denied')}}});"
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    load(page, base)
    assert not page.evaluate("rs.status().persistent")
    page.evaluate("async()=>{await rs.mark(rs.entries[0]);}")
    assert page.evaluate("rs.isRead(rs.entries[0])")
    assert page.locator("#read-sync-note").inner_text().startswith("记录仅暂存")
    assert not errors, errors
    context.close()
    return {"sessionFallbackVisible": True, "noFalseSync": True, "errors": errors}


def ui_contract(browser, base, output):
    results = []
    for width in (1440, 390, 320):
        for theme in ("light", "dark"):
            context = browser.new_context(
                ignore_https_errors=True,
                viewport={"width": width, "height": 1000 if width == 1440 else 844},
                color_scheme=theme,
                service_workers="block",
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            load(page, base, "/reader/settings/preferences")
            expect(page.locator('[name="read-mode"]')).to_have_count(3)
            expect(page.locator('#settings-root[data-tab="account"]')).to_be_visible()
            expect(page.locator(".settings-topbar")).to_be_visible()
            expect(page.locator(".settings-nav-link[data-tab]")).to_have_count(5)
            expect(page.locator('.settings-nav-link[data-tab="account"]')).to_have_attribute("aria-current", "page")
            page.locator('[name="read-mode"][value="scroll_center"]').check()
            page.reload()
            load_after_reload_preferences(page)
            expect(page.locator('[name="read-mode"][value="scroll_center"]')).to_be_checked()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator("#settings-root").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            page.screenshot(path=str(output / f"preferences-{width}-{theme}.png"))
            if width < 960:
                page.get_by_role("button", name="设置分区", exact=True).click()
            page.locator('a[data-tab="subscriptions"]').click()
            expect(page.locator('[name="read-mode"]')).to_have_count(0)
            page.goto(base + "/reader/settings/preferences")
            expect(page.locator('[name="read-mode"][value="scroll_center"]')).to_be_checked()
            assert not errors, errors
            results.append(
                {
                    "width": width,
                    "theme": theme,
                    "settingsShellPreserved": True,
                    "publicPreferences": True,
                    "modePersists": True,
                    "errors": errors,
                }
            )
            context.close()
    return results


def load_after_reload_preferences(page):
    expect(page.locator('[name="read-mode"]')).to_have_count(3)


def main(base, output):
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        results = {"chromium": browser.version, "ui": ui_contract(browser, base, output)}
        context = browser.new_context(ignore_https_errors=True, service_workers="block")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        load(page, base)
        results["scroll"] = scroll_contract(browser, base, output)
        results["sampler"] = sampler(page)
        results["local"] = local_contract(page, context, base)
        results["sync"] = sync_contract(browser, base, output)
        results["failure"] = failure_contract(browser, base)
        results["mobileMerge"] = mobile_merge(browser, base, output)
        assert not errors, errors
        results["errors"] = errors
        context.close()
        browser.close()
    (output / "read-state-results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2)
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    main(args.base.rstrip("/"), args.artifacts)
