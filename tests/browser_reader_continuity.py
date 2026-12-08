"""Continuity A and T-149 chrome behavior in real Chromium.

Use an isolated reader_views_fixture server, never production. Evidence belongs
outside the repository. --design-source optionally compares the approved HTML
frames with the same synthetic content, without introducing a product API.

Run with Playwright's Python environment, --base-url http://127.0.0.1:8153
--artifacts <task-output-dir> [--design-source <T-149/source/A>].
"""

import argparse
import hashlib
import html
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VERSION = "20261208.153"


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
    page.screenshot(path=str(out / f"{label}-chrome-02-hiding.png"))
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    hidden = chrome_state(page)
    assert hidden["p"] == 1 and hidden["inert"] and hidden["hidden"] == "true", hidden
    page.screenshot(path=str(out / f"{label}-chrome-03-hidden.png"))
    assert geometry(page) == before, (before, geometry(page))
    # Small alternating tail displacements never satisfy a direction run.
    y = hidden["y"]
    for dy in [-2, 2] * 15:
        actual_scroll(page, dy)
    assert chrome_state(page)["p"] == 1
    wheel(page, -7)
    page.wait_for_timeout(20)
    actual_scroll(page, -15, 20)
    revealing = chrome_state(page)
    assert 0 < revealing["p"] < 1 and revealing["inert"], revealing
    page.screenshot(path=str(out / f"{label}-chrome-04-revealing.png"))
    page.wait_for_function("() => document.querySelector('#reader-bar').style.transform==='translate3d(0px, 0%, 0px)'")
    assert chrome_state(page)["p"] == 0
    assert geometry(page) == before
    # Every scroll-linked style write belongs to a chrome region and uses only these properties.
    evidence = page.evaluate("""() => {
      window.__chromeObserver.disconnect();window.__shiftObserver.disconnect();
      return {mutations:window.__chromeMutations,shifts:window.__chromeShifts};
    }""")
    for mutation in evidence["mutations"]:
        assert mutation["id"] in ("reader-bar", "reader-bottom", "reader-tools"), mutation
        names = re.findall(r"(?:^|;)\s*([\w-]+):", mutation["style"])
        assert set(names) <= {"transform", "opacity"}, mutation
    assert sum(evidence["shifts"]) == 0, evidence["shifts"]
    assert y >= 200
    return {"visible": {"p": 0}, "hiding": hiding, "hidden": hidden, "revealing": revealing,
            "geometry_unchanged": before, "style_writes": len(evidence["mutations"]),
            "cls": sum(evidence["shifts"]), "tail_reversals": 30}


def behavior(page, base, out, label):
    width = page.viewport_size["width"]
    read(page, base)
    states = capture_motion(page, out, label)
    # Programmatic top, pinning, escape, keyboard and viewport baselines.
    page.keyboard.press("Tab")
    if width < 768:
        page.locator("#reader-tools-toggle").click()
    page.locator("#back-to-top").click()
    page.wait_for_function("() => document.querySelector('#article-view').scrollTop===0")
    assert chrome_state(page)["p"] == 0
    pin = page.locator("#reader-bottom [data-reader-pin]" if width < 768 else ".reader-pin")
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
    # Tail links stay in content when chrome is hidden and open canonical REST routes.
    wheel(page, 150)
    page.wait_for_function("() => document.querySelector('#reader-bar').getAttribute('aria-hidden')==='true'")
    assert page.locator("#article-tail").evaluate("e => !e.inert && !e.closest('[inert]')")
    assert page.locator('#article-tail a[data-adjacent="1"]').get_attribute("href").startswith("/reader/feeds/")
    page.keyboard.press("Tab")
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).to_be_hidden()
    page.locator("#timeline-scroll").evaluate("e => e.scrollTop=0")
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    page.locator("#continuity-source-search").fill("小众")
    expect(page.locator(".continuity-source-row")).to_have_count(1)
    page.locator(".continuity-source-row").click()
    expect(page.locator(".entry")).to_have_count(18)
    page.locator('[data-read-filter="unread"]').click()
    count = page.locator(".entry:visible").count()
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#read-undo-toast")).to_be_visible()
    expect(page.locator("#unread-summary")).to_have_text("0 篇未读")
    page.locator("#undo-read").click()
    expect(page.locator("#unread-summary")).to_have_text(f"{count} 篇未读")
    # All six entries stay reachable; media retains the previous shell and stylesheet.
    if width < 768:
        page.locator("#continuity-views").click()
        page.locator('#view-bottom [data-view="podcast"]').click()
    else:
        page.locator('#view-rail [data-view="podcast"]').click()
    assert not page.locator("body").evaluate("e=>e.classList.contains('continuity')")
    expect(page.locator("#podcast-filters")).to_be_visible()
    nav = "#view-bottom" if width < 768 else "#view-rail"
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


def text_content(value):
    return html.unescape(re.sub(r"<[^>]*>", "", value)).strip()


def design_fixture(page, base, source):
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
            body = prose if index == 0 else "<p>"+escape(row["excerpt"])+"</p>"
            # A later paragraph supplies real scrolling without changing the comp's first viewport.
            if index == 0:
                body += "<p>阅读验证保留原生滚动与稳定的正文平面。</p>"*40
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
    # Excerpts come from the feed body. Set the fixture feed projection to the comp excerpt only.
    page.locator(".entry-excerpt").evaluate_all("(nodes, rows) => nodes.forEach((e,i)=>e.textContent=rows[i].excerpt)", rows)
    return rows


def compare_design(page, base, out, source, label):
    width = page.viewport_size["width"]
    design_fixture(page, base, source)
    page.screenshot(path=str(out/f"{label}-home.png"))
    live = page.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {heading:rect('#timeline-heading'),scope:rect('.header-bottom'),entry:rect('.entry'),title:rect('.entry-title')};
    }""")
    comp = page.context.new_page()
    comp.goto((source / ("dark-home.html" if "dark" in label else "home.html")).as_uri())
    comp.evaluate("document.fonts.ready")
    reference = comp.evaluate("""() => {
      const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}};
      return {heading:rect('.heading h1'),scope:rect('.scope'),entry:rect('.entry-link'),title:rect('.entry-title')};
    }""")
    # Compare content edges, first-row origin and type measure; h1 wraps its mobile view picker.
    for key in ["scope", "entry", "title"]:
        for axis in ["x", "y", "w"]:
            assert abs(live[key][axis]-reference[key][axis]) <= (12 if axis == "y" else 2), (label, key, axis, live, reference)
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
