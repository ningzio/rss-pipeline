"""Reader AI integration in Chromium, using real sessions, HTTP SSE and synthetic LiteLLM.

Run with --artifacts outside the repository. Model I/O is replaced only at the
LiteLLM boundary; authentication, generation, persistence and UI are real."""

import argparse
import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SOCIAL_GUID = 'urn:rss-pipeline:' + hashlib.sha256(b'social-ai-post').hexdigest()
NOTIFICATION_GUID = 'urn:rss-pipeline:' + hashlib.sha256(b'notification-ai-entry').hexdigest()


def serve(state, port):
    import uvicorn
    from fastapi import Response

    import rss_pipeline.ai as ai_module
    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.auth import COOKIE_NAME
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item
    from rss_pipeline.users import Identity

    os.environ['RSS_PIPELINE_CONFIG_BACKEND'] = 'db'
    os.environ['STREAM_FIXTURE_API_KEY'] = 'synthetic-fixture-only'
    PriceSync.start = lambda self: None
    settings = Config(ai={
        'providers': [{'id': 'stream-fixture', 'source': 'custom', 'name': 'Fixture',
                       'api_base': 'https://fixture.invalid/v1', 'protocol': 'openai-chat',
                       'models': [{'id': 'model'}]}],
        'reader_defaults': {kind: {'provider': 'stream-fixture', 'model': 'model'}
                            for kind in ('summary', 'translation')},
    }, workflows=[
        {'id': 'stream-feed', 'interval': '1d', 'enabled': False,
         'sources': [{'id': 'current', 'url': 'https://fixture.invalid/rss.xml'}]},
        {'id': 'social-feed', 'interval': '1d', 'enabled': False,
         'sources': [{'id': 'current', 'url': 'https://fixture.invalid/social.xml'}]},
        {'id': 'notification-feed', 'interval': '1d', 'enabled': False,
         'sources': [{'id': 'current', 'url': 'https://fixture.invalid/notification.xml'}]},
    ], subscriptions=[
        {'id': 'stream-feed', 'workflow_id': 'stream-feed', 'title': 'Reader fixture',
         'view': 'article'},
        {'id': 'social-feed', 'workflow_id': 'social-feed', 'title': 'Social fixture',
         'view': 'social'},
        {'id': 'notification-feed', 'workflow_id': 'notification-feed',
         'title': 'Notification fixture', 'view': 'notification'},
    ])
    calls = []
    provider_first_deltas = []
    translation_release = asyncio.Event()
    translation_pause_armed = False
    translation_paused = False

    class SDK:
        async def acompletion(self, **kwargs):
            calls.append({'stream': kwargs.get('stream', False)})
            if kwargs.get('stream'):
                translating = kwargs['messages'][0]['content'].startswith(
                    'Faithfully translate the supplied HTML fragment'
                )
                source = kwargs['messages'][-1]['content']
                kind = 'translation' if translating else 'summary'
                generated = (source.replace('Read the guide.', '读指南。') if translating
                             else '实时中文 😀第二段\n\nevent: error')
                if translating:
                    # Merge adjacent paragraphs while retaining source text, links and code.
                    generated = generated.replace(
                        '<p>读指南。</p><p>读指南。</p>', '<p>读指南。读指南。</p>',
                    )
                first_visible = '读指南。' if translating else '实时中文 😀'
                first_end = generated.index(first_visible) + len(first_visible)
                first = generated[:first_end]
                rest = generated[first_end:]

                async def chunks():
                    nonlocal translation_pause_armed, translation_paused
                    provider_first_deltas.append({'kind': kind, 'time': time.time()})
                    yield {'choices': [{'delta': {'content': first}, 'finish_reason': None}]}
                    if kind == 'translation' and translation_pause_armed:
                        translation_pause_armed = False
                        translation_paused = True
                        await translation_release.wait()
                        translation_paused = False
                    else:
                        await asyncio.sleep(0.25)
                    if rest:
                        yield {'choices': [{'delta': {'content': rest}, 'finish_reason': None}]}
                    yield {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}
                    yield {'choices': [], 'usage': {'prompt_tokens': 20, 'completion_tokens': 9}}
                return chunks()
            await asyncio.sleep(0.04)
            text = kwargs['messages'][-1]['content'].replace('Read the guide.', '读指南。')
            return {'choices': [{'message': {'content': text}, 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 17, 'completion_tokens': 21}}

    sdk = SDK()
    ai_module.import_module = lambda _: sdk
    app = create_app(settings, state)
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            store = app.state.pollers['stream-feed'].store
            store.ingest('current', [Item(
                guid='urn:rss-pipeline:' + hashlib.sha256(name.encode()).hexdigest(),
                title='Fixture ' + name, source='Fixture', link='https://fixture.invalid/' + name,
                published=None, summary='', content='<section>' + '<p>Read the guide.</p>' * 500
                + '<pre><code>dig github.com</code></pre>'
                + '<a href="https://fixture.invalid/dns">DNS</a></section>',
            ) for name in ('desktop-light', 'desktop-dark', 'mobile-light', 'mobile-dark',
                           'guest-desktop-light', 'guest-desktop-dark',
                           'guest-mobile-light', 'guest-mobile-dark')], {}, [])
            social_store = app.state.pollers['social-feed'].store
            social_store.ingest('current', [Item(
                guid=SOCIAL_GUID, title='漫读社媒 AI 验收帖子', source='Social fixture',
                link='https://fixture.invalid/social-ai-post', published=None, summary='',
                content='<p>Read the guide.</p>' * 3,
            )], {}, [])
            notification_store = app.state.pollers['notification-feed'].store
            notification_store.ingest('current', [Item(
                guid=NOTIFICATION_GUID, title='漫读通知 AI 验收更新', source='Notification fixture',
                link='https://fixture.invalid/notification-ai-entry', published=None, summary='',
                content='<p>Read the guide.</p>',
            )], {}, [])
            yield

    app.router.lifespan_context = lifespan

    @app.get('/fixture/login/{name}')
    async def login(name: str, response: Response):
        token, user = app.state.user_store.login(
            Identity('google', 'stream-' + name, name), ['google:stream-' + name], [], 'fixture',
        )
        response.set_cookie(COOKIE_NAME, token, httponly=True, samesite='lax')
        return {'subject': user['user_id']}

    @app.get('/fixture/status')
    async def status():
        database = app.state.ai_usage_store.database
        with closing(database.connect()) as db:
            return {'calls': len(calls), 'stream_calls': sum(c['stream'] for c in calls),
                    'provider_first_deltas': provider_first_deltas,
                    'translation_paused': translation_paused,
                    'generations': db.execute('SELECT COUNT(*) FROM reader_ai_generations').fetchone()[0],
                    'artifacts': db.execute('SELECT COUNT(*) FROM entry_ai_artifacts').fetchone()[0],
                    'usage': [dict(r) for r in db.execute(
                        'SELECT actor_kind,user_id,kind,status,usage_quality FROM ai_usage')],
                    'active_flights': len(app.state.ai_flights.flights)}

    @app.post('/fixture/translation-release')
    async def release_translation():
        translation_release.set()
        return {'released': True}

    @app.post('/fixture/translation-arm')
    async def arm_translation():
        nonlocal translation_pause_armed
        translation_release.clear()
        translation_pause_armed = True
        return {'armed': True}

    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', proxy_headers=True)


def social_signed_in_flow(browser, base, output):
    from playwright.sync_api import expect

    width, height, theme = 390, 844, 'light'
    context = browser.new_context(viewport={'width': width, 'height': height},
                                 has_touch=True, color_scheme=theme, service_workers='block')
    subject = context.request.get(base + '/fixture/login/alice').json()['subject']
    page = context.new_page()
    ai_requests, ai_responses, errors = [], [], []
    page.on('request', lambda request: ai_requests.append({
        'url': request.url, 'body': request.post_data_json,
        'reader_subject': request.headers.get('x-reader-subject'),
    }) if '/reader/api/ai/' in request.url else None)
    page.on('response', lambda response: ai_responses.append({
        'status': response.status, 'content_type': response.headers.get('content-type'),
        'cache_control': response.headers.get('cache-control'),
    }) if '/reader/api/ai/' in response.url else None)
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
    page.goto(base + '/reader')
    expect(page.locator('#reader-account')).to_have_attribute('aria-label', '账户菜单')
    if page.locator('#continuity-views').is_visible():
        page.locator('#continuity-views').tap()
    page.locator('#view-bottom [data-view="social"]').tap()
    expect(page.locator('.social-entry')).to_have_count(1)
    page.locator('.social-entry .social-byline').tap()
    expect(page.locator('#reader-ai')).to_be_visible()
    assert not ai_requests, ai_requests
    before = context.request.get(base + '/fixture/status').json()
    original_html = page.locator('#article-content').inner_html()
    original_text = page.locator('#article-content').inner_text()
    title = page.locator('#article-title').inner_text()

    page.locator('#reader-ai').tap()
    expect(page.locator('#reader-ai-menu')).to_be_visible()
    assert not ai_requests, ai_requests
    page.locator('#reader-ai-summary').tap()
    expect(page.locator('#reader-ai-summary-copy')).to_contain_text('实时中文')
    expect(page.locator('#reader-ai-summary-status')).to_contain_text('已完成')
    expect(page.locator('#reader-ai-panel-title')).to_have_text('帖子总结')
    assert page.locator('#article-content').inner_html() == original_html
    assert '实时中文' not in page.locator('#article-content').inner_text()
    page.screenshot(path=str(output / 'social-mobile-signed-in-summary.png'))
    after_summary = context.request.get(base + '/fixture/status').json()
    assert after_summary['calls'] == before['calls'] + 1
    assert len(after_summary['usage']) == len(before['usage']) + 1
    summary_usage = after_summary['usage'][-1]
    assert summary_usage['kind'] == 'summary' and summary_usage['status'] == 'completed'
    assert summary_usage['actor_kind'] == 'user' and summary_usage['user_id'] == subject

    page.locator('#reader-ai-panel-close').tap()
    page.locator('#reader-ai').tap()
    expect(page.locator('#reader-ai-menu')).to_be_visible()
    page.locator('#reader-ai-translation-action').tap()
    expect(page.locator('#reader-ai-translation')).to_be_visible()
    expect(page.locator('#reader-ai-translation-state')).to_contain_text('翻译完成', timeout=10000)
    expect(page.locator('#reader-ai-translation-heading')).to_have_text(title)
    assert page.locator('#reader-ai-source-content').inner_text() == original_text
    expect(page.locator('#reader-ai-result-content')).to_contain_text('读指南。')
    assert page.locator('#article-content').inner_html() == original_html
    assert page.locator('#article-title').inner_text() == title
    assert ai_requests[1]['reader_subject'] == subject
    assert ai_requests[1]['body'] == {
        'feed_id': 'social-feed', 'guid': SOCIAL_GUID, 'kind': 'translation', 'language': 'zh',
    }
    page.screenshot(path=str(output / 'social-mobile-signed-in-translation.png'))
    after_translation = context.request.get(base + '/fixture/status').json()
    assert after_translation['calls'] == before['calls'] + 2
    assert len(after_translation['usage']) == len(before['usage']) + 2
    new_usage = after_translation['usage'][len(before['usage']):]
    assert {row['kind'] for row in new_usage} == {'summary', 'translation'}
    assert all(row['status'] == 'completed' and row['actor_kind'] == 'user'
               and row['user_id'] == subject for row in new_usage)

    # The same social entry and endpoint serve cached results without another
    # model invocation or usage charge.
    page.locator('#reader-ai-translation-close').tap()
    page.locator('#reader-ai').tap()
    page.locator('#reader-ai-summary').tap()
    expect(page.locator('#reader-ai-panel')).to_be_visible()
    expect(page.locator('#reader-ai-summary-status')).to_contain_text('已完成')
    page.locator('#reader-ai-panel-close').tap()
    page.locator('#reader-ai').tap()
    page.locator('#reader-ai-translation-action').tap()
    expect(page.locator('#reader-ai-translation')).to_be_visible()
    expect(page.locator('#reader-ai-translation-state')).to_contain_text('翻译完成', timeout=10000)
    cached = context.request.get(base + '/fixture/status').json()
    assert cached['generations'] == before['generations'] + 2
    assert cached['calls'] == after_translation['calls']
    assert len(cached['usage']) == len(after_translation['usage'])
    cached_replay_calls = cached['calls'] - after_translation['calls']
    cached_replay_usage = len(cached['usage']) - len(after_translation['usage'])
    assert cached_replay_calls == cached_replay_usage == 0
    assert len(ai_requests) == len(ai_responses) == 4
    assert all(request['url'].endswith('/reader/api/ai/generate')
               and request['body']['feed_id'] == 'social-feed'
               and request['body']['guid'] == SOCIAL_GUID
               and request['reader_subject'] == subject for request in ai_requests)
    assert all(response['status'] == 200
               and response['content_type'].startswith('text/event-stream')
               and response['cache_control'] == 'no-store' for response in ai_responses)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors, errors
    context.close()
    return {'viewport': [width, height], 'theme': theme, 'view': 'social',
            'identity': 'signed-in', 'real_touch_taps': True, 'actual_http_sse': True,
            'summary_and_translation': True, 'same_endpoint_and_feed_guid': True,
            'model_invocations_for_two_generations': 2, 'cached_requests_without_new_usage': 2,
            'body_unchanged': True, 'javascript_errors': errors,
            'requests': ai_requests, 'responses': ai_responses}


def notification_signed_in_flow(browser, base, output):
    from playwright.sync_api import expect

    width, height, theme = 390, 844, 'light'
    context = browser.new_context(viewport={'width': width, 'height': height},
                                 has_touch=True, color_scheme=theme, service_workers='block')
    subject = context.request.get(base + '/fixture/login/alice').json()['subject']
    page = context.new_page()
    ai_requests, ai_responses, errors = [], [], []
    page.on('request', lambda request: ai_requests.append({
        'url': request.url, 'body': request.post_data_json,
        'reader_subject': request.headers.get('x-reader-subject'),
    }) if '/reader/api/ai/' in request.url else None)
    page.on('response', lambda response: ai_responses.append({
        'status': response.status, 'content_type': response.headers.get('content-type'),
        'cache_control': response.headers.get('cache-control'),
    }) if '/reader/api/ai/' in response.url else None)
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
    page.goto(base + '/reader')
    expect(page.locator('#reader-account')).to_have_attribute('aria-label', '账户菜单')
    page.locator('#mobile-more-trigger').tap()
    page.locator('#mobile-more [data-view="notification"]').tap()
    expect(page.locator('.notification-list .entry')).to_have_count(1)
    page.locator('.notification-list .entry').first.tap()
    expect(page.locator('#reader-ai')).to_be_visible()
    expect(page.locator('#reader-ai-panel-title')).to_have_text('通知总结')
    expect(page.locator('#reader-ai-panel-caption')).to_have_text('只对当前通知生成')
    assert not ai_requests, ai_requests
    before = context.request.get(base + '/fixture/status').json()
    original_html = page.locator('#article-content').inner_html()
    original_text = page.locator('#article-content').inner_text()
    title = page.locator('#article-title').inner_text()

    page.locator('#reader-ai').tap()
    expect(page.locator('#reader-ai-menu')).to_be_visible()
    assert not ai_requests, ai_requests
    page.locator('#reader-ai-summary').tap()
    expect(page.locator('#reader-ai-summary-copy')).to_contain_text('实时中文')
    expect(page.locator('#reader-ai-summary-status')).to_contain_text('已完成')
    assert page.locator('#article-content').inner_html() == original_html
    assert '实时中文' not in page.locator('#article-content').inner_text()
    page.screenshot(path=str(output / 'notification-mobile-signed-in-summary.png'))
    after_summary = context.request.get(base + '/fixture/status').json()
    assert after_summary['calls'] == before['calls'] + 1
    assert len(after_summary['usage']) == len(before['usage']) + 1
    summary_usage = after_summary['usage'][-1]
    assert summary_usage['kind'] == 'summary' and summary_usage['status'] == 'completed'
    assert summary_usage['actor_kind'] == 'user' and summary_usage['user_id'] == subject

    page.locator('#reader-ai-panel-close').tap()
    page.locator('#reader-ai').tap()
    expect(page.locator('#reader-ai-menu')).to_be_visible()
    page.locator('#reader-ai-translation-action').tap()
    expect(page.locator('#reader-ai-translation')).to_be_visible()
    expect(page.locator('#reader-ai-translation-state')).to_contain_text('翻译完成', timeout=10000)
    expect(page.locator('#reader-ai-translation-heading')).to_have_text(title)
    assert page.locator('#reader-ai-source-content').inner_text() == original_text
    expect(page.locator('#reader-ai-result-content')).to_contain_text('读指南。')
    assert page.locator('#article-content').inner_html() == original_html
    assert page.locator('#article-title').inner_text() == title
    assert ai_requests[0]['body'] == {
        'feed_id': 'notification-feed', 'guid': NOTIFICATION_GUID,
        'kind': 'summary', 'language': 'zh',
    }
    assert ai_requests[1]['body'] == {
        'feed_id': 'notification-feed', 'guid': NOTIFICATION_GUID,
        'kind': 'translation', 'language': 'zh',
    }
    assert all(request['reader_subject'] == subject for request in ai_requests)
    page.screenshot(path=str(output / 'notification-mobile-signed-in-translation.png'))
    after_translation = context.request.get(base + '/fixture/status').json()
    assert after_translation['calls'] == before['calls'] + 2
    new_usage = after_translation['usage'][len(before['usage']):]
    assert {row['kind'] for row in new_usage} == {'summary', 'translation'}
    assert all(row['status'] == 'completed' and row['actor_kind'] == 'user'
               and row['user_id'] == subject for row in new_usage)

    page.locator('#reader-ai-translation-close').tap()
    page.locator('#reader-ai').tap()
    page.locator('#reader-ai-summary').tap()
    expect(page.locator('#reader-ai-panel')).to_be_visible()
    expect(page.locator('#reader-ai-summary-status')).to_contain_text('已完成')
    cached = context.request.get(base + '/fixture/status').json()
    assert cached['generations'] == before['generations'] + 2
    assert cached['calls'] == after_translation['calls']
    assert len(cached['usage']) == len(after_translation['usage'])
    cached_replay_calls = cached['calls'] - after_translation['calls']
    cached_replay_usage = len(cached['usage']) - len(after_translation['usage'])
    assert cached_replay_calls == cached_replay_usage == 0
    assert len(ai_requests) == len(ai_responses) == 3
    assert all(response['status'] == 200
               and response['content_type'].startswith('text/event-stream')
               and response['cache_control'] == 'no-store' for response in ai_responses)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors, errors
    context.close()
    return {'viewport': [width, height], 'theme': theme, 'view': 'notification',
            'identity': 'signed-in', 'real_touch_taps': True, 'actual_http_sse': True,
            'summary_and_translation': True, 'feed_id': 'notification-feed',
            'guid': NOTIFICATION_GUID, 'only_actual_generations_charged': True,
            'generated_requests': 2, 'usage_records_added': len(new_usage),
            'cached_replay_requests': 1, 'cached_replay_model_calls': cached_replay_calls,
            'cached_replay_usage_records': cached_replay_usage,
            'body_unchanged': True, 'javascript_errors': errors,
            'requests': ai_requests, 'responses': ai_responses}


def check_browser(base, output):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        guest = browser.new_context()
        before_guest = guest.request.get(base + '/fixture/status').json()
        direct = []
        for feed, guid in (
            ('stream-feed', 'urn:rss-pipeline:' + hashlib.sha256(b'desktop-light').hexdigest()),
            ('social-feed', SOCIAL_GUID), ('notification-feed', NOTIFICATION_GUID),
        ):
            for kind in ('summary', 'translation'):
                reply = guest.request.post(base + '/reader/api/ai/generate',
                                           headers={'Origin': base},
                                           data={'feed_id': feed, 'guid': guid,
                                                 'kind': kind, 'language': 'zh'})
                assert reply.status == 401 and reply.json()['code'] == 'authentication_required'
                direct.append({'feed': feed, 'kind': kind, 'status': reply.status})
        assert guest.request.get(base + '/fixture/status').json() == before_guest
        assert before_guest['calls'] == before_guest['generations'] == 0
        guest.close()
        for width, height, name in ((1440, 900, 'desktop-light'), (1440, 900, 'desktop-dark'),
                                    (390, 844, 'mobile-light'), (390, 844, 'mobile-dark')):
            theme = name.rsplit('-', 1)[1]
            contexts, pages, identities, errors, requests, responses = [], [], [], [], [], []
            for user in ('alice', 'bob'):
                context = browser.new_context(viewport={'width': width, 'height': height},
                                              service_workers='block', color_scheme=theme)
                identity = context.request.get(base + '/fixture/login/' + user).json()['subject']
                page = context.new_page()
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
                page.on('request', lambda request: requests.append({
                    'method': request.method, 'body': request.post_data_json,
                }) if '/reader/api/ai/' in request.url else None)
                page.on('response', lambda response: responses.append({
                    'status': response.status, 'content_type': response.headers.get('content-type'),
                    'cache_control': response.headers.get('cache-control'),
                }) if '/reader/api/ai/' in response.url else None)
                page.goto(base + '/reader')
                expect(page.locator('#reader-account')).to_have_attribute('aria-label', '账户菜单')
                expect(page.locator('.entry', has_text='Fixture ' + name)).to_be_visible()
                page.locator('.entry', has_text='Fixture ' + name).click()
                expect(page.locator('#reader-ai')).to_be_visible()
                contexts.append(context)
                pages.append(page)
                identities.append(identity)
            before = contexts[0].request.get(base + '/fixture/status').json()
            assert before['stream_calls'] == sum(result['stream_calls'] for result in results)
            assert before['calls'] == len(before['usage'])
            assert before['artifacts'] == 2 * len(results)
            assert not requests, requests
            a, b = pages
            a.locator('#reader-ai').click()
            a.locator('#reader-ai-summary').click()
            expect(a.locator('#reader-ai-summary-copy')).to_contain_text('实时中文')
            b.locator('#reader-ai').click()
            b.locator('#reader-ai-summary').click()
            for page in pages:
                expect(page.locator('#reader-ai-summary-status')).to_contain_text('已完成')
                expect(page.locator('#reader-ai-summary-copy')).to_have_text('实时中文 😀第二段\n\nevent: error')
            a.screenshot(path=str(output / (name + '-summary.png')))
            state = contexts[0].request.get(base + '/fixture/status').json()
            assert state['stream_calls'] == before['stream_calls'] + 1
            assert state['usage'][-1]['user_id'] == identities[0]
            assert state['usage'][-1]['status'] == 'completed'
            # Existing production parser reads actual HTTP SSE byte-by-byte too.
            parser_result = b.evaluate('''async ({subject, guid}) => {
                const {createSSEParser} = await import('/reader/assets/reader-ai.js');
                const response = await fetch('/reader/api/ai/generate', {
                    method: 'POST', credentials: 'same-origin', cache: 'no-store',
                    headers: {'Content-Type':'application/json', 'X-Reader-Subject':subject},
                    body: JSON.stringify({feed_id:'stream-feed', guid, kind:'summary', language:'zh'})
                });
                const events = [], parser = createSSEParser(event => events.push(event));
                const reader = response.body.getReader();
                while (true) {
                    const {done, value} = await reader.read();
                    if (done) break;
                    for (const byte of value) parser.feed(new Uint8Array([byte]));
                }
                parser.finish();
                return {status:response.status, events};
            }''', {'subject': identities[1], 'guid': 'urn:rss-pipeline:' + hashlib.sha256(name.encode()).hexdigest()})
            assert parser_result['status'] == 200
            assert [event['event'] for event in parser_result['events']] == ['meta', 'delta', 'done']
            assert parser_result['events'][0]['data']['cache'] == 'runtime'
            assert parser_result['events'][1]['data']['text'] == '实时中文 😀第二段\n\nevent: error'
            a.locator('#reader-ai-panel-close').click()
            a.locator('#reader-ai').click()
            a.locator('#reader-ai-summary').click()
            expect(a.locator('#reader-ai-summary-status')).to_contain_text('已完成')
            assert contexts[0].request.get(base + '/fixture/status').json()['calls'] == state['calls']
            a.locator('#reader-ai-panel-close').click()
            a.locator('#reader-ai').click()
            translation_before = contexts[0].request.get(base + '/fixture/status').json()
            a.evaluate('''() => {
                window.__readerAIFirstTranslationVisibleAt = null;
                const target = document.querySelector('#reader-ai-result-content');
                const observer = new MutationObserver(() => {
                    if (window.__readerAIFirstTranslationVisibleAt === null
                        && target.textContent.includes('读指南。')) {
                        window.__readerAIFirstTranslationVisibleAt = Date.now();
                        observer.disconnect();
                    }
                });
                observer.observe(target, {subtree:true, childList:true, characterData:true});
            }''')
            arm_response = contexts[0].request.post(base + '/fixture/translation-arm')
            assert arm_response.status == 200
            a.locator('#reader-ai-translation-action').click()
            expect(a.locator('#reader-ai-result-content')).to_have_text('读指南。', timeout=10000)
            assert a.locator('#reader-ai-result-content').evaluate(
                "e => e.childNodes.length === 1 && e.children.length === 0 "
                "&& e.firstChild.nodeType === Node.TEXT_NODE"
            )
            paused = contexts[0].request.get(base + '/fixture/status').json()
            assert paused['translation_paused'] is True
            if width < 768:
                a.locator('button[data-translation-focus="translated"]').click()
            expect(a.locator('#reader-ai-result-content')).to_be_in_viewport()
            a.screenshot(path=str(output / (name + '-first-delta.png')))
            visible_at = a.evaluate('window.__readerAIFirstTranslationVisibleAt')
            first_translation_delta = next(
                mark for mark in paused['provider_first_deltas'][
                    len(translation_before['provider_first_deltas']):
                ] if mark['kind'] == 'translation'
            )
            first_delta_to_visible_ms = visible_at - first_translation_delta['time'] * 1000
            assert 0 <= first_delta_to_visible_ms <= 500, {
                'provider_first_delta': first_translation_delta,
                'visible_at_ms': visible_at,
                'elapsed_ms': first_delta_to_visible_ms,
            }
            release_response = contexts[0].request.post(base + '/fixture/translation-release')
            assert release_response.status == 200
            expect(a.locator('#reader-ai-translation-state')).to_contain_text('翻译完成', timeout=10000)
            assert a.locator('#reader-ai-source-content').inner_text().count('Read the guide.') == 500
            assert a.locator('#reader-ai-result-content').inner_text().count('读指南。') == 500
            assert a.locator('#reader-ai-translation-heading').inner_text().startswith('Fixture ' + name)
            result = a.locator('#reader-ai-result-content')
            assert 0 < result.locator('p').count() < 500
            expect(result.locator('pre code')).to_have_text('dig github.com')
            expect(result.locator('a')).to_have_attribute('href', 'https://fixture.invalid/dns')
            expect(a.locator('#reader-ai-translation-error')).to_be_hidden()
            if width < 768:
                expect(a.locator('.reader-ai-translation-pane').first).to_have_class(
                    'reader-ai-translation-pane reader-ai-result-pane',
                )
            a.screenshot(path=str(output / (name + '-translation.png')))
            result.locator('a').scroll_into_view_if_needed()
            expect(result.locator('pre code')).to_be_in_viewport()
            expect(result.locator('a')).to_be_in_viewport()
            a.screenshot(path=str(output / (name + '-translation-end.png')))
            if width < 768:
                a.locator('button[data-translation-focus="original"]').click()
                expect(a.locator('.reader-ai-translation-pane').first).to_have_class(
                    'reader-ai-translation-pane reader-ai-source-pane',
                )
            assert not errors, errors
            after = contexts[0].request.get(base + '/fixture/status').json()
            assert after['active_flights'] == 0
            assert after['generations'] == before['generations'] + 2
            assert after['calls'] == len(after['usage'])
            assert after['stream_calls'] > state['stream_calls']
            assert len(requests) == len(responses) == 5
            assert all(response['status'] == 200
                       and response['content_type'].startswith('text/event-stream')
                       and response['cache_control'] == 'no-store' for response in responses)
            for page in pages:
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            # A fresh guest context must reach login without touching generation or usage.
            guest = browser.new_context(viewport={'width': width, 'height': height},
                                        color_scheme=theme, service_workers='block')
            page = guest.new_page()
            ai_requests, ai_responses = [], []
            page.on('request', lambda request: ai_requests.append({
                'url': request.url, 'body': request.post_data_json,
                'reader_subject': request.headers.get('x-reader-subject'),
            })
                    if '/reader/api/ai/' in request.url else None)
            page.on('response', lambda response: ai_responses.append({
                'status': response.status, 'content_type': response.headers.get('content-type'),
                'cache_control': response.headers.get('cache-control'),
            }) if '/reader/api/ai/' in response.url else None)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
            page.goto(base + '/reader')
            expect(page.locator('#reader-account')).to_have_attribute('aria-label', '登录')
            guest_name = 'guest-' + name
            page.locator('.entry', has_text='Fixture ' + guest_name).click()
            expect(page.locator('#reader-ai')).to_be_visible()
            for action in ('summary', 'translation-action'):
                page.locator('#reader-ai').click()
                page.locator('#reader-ai-' + action).click()
                login = page.get_by_role('dialog', name='登录漫读')
                expect(login).to_be_visible()
                expect(page.locator('#reader-ai-panel')).to_be_hidden()
                expect(page.locator('#reader-ai-translation')).to_be_hidden()
                page.screenshot(path=str(output / f'{name}-guest-{action}.png'))
                login.get_by_role('button', name='继续公开阅读').click()
                assert not ai_requests and not ai_responses
            assert guest.request.get(base + '/fixture/status').json() == after
            assert not errors, errors
            guest.close()
            results.append({'viewport': [width, height], 'theme': theme,
                            'anonymous_ai_requests': ai_requests, 'anonymous_ai_responses': ai_responses,
                            'guest_login_before_summary_and_translation': True,
                            'real_user_clicks': True,
                            'real_http_sse': True, 'shared_stream_calls': 1,
                            'late_subscriber_prefix': True, 'runtime_cache_no_call': True,
                            'actual_fetch_bytewise_parser': parser_result,
                            'provider_first_delta_to_dom_visible_ms': round(first_delta_to_visible_ms, 3),
                            'page_load_ai_requests': 0, 'requests': requests, 'responses': responses,
                            'source_paragraphs': 500, 'translation_paragraphs': result.locator('p').count(),
                            'translated_phrases': 500, 'code_and_link': True, 'title_original': True,
                            'javascript_errors': errors, 'ledger': after,
                            'stream_calls': after['stream_calls'] - before['stream_calls']})
            for context in contexts:
                context.close()
        social = social_signed_in_flow(browser, base, output)
        notification = notification_signed_in_flow(browser, base, output)
        result = {'browser': browser.version, 'source_root': str(ROOT),
                  'fixture': 'isolated SQLite + synthetic LiteLLM boundary, actual /generate and reader UI',
                  'guest_direct': direct, 'guest_ledger': before_guest,
                  'matrix': results, 'social_ai': social, 'notification_ai': notification}
        browser.close()
    return result


def check_notification_browser(base, output):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        notification = notification_signed_in_flow(browser, base, output)
        result = {'browser': browser.version, 'source_root': str(ROOT),
                  'fixture': 'isolated SQLite + synthetic LiteLLM boundary, actual /generate and reader UI',
                  'notification_ai': notification}
        browser.close()
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--state', type=Path)
    parser.add_argument('--port', type=int)
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--notification-only', action='store_true')
    args = parser.parse_args()
    if args.serve:
        serve(args.state, args.port)
        return
    if args.artifacts is None:
        parser.error('--artifacts is required for browser verification')
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), 'Evidence must stay outside the repo'
    output.mkdir(parents=True, exist_ok=True)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryDirectory(prefix='reader-ai-integration-') as state:
        with (output / 'browser-fixture.log').open('w') as log:
            process = subprocess.Popen([sys.executable, __file__, '--serve',
                                        '--state', state, '--port', str(port)],
                                       cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT)},
                                       stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urlopen(base + '/healthz', timeout=.3).close()
                        break
                    except OSError:
                        if process.poll() is not None:
                            raise RuntimeError('fixture server exited')
                        time.sleep(.1)
                else:
                    raise RuntimeError('fixture server did not start')
                result = (check_notification_browser(base, output) if args.notification_only
                          else check_browser(base, output))
                (output / 'browser-results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == '__main__':
    main()
