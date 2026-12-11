"""T-70 social timeline regressions in Chromium against the isolated reader fixture.

Run with --base-url for tests/reader_views_fixture.py and --artifacts outside git.
All feed bodies below are synthetic; public design samples never enter the repo.
"""

import argparse
import json
import re
from email.utils import format_datetime
from html import escape
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_design import contrast
from browser_reader_views import no_overflow, source
from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
LONG_TITLE = "很长的社区真实标题用于验证两行截断。" * 15
LONG_NAME = "很长的作者姓名用于验证省略与完整阅读。" * 15
TOTAL = 21
SUBSCRIPTIONS = [
    {"id": name, "workflow_id": name, "title": title, "view": "social", "status": "ready",
     "url": "/feeds/" + name + ".xml"}
    for name, title in (("x-subscriptions", "X 订阅"), ("community", "社区"), ("empty", "空来源"))
]


def item(identity, title, body, source="测试作者", sid="x", link=None, author="", date=True):
    return {
        "id": identity, "title": title, "body": body, "source": source, "sid": sid,
        "link": link or f"https://x.com/fixture/status/{identity}", "author": author, "date": date,
    }


def fixtures(base):
    def image(i):
        return f'<img src="{base}/fixtures/mountain.jpg?image={i}" alt="合成配图 {i}">'
    quote = ('<blockquote class="rsshub-quote"><p class="rsshub-quote-author">引用作者</p><p>'
             + "引用内容与独立的链接。" * 40 + '<a href="https://example.org/quote">引用原帖</a></p>'
             f'<video poster="{base}/fixtures/mountain.jpg?poster=1"><source src="https://example.org/video.mp4"></video>'
             '</blockquote>')
    original = "<p>原帖正文，不重述标题。</p>" + quote + "<p>引用之后的正文。</p>"
    published = ('<p><strong>AI 摘要</strong></p><p>合成摘要内容。</p><hr>'
                 '<p><strong>AI 翻译</strong></p><p>合成译文内容。</p>' + quote
                 + '<hr><p><strong>原文</strong></p>' + original)
    x = [
        item("short", "[测试作者] 这是被硬切的假标题", '短帖正文，只出现一次。<a href="https://example.org/read">正文链接</a>'),
        item("quote", "[测试作者] 重复的假标题", published),
        item("long", "[测试作者] 长帖假标题", "<p>" + "长帖子需要按真实行数截断，同时保留完整的阅读入口。" * 45 + "</p>"),
        item("gallery", "[测试作者] 图库假标题", '<p><strong>AI 翻译</strong></p><p>译文。</p>' + image(1)
             + '<hr><p><strong>原文</strong></p><p>原帖三张图片。</p>' + image(1) + image(2) + image(3) + image(1)),
        item("single", "[测试作者] 单图假标题", '<p>自然比例单图。</p>' + image(4)),
        item("unknown", "不能从这个标题推定作者", '<p>没有作者字段的帖子。</p>', source=""),
        item("empty", "[测试作者] 只有假标题", ""),
        item("fallback", "[测试作者] 发布内容回退", '<p><strong>AI 摘要</strong></p><p>没有原文标记时保留发布内容。</p>'),
        item("two", "[测试作者] 两图", image(5) + image(6)),
        item("plain-quote", "[测试作者] 普通引文", '<p>普通引文前。</p><blockquote>没有社交引用语义的文字。</blockquote><p>普通引文后。</p>'),
        item("unsafe", "[测试作者] 安全预览", '<p>可阅读的内容。</p><script>window.badFeed=true</script><img src="javascript:alert(1)"><a href="javascript:alert(1)">不安全链接</a>'),
        item("sections", "[测试作者] 原文在前", '<p><strong>原文</strong></p><p>仅此原文。</p><hr><p><strong>AI 翻译</strong></p><p>后续译文不可混入列表。</p>'),
        item("nested", "[测试作者] 嵌套引用", '<div class="rsshub-quote"><p>第一层引用。</p><blockquote class="rsshub-quote"><p class="rsshub-quote-author">仅属于内层的作者</p><p>更深引用。</p></blockquote></div>'
             '<div class="rsshub-reply-context"><blockquote><a href="https://example.org/author">第二引用作者</a><p>第二引用正文。</p></blockquote></div>'),
        item("video", "[测试作者] 没有视频封面", '<video><source src="https://example.org/video.mp4"></video>'),
        item("interleaved", "[测试作者] 图文交错", '<p>文字 A。</p>' + image(60) + '<p>文字 B。</p>' + image(61) + image(62)
             + '<div class="rsshub-quote"><p>引用边界。</p></div>' + image(63)
             + f'<video poster="{base}/fixtures/mountain.jpg?poster=2"></video>' + image(64) + image(65)),
    ]
    community = [
        item("community", "[V2EX 最热主题] 社区的真实标题", "<p>" + "这是社区长文，保留真实标题并控制时间线的文字预算。" * 35 + "</p>",
             source="V2EX 最热主题", sid="v2ex", link="https://www.v2ex.com/t/fixture"),
        item("thirteen", "[LINUX DO 热门话题] 十三张图片的社区帖子", '<p>多图内容与图片总数保持一致。</p>' + "".join(image(20 + i) for i in range(13)),
             source="LINUX DO 热门话题", sid="linux", link="https://linux.do/t/fixture"),
        item("cover", "[B站每周必看] 视频的真实标题", '<p>视频的真实标题</p>' + image(40), source="B站每周必看", sid="bili", date=False,
             link="https://www.bilibili.com/video/fixture"),
        item("author", "[V2EX 最热主题] 已知作者的社区帖", '<p>显式作者字段优先。</p>', source="V2EX 最热主题", sid="v2ex", author="真实字段作者",
             link="https://www.v2ex.com/t/author"),
        item("broken", "[LINUX DO 热门话题] 图片失败仍可阅读", f'<p>图片失败保留正文。</p><img src="{base}/fixtures/missing.jpg" alt="失败配图">',
             source="LINUX DO 热门话题", sid="linux", link="https://linux.do/t/broken"),
        item("long-name", "[V2EX 最热主题] " + LONG_TITLE, '<p>长名称也不撑宽时间线。</p>', source="V2EX 最热主题", sid="v2ex", author=LONG_NAME,
             link="https://www.v2ex.com/t/long-name"),
    ]
    return {"x-subscriptions": x, "community": community}


def feed_xml(entries):
    from datetime import UTC, datetime, timedelta

    rows = []
    for index, value in enumerate(entries):
        published = format_datetime(datetime.now(UTC) - timedelta(minutes=index + 10))
        rows.append(
            f"<item><guid>{fixture_guid(value['id'])}</guid><title>{escape(value['title'])}</title>"
            f"<link>{escape(value['link'])}</link>"
            + (f"<pubDate>{published}</pubDate>" if value["date"] else "")
            + (f"<dc:creator>{escape(value['author'])}</dc:creator>" if value["author"] else "")
            + f'<source id="{value["sid"]}" view="social">{escape(value["source"])}</source>'
            + f"<content:encoded><![CDATA[{value['body']}]]></content:encoded></item>"
        )
    return ('<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>合成社媒</title>'
            + "".join(rows) + "</channel></rss>")


def install_routes(context, base):
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={"subscriptions": SUBSCRIPTIONS}))
    data = {**fixtures(base), "empty": []}
    entries = [{"feed_id": feed, "guid": fixture_guid(entry["id"]), "read": False}
               for feed, items in data.items() for entry in items]
    views = {view: {"total": 0, "unread": 0, "entries": []}
             for view in ("article", "social", "picture", "video", "notification", "podcast")}
    views["social"].update(total=len(entries), unread=len(entries), entries=entries)
    context.route("**/reader/api/view-counts", lambda route: route.fulfill(
        json={"subject": None, "views": views}))
    for name, entries in data.items():
        context.route(f"**/feeds/{name}.xml", lambda r, _request, body=feed_xml(entries): r.fulfill(content_type="application/rss+xml", body=body))


def row(page, identity, feed="x-subscriptions"):
    key = json.dumps([feed, fixture_guid(identity)], separators=(",", ":"))
    return page.locator("[data-entry=" + json.dumps(key) + "]")


def choose_social(page):
    if page.viewport_size["width"] < 768 and page.locator("body.continuity").count():
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(nav + ' [data-view="social"]').click()
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    page.evaluate("document.fonts.ready")


def close_reader(page):
    page.keyboard.press("Escape")
    expect(page.locator("#reader-layer")).not_to_be_visible()


def walk(page, context, base, out, width, theme):
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    choose_social(page)
    short = row(page, "short")
    expect(short.locator(".social-title, .entry-title, .entry-excerpt")).to_have_count(0)
    expect(short.locator(".social-identity")).to_have_text("测试作者")
    expect(short.locator(".social-more")).to_be_hidden()
    assert "假标题" not in short.inner_text()
    with page.expect_popup() as popup:
        short.get_by_role("link", name="正文链接").click()
    assert popup.value.url == "https://example.org/read"
    popup.value.close()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(short).to_have_class(re.compile("unread"))
    page.screenshot(path=str(out / f"short-{width}-{theme}.png"))
    short.focus()
    page.keyboard.press("Space")
    expect(page.locator("#reader-layer")).to_be_visible()
    expect(page.locator("#article-title")).to_have_class("social-accessible-title")
    expect(page.locator("#article-origin")).to_be_hidden()
    expect(page.locator("#reading-meta")).to_be_hidden()
    expect(page.locator("#social-reading-meta .social-identity")).to_have_text("测试作者")
    expect(page.locator("#social-reading-meta .social-avatar")).to_be_visible()
    expect(page.locator("#social-reading-meta .social-time")).to_be_visible()
    expect(page.locator("#social-reading-meta .social-origin")).to_have_text("X")
    expect(page.locator(".reader-article .social-avatar:visible, .reader-article .source-monogram:visible")).to_have_count(1)
    expect(page.locator("#article-content")).to_contain_text("短帖正文，只出现一次。")
    expect(short).to_have_class(re.compile("read"))
    page.screenshot(path=str(out / f"reader-short-{width}-{theme}.png"))
    close_reader(page)
    expect(short).to_be_focused()
    interleaved = row(page, "interleaved")
    expect(interleaved.locator(".social-media")).to_have_count(3)
    expect(interleaved.locator(".social-media .social-image")).to_have_count(4)
    expect(interleaved.locator(".social-more-images")).to_have_text("+2")
    flow = interleaved.locator(".social-post-content").evaluate("""e=>[...e.children].map(n=>
      n.matches('.social-body') ? n.textContent.trim() :
      n.matches('.social-media') ? [...n.querySelectorAll('img')].map(i=>i.alt).join(',') :
      n.matches('blockquote') ? '引用边界' : n.matches('a') ? '视频封面' : '阅读全文')""")
    assert flow == ['文字 A。', '合成配图 60', '文字 B。', '合成配图 61,合成配图 62', '引用边界', '合成配图 63', '视频封面', '阅读全文'], flow
    interleaved.locator(".social-image").last.click()
    expect(page.locator("#lightbox-position")).to_have_text("4 / 6")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#lightbox-position")).to_have_text("6 / 6")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    expect(interleaved.locator(".social-image").last).to_be_focused()
    interleaved.evaluate("e=>e.scrollIntoView({block:'start'})")
    interleaved.locator(".social-media img").evaluate_all("es=>Promise.all(es.map(e=>e.decode()))")
    assert interleaved.locator(".social-media img").evaluate_all("es=>es.every(e=>e.complete && e.naturalWidth>0)")
    page.screenshot(path=str(out / f"interleaved-{width}-{theme}.png"))

    q = row(page, "quote")
    assert "合成摘要" not in q.inner_text() and "合成译文" not in q.inner_text()
    expect(q.locator(".social-quote")).to_have_count(1)
    expect(q.locator(".social-more-quote")).to_be_visible()
    assert q.locator(".social-post-content").evaluate("e => [...e.children].map(c=>c.className)")[:3] == ["social-body", "social-quote", "social-body"]
    q.locator(".social-more-quote").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    assert page.locator("#article-content .content-label").all_text_contents() == ["AI 摘要", "AI 翻译", "原文"]
    assert page.locator("#article-content .social-reader-quote").count() == 2
    last_quote = page.locator(".social-reader-quote").last
    expect(last_quote).to_be_in_viewport()
    page.wait_for_function("document.querySelectorAll('.social-reader-quote')[1].getBoundingClientRect().y < 180")
    close_reader(page)

    long = row(page, "long")
    expect(long.locator(".social-more")).to_be_visible()
    metrics = long.locator(".social-body").evaluate("e=>({height:e.clientHeight,line:parseFloat(getComputedStyle(e).lineHeight)})")
    assert 5.9 < metrics["height"] / metrics["line"] < 6.1, metrics
    community = row(page, "community", "community")
    expect(community.locator(".social-title")).to_have_text("社区的真实标题")
    expect(community.locator(".social-identity")).to_have_text("作者未提供")
    expect(community.locator(".social-avatar")).to_have_class(re.compile("source-fallback"))
    metrics = community.locator(".social-body").evaluate("e=>({height:e.clientHeight,line:parseFloat(getComputedStyle(e).lineHeight)})")
    assert 2.9 < metrics["height"] / metrics["line"] < 3.1, metrics
    community.locator(".social-more").click()
    expect(page.locator("#article-title")).to_have_text("社区的真实标题")
    page.screenshot(path=str(out / f"reader-community-{width}-{theme}.png"))
    close_reader(page)

    gallery = row(page, "gallery")
    expect(gallery.locator(".social-media .social-image")).to_have_count(3)
    for identity in ("two", "gallery"):
        target = row(page, identity)
        target.evaluate("e=>e.scrollIntoView({block:'start'})")
        target.locator("img").evaluate_all("es=>Promise.all(es.map(e=>e.decode()))")
        page.screenshot(path=str(out / f"grid-{identity}-{width}-{theme}.png"))
    thirteen = row(page, "thirteen", "community")
    expect(thirteen.locator(".social-media .social-image")).to_have_count(4)
    expect(thirteen.locator(".social-more-images")).to_have_text("+9")
    thirteen.locator(".social-image").last.scroll_into_view_if_needed()
    thirteen.locator(".social-image img").last.evaluate("e=>e.decode()")
    thirteen.locator(".social-image").last.evaluate("""e=>e.addEventListener('pointerdown', () => {
      window.socialClickTop = document.querySelector('#timeline-scroll').scrollTop;
    }, {once:true})""")
    thirteen.locator(".social-image").last.click()
    before = page.evaluate("window.socialClickTop")
    expect(page.locator("#image-lightbox")).to_be_visible()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("4 / 13")
    for _ in range(9):
        page.keyboard.press("ArrowRight")
    expect(page.locator("#lightbox-position")).to_have_text("13 / 13")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    expect(thirteen.locator(".social-image").last).to_be_focused()
    expect(page.locator("#timeline-scroll")).to_have_js_property("scrollTop", before)
    expect(thirteen).to_have_class(re.compile("read"))
    page.go_forward()
    expect(page.locator("#image-lightbox")).to_be_visible()
    expect(page.locator("#lightbox-position")).to_have_text("13 / 13")
    page.go_back()
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    thirteen.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#article-content img")).to_have_count(13)
    page.locator("#article-content img").last.click()
    expect(page.locator("#lightbox-position")).to_have_text("13 / 13")
    page.keyboard.press("Escape")
    expect(page.locator("#image-lightbox")).not_to_be_visible()
    expect(page.locator("#reader-layer")).to_be_visible()
    close_reader(page)

    cover = row(page, "cover", "community")
    expect(cover.locator(".social-time")).to_have_text("时间未提供")
    expect(cover.locator(".social-body")).to_have_count(0)
    expect(cover.locator(".social-cover-caption")).to_have_text("视频封面 · 前往原文")
    expect(row(page, "unknown").locator(".social-identity")).to_have_text("作者未提供")
    expect(row(page, "author", "community").locator(".social-identity")).to_have_text("真实字段作者")
    expect(row(page, "empty").locator(".social-body-empty")).to_be_visible()
    expect(row(page, "fallback").locator(".social-more")).to_be_visible()
    expect(row(page, "two").locator(".social-image")).to_have_count(2)
    expect(row(page, "plain-quote").locator(".social-quote")).to_have_count(0)
    expect(row(page, "plain-quote").locator("blockquote")).to_have_count(1)
    expect(row(page, "unsafe").locator("script, img[src^='javascript:'], a[href^='javascript:']")).to_have_count(0)
    assert not page.evaluate("Boolean(window.badFeed)")
    assert "后续译文" not in row(page, "sections").inner_text()
    long_name = row(page, "long-name", "community")
    expect(long_name.locator(".social-identity")).to_have_attribute("title", LONG_NAME)
    expect(long_name.locator(".social-more")).to_be_visible()
    title_size = long_name.locator(".social-title").evaluate("e=>({height:e.clientHeight,line:parseFloat(getComputedStyle(e).lineHeight)})")
    assert 1.9 < title_size["height"] / title_size["line"] < 2.1, title_size
    expect(row(page, "video").locator("video")).to_have_count(0)
    expect(row(page, "video").locator(".social-original-link")).to_have_attribute("href", "https://x.com/fixture/status/video")
    nested = row(page, "nested")
    expect(nested.locator(".social-quote")).to_have_count(2)
    expect(nested.locator(".social-quote-author").first).to_have_text("引用内容")
    expect(nested.locator(".social-quote-author").last).to_have_text("第二引用作者")
    expect(nested.locator(".social-more-quote").first).to_be_visible()
    nested.locator(".social-more-quote").first.click()
    expect(page.locator("#article-content .social-reader-quote")).to_have_count(3)
    expect(page.locator("#article-content")).to_contain_text("更深引用。")
    close_reader(page)
    broken = row(page, "broken", "community")
    broken.scroll_into_view_if_needed()
    expect(broken.locator(".social-image-error")).to_have_text("图片未能加载")
    expect(broken.locator(".social-body")).to_have_text("图片失败保留正文。")
    no_overflow(page)

    # Both themes, long-name stress, text enlargement and all-read remain legible.
    colors = contrast(page, [".social-body", ".social-title", ".social-identity", ".social-time", ".social-origin"])
    assert min(v["ratio"] for v in colors) >= 4.5, colors
    page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
    expect(page.locator("#list-meta")).to_have_attribute("aria-hidden", "false")
    page.locator("#mark-workflow-read").click()
    expect(page.locator(".social-entry.unread")).to_have_count(0)
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    expect(page.locator("#unread-summary")).to_have_text("0 条未读")
    page.screenshot(path=str(out / f"all-read-{width}-{theme}.png"))
    page.locator("#undo-read").click()
    expect(page.locator(".social-entry.unread").first).to_be_visible()
    page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
    page.screenshot(path=str(out / f"timeline-{width}-{theme}.png"))
    page.locator(".social-body, .social-title").evaluate_all("nodes=>nodes.forEach(e=>e.style.fontSize=(parseFloat(getComputedStyle(e).fontSize)*2)+'px')")
    no_overflow(page)

    # Refresh failures keep old posts, and empty sources differ from no sources.
    def failed_feed(route):
        route.fulfill(status=503, body="fixture unavailable")
    context.route("**/feeds/community.xml", failed_feed)
    page.locator("#continuity-refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    expect(page.locator("#feed-status")).to_contain_text("已保留")
    source(page, "空来源")
    expect(page.locator("#empty-title")).to_have_text("这里还没有帖子")
    expect(page.locator("#feed-status")).to_be_hidden()
    source(page, "X 订阅")
    expect(page.locator("#feed-status")).to_be_hidden()
    source(page, "社区")
    expect(page.locator(".social-entry")).to_have_count(6)
    expect(page.locator("#feed-status")).to_contain_text("已保留")
    source(page, "全部")
    context.unroute("**/feeds/community.xml", failed_feed)
    page.locator("#continuity-refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(row(page, "short")).to_have_class(re.compile("read"))
    source(page, "空来源")
    expect(page.locator(".social-entry")).to_have_count(0)
    expect(page.locator("#empty-title")).to_have_text("这里还没有帖子")
    page.screenshot(path=str(out / f"empty-source-{width}-{theme}.png"))
    page.locator("#empty-action").click()
    expect(page.locator(".social-entry")).to_have_count(TOTAL)
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={"subscriptions": []}))
    page.locator("#continuity-refresh").click()
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#empty-title")).to_have_text("还没有社媒订阅")
    page.screenshot(path=str(out / f"no-sources-{width}-{theme}.png"))
    return {"shape_checks": True, "links_do_not_open_reader": True, "original_section_and_published_order": True,
            "clamps_6_3_2": True, "gallery_4_plus9_full13": True, "history_focus_scroll": True,
            "read_and_undo": True, "safe_html": True, "contrast_min": min(v["ratio"] for v in colors), "text_200_percent": True,
            "partial_failure_retains_posts": True, "errors_scoped_to_subscription": True, "distinct_empty_states": True, "nested_quotes": True,
            "interleaved_sequence_and_total_media_budget": True}


def settings_view_changes(page, base, out, prefix):
    """A settings return can reclassify the same published body in both directions."""
    login = page.context.request.post(base + "/reader/api/auth/login",
                                      data={"token": "views-fixture-only"},
                                      headers={"Origin": base})
    assert login.ok
    mode = {"view": "social"}
    page.route("**/reader/api/subscriptions", lambda route: route.fulfill(json={
        "subscriptions": [{**s, "view": mode["view"]} if s["id"] == "x-subscriptions" else s
                          for s in SUBSCRIPTIONS],
    }))
    page.goto(base + "/reader?view=social")
    expect(page.locator("#refresh")).to_be_enabled()
    choose_social(page)
    row(page, "quote").locator(".social-byline").click()
    expect(page.locator("#article-content .social-reader-quote")).to_have_count(2)
    expect(page.locator("#article-content video")).to_have_count(0)
    for view in ("article", "social"):
        # Reach settings through the visible account menu, without config writes.
        close_reader(page)
        page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
        page.locator("#reader-account").click()
        page.locator('dialog.ac-menu [data-settings-tab="account"]').click()
        expect(page.locator("#settings-root")).to_be_visible()
        mode["view"] = view
        page.locator('#settings-root [data-return]:visible').first.click()
        expect(page.locator("#settings-root")).to_be_hidden()
        expect(page.locator("#refresh")).to_be_enabled()
        if page.viewport_size["width"] < 768:
            page.locator("#continuity-views").click()
        nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
        page.locator(nav + f' [data-view="{view}"]').click()
        row(page, "quote").locator(".social-byline" if view == "social" else ".entry-source").click()
        expect(page.locator("#reader-layer")).to_be_visible()
        expect(page.locator("#article-content .social-reader-quote")).to_have_count(2 if view == "social" else 0)
        expect(page.locator("#article-content video")).to_have_count(0)
        if view == "social":
            expect(page.locator("#article-origin")).to_be_hidden()
            expect(page.locator("#social-reading-meta")).to_be_visible()
        else:
            expect(page.locator("#article-origin")).to_be_visible()
            expect(page.locator("#article-origin")).to_contain_text("测试作者")
            expect(page.locator("#article-origin .source-monogram")).to_be_visible()
            expect(page.locator("#social-reading-meta")).to_be_hidden()
        page.screenshot(path=str(out / f"reader-reclassified-{view}-{prefix}.png"))
        assert page.locator("#article-content .content-label").all_text_contents() == ["AI 摘要", "AI 翻译", "原文"]
        expect(page.locator("#reader-dock, #previous-article, #next-article, #wake-tools")).to_have_count(0)
    close_reader(page)
    return {"same_body_reclassified_both_directions": True, "published_artifacts_preserved": True,
            "corner_tools_preserved": True, "social_identity_not_duplicated": True,
            "article_origin_restored": True}


def reading_pointer_targets(page, base, out, prefix):
    """Only visible reading tools may intercept clicks over a social post."""
    destination = "https://example.org/social-reading-link"
    body = (f'<p><a href="{destination}">' + "正文链接可以点击。" * 30 + "</a></p>") * 12
    page.route("**/feeds/x-subscriptions.xml", lambda route: route.fulfill(
        content_type="application/rss+xml",
        body=feed_xml([item("pointer-targets", "[测试作者] 点击区域验证", body)]),
    ))
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    if page.viewport_size["width"] < 768:
        page.locator("#continuity-views").click()
    nav = "#view-bottom" if page.viewport_size["width"] < 768 else "#view-rail"
    page.locator(nav + ' [data-view="social"]').click()
    row(page, "pointer-targets").locator(".social-byline").click()
    expect(page.locator("#reader-layer")).to_be_visible()
    page.locator("[data-reader-pin]").click()
    expect(page.locator("#back-to-top")).to_be_hidden()
    slot = page.locator("#back-to-top").evaluate("e => e.getBoundingClientRect().toJSON()")
    x, y = slot["x"] + slot["width"] / 2, slot["y"] + slot["height"] / 2
    if page.viewport_size["width"] < 768:
        # Align a real line of the published link with the reserved hidden slot.
        offset = page.locator("#article-content a").evaluate_all("""(anchors, point) => {
          const viewport = document.querySelector('#article-view').clientHeight;
          for (const anchor of anchors) for (const r of anchor.getClientRects()) {
            const offset = r.y + r.height / 2 - point.y;
            if (r.left <= point.x && r.right > point.x && offset > 40 && offset < viewport) return offset;
          }
          throw Error('No link line under the reserved slot');
        }""", {"x": x, "y": y})
        page.locator("#article-view").evaluate("(e, offset) => e.scrollTop = offset", offset)
        page.wait_for_timeout(100)
    page.screenshot(path=str(out / f"reader-pointer-targets-{prefix}.png"))
    hit = page.evaluate("""point => {
      const at = document.elementFromPoint(point.x, point.y);
      return {tool: Boolean(at?.closest('#reader-tools')), href: at?.closest('a')?.href};
    }""", {"x": x, "y": y})
    assert not hit["tool"], hit
    if page.viewport_size["width"] < 768:
        assert hit["href"] == destination, hit
        with page.expect_popup() as popup:
            page.mouse.click(x, y)
        assert popup.value.url == destination
        popup.value.close()
    # The visible original control stays clickable and in its original position.
    with page.expect_popup() as popup:
        page.locator("#original-link").click()
    assert popup.value.url == "https://x.com/fixture/status/pointer-targets"
    popup.value.close()
    page.locator("[data-reader-pin]").click()
    page.locator("#article-view").focus()
    page.mouse.move(page.viewport_size["width"] / 2, page.viewport_size["height"] / 2)
    for _ in range(4):
        page.mouse.wheel(0, 120)
        page.wait_for_timeout(30)
    expect(page.locator("#reader-tools")).to_have_attribute("aria-hidden", "true")
    assert page.locator("#reader-tools").evaluate("""tools => [...tools.querySelectorAll('.reader-tool')].every(button => {
      const r = button.getBoundingClientRect();
      return !tools.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    })"""), "Hidden chrome must not intercept clicks"
    return {"reserved_slot_passes_clicks": True, "body_link_click": page.viewport_size["width"] < 768,
            "visible_original_link_works": True, "hidden_chrome_not_clickable": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}, "Use an isolated local fixture"
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside git"
    out.mkdir(parents=True, exist_ok=True)
    errors = []
    external = []
    result = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        result["chromium"] = browser.version
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme, service_workers="block")
                # External anchors can be tested without contacting their hosts.
                def external_route(route):
                    if urlparse(route.request.url).hostname not in {"127.0.0.1", "localhost"}:
                        external.append(route.request.url)
                        route.fulfill(body="synthetic external destination")
                    else:
                        route.continue_()
                context.route("**/*", external_route)
                install_routes(context, args.base_url)
                page = context.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                print(f"Testing {width}-{theme}", flush=True)
                result[f"{width}-{theme}"] = walk(page, context, args.base_url, out, width, theme)
                result[f"{width}-{theme}"]["settings_view_changes"] = settings_view_changes(page, args.base_url, out, f"{width}-{theme}")
                result[f"{width}-{theme}"]["reading_pointer_targets"] = reading_pointer_targets(page, args.base_url, out, f"{width}-{theme}")
                context.close()
        browser.close()
    assert not errors, errors
    result["javascript_errors"] = errors
    result["intercepted_external_anchors"] = external
    (out / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
