import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions.full_text import (
    Params,
    _extract_html,
    comparison_text,
    extract_article,
    run,
)
from rss_pipeline.items import Item, plain_text
from rss_pipeline.network import FetchResponse


def item(content):
    return Item(
        guid="article", title="研究发现新的材料", link="https://example.org/article",
        published=None, content=content, summary="摘要", source="Fixture",
    )


def fetcher(body):
    return SimpleNamespace(get=AsyncMock(return_value=FetchResponse(
        200, {"Content-Type": "text/html; charset=utf-8"}, body,
        "https://example.org/article",
    )))


def test_solidot_shaped_furniture_is_removed_and_body_image_survives():
    body = "研究人员公布了新的实验结果，材料在不同温度下表现稳定，后续研究将验证其应用价值。" * 5
    html = (
        '<html><body><main><article><h1>研究发现新的材料</h1>'
        '<div class="talk_time">由 奇客 发表于 2026年12月07日 12时20分</div>'
        '<div class="block_r"><h2>消息</h2><b>本文已被查看 99 次</b></div>'
        '<p>浏览次数：12,345</p>'
        '<a href="/search?tid=1"><img src="/images/topics/science.png" alt="科学栏目"></a>'
        f'<p>{body}</p><p><img src="/photos/experiment.jpg" width="1200" height="800"></p>'
        '<div class="share"><a href="https://service.weibo.com/share/share.php?url=a">微博</a></div>'
        '<p><a href="https://twitter.com/intent/tweet?url=a">分享链接</a></p>'
        '<footer>关于本站 联系我们</footer></article></main></body></html>'
    ).encode()
    extracted = _extract_html(html, "https://example.org/article")
    assert extracted and body in plain_text(extracted)
    for furniture in (
        "奇客", "发表于", "浏览次数", "12,345", "查看", "消息", "science.png",
        "微博", "分享链接", "关于本站",
    ):
        assert furniture not in extracted
    assert "experiment.jpg" in extracted
    assert 'width="1200"' in extracted and 'height="800"' in extracted


def test_plaintext_length_accepts_article_despite_long_feed_markup(monkeypatch):
    original = item('<p>' + '<span title="very long attribute">摘要内容</span>' * 20 + '</p>')
    article = '<p>' + '有效正文' * 40 + '</p>'
    assert len(original.content) > len(article)
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: article)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert plain_text(result.item.content) == plain_text(article)
    assert result.metadata["feed_text_length"] == 80
    assert result.metadata["extracted_text_length"] == 160


def test_reference_only_growth_does_not_replace_full_feed(monkeypatch):
    body = '研究人员公布了新的实验结果，后续研究将验证其应用价值。' * 5
    original = item(f'<p>{body}</p>')
    article = f'<h2>{original.title}</h2><p>{body}<br>https://example.org/source</p>'
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: article)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert result.item == original
    assert result.metadata["extracted_text_length"] == result.metadata["feed_text_length"]
    assert result.metadata["extracted_raw_text_length"] > result.metadata["feed_raw_text_length"]
    # Cleaned extraction remains useful for callers and retains citations.
    extracted = asyncio.run(extract_article(fetcher(b"html"), original.link))
    assert 'https://example.org/source' in extracted


def test_comparison_metric_preserves_inline_links_and_prose():
    content = (
        '<h1>Article title</h1><p>Use <a href="https://example.org">the original study</a>.</p>'
        '<p>The endpoint https://example.org/api returns data.</p>'
        '<p>https://example.org/reference<br>https://example.org/reference2</p>'
    )
    assert comparison_text(content, 'Article title') == (
        'Use the original study. The endpoint https://example.org/api returns data.'
    )


def test_accepted_article_keeps_citation_urls(monkeypatch):
    original = item('短摘要')
    article = '<p>' + '有效正文内容' * 50 + '<br>https://example.org/reference</p>'
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: article)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert result.item.content == article
    assert 'https://example.org/reference' in result.item.content


def test_inflation_guard_preserves_feed_and_records_reason(monkeypatch):
    original = item('<p>' + '完整短正文' * 50 + '</p>')
    inflated = '<p>' + '家具污染文本' * 3000 + '</p>'
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: inflated)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert result.item == original
    assert result.metadata["reason"] == "extraction_inflation_limit"
    assert result.metadata["extracted_text_length"] == 18000
    # Sampling must see the same cleaned extraction without replacement guards.
    assert len(plain_text(asyncio.run(extract_article(fetcher(b"html"), original.link)))) == 18000


def test_openai_news_length_article_is_not_rejected_as_inflation(monkeypatch):
    title = "Staying in the loop: Measuring human oversight of agent-mediated AI research"
    original = item("<p>Short research summary.</p>").model_copy(update={
        "title": title,
        "link": "https://openai.com/index/human-oversight-of-ai-research",
    })
    article_text = ("Researchers measured the decisions their agents make. " * 500)[:12419]
    article = f"<p>{article_text}</p>"
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: article)

    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))

    assert result.metadata["feed_text_length"] < 1000
    assert result.metadata["extracted_text_length"] == 12419
    assert result.item.content == article


def test_semantic_footnotes_survive_extraction_and_stay_under_inflation_guard():
    note_texts = [
        "A context window is the amount of text a model can process at once. "
        "A single Codex session can span multiple context windows.",
        "We excluded automated workflows in which accounts had 40+ concurrent sessions "
        "to target how researchers use Codex interactively.",
        "We limited the survey to Codex sessions that had been active in the preceding week.",
        "We define a 7 as a decision that “could invalidate the task if incorrect (e.g., by "
        "changing what the experiment or analysis is testing) and be costly to redo.” A 1 means "
        "that “any of the decisions would yield basically the same experiment.”",
    ]
    article_body = "".join(
        f"<p>Section {index}: "
        + "Researchers reviewed evidence from agent-assisted research and recorded their "
        "rationale before advancing each analysis. " * 13
        + f"Each section records a distinct verification step, number {index}.</p>"
        for index in range(8)
    )
    notes = "".join(
        f'<li id="citation-bottom-{index}"><span>{index}</span><p>{text}</p></li>'
        for index, text in enumerate(note_texts, 1)
    )
    body = (
        "<html><body>"
        f"<article><h1>Research oversight study</h1>{article_body}</article>"
        '<section id="citations"><div><h2>Footnotes</h2><ol>'
        f"{notes}</ol></div></section>"
        "<footer><h2>Footnotes</h2><p>Page footer noise must stay out.</p></footer>"
        "</body></html>"
    ).encode()
    original = item("<p>Short research summary.</p>")

    result = asyncio.run(run(original, Params(), ActionContext(fetcher(body), None, True)))

    text = plain_text(result.item.content)
    assert all(note in text for note in note_texts)
    assert not re.search(r"<li>\s*<span>\s*[1-4]\s*</span>", result.item.content)
    assert "Page footer noise" not in text
    assert result.metadata["extracted_text_length"] < 16_000
    assert result.item.content != original.content


def test_title_only_feed_can_receive_legitimate_long_article(monkeypatch):
    original = item("简短标题")
    article = '<p>' + '正常全文内容' * 1000 + '</p>'
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: article)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert result.item.content == article


@pytest.mark.parametrize("content", ["正文" * 49, "正文" * 100])
def test_shorter_or_equal_extraction_keeps_original(monkeypatch, content):
    original = item('<p>' + '正文' * 100 + '</p>')
    monkeypatch.setattr("rss_pipeline.actions.full_text._extract_html", lambda *_: content)
    result = asyncio.run(run(original, Params(), ActionContext(fetcher(b"html"), None, True)))
    assert result.item == original
    assert result.metadata["reason"] == "extraction_too_short"


def test_extractor_requests_precision(monkeypatch):
    calls = []

    def extract(tree, **kwargs):
        calls.append(kwargs)
        return '<p>' + '正文内容' * 40 + '</p>'

    monkeypatch.setattr("rss_pipeline.actions.full_text.trafilatura.extract", extract)
    _extract_html(b"<html><body><p>Article</p></body></html>", "https://example.org/article")
    assert calls[0]["favor_precision"] is True
    assert calls[0]["include_comments"] is False


@pytest.mark.parametrize("status,content_type,error", [
    (403, "text/html", "article HTTP 403"),
    (200, "application/json", "article response is not HTML"),
])
def test_article_fetch_validation(status, content_type, error):
    source = SimpleNamespace(get=AsyncMock(return_value=FetchResponse(
        status, {"Content-Type": content_type}, b"{}", "https://example.org/article",
    )))
    with pytest.raises(ValueError, match=error):
        asyncio.run(extract_article(source, "https://example.org/article"))
