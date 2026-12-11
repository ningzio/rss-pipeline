"""Continuity A and T-149 chrome behavior in real Chromium.

Use an isolated reader_views_fixture server, never production. Evidence belongs
outside the repository. --design-source optionally compares the approved HTML
frames with the same synthetic content, without introducing a product API.

Run with Playwright's Python environment, --base-url http://127.0.0.1:8153
--artifacts <task-output-dir> [--design-source <T-149/source/A>].
"""

import argparse
import base64
import hashlib
import html
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261210.002"


def chrome_state(page):
    return page.evaluate("""() => {
      const bar = document.querySelector('#reader-bar');
      const matrix = new DOMMatrixReadOnly(getComputedStyle(bar).transform);
      return {p: -matrix.m42 / bar.offsetHeight, opacity: Number(bar.style.opacity),
        inert: bar.inert, hidden: bar.getAttribute('aria-hidden'),
        y: document.querySelector('#article-view').scrollTop};
    }""")


def geometry(page):
    return page.evaluate("""() => {
      const s = document.querySelector('#article-view');
      const box = e => { const r=e.getBoundingClientRect();
        return {x:r.x, y:r.y+s.scrollTop, width:r.width, height:r.height}; };
      return {article:box(s.querySelector('article')), prose:box(s.querySelector('.prose')),
        first:box(s.querySelector('.prose p')), height:s.scrollHeight, viewport:s.clientHeight};
    }""")


def read(page, base, index=5):
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(25)
    page.locator(".entry").nth(index).click()
    expect(page.locator("#reader-layer")).to_have_class(re.compile("continuity-reader"))
    expect(page.locator("#reader-loading")).to_be_hidden()
    page.wait_for_timeout(250)


def wheel(page, delta):
    page.mouse.move(page.viewport_size["width"] / 2, page.viewport_size["height"] / 2)
    page.mouse.wheel(0, delta)


def actual_scroll(page, delta, wait=20):
    page.locator("#article-view").evaluate("(e, dy) => e.scrollTop += dy", delta)
    page.wait_for_timeout(wait)


def small_reverse_inputs(page, scroller, chrome):
    """Probe trusted small wheel inputs after a measured, long-scroll baseline.

    Sample computed chrome styles each frame, including the 300ms deadline;
    screenshots and Playwright's retrying assertions cannot establish timing.
    The same probe covers the list header and the reading bar.
    """
    def state():
        return page.evaluate("""([scroller,chrome]) => {
          const s=document.querySelector(scroller),h=document.querySelector(chrome),c=getComputedStyle(h);
          return {y:s.scrollTop,max:s.scrollHeight-s.clientHeight,opacity:Number(c.opacity),
            transform:c.transform,translateY:new DOMMatrixReadOnly(c.transform).m42,
            inert:h.inert,hidden:h.getAttribute('aria-hidden')};
        }""", [scroller, chrome])

    def baseline(depth):
        page.keyboard.press("Tab")
        page.locator(scroller).evaluate("e=>{e.focus({preventScroll:true});e.scrollTop=0}")
        page.wait_for_timeout(40)
        assert state()["max"] > 1200, state()
        page.mouse.move(page.viewport_size["width"]/2, page.viewport_size["height"]*.7)
        for _ in range(depth//40):
            page.mouse.wheel(0, 40)
            page.wait_for_timeout(24)
        page.wait_for_timeout(240)
        before = state()
        assert abs(before["y"]-depth) <= 1, before
        assert before["opacity"] == 0 and before["translateY"] < 0 and before["inert"], before
        return before

    def start_probe():
        page.evaluate("""([scroller,chrome]) => {
          const s=document.querySelector(scroller),h=document.querySelector(chrome);
          const probe=window.smallReverseProbe={frames:[],inputs:[]};
          probe.input=e=>probe.inputs.push({t:performance.now(),trusted:e.isTrusted,delta:e.deltaY});
          s.addEventListener('wheel',probe.input,{passive:true});
          function sample(t) {
            const c=getComputedStyle(h);
            probe.frames.push({t,y:s.scrollTop,opacity:Number(c.opacity),
              translateY:new DOMMatrixReadOnly(c.transform).m42,inert:h.inert});
            probe.frame=requestAnimationFrame(sample);
          }
          probe.frame=requestAnimationFrame(sample);
        }""", [scroller, chrome])

    def stop_probe():
        return page.evaluate("""scroller => {
          const p=window.smallReverseProbe;
          cancelAnimationFrame(p.frame);
          document.querySelector(scroller).removeEventListener('wheel',p.input);
          return {inputs:p.inputs,frames:p.frames};
        }""", scroller)

    results = {}
    for depth in (120, 800):
        for label, deltas in (("notch", [-32]), ("trackpad", [-8]*4)):
            before = baseline(depth)
            start_probe()
            for index, delta in enumerate(deltas):
                if index:
                    page.wait_for_timeout(8)
                page.mouse.wheel(0, delta)
            page.wait_for_timeout(300)
            after = state()
            probe = stop_probe()
            assert len(probe["inputs"]) == len(deltas) and all(i["trusted"] for i in probe["inputs"]), probe
            assert abs(before["y"]-after["y"]-32) <= 1, (before, after)
            assert after["opacity"] == 1 and after["translateY"] == 0 and not after["inert"], after
            visible = next((f for f in probe["frames"] if f["opacity"] == 1
                            and f["translateY"] == 0 and not f["inert"]), None)
            assert visible is not None, probe
            first = probe["inputs"][0]["t"]
            last = probe["inputs"][-1]["t"]
            assert visible["t"]-first <= 300, probe
            results[f"{depth}-{label}"] = {"before":before,"after":after,
                "reveal_ms_from_first_input":visible["t"]-first,
                "reveal_ms_from_last_input":visible["t"]-last,**probe}

    # Alternating small directions and a tiny rollback during a longer downward
    # run must stay hidden in every rendered frame, not just at the endpoint.
    for label, deltas in (("alternating", [-16,16]*10), ("downward-with-rollback", [40,40,-4,40]*5)):
        before = baseline(800)
        start_probe()
        for delta in deltas:
            page.mouse.wheel(0, delta)
            page.wait_for_timeout(24)
        page.wait_for_timeout(240)
        after = state()
        probe = stop_probe()
        assert abs(after["y"]-before["y"]-sum(deltas)) <= 1, (before, after)
        assert probe["frames"] and all(f["opacity"] == 0 and f["translateY"] < 0
                                       and f["inert"] for f in probe["frames"]), probe
        results[label] = {"before":before,"after":after,**probe}
    return results


def motion_screenshot(page, session, path):
    """Pause the real JS frame with DevTools so screenshot encoding cannot skip a state."""
    paused = []
    session.on("Debugger.paused", lambda event: paused.append(event))
    session.send("Runtime.evaluate", {"expression": "setTimeout(() => { debugger; }, 0)"})
    for _ in range(100):
        if paused:
            break
        page.wait_for_timeout(5)
    assert paused, "DevTools did not pause the screenshot frame"
    try:
        state = session.send("Debugger.evaluateOnCallFrame", {
            "callFrameId": paused[0]["callFrames"][0]["callFrameId"],
            "expression": "(() => { const b=document.querySelector('#reader-bar'); return {p:-new DOMMatrixReadOnly(getComputedStyle(b).transform).m42/b.offsetHeight,opacity:Number(b.style.opacity)}; })()",
            "returnByValue": True,
        })["result"]["value"]
        assert 0 < state["p"] < 1, state
        shot = session.send("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        path.write_bytes(base64.b64decode(shot["data"]))
        return state
    finally:
        session.send("Debugger.resume")


def unit_contract(page):
    """Temporal/boundary cases require precise subpixel samples, beyond wheel resolution."""
    return page.evaluate("""async version => {
      const {ChromeIntent: Intent, chromeOpacity} = await import('/reader/assets/reader-continuity.js?v='+version);
      const passed = [], check = (name, ok) => { if (!ok) throw Error(name); passed.push(name); };
      for (const mobile of [false,true]) {
        const name = mobile ? 'mobile: ' : 'desktop: ';
        const down = mobile ? 18:24, up=mobile ? 8:10, travel=mobile ? 48:64;
        let m=new Intent(mobile); m.rebase(160,0);
        check(name+'first sample cannot hide', m.sample(160+down-1,2000,20)===0);
        check(name+'threshold does not count toward travel', m.sample(160+down,2000,40)===0);
        check(name+'remaining travel follows immediately', Math.abs(m.sample(160+down+12,2000,60)-12/travel)<1e-8);
        m=new Intent(mobile); m.p=1; m.rebase(800,0);
        check(name+'single trusted 32px reverse sample starts reveal',
          m.sample(768,2000,20,{fresh:true})<1&&m.activeDir===-1);
        m=new Intent(mobile); m.p=1; m.rebase(800,0);
        check(name+'single untrusted 32px reverse sample stays pending',
          m.sample(768,2000,20)===1&&m.activeDir===0);
        m=new Intent(mobile); m.p=1; m.rebase(800,0);
        for(let i=1;i<=8;i++)m.sample(800-i*4,2000,i*20,{fresh:true});
        check(name+'small sustained reverse samples establish intent',m.p<1&&m.activeDir===-1);
        m=new Intent(mobile); m.p=1; m.rebase(800,0);
        for(let i=0;i<30;i++)m.sample(800-(i%2?0:4),2000,(i+1)*20,{fresh:true});
        check(name+'trusted alternating 4px samples stay hidden',m.p===1);
        m=new Intent(mobile); m.rebase(160,0);
        check(name+'untrusted large jump needs continuity', m.sample(500,2000,20)===0);
        check(name+'two samples must span 16ms',m.sample(510,2000,28)===0);
        check(name+'single frame cap',m.sample(520,2000,40)===.45);
        m=new Intent(mobile); m.rebase(160,0);
        check(name+'trusted fling still capped',m.sample(500,2000,20,{fresh:true})===.45);
        m.p=1;m.rebase(500,100);
        for(let i=0;i<30;i++){m.sample(500+(i%2?2:0),2000,120+i*20);}
        check(name+'30 tail reversals stay hidden',m.p===1);
        m.rebase(500,800);m.sample(500-up+1,2000,820);
        check(name+'reverse threshold',m.p===1);
        m.sample(500-up-8,2000,840);
        check(name+'reverse resumes current progress',m.p<1&&m.p>.5);
        m.p=1;m.rebase(500,900);
        for(let i=0;i<30;i++)m.sample(500+(i%2?.3:0),2000,920+i*20);
        check(name+'subpixel deadband',m.p===1&&m.samples===0);
        m.p=.7;m.rebase(1900,1600);m.sample(2001,2000,1620);
        check(name+'raw overscroll locks boundary',m.boundary&&m.p===.7);
        m.sample(1980,2000,1640);m.sample(1950,2000,1660);
        check(name+'old momentum cannot unlock',m.boundary&&m.p===.7);
        m.input();m.sample(1940,2000,1680);
        check(name+'new input needs 24px inward travel',m.boundary);
        m.sample(1925,2000,1700);
        check(name+'release establishes baseline',!m.boundary&&m.p===.7&&m.activeDir===0);
        m.sample(1920,2000,1720);m.sample(1900,2000,1740);
        check(name+'new direction after boundary',m.p<.7);
        m.p=.6;m.rebase(1900,1800);m.sample(1999,2000,1820);
        check(name+'bottom 2px freezes progress',m.boundary&&m.p===.6);
        m.sample(-2,2000,1840);check(name+'top rubber band reveals',m.p===0&&m.boundary);
        m.p=.8;m.sample(20,2000,1860);check(name+'top 24px forces visible',m.p===0);
        m.p=.8;m.sample(160,2000,1880,{locked:true});check(name+'protected content reveals',m.p===0);
        m=new Intent(mobile);m.rebase(0,0);m.sample(mobile?70:90,2000,20,{fresh:true});
        check(name+'top protection before 84/96px',m.p===0);
      }
      check('opacity endpoints',chromeOpacity(0)===1&&chromeOpacity(1)===0);
      check('p=.5 opacity 0.432',Math.abs(chromeOpacity(.5)-.4319973530433977)<.002);
      return passed;
    }""", VERSION)


def capture_motion(page, out, label):
    """Capture actual controller states; no product debug API or forced chrome styles."""
    page.locator("#article-view").evaluate("e => e.scrollTop = 160")
    page.wait_for_timeout(1100)
    page.keyboard.press("Tab")  # synchronous reveal before the browser moves focus
    page.locator("#article-view").evaluate("e => {e.focus({preventScroll:true});e.scrollTop=160}")
    page.wait_for_timeout(30)
    page.mouse.move(200 if page.viewport_size["width"] > 767 else 120, 500)
    page.screenshot(path=str(out / f"{label}-chrome-01-visible.png"))
    session = page.context.new_cdp_session(page)
    session.send("Debugger.enable")
    before = geometry(page)
    page.evaluate("""() => {
      window.__chromeMutations=[];window.__chromeShifts=[];
      window.__chromeObserver=new MutationObserver(rs => {
        for(const r of rs) if(r.attributeName==='style') window.__chromeMutations.push({id:r.target.id,style:r.target.getAttribute('style')});
      });
      window.__chromeObserver.observe(document.querySelector('#reader-layer'),{subtree:true,attributes:true,attributeFilter:['style']});
      window.__shiftObserver=new PerformanceObserver(l => window.__chromeShifts.push(...l.getEntries().map(e=>e.value)));
      window.__shiftObserver.observe({type:'layout-shift'});
    }""")
    # A real trusted wheel clears keyboard mode. Its actual scrollTop enters the model.
    wheel(page, 100)
    page.wait_for_function("() => Number(document.querySelector('#reader-bar').style.opacity)<1")
    hiding = chrome_state(page)
    assert 0 < hiding["p"] < 1 and hiding["inert"], hiding
    hiding_capture = motion_screenshot(page, session, out / f"{label}-chrome-02-hiding.png")
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    hidden = chrome_state(page)
    assert hidden["p"] == 1 and hidden["inert"] and hidden["hidden"] == "true", hidden
    expect(page.locator("#reader-tools")).to_have_css("opacity", "0")
    expect(page.locator("#reader-tools")).to_have_attribute("inert", "")
    page.screenshot(path=str(out / f"{label}-chrome-03-hidden.png"))
    assert geometry(page) == before, (before, geometry(page))
    # Small alternating tail displacements never satisfy a direction run.
    y = hidden["y"]
    for dy in [-2, 2] * 15:
        actual_scroll(page, dy)
    assert chrome_state(page)["p"] == 1
    wheel(page, -7)
    page.wait_for_timeout(20)
    actual_scroll(page, -17 if page.viewport_size["width"] < 768 else -23, 20)
    revealing = chrome_state(page)
    assert 0 < revealing["p"] < 1 and revealing["inert"], revealing
    revealing_capture = motion_screenshot(page, session, out / f"{label}-chrome-04-revealing.png")
    session.detach()
    page.wait_for_function("() => document.querySelector('#reader-bar').style.transform==='translate3d(0px, 0%, 0px)'")
    assert chrome_state(page)["p"] == 0
    expect(page.locator("#reader-tools")).to_have_css("opacity", "1")
    expect(page.locator("#reader-tools")).not_to_have_attribute("inert", "")
    assert geometry(page) == before
    # Every scroll-linked style write belongs to a chrome region and uses only these properties.
    evidence = page.evaluate("""() => {
      window.__chromeObserver.disconnect();window.__shiftObserver.disconnect();
      return {mutations:window.__chromeMutations,shifts:window.__chromeShifts};
    }""")
    for mutation in evidence["mutations"]:
        assert mutation["id"] in ("reader-bar", "reader-tools"), mutation
        names = re.findall(r"(?:^|;)\s*([\w-]+):", mutation["style"])
        assert set(names) <= {"transform", "opacity"}, mutation
    assert sum(evidence["shifts"]) == 0, evidence["shifts"]
    assert y >= 200
    return {"visible": {"p": 0}, "hiding": hiding, "hidden": hidden, "revealing": revealing,
            "geometry_unchanged": before, "style_writes": len(evidence["mutations"]),
            "cls": sum(evidence["shifts"]), "tail_reversals": 30,
            "frozen_screenshot_states": {"hiding": hiding_capture, "revealing": revealing_capture}}


def reader_entry_points(page, out, label):
    """The same corner tools are directly available on desktop and phone."""
    expect(page.locator("#listen-article, #reader-ai-slot, #article-audio-state")).to_have_count(0)
    expect(page.locator("#reader-bottom, #reader-tools-toggle, #article-tail, [data-adjacent]")).to_have_count(0)
    tools = page.locator("#reader-tools")
    assert tools.evaluate("e => [...e.children].map(n => n.id)") == [
        "share-article", "reader-ai", "original-link", "back-to-top",
    ]
    expect(page.locator("#back-to-top")).to_be_hidden()
    for name in ("分享文章", "AI 助手", "阅读原文"):
        expect(tools.get_by_role("link" if name == "阅读原文" else "button", name=name)).to_be_visible()
    page.screenshot(path=str(out / f"{label}-reader-tools.png"))
    page.keyboard.press("Tab")
    page.locator("#article-view").evaluate("e => e.scrollTop = e.scrollHeight")
    expect(page.locator("#back-to-top")).to_be_visible()
    expect(page.locator("#reader-layer")).not_to_contain_text("朗读当前正文")
    expect(page.locator("#reader-layer").get_by_role("button", name="听这篇文章")).to_have_count(0)
    page.screenshot(path=str(out / f"{label}-article-end.png"))
    # Share and original retain their existing destinations and behavior.
    title = page.locator("#article-title").text_content()
    original = page.locator("#original-link").get_attribute("href")
    page.evaluate("Object.defineProperty(navigator,'share',{configurable:true,value:async data=>{window.sharedArticle=data}})")
    page.locator("#share-article").click()
    expect(page.locator("#share-article")).to_be_enabled()
    assert page.evaluate("window.sharedArticle") == {"title": title, "url": original}
    assert page.locator("#original-link").get_attribute("target") == "_blank"
    assert "noopener" in page.locator("#original-link").get_attribute("rel")
    page.locator("#article-view").evaluate("e => {e.focus({preventScroll:true});e.scrollTop=0}")
    page.wait_for_timeout(250)
    return {"removed_listen_ai_narration_dock_and_adjacent": True, "share_payload": True}


def behavior(page, base, out, label):
    width = page.viewport_size["width"]
    read(page, base)
    reverse_inputs = small_reverse_inputs(page, "#article-view", "#reader-bar")
    page.locator("#article-view").evaluate("e=>e.scrollTop=0")
    page.wait_for_timeout(30)
    entry_points = reader_entry_points(page, out, label)
    states = capture_motion(page, out, label)
    states["entry_points"] = entry_points
    states["small_reverse_inputs"] = reverse_inputs
    # Programmatic top, pinning, escape, keyboard and viewport baselines.
    page.keyboard.press("Tab")
    page.locator("#article-view").evaluate("e => e.scrollTop=e.clientHeight+120")
    expect(page.locator("#back-to-top")).to_be_visible()
    page.locator("#back-to-top").click()
    page.wait_for_function("() => document.querySelector('#article-view').scrollTop===0")
    assert chrome_state(page)["p"] == 0
    pin = page.locator(".reader-pin")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    page.locator("#article-view").evaluate("e => e.focus({preventScroll:true})")
    wheel(page, 600)
    page.wait_for_timeout(300)
    assert chrome_state(page)["p"] == 0
    page.keyboard.press("Escape")
    expect(pin).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#reader-layer")).to_be_visible()
    actual_scroll(page, 200, 20)
    wheel(page, 150)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    page.keyboard.press("Tab")
    assert chrome_state(page)["p"] == 0
    page.locator("#article-view").evaluate("e => {e.focus({preventScroll:true});e.scrollTop=400}")
    page.wait_for_timeout(30)
    wheel(page, 150)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    old = page.viewport_size
    page.set_viewport_size({"width": old["width"], "height": old["height"] - 90})
    page.wait_for_timeout(250)
    assert chrome_state(page)["p"] == 0
    page.set_viewport_size(old)
    page.wait_for_timeout(250)
    # Removed adjacent controls stay absent while the article owns the scroll.
    wheel(page, 150)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    expect(page.locator("#article-tail, [data-adjacent]")).to_have_count(0)
    page.keyboard.press("Tab")
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    page.locator("#timeline-scroll").evaluate("e => e.scrollTop=0")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    page.locator("#continuity-source-back").click()
    expect(page.locator("#continuity-source-index")).to_be_hidden()
    page.go_forward()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    page.locator("#continuity-source-search").fill("小众")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    page.locator(".continuity-source-row").click()
    expect(page.locator(".entry")).to_have_count(18)
    expect(page.locator("#timeline-title")).to_have_text("小众软件")
    page.locator('[data-read-filter="unread"]').click()
    count = page.locator(".entry:visible").count()
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-toast")).to_be_visible()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    expect(page.locator("#empty-title")).to_have_text("未读已经读完")
    expect(page.locator(".entry:visible")).to_have_count(0)
    page.locator("#undo-read").click()
    expect(page.locator("#unread-summary")).to_have_text(f"{count} 篇未读")
    expect(page.locator(".entry:visible")).to_have_count(count)
    # All six entries share Continuity after the T-160 media extension.
    if width < 768:
        page.locator("#continuity-views").click()
        page.locator('#view-bottom [data-view="podcast"]').click()
    else:
        page.locator('#view-rail [data-view="podcast"]').click()
    assert page.locator("body").evaluate("e=>e.classList.contains('continuity')")
    expect(page.locator("#podcast-filters")).to_be_visible()
    nav = "#view-bottom" if width < 768 else "#view-rail"
    if width < 768:
        page.locator("#continuity-views").click()
    page.locator(nav+' [data-view="article"]').click()
    expect(page.locator("body")).to_have_class(re.compile("continuity"))
    page.locator('[data-read-filter="all"]').click()
    page.locator(".entry").nth(5).click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("#article-view").evaluate("e => e.focus({preventScroll:true})")
    wheel(page, 600)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_function("() => document.querySelector('#reader-bar').style.opacity==='1'")
    assert chrome_state(page)["opacity"] == 1
    wheel(page, 150)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    assert chrome_state(page)["p"] == 0  # reduced motion cancels all translation
    page.keyboard.press("Tab")
    assert chrome_state(page)["opacity"] == 1
    return states


def history_and_edges(page, base):
    """Read state, navigation depth and list anchors survive the new presentation."""
    read(page, base)
    first_url = page.url
    assert "/reader/feeds/" in first_url and "/entries/" in first_url
    page.keyboard.press("Tab")
    page.locator("#article-view").evaluate("e => e.scrollTop=300")
    page.wait_for_function("() => history.state.readTop===300")
    mobile = page.viewport_size["width"] < 768
    if mobile:
        page.locator("#back-to-list").click()
        expect(page.locator("#reader-layer")).to_be_hidden()
        page.go_forward()
        expect(page).to_have_url(first_url)
        expect(page.locator("#article-view")).to_have_js_property("scrollTop", 300)
        page.locator("#back-to-list").click()
        page.locator(".entry").nth(6).click()
    else:
        page.keyboard.press("j")
    second_url = page.url
    assert first_url != second_url
    page.locator("#article-view").evaluate("e => e.scrollTop=450")
    page.wait_for_function("() => history.state.readTop===450")
    page.go_back()
    if mobile:
        expect(page.locator("#reader-layer")).to_be_hidden()
    else:
        expect(page).to_have_url(first_url)
        expect(page.locator("#article-view")).to_have_js_property("scrollTop", 300)
    page.go_forward()
    expect(page).to_have_url(second_url)
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", 450)
    page.reload()
    expect(page.locator("#article-title")).to_have_text(re.compile("阅读验证"))
    expect(page.locator("#article-view")).to_have_js_property("scrollTop", 450)
    assert not page.locator('[data-reader-pin][aria-pressed="true"]').count()
    page.keyboard.press("Tab")
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    # Reload restores the list asynchronously. Keep the same read-count condition
    # and wait for it, as the surrounding DOM assertions already do.
    page.wait_for_function("() => document.querySelectorAll('.entry.read').length >= 2")
    # Empty-body article remains readable, with original/share correctly unavailable.
    page.locator(".entry", has_text="只有标题的夹具条目").click()
    expect(page.locator("#article-body-empty")).to_be_visible()
    expect(page.locator("#original-link")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#share-article")).to_be_disabled()
    assert chrome_state(page)["p"] == 0
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    # A pinned tool preference belongs only to its article.
    page.locator(".entry").nth(5).click()
    pin = page.locator(".reader-pin")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    if mobile:
        page.locator("#back-to-list").click()
        page.locator(".entry").nth(6).click()
    else:
        page.keyboard.press("j")
    expect(pin).to_have_attribute("aria-pressed", "false")
    return {"rest_routes": [first_url, second_url], "history_reload_positions": [300, 450],
            "read_state": True, "title_only": True, "pin_resets_per_article": True}


def input_edges(page, base):
    page.emulate_media(reduced_motion="no-preference")
    read(page, base)
    page.keyboard.press("Tab")
    page.locator("#article-view").evaluate("e => {e.focus({preventScroll:true});e.scrollTop=400}")
    page.wait_for_timeout(30)
    wheel(page, 200)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    # Entering the real bottom freezes progress. Old momentum cannot release it.
    page.locator("#article-view").evaluate("e => e.scrollTop=e.scrollHeight-e.clientHeight")
    page.wait_for_timeout(30)
    actual_scroll(page, -35)
    actual_scroll(page, -35)
    page.wait_for_timeout(250)
    assert chrome_state(page)["p"] == 1
    wheel(page, -30)
    page.wait_for_timeout(30)
    assert chrome_state(page)["p"] == 1  # first 24px only establishes the new baseline
    wheel(page, -24)
    page.wait_for_timeout(30)
    wheel(page, -24)
    page.wait_for_function("() => document.querySelector('#reader-bar').style.opacity==='1'")
    # Horizontal wheel and zoom must reveal, without adding reading intent.
    page.mouse.wheel(120, 1)
    page.wait_for_timeout(30)
    assert chrome_state(page)["p"] == 0
    session = page.context.new_cdp_session(page)
    session.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1.5})
    page.wait_for_timeout(250)
    wheel(page, 100)
    page.wait_for_timeout(200)
    assert chrome_state(page)["p"] == 0
    session.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
    page.wait_for_timeout(250)
    result = {"native_bottom_lock": True, "fresh_gesture_rebases": True, "horizontal_wheel": True, "viewport_zoom": True}
    if page.viewport_size["width"] < 768:
        page.keyboard.press("Tab")
        page.locator("#article-view").evaluate("e => {e.focus({preventScroll:true});e.scrollTop=400}")
        page.wait_for_timeout(30)
        def touch(start, end):
            session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 180, "y": start}]})
            for step in range(1, 9):
                session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 180, "y": start+(end-start)*step/8}]})
                page.wait_for_timeout(20)
            session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(250)
        touch(600, 300)
        assert chrome_state(page)["p"] == 1
        touch(300, 550)
        assert chrome_state(page)["p"] == 0
        result["native_touch_down_up"] = True
    session.detach()
    return result


def text_content(value):
    return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()


def design_fixture(page, base, source, reader=False):
    """Use the approved comp's own synthetic rows/prose for measured comparisons."""
    raw = (source / "home.html").read_text()
    rows = []
    for index, entry in enumerate(re.findall(r'<li class="entry.*?</li>', raw)):
        def value(cls):
            return text_content(re.search(r'class="'+cls+r'"[^>]*>(.*?)</', entry).group(1))
        # The source label follows the source-monogram's closing span.
        name = text_content(re.search(r'</span><span>(.*?)</span>', entry).group(1))
        rows.append({"title": value("entry-title"), "excerpt": value("entry-excerpt"),
                     "source": name, "monogram": value("source-monogram"), "read": 'entry read' in entry,
                     "guid": "urn:rss-pipeline:"+hashlib.sha256(f"continuity-{index}".encode()).hexdigest()})
    article = (source / "read.html").read_text()
    prose = re.search(r'<div class="prose">(.*?)</div><nav', article).group(1)
    subscriptions, feeds = [], {}
    for name in dict.fromkeys(row["source"] for row in rows):
        feed_id = "design-"+str(len(subscriptions))
        subscriptions.append({"id": feed_id, "workflow_id": feed_id, "title": name,
                              "kind": "aggregation", "view": "article", "status": "ready",
                              "url": base+"/fixtures/"+feed_id+".xml"})
        items = []
        for index, row in enumerate(rows):
            if row["source"] != name:
                continue
            body = prose if reader and index == 0 else "<p>"+escape(row["excerpt"])+"</p>"
            items.append(f'<item><guid>{row["guid"]}</guid><title>{escape(row["title"])}</title>'
                         f'<link>https://fixtures.example.org/design/{index}</link>'
                         f'<source>{escape(name)}</source><pubDate>Tue, 08 Dec 2026 {15-index:02d}:42:00 GMT</pubDate>'
                         f'<description>{escape(body)}</description></item>')
        feeds[feed_id] = '<rss version="2.0"><channel><title>'+escape(name)+'</title>'+''.join(items)+'</channel></rss>'
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(json={"subscriptions": subscriptions}))
    for feed_id, xml in feeds.items():
        page.route("**/fixtures/"+feed_id+".xml", lambda route, request, body=xml: route.fulfill(body=body, content_type="application/rss+xml"))
    read_keys = []
    for row in rows:
        if row["read"]:
            feed = next(s for s in subscriptions if s["title"] == row["source"])
            read_keys.append([feed["workflow_id"], row["guid"]])
    page.add_init_script("for(const [id,guid] of "+json.dumps(read_keys)+")localStorage.setItem('rss-reader:read:v1:'+encodeURIComponent(id)+':'+encodeURIComponent(guid),'1');")
    page.goto(base+"/reader")
    expect(page.locator(".entry")).to_have_count(len(rows))
    expect(page.locator("#refresh")).to_be_enabled()
    return rows


def compare_design(page, base, out, source, label):
    width = page.viewport_size["width"]
    design_fixture(page, base, source)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=str(out/f"{label}-home.png"))
    live = page.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {scope:rect('.header-bottom'),entry:rect('.entry'),title:rect('.entry-title'),second:rect('.entry-with-audio:nth-child(2)'),third:rect('.entry-with-audio:nth-child(3)')};
    }""")
    comp = page.context.new_page()
    comp.goto((source / ("dark-home.html" if "dark" in label else "home.html")).as_uri())
    comp.evaluate("document.fonts.ready")
    reference = comp.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {scope:rect('.scope'),entry:rect('.entry-link'),title:rect('.entry-title'),second:rect('.entry:nth-child(2) .entry-link'),third:rect('.entry:nth-child(3) .entry-link')};
    }""")
    for key in live:
        for axis in ["x", "y", "w", "h"]:
            assert abs(live[key][axis]-reference[key][axis]) <= 2, (label, key, axis, live, reference)
    tokens = ["page", "surface", "paper", "ink", "muted", "line", "strong", "accent", "selected", "error", "success", "ring", "on-accent"]
    live_tokens = page.locator("#shell-root").evaluate("(e, names) => names.map(n=>getComputedStyle(e).getPropertyValue('--'+n).trim().toLowerCase())", tokens)
    comp_tokens = comp.locator("html").evaluate("(e, names) => names.map(n=>getComputedStyle(e).getPropertyValue('--'+n).trim().toLowerCase())", tokens)
    assert [v.replace("#fff", "#ffffff") if v == "#fff" else v for v in live_tokens] == comp_tokens
    # A separate feed fixture supplies the comp's prose. No rendered DOM or styles are changed.
    design_fixture(page, base, source, reader=True)
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.screenshot(path=str(out/f"{label}-read.png"))
    live_read = page.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {column:rect('.reader-article'),origin:rect('.article-origin'),title:rect('#article-title'),meta:rect('.reading-meta'),first:rect('.prose p')};
    }""")
    comp.goto((source / ("dark-read.html" if "dark" in label else "read.html")).as_uri())
    comp.evaluate("document.fonts.ready")
    reference_read = comp.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {column:rect('.reading-column'),origin:rect('.article-origin'),title:rect('.article-title'),meta:rect('.article-meta'),first:rect('.prose p')};
    }""")
    for key in ["column", "origin", "title", "meta", "first"]:
        for axis in ["x", "y", "w"]:
            assert abs(live_read[key][axis]-reference_read[key][axis]) <= 2, (label, key, axis, live_read, reference_read)
    assert live_read["column"]["w"] == (720 if width >= 1100 else width - 40)
    comp.close()
    return {"home": live, "home_reference": reference, "read": live_read, "read_reference": reference_read}


def mobile_navigation_refresh(page):
    if page.viewport_size["width"] >= 768:
        return {"skipped": "desktop navigation is persistent"}
    if page.locator("#reader-layer").evaluate("element => element.open"):
        page.locator("#back-to-list").click()
        expect(page.locator("#reader-layer")).to_be_hidden()
    page.locator("#continuity-views").click()
    expect(page.locator("#timeline-view")).to_have_js_property("inert", True)
    expect(page.locator("#view-bottom")).to_be_visible()
    refresh = page.locator("#continuity-refresh")
    refresh.click()
    expect(refresh).to_be_disabled()
    expect(refresh).to_have_attribute("aria-busy", "true")
    expect(refresh).to_have_attribute("aria-label", "正在刷新订阅")
    expect(page.locator("#timeline-view")).to_have_js_property("inert", True)
    expect(page.locator("#view-bottom")).to_be_visible()
    expect(page.locator("#refresh")).to_be_enabled(timeout=15000)
    expect(refresh).to_be_enabled()
    expect(refresh).to_have_attribute("aria-busy", "false")
    expect(refresh).to_have_attribute("aria-label", "刷新订阅")
    expect(page.locator("#timeline-view")).to_have_js_property("inert", True)
    expect(page.locator("#view-bottom")).to_be_visible()
    expect(page.locator("#view-bottom .bottom-link").first).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#timeline-view")).to_have_js_property("inert", False)
    expect(page.locator("#continuity-views")).to_have_attribute("aria-expanded", "false")
    page.locator("#continuity-views").click()
    page.keyboard.press("Tab")
    expect(page.locator("#view-bottom .bottom-link").nth(1)).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#view-bottom .bottom-link").first).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#view-bottom .bottom-link").last).to_be_focused()
    page.keyboard.press("Escape")
    # Foreground native dialogs retain their own Tab and Escape behavior.
    page.locator("#continuity-views").click()
    page.locator("#reader-account").click()
    page.locator("dialog.ac-menu").get_by_role("button", name="登录", exact=True).click()
    login = page.locator(".account-dialog:not(.ac-menu)")
    expect(login).to_be_visible()
    login.locator("h1").focus()
    page.keyboard.press("Shift+Tab")
    expect(login.get_by_role("button", name="关闭", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(login).to_be_hidden()
    # Native close dispatch is asynchronous: wait for removal and focus restoration.
    expect(login).to_have_count(0)
    expect(page.locator("#view-bottom")).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.locator("#view-bottom .bottom-link").first).to_be_focused()
    page.keyboard.press("Escape")
    return {"refresh_busy_state": True, "background_remains_inert": True,
            "escape_restores_background": True, "focus_restored_and_trapped": True,
            "login_keeps_native_keyboard_control": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--design-source", type=Path)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside git"
    out.mkdir(parents=True, exist_ok=True)
    errors, results = [], {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        results["chromium"] = browser.version
        for width, height in [(1440, 900), (390, 844)]:
            for theme in ["light", "dark"]:
                label = f"{width}-{theme}"
                context = browser.new_context(viewport={"width": width, "height": height},
                                              color_scheme=theme, has_touch=width < 768,
                                              service_workers="block", device_scale_factor=1)
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(args.base_url+"/reader")
                if "model" not in results:
                    results["model"] = unit_contract(page)
                results[label] = behavior(page, args.base_url, out, label)
                results[label]["history"] = history_and_edges(page, args.base_url)
                results[label]["input_edges"] = input_edges(page, args.base_url)
                results[label]["mobile_navigation_refresh"] = mobile_navigation_refresh(page)
                context.close()
                if args.design_source:
                    context = browser.new_context(viewport={"width": width, "height": height},
                                                  color_scheme=theme, service_workers="block")
                    page = context.new_page()
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    results[label]["design"] = compare_design(page, args.base_url, out, args.design_source.resolve(), label)
                    context.close()
                print(label+" passed", flush=True)
        browser.close()
    results["errors"] = errors
    (out/"continuity-verification.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    assert not errors, errors
    print("Continuity browser checks passed", flush=True)


if __name__ == "__main__":
    main()
