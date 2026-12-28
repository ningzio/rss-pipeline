"""T-195 reading-page boundaries in real Chromium, using synthetic feeds only.

Run with Playwright's Python environment, an isolated reader_views_fixture server,
--base-url http://127.0.0.1:8195 --artifacts <task scratch directory>.
"""

import argparse
import hashlib
import json
from pathlib import Path
from xml.sax.saxutils import escape

from browser_reader_ai import mock_reader_session
from browser_reader_continuity import chrome_state, wheel
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
IMAGE_SIZES = [(1050, 700), (800, 1200), (800, 4000), (2400, 600), (300, 200)]
AI_FAILURES = []


def fixture(page, base):
    def mock_ai_failure(route):
        AI_FAILURES.append({'path': route.request.url, 'method': route.request.method})
        route.fulfill(status=503, content_type='application/json',
                      body='{"code":"fixture_unavailable"}')

    page.route('**/reader/api/ai/generate', mock_ai_failure)
    short = '<p>短篇正文，保留阅读工具。</p>' * 14
    rich = (
        '<h2>正文排版与横向内容</h2><p>保留<strong>强调</strong>、<em>斜体</em>和'
        '<a href="https://fixtures.example.org/reference">参考链接</a>。</p>'
        '<blockquote><p>引用内容。</p></blockquote><ol><li>第一项</li><li>第二项</li></ol>'
        '<pre><code>' + 'const wideLine = "unchanged"; ' * 35 + '</code></pre>'
        '<table><thead><tr>' + '<th>列标题</th>' * 16 + '</tr></thead><tbody><tr>'
        + '<td>表格数据</td>' * 16 + '</tr></tbody></table>'
        f'<figure><img src="{base}/fixtures/mountain.jpg" alt="山脊测试图片">'
        '<figcaption>原始图注。</figcaption></figure>'
        + '<p>长文正文用于检查回顶、自动收放和阅读位置。</p>' * 65
    )
    links = ('<p><a href="https://fixtures.example.org/prose-link">'
             + '正文中的链接需要能够正常点击。' * 550 + '</a></p>')
    layout = ('<p>首段</p><h2>小标题</h2><pre>first line\nsecond line</pre>'
              '<div tabindex="0" aria-label="原表格滚动区域"><table><caption>状态</caption>'
              '<tr><th>设备</th><th>本机记录</th><th>账户记录</th><th>下一步</th></tr>'
              '<tr><td>当前设备</td><td>保留阅读位置</td><td>等待联网同步</td>'
              '<td>继续阅读</td></tr></table></div>')
    for width, height in IMAGE_SIZES:
        url = f'{base}/fixtures/{width}x{height}.svg'
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
               '<rect width="100%" height="100%" fill="teal"/></svg>')
        page.route(url, lambda route, *, data=svg: route.fulfill(body=data, content_type='image/svg+xml'))
        # Feed dimensions can be stale. Only the first image is a large landscape.
        layout += f'<img width="1050" height="700" src="{url}" alt="{width}x{height}">'
    items = []
    for key, title, body in [('short', '短文章：工具应保持可见', short),
                             ('rich', '长文章：代码、表格与图片', rich),
                             ('links', '正文链接：隐藏占位不拦截', links),
                             ('layout', '图文排版', layout)]:
        guid = 'urn:rss-pipeline:' + hashlib.sha256(key.encode()).hexdigest()
        items.append(f'<item><guid>{guid}</guid><title>{title}</title>'
                     f'<link>https://fixtures.example.org/{key}</link>'
                     '<source>阅读页夹具</source>'
                     f'<pubDate>Wed, 09 Dec 2026 06:00:00 GMT</pubDate>'
                     f'<description>{escape(body)}</description></item>')
    rss = '<rss version="2.0"><channel><title>阅读页夹具</title>' + ''.join(items) + '</channel></rss>'
    page.route('**/reader/api/subscriptions', lambda route: route.fulfill(json={
        'subscriptions': [{'id': 'review-reading', 'workflow_id': 'review-reading',
                           'kind': 'aggregation', 'view': 'article', 'status': 'ready',
                           'title': '阅读页夹具', 'url': base + '/fixtures/review.xml'}],
    }))
    page.route('**/fixtures/review.xml', lambda route: route.fulfill(
        body=rss, content_type='application/rss+xml'))
    page.goto(base + '/reader')
    expect(page.locator('.entry')).to_have_count(4)
    expect(page.locator('#refresh')).to_be_enabled()


def article_geometry(page):
    return page.locator('#article-view').evaluate("""s => {
      const rect=e=>{const r=e.getBoundingClientRect();return [r.x,r.y+s.scrollTop,r.width,r.height]};
      return {article:rect(s.querySelector('article')),prose:rect(s.querySelector('.prose')),
        height:s.scrollHeight,width:s.scrollWidth,viewport:s.clientWidth};
    }""")


def article_layout(page, out, label):
    page.locator('.entry', has_text='图文排版').click()
    body = page.locator('#article-content')
    mobile = page.viewport_size['width'] < 768
    sizes = {'p': 33.15 if mobile else 35.1, 'h2': 44.84 if mobile else 50.69,
             'pre': 80.19, 'table': 127.03}
    for selector, height in sizes.items():
        box = body.locator(selector).bounding_box()
        assert abs(box['height'] - height) < 1, (selector, box)
    assert body.locator('table').bounding_box()['width'] == 680
    viewport = body.get_by_role('region', name='可横向滚动的表格')
    expect(viewport).to_have_attribute('tabindex', '0')
    assert viewport.evaluate('e=>e.parentElement.tabIndex') == -1
    if mobile:
        viewport.press('ArrowRight')
        expect(viewport).not_to_have_js_property('scrollLeft', 0)
    results = []
    for index, (width, height) in enumerate(IMAGE_SIZES):
        image = body.locator('img').nth(index)
        image.scroll_into_view_if_needed()
        image.evaluate('e=>e.decode()')
        box = image.bounding_box()
        results.append({'natural': [width, height], 'box': box})
        if index:
            assert abs(box['width'] / box['height'] - width / height) < .01, box
            continue
        expect(image).to_have_css('object-fit', 'cover')
        assert box['height'] == (188 if mobile else 230), box
        if mobile:
            image.tap()
        else:
            image.click()
        full = page.locator('#lightbox-image')
        expect(full).to_be_visible()
        expect(full).to_have_css('object-fit', 'contain')
        assert full.evaluate('e=>[e.naturalWidth,e.naturalHeight]') == [width, height]
        assert full.get_attribute('src') == image.get_attribute('src')
        page.screenshot(path=str(out / f'{label}-full-original-{width}x{height}.png'))
        page.locator('#lightbox-close').click()
        expect(image).to_be_focused()
    # The error-state AI drawer remains independent of article geometry.
    page.locator('#article-view').evaluate('e=>e.scrollTop=0')
    page.mouse.move(0, 0)
    page.wait_for_timeout(260)
    article = article_geometry(page)
    html = body.evaluate('e=>e.innerHTML')
    scroll = page.locator('#article-view').evaluate('e=>e.scrollTop')
    page.locator('#reader-ai').click()
    page.locator('#reader-ai-summary').click()
    expect(page.locator('#reader-ai-panel')).to_be_visible()
    expect(page.locator('#reader-ai-summary-error')).to_be_visible()
    assert article_geometry(page) == article
    assert body.evaluate('e=>e.innerHTML') == html
    assert page.locator('#article-view').evaluate('e=>e.scrollTop') == scroll
    page.screenshot(path=str(out / f'{label}-drawer-open.png'))
    page.locator('#reader-ai-panel-close').click()
    expect(page.locator('#reader-ai')).to_be_focused()
    page.screenshot(path=str(out / f'{label}-drawer-closed.png'))
    geometry = article_geometry(page)
    assert geometry['width'] == geometry['viewport'], geometry
    page.go_back()
    expect(page.locator('#reader-layer')).to_be_hidden()
    return results


def check(page, context, base, out, label):
    fixture(page, base)
    images = article_layout(page, out, label)
    page.locator('.entry', has_text='短文章').click()
    pin = page.locator('[data-reader-pin]')
    expect(pin).to_have_accessible_name('固定阅读工具')
    expect(pin).to_have_attribute('aria-pressed', 'false')
    expect(page.locator('#reader-bar-status')).to_have_count(0)
    expect(page.locator('.article-read-state')).to_have_text('已读')
    pin.click()
    expect(pin).to_have_accessible_name('恢复工具自动收放')
    expect(pin).to_have_attribute('aria-pressed', 'true')
    pin.click()
    expect(pin).to_have_accessible_name('固定阅读工具')
    expect(pin).to_have_attribute('aria-pressed', 'false')
    scroller = page.locator('#article-view')
    top = page.locator('#back-to-top')
    tools = page.locator('#reader-tools')
    previous = page.locator('#reader-previous')
    next_item = page.locator('#reader-next')
    expect(previous).to_be_visible()
    expect(next_item).to_be_visible()
    expect(previous).to_be_disabled()
    expect(next_item).to_be_enabled()
    expect(page.locator('#reader-dock-progress')).to_contain_text('1 / 4')
    first_title = page.locator('#article-title').text_content()
    next_item.click()
    expect(page.locator('#article-title')).not_to_have_text(first_title)
    expect(previous).to_be_enabled()
    previous.click()
    expect(page.locator('#article-title')).to_have_text(first_title)
    expect(page.locator('#share-article')).to_be_visible()
    expect(page.locator('#original-link')).to_be_visible()
    expect(top).to_be_hidden()
    page.wait_for_timeout(250)
    maximum, viewport = scroller.evaluate('e=>[e.scrollHeight-e.clientHeight,e.clientHeight]')
    assert 180 < maximum <= viewport, (maximum, viewport)
    before = article_geometry(page)
    for _ in range(4):
        wheel(page, 45)
        page.wait_for_timeout(45)
    page.wait_for_timeout(300)
    short = chrome_state(page)
    assert short['y'] >= 170 and short['opacity'] == 1 and short['p'] == 0, short
    assert article_geometry(page) == before
    expect(top).to_be_hidden()
    page.screenshot(path=str(out / f'{label}-short-protected.png'))
    page.locator('#back-to-list').click()
    page.locator('.entry', has_text='长文章').click()
    expect(top).to_be_hidden()
    page.evaluate('document.fonts.ready')
    expect(page.locator('#article-content img')).to_have_js_property('complete', True)
    page.locator('#article-content img').evaluate('e=>e.decode()')
    # Code and tables own their horizontal scroll, leaving the article column fixed.
    geometry = article_geometry(page)
    assert geometry['width'] == geometry['viewport'], geometry
    for selector in ['pre', '.article-table']:
        box = page.locator('#article-content ' + selector)
        assert box.evaluate('e=>e.scrollWidth>e.clientWidth'), selector
        box.evaluate('e=>e.scrollLeft=100')
        assert box.evaluate('e=>e.scrollLeft') > 0
    expect(page.locator('#article-content strong')).to_have_text('强调')
    expect(page.locator('#article-content em')).to_have_text('斜体')
    expect(page.locator('#article-content li')).to_have_count(2)
    expect(page.locator('#article-content figcaption')).to_have_text('原始图注。')
    image = page.locator('#article-content img')
    assert image.evaluate('e=>Math.abs(e.width/e.height-e.naturalWidth/e.naturalHeight)<.01')
    page.screenshot(path=str(out / f'{label}-rich-top.png'))
    # Keep keyboard chrome visible while crossing the one-screen boundary.
    page.keyboard.press('Tab')
    initial_tools = tools.bounding_box()
    scroller.evaluate('e=>{e.focus({preventScroll:true});e.scrollTop=e.clientHeight-10}')
    expect(top).to_be_hidden()
    scroller.evaluate('e=>e.scrollTop=e.clientHeight+120')
    expect(top).to_be_visible()
    assert tools.bounding_box() == initial_tools
    assert article_geometry(page) == geometry
    page.screenshot(path=str(out / f'{label}-top-available.png'))
    scroller.evaluate("""e=>{window.topPositions=[];e.addEventListener('scroll',()=>window.topPositions.push(e.scrollTop))}""")
    start = scroller.evaluate('e=>e.scrollTop')
    top.click()
    expect(scroller).to_have_js_property('scrollTop', 0, timeout=5000)
    positions = page.evaluate('window.topPositions')
    assert any(0 < position < start for position in positions), positions
    expect(top).to_be_hidden()
    expect(scroller).to_be_focused()
    assert tools.bounding_box() == initial_tools
    assert page.evaluate('history.state.readTop') == 0
    # Native-share payload is intercepted; clipboard and new-tab APIs are real.
    original = page.locator('#original-link').get_attribute('href')
    title = page.locator('#article-title').inner_text()
    page.evaluate("Object.defineProperty(navigator,'share',{configurable:true,value:async data=>{window.shared=data}})")
    page.locator('#share-article').click()
    expect(page.locator('#share-article')).to_be_enabled()
    assert page.evaluate('window.shared') == {'title': title, 'url': original}
    context.grant_permissions(['clipboard-read', 'clipboard-write'], origin=base)
    page.evaluate("Object.defineProperty(navigator,'share',{configurable:true,value:undefined})")
    page.locator('#share-article').click()
    expect(page.locator('#share-toast')).to_contain_text('链接已复制')
    assert page.evaluate('navigator.clipboard.readText()') == original
    page.screenshot(path=str(out / f'{label}-share-copied.png'))
    context.route('https://fixtures.example.org/**', lambda route: route.fulfill(body='Original fixture'))
    with page.expect_popup() as popup:
        page.locator('#original-link').click()
    original_page = popup.value
    original_page.wait_for_load_state()
    assert original_page.url == original
    assert original_page.evaluate('window.opener===null')
    original_page.close()
    page.emulate_media(reduced_motion='reduce')
    scroller.evaluate('e=>e.scrollTop=e.clientHeight+200')
    expect(top).to_be_visible()
    top.click()
    expect(scroller).to_have_js_property('scrollTop', 0)
    expect(top).to_be_hidden()
    # Safe area and viewport changes keep the direct controls inside the reader.
    page.set_viewport_size({'width': page.viewport_size['width'], 'height': 640})
    page.evaluate("document.documentElement.style.setProperty('--safe-bottom','34px')")
    page.wait_for_timeout(250)
    assert chrome_state(page)['opacity'] == 1
    bounds = tools.bounding_box()
    assert bounds['x'] >= 0 and bounds['y'] >= 60
    assert abs(bounds['y'] + bounds['height'] - 640) < 1
    actions = page.locator('#reader-dock-actions').bounding_box()
    assert actions['y'] + actions['height'] <= 640 - (34 if page.viewport_size['width'] < 768 else 0)
    page.screenshot(path=str(out / f'{label}-safe-area.png'))
    hits = []
    # Prose links above the opaque dock remain reachable through ordinary input.
    if page.viewport_size['width'] < 768:
        page.locator('#back-to-list').click()
        page.locator('.entry', has_text='正文链接：').click()
        page.locator('[data-reader-pin]').click()
        expect(top).to_be_hidden()
        hits = page.evaluate("""() => {
          const link=document.querySelector('#article-content a');
          const dock=document.getElementById('reader-tools').getBoundingClientRect();
          const line=[...link.getClientRects()].find(r=>r.top>=60 && r.bottom<dock.top);
          if(!line)return [];
          const x=line.left+2,y=line.top+2;
          return [{x,y,target:document.elementFromPoint(x,y)===link}];
        }""")
        assert hits and all(hit['target'] for hit in hits), hits
        for hit in hits:
            with page.expect_popup() as popup:
                page.mouse.click(hit['x'], hit['y'])
            popup.value.wait_for_load_state()
            assert popup.value.url == 'https://fixtures.example.org/prose-link'
            popup.value.close()
        page.screenshot(path=str(out / f'{label}-prose-link-above-dock.png'))
    return {'images': images, 'short': short, 'short_scroll_range': maximum, 'short_geometry_unchanged': True,
            'rich_content_geometry': geometry, 'top_slot_stable': True,
            'smooth_scroll_samples': len(positions), 'real_clipboard': True,
            'native_share_payload': True, 'original_new_tab_no_opener': True,
            'reduced_motion_top': True, 'safe_bottom_34': True,
            'prose_links_above_dock': hits or 'outside prose'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    results, errors, console_errors = {}, [], []
    expected_ai_console_errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        results['chromium'] = browser.version
        for width, height, theme in [(1440, 900, 'light'), (1440, 900, 'dark'),
                                     (390, 844, 'light'), (390, 844, 'dark'),
                                     (320, 780, 'light'), (768, 1024, 'light')]:
            label = f'{width}-{theme}'
            context = browser.new_context(viewport={'width': width, 'height': height},
                                          color_scheme=theme, has_touch=width < 768,
                                          service_workers='block')
            mock_reader_session(context)
            page = context.new_page()
            page.on('pageerror', lambda e: errors.append(str(e)))
            def capture_console_error(message):
                if message.type != 'error':
                    return
                if ('503 (Service Unavailable)' in message.text
                        and message.location['url'].endswith('/reader/api/ai/generate')):
                    expected_ai_console_errors.append(message.text)
                else:
                    console_errors.append(message.text)

            page.on('console', capture_console_error)
            results[label] = check(page, context, args.base_url, out, label)
            context.close()
            print(label + ' passed', flush=True)
        browser.close()
    results.update(errors=errors, console_errors=console_errors)
    results['mock_ai_503_requests'] = list(AI_FAILURES)
    results['expected_mock_503_console_errors'] = expected_ai_console_errors
    (out / 'reading-review-verification.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    assert not errors and not console_errors, (errors, console_errors)


if __name__ == '__main__':
    main()
