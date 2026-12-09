"""List chrome in Chromium against an isolated reader_views_fixture.

Use Playwright's Python environment, --base-url http://127.0.0.1:8179
--artifacts <task-output-dir>. Evidence must stay outside the repository.
"""

import argparse
import json
import re
from pathlib import Path

from browser_reader_continuity import small_reverse_inputs
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def state(page):
    return page.evaluate("""() => {
      const h = document.querySelector('.list-header'), s = document.querySelector('#timeline-scroll');
      const computed = getComputedStyle(h);
      return {y:s.scrollTop, max:s.scrollHeight-s.clientHeight, opacity:Number(computed.opacity),
        transform:h.style.transform, computedTransform:computed.transform,
        computedOpacity:Number(computed.opacity), inert:h.inert, hidden:h.getAttribute('aria-hidden'),
        top:h.getBoundingClientRect().top, position:computed.position};
    }""")


def geometry(page):
    return page.evaluate("""() => {
      const s = document.querySelector('#timeline-scroll');
      const box = selector => {const r = document.querySelector(selector).getBoundingClientRect();
        return [r.x, r.y+s.scrollTop, r.width, r.height].map(v => Math.round(v*100)/100);};
      return {list:box('#article-list'), first:box('.entry'), height:s.scrollHeight,
        viewport:s.clientHeight, padding:getComputedStyle(s).paddingTop};
    }""")


def shown(page):
    expect(page.locator('.list-header')).to_have_attribute('aria-hidden', 'false')
    assert state(page)['opacity'] == 1 and not state(page)['inert'], state(page)


def hidden(page):
    expect(page.locator('.list-header')).to_have_attribute('aria-hidden', 'true')
    assert state(page)['opacity'] == 0 and state(page)['inert'], state(page)


def scroll(page, top):
    page.locator('#timeline-scroll').evaluate('(node, value) => node.scrollTop = value', top)
    page.wait_for_timeout(240)


def wheel(page, *deltas):
    page.mouse.move(page.viewport_size['width']/2, page.viewport_size['height']*.7)
    for delta in deltas:
        page.mouse.wheel(0, delta)
        page.wait_for_timeout(40)
    page.wait_for_timeout(240)


def single_wheel(page, delta):
    page.mouse.move(page.viewport_size['width']/2, page.viewport_size['height']*.7)
    page.mouse.wheel(0, delta)
    page.wait_for_timeout(300)
    current = state(page)
    assert current['computedOpacity'] == 1 and not current['inert'], current
    assert current['computedTransform'] == 'matrix(1, 0, 0, 1, 0, 0)', current


def fresh_list(page, base):
    if page.url.startswith(base):
        page.evaluate('history.replaceState(null, "")')
    page.goto(base + '/reader')
    expect(page.locator('.entry')).to_have_count(25)
    expect(page.locator('#refresh')).to_be_enabled()
    page.wait_for_timeout(260)
    page.locator('#timeline-scroll').focus()


def select_view(page, view):
    if page.viewport_size['width'] < 768:
        page.locator('#continuity-views').click()
        page.locator(f'#view-bottom [data-view="{view}"]').click()
    else:
        page.locator(f'#view-rail [data-view="{view}"]').click()
    expect(page.locator('body')).to_have_attribute('data-view', view)


def touch(page, session, start, end):
    x = page.viewport_size['width']/2
    session.send('Input.dispatchTouchEvent', {'type':'touchStart', 'touchPoints':[{'x':x, 'y':start}]})
    for step in range(1, 9):
        session.send('Input.dispatchTouchEvent', {'type':'touchMove',
                     'touchPoints':[{'x':x, 'y':start+(end-start)*step/8}]})
        page.wait_for_timeout(20)
    session.send('Input.dispatchTouchEvent', {'type':'touchEnd', 'touchPoints':[]})
    page.wait_for_timeout(300)


def verify(page, base, out, label):
    fresh_list(page, base)
    reverse_inputs = small_reverse_inputs(page, '#timeline-scroll', '.list-header')
    fresh_list(page, base)
    mobile = page.viewport_size['width'] < 768
    initial = geometry(page)
    assert state(page)['position'] == 'fixed', state(page)
    assert state(page)['max'] > 1200, state(page)
    page.screenshot(caret='initial', path=str(out / f'{label}-top.png'))
    page.evaluate("""() => {
      window.chromeWrites=[]; window.chromeShifts=[];
      window.chromeObserver=new MutationObserver(rs => {
        for(const r of rs) if(r.attributeName==='style')
          window.chromeWrites.push({header:r.target.matches('.list-header'),style:r.target.getAttribute('style')});
      });
      window.chromeObserver.observe(document.querySelector('#timeline-scroll'),
        {subtree:true,attributes:true,attributeFilter:['style']});
      window.shiftObserver=new PerformanceObserver(l => window.chromeShifts.push(...l.getEntries().map(e=>e.value)));
      window.shiftObserver.observe({type:'layout-shift'});
    }""")
    wheel(page, 700, 100)
    hidden(page)
    down = state(page)
    page.screenshot(caret='initial', path=str(out / f'{label}-hidden.png'))
    assert geometry(page) == initial, (initial, geometry(page))
    single_wheel(page, -32)
    shown(page)
    up = state(page)
    assert up['y'] > 500 and 0 < down['y']-up['y'] <= 33, (down, up)
    assert up['computedOpacity'] == 1 and up['computedTransform'] == 'matrix(1, 0, 0, 1, 0, 0)', up
    assert abs(up['top']-page.locator('#timeline-scroll').bounding_box()['y']) < 1
    assert geometry(page) == initial, (initial, geometry(page))
    page.screenshot(caret='initial', path=str(out / f'{label}-revealed.png'))
    evidence = page.evaluate("""() => {
      window.chromeObserver.disconnect(); window.shiftObserver.disconnect();
      return {writes:window.chromeWrites, shifts:window.chromeShifts};
    }""")
    assert evidence['writes'] and sum(evidence['shifts']) == 0, evidence
    for write in evidence['writes']:
        assert write['header'], write
        assert set(re.findall(r'(?:^|;)\s*([\w-]+):', write['style'])) <= {'transform', 'opacity'}, write

    # Use both switches at depth; switching intentionally opens a new list.
    view_switch_y = state(page)['y']
    select_view(page, 'social')
    expect(page.locator('.social-entry')).to_have_count(4)
    page.screenshot(caret='initial', path=str(out / f'{label}-view-switched.png'))
    select_view(page, 'article')
    expect(page.locator('.entry')).to_have_count(25)
    page.locator('#timeline-scroll').focus()
    wheel(page, 700, 100)
    hidden(page)
    single_wheel(page, -32)
    shown(page)
    source_switch_y = state(page)['y']
    assert source_switch_y > 500
    page.locator('#toggle-workflows').click()
    expect(page.locator('#continuity-source-index')).to_be_visible()
    page.screenshot(caret='initial', path=str(out / f'{label}-source-picker.png'))
    page.locator('.continuity-source-row').filter(has_text='小众软件').click()
    expect(page.locator('#source-picker-name')).to_have_text('小众软件')
    expect(page.locator('.entry')).to_have_count(18)
    page.screenshot(caret='initial', path=str(out / f'{label}-source-switched.png'))

    fresh_list(page, base)
    positions = []
    for top in [0, int(state(page)['max']/2), int(state(page)['max'])]:
        scroll(page, top)
        if top == 0:
            shown(page)
        else:
            wheel(page, 160, 100)
            wheel(page, -24, -24, -24, -24)
            shown(page)
        positions.append(state(page))
    page.screenshot(caret='initial', path=str(out / f'{label}-bottom-revealed.png'))
    scroll(page, 0)
    shown(page)
    page.wait_for_timeout(300)
    shown(page)
    page.screenshot(caret='initial', path=str(out / f'{label}-returned-top.png'))

    # Tab and focused/touched controls pin the header, independently of scrolling.
    page.locator('#timeline-scroll').focus()
    wheel(page, 700, 100)
    hidden(page)
    page.keyboard.press('Tab')
    shown(page)
    page.locator('#toggle-workflows').focus()
    wheel(page, 150, 100)
    shown(page)
    expect(page.locator('#toggle-workflows')).to_be_focused()
    focused = state(page)
    page.screenshot(caret='initial', path=str(out / f'{label}-focus.png'))
    if mobile:
        session = page.context.new_cdp_session(page)
        box = page.locator('#toggle-workflows').bounding_box()
        session.send('Input.dispatchTouchEvent', {'type':'touchStart',
                     'touchPoints':[{'x':box['x']+10,'y':box['y']+10}]})
        page.locator('#timeline-scroll').evaluate('e => {e.focus({preventScroll:true});e.scrollTop+=150}')
        page.wait_for_timeout(220)
        shown(page)
        session.send('Input.dispatchTouchEvent', {'type':'touchCancel','touchPoints':[]})
        touch(page, session, 650, 400)
        hidden(page)
        touch_before = state(page)['y']
        touch(page, session, 400, 432)
        shown(page)
        touch_after = state(page)
        assert 0 < touch_before-touch_after['y'] <= 33, (touch_before, touch_after)
        assert touch_after['computedOpacity'] == 1
        assert touch_after['computedTransform'] == 'matrix(1, 0, 0, 1, 0, 0)', touch_after
        page.screenshot(caret='initial', path=str(out / f'{label}-touch-revealed.png'))
        session.detach()

    # Reduced motion stays visible, even when enabled while chrome is hidden.
    page.locator('#timeline-scroll').focus()
    wheel(page, 200, 100)
    hidden(page)
    page.emulate_media(reduced_motion='reduce')
    shown(page)
    wheel(page, 200, 100)
    shown(page)
    expect(page.locator('.list-header')).to_have_css('transform', 'none')
    page.screenshot(caret='initial', path=str(out / f'{label}-reduced-motion.png'))
    page.emulate_media(reduced_motion='no-preference')
    wheel(page, 200, 100)
    hidden(page)
    viewport = page.viewport_size
    page.set_viewport_size({'width':viewport['width']+2,'height':viewport['height']})
    page.wait_for_timeout(300)
    shown(page)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    return {'down':down,'up_after_32px':up,'view_switch_y':view_switch_y,'source_switch_y':source_switch_y,
            'small_reverse_inputs':reverse_inputs,
            'source_item_count':18,'positions':positions,'focused':focused,'geometry':initial,
            'style_writes':len(evidence['writes']),'cls':sum(evidence['shifts']),
            'native_touch':mobile,'reduced_motion':True,'resize':True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), 'Evidence must stay outside git'
    out.mkdir(parents=True, exist_ok=True)
    errors, console_errors, results = [], [], {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        results['chromium'] = browser.version
        for width, height in [(390,844),(402,874),(1440,1000)]:
            for theme in ['light','dark']:
                label = f'{width}-{theme}'
                context = browser.new_context(viewport={'width':width,'height':height},
                                              color_scheme=theme, has_touch=width<768, service_workers='block')
                page = context.new_page()
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('console', lambda msg: console_errors.append(msg.text) if msg.type=='error' else None)
                results[label] = verify(page, args.base_url, out, label)
                context.close()
                print(label + ' passed', flush=True)
        browser.close()
    results['page_errors'], results['console_errors'] = errors, console_errors
    (out/'list-chrome.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    assert not errors and not console_errors, (errors, console_errors)
    print('List chrome browser checks passed', flush=True)


if __name__ == '__main__':
    main()
