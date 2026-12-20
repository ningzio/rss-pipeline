import asyncio
import json
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from test_pipeline import TECH, SourceResponses, config, rss

from rss_pipeline.actions import Action, ActionContext, ActionResult, registry
from rss_pipeline.actions._translation import (
    MAX_CHUNK_CHARS,
    TRANSLATION_CHUNK_CHARS_ENV,
    TranslationValidationError,
    _strip_model_padding,
    configured_max_chunk_chars,
    translate_html,
)
from rss_pipeline.actions.ai_translate import Params, run
from rss_pipeline.ai import AIClients, ResolvedAI
from rss_pipeline.config import StrictModel
from rss_pipeline.items import Item
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


def step(**params):
    return {
        "type": "ai_translate",
        "ai_config": {"provider": "chat", "model": "gpt-6.1-sol"},
        "params": params,
    }


def article(content="<p>Read the guide.</p>", title="A title"):
    return Item(
        guid="fixture",
        title=title,
        content=content,
        summary="Old summary",
        link="https://example.net/article",
        published=None,
        source="Fixture",
    )


def translated(source):
    return source.replace("A title", "标题").replace("Read ", "阅读").replace("the guide", "指南")


def context(ai=None):
    provider = config(TECH).ai.providers[1]
    return ActionContext(
        None,
        ai
        or SimpleNamespace(
            translate=AsyncMock(side_effect=lambda _, source, language: translated(source))
        ),
        False,
        ResolvedAI(provider, provider.models[0].id),
    )


@pytest.fixture
def sdk(monkeypatch):
    sdk = SimpleNamespace(acompletion=AsyncMock(), aresponses=AsyncMock())
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: sdk)
    return sdk


def chat_response(text, finish_reason="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish_reason}]}


def queued(tmp_path, sdk, *, content=None, params=None, protocol="openai-chat"):
    settings = config(TECH, actions=[step(**(params or {}))])
    provider = settings.ai.providers[1]
    provider.protocol = protocol
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    item = article() if content is None else article(content)
    store.ingest(workflow.sources[0].key, [item], {}, workflow.actions)
    fetch = SourceResponses(**{TECH: [(304, {}, b""), (304, {}, b"")]})
    ai = AIClients({"CHAT_API_KEY": "fixture-key"})
    poller = Poller(workflow, store, fetch, ai, {provider.id: provider})
    return poller, item


def action_records(store):
    with closing(store.database.connect()) as db:
        return [
            (row["outcome"], json.loads(row["metadata"]))
            for row in db.execute("SELECT outcome,metadata FROM action_runs")
        ]


def test_translate_schema_defaults_and_provider_references():
    action = registry()["ai_translate"]
    assert action.requires == "chat"
    assert action.schema().model_dump() == {"target_language": "简体中文", "mode": "replace"}
    schema = action.schema.model_json_schema()
    assert schema["title"] == "AI 翻译"
    assert schema["properties"]["mode"]["enum"] == ["replace", "bilingual"]
    assert config(TECH, actions=[step()]).workflows[0].actions[0].ai_config.provider == "chat"
    for params in (
        {"target_language": ""},
        {"target_language": "  "},
        {"mode": "other"},
        {"unexpected": True},
    ):
        with pytest.raises(ValidationError):
            Params(**params)
    for reference in (
        None,
        {"provider": "missing", "model": "x"},
        {"provider": "chat", "model": "missing"},
    ):
        with pytest.raises(ValidationError):
            config(TECH, actions=[{**step(), "ai_config": reference}])


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_modes_preserve_html_links_images_and_code(mode):
    body = (
        '<section>\n<p>Read <a href="https://example.net/?a=1&amp;b=2" title="Guide">'
        'the guide</a>.<br><img src="https://example.net/a.png" alt="chart" '
        'width="1200" height="800"></p>\n'
        '<pre><code>print("keep &lt;code&gt;")\n# Read the guide</code></pre></section>'
    )
    item = article(body)
    expected = body.replace("Read <", "阅读 <").replace(
        'title="Guide">the guide', 'title="Guide">指南'
    )
    ai = SimpleNamespace(
        translate=AsyncMock(
            side_effect=lambda _, source, lang: (
                source.replace("A title", "标题")
                .replace("Read <", "阅读<")
                .replace('title="Guide">the guide', 'title="Guide">指南')
                .replace(
                    'href="https://example.net/?a=1&amp;b=2"',
                    "href='https://example.net/?a=1&amp;b=2'",
                )
            )
        )
    )
    result = asyncio.run(run(item, Params(mode=mode), context(ai)))
    assert result.item == item
    assert [artifact.model_dump() for artifact in result.artifacts] == [
        {"kind": "translation", "position": "lead", "format": "html", "body": expected}
    ]
    assert [call.args[1] for call in ai.translate.await_args_list] == [body]
    assert result.item.guid == item.guid
    assert result.item.link == item.link
    assert item.title == "A title" and item.content == body
    assert not result.dropped


def test_model_can_omit_empty_classes_without_changing_the_original_markup():
    # Six empty-class paragraphs match the public T-398 article's HTML shape.
    # Prose and model output are synthetic; this is not a captured provider reply.
    fixture = json.loads((Path(__file__).parent / "fixtures/translation-empty-classes.json").read_text())
    item = article(fixture["source"])
    ai = SimpleNamespace(translate=AsyncMock(return_value=fixture["response"]))
    result = asyncio.run(run(item, Params(), context(ai)))
    assert result.item == item
    assert result.artifacts[0].body == fixture["expected"]
    assert ai.translate.call_args.args[1] == fixture["source"]


def test_model_can_translate_image_alt_without_changing_source_markup():
    source = (
        '<p>Read the guide.</p><img src="https://example.net/chart.png" '
        'alt="Chart" width="1200" height="800">'
    )
    response = (
        '<p>阅读指南。</p><img src="https://example.net/chart.png" '
        'alt="图表" width="1200" height="800">'
    )
    result = asyncio.run(run(article(source), Params(), context(SimpleNamespace(
        translate=AsyncMock(return_value=response),
    ))))
    assert result.artifacts[0].body == source.replace("Read the guide.", "阅读指南。")


def test_translation_accepts_merged_inline_children_and_preserves_links_and_blocks():
    source = (
        '<section><p class="story">Read <span>the</span> <strong>important</strong> '
        '<a href="https://example.net/guide">guide</a> now.</p>'
        '<p>Read next.</p></section>'
    )
    response = (
        '<section><p class="story">阅读<a href="https://example.net/guide">指南</a>。</p>'
        '<p>阅读下一篇。</p></section>'
    )
    # The first source paragraph has seven significant children; the model
    # merges the inline wrappers into three while preserving its link.
    result = asyncio.run(run(article(source), Params(), context(SimpleNamespace(
        translate=AsyncMock(return_value=response),
    ))))
    assert result.artifacts[0].body == response


def test_translation_still_rejects_inline_merge_that_drops_a_link():
    source = (
        '<p>Read <span>the</span> <strong>important</strong> '
        '<a href="https://example.net/guide">guide</a> now.</p>'
    )
    response = '<p>阅读重要指南。</p>'
    with pytest.raises(TranslationValidationError) as error:
        asyncio.run(run(article(source), Params(), context(SimpleNamespace(
            translate=AsyncMock(return_value=response),
        ))))
    assert error.value.reason == "structure_changed"
    assert error.value.details["path"] == "root.children[0]"


def test_real_model_padding_sample_is_accepted_and_restores_source_whitespace():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/translation-real-model-padding.json").read_text()
    )
    item = article(fixture["source"])
    ai = SimpleNamespace(translate=AsyncMock(return_value=fixture["response"]))
    result = asyncio.run(run(item, Params(), context(ai)))
    assert result.item == item
    assert result.artifacts[0].body == fixture["expected"]
    assert result.artifacts[0].body.count("<p class=\"\">") == 6
    assert not any(char in result.artifacts[0].body for char in "\u200b\u200c\u200d\u2060\u2062\u2063\ufeff")
    assert _strip_model_padding(fixture["response"]).count("<p class=\"\">") == 6


@pytest.mark.parametrize(
    "source,response",
    [
        (
            '<section><p>Read one.</p><p>Read two.</p></section>',
            '\n<section>\n  <p>阅读一。</p>\n  <p>阅读二。</p>\n</section>\u200b\u200c',
        ),
        (
            '<p title="Guide" class="">Read the guide.</p>',
            '<p class="" title="Guide">阅读指南。</p>',
        ),
        (
            '<p title="">Read the guide.</p>',
            '<p>阅读指南。</p>',
        ),
    ],
)
def test_translation_accepts_boundary_padding_attribute_order_and_whitespace(source, response):
    result = asyncio.run(
        run(article(source), Params(), context(SimpleNamespace(
            translate=AsyncMock(return_value=response),
        )))
    )
    assert result.artifacts[0].body == source.replace(
        "Read one.", "阅读一。"
    ).replace("Read two.", "阅读二。", 1).replace("Read the guide.", "阅读指南。")


@pytest.mark.parametrize(
    "source,response",
    [
        (
            "<section><h2>Read one.</h2><p>Read two.</p></section>",
            "<section><h2>阅读一。</h2></section>",
        ),
        (
            "<section><h2>Read one.</h2><p>Read two.</p></section>",
            "<section><p>阅读二。</p><h2>阅读一。</h2></section>",
        ),
        (
            "<section><p>Read one.</p><p>Read two.</p></section>",
            "<section><p>阅读一。</p><p>阅读二。</p><script>alert(1)</script></section>",
        ),
        (
            "<section><p>Read one.</p><p>Read two.</p></section>",
            "<section><p>阅读一。</p>\u200b<p>阅读二。</p></section>",
        ),
        (
            "<p>Read the guide.</p>",
            "<p>阅读指南。</p>\u200d",
        ),
    ],
)
def test_translation_rejects_missing_reordered_injected_or_internal_padding_nodes(source, response):
    with pytest.raises(TranslationValidationError) as error:
        asyncio.run(run(article(source), Params(), context(SimpleNamespace(
            translate=AsyncMock(return_value=response),
        ))))
    assert error.value.reason == "structure_changed"
    assert error.value.details["kind"] in {"child_count_changed", "tag_changed"}
    assert error.value.details["path"].startswith("root")
    assert "Read" not in json.dumps(error.value.details)


def test_translation_rejects_model_added_empty_attributes():
    with pytest.raises(TranslationValidationError) as error:
        asyncio.run(run(article("<p>Read the guide.</p>"), Params(), context(SimpleNamespace(
            translate=AsyncMock(return_value='<p title="">阅读指南。</p>'),
        ))))
    assert error.value.reason == "structure_changed"
    assert error.value.details["kind"] == "attributes_changed"


@pytest.mark.parametrize("source,response", [
    ('<p class=" ">Read the guide.</p>', '<p>阅读指南。</p>'),
    ('<p>Read the guide.</p>', '<p class="">阅读指南。</p>'),
    ('<p class="">Read the guide.</p>', '<p class>阅读指南。</p>'),
])
def test_empty_class_serializations_restore_source_spelling(source, response):
    result = asyncio.run(run(article(source), Params(), context(SimpleNamespace(
        translate=AsyncMock(return_value=response),
    ))))
    assert result.artifacts[0].body == source.replace("Read the guide.", "阅读指南。")


@pytest.mark.parametrize("chunk_chars", [2000, 3000, 4000])
def test_translation_chunk_budget_can_be_selected_per_process(monkeypatch, chunk_chars):
    monkeypatch.setenv(TRANSLATION_CHUNK_CHARS_ENV, str(chunk_chars))
    calls = []

    async def translate(_, source, language):
        calls.append(source)
        return source

    source = "<p>" + "word " * 1300 + "</p>"
    result = asyncio.run(translate_html(
        source, "中文", context(SimpleNamespace(translate=translate)),
    ))

    assert configured_max_chunk_chars() == chunk_chars
    assert result == source
    assert len(calls) > 1
    assert all(len(fragment) <= chunk_chars for fragment in calls)


def test_translation_chunk_budget_defaults_to_4000_and_rejects_unsafe_values(monkeypatch):
    monkeypatch.delenv(TRANSLATION_CHUNK_CHARS_ENV, raising=False)
    assert configured_max_chunk_chars() == MAX_CHUNK_CHARS == 4000
    for value in ("not-a-number", "1000", "4001"):
        monkeypatch.setenv(TRANSLATION_CHUNK_CHARS_ENV, value)
        with pytest.raises(ValueError, match=TRANSLATION_CHUNK_CHARS_ENV):
            configured_max_chunk_chars()


def test_reader_translation_stream_records_content_free_provider_spans(sdk, caplog):
    provider = config(TECH).ai.providers[1]
    source = "<p>PRIVATE_SOURCE_MARKER</p>"
    translated_body = "<p>PRIVATE_TRANSLATION_MARKER</p>"

    async def stream():
        yield {"choices": [{"delta": {"content": "<p>PRIVATE_"}, "finish_reason": None}]}
        yield {"choices": [{"delta": {"content": "TRANSLATION_MARKER</p>"},
                            "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 4}}

    sdk.acompletion.return_value = stream()
    clients = AIClients({"CHAT_API_KEY": "fixture-key"})
    deltas = []

    async def collect_delta(text):
        deltas.append(text)

    with caplog.at_level("INFO", logger="rss_pipeline.ai_runtime.streaming"):
        result = asyncio.run(clients.translate_stream(
            ResolvedAI(provider, provider.models[0].id), source, "中文",
            on_delta=collect_delta,
        ))

    events = [
        json.loads(record.getMessage().removeprefix("reader_ai_provider_span "))
        for record in caplog.records
        if record.getMessage().startswith("reader_ai_provider_span ")
    ]
    assert result == translated_body
    assert deltas == ["<p>PRIVATE_", "TRANSLATION_MARKER</p>"]
    assert sdk.acompletion.call_args.kwargs["stream"] is True
    assert [event["event"] for event in events] == [
        "provider_call_start", "first_delta", "delta_count", "done",
    ]
    assert len({event["span_id"] for event in events}) == 1
    assert events[1]["elapsed_ms"] >= 0
    assert events[2]["delta_count"] == events[3]["delta_count"] == 2
    assert events[-1]["status"] == "completed"
    assert "PRIVATE_SOURCE_MARKER" not in caplog.text
    assert "PRIVATE_TRANSLATION_MARKER" not in caplog.text


def test_reader_translation_stream_forwards_delimited_provider_deltas_before_completion(sdk):
    provider = config(TECH).ai.providers[1]
    first = "<p>first|"
    second = "|second</p>"
    release_second = asyncio.Event()
    first_forwarded = asyncio.Event()
    deltas = []

    async def stream():
        yield {"choices": [{"delta": {"content": first}, "finish_reason": None}]}
        await release_second.wait()
        yield {"choices": [{"delta": {"content": second}, "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 4}}

    async def on_delta(text):
        deltas.append(text)
        if len(deltas) == 1:
            first_forwarded.set()

    sdk.acompletion.return_value = stream()
    clients = AIClients({"CHAT_API_KEY": "fixture-key"})

    async def run():
        generation = asyncio.create_task(clients.translate_stream(
            ResolvedAI(provider, provider.models[0].id), "<p>source</p>", "中文",
            on_delta=on_delta,
        ))
        await asyncio.wait_for(first_forwarded.wait(), timeout=1)
        assert deltas == [first]
        assert not generation.done()
        release_second.set()
        return await generation

    result = asyncio.run(run())

    assert deltas == [first, second]
    assert result == first + second


@pytest.mark.parametrize("source,response", [
    ('<p class="quote">Read the guide.</p>', '<p>阅读指南。</p>'),
    ('<p class="">Read the guide.</p>', '<p class="quote">阅读指南。</p>'),
    ('<p class="quote">Read the guide.</p>', '<p class="changed">阅读指南。</p>'),
    ('<p class="\u00a0">Read the guide.</p>', '<p>阅读指南。</p>'),
])
def test_class_tolerance_keeps_meaningful_and_other_attributes_strict(source, response):
    with pytest.raises(ValueError):
        asyncio.run(run(article(source), Params(), context(SimpleNamespace(
            translate=AsyncMock(return_value=response),
        ))))


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
def test_litellm_protocols_audit_and_restart_do_not_rebill(tmp_path, sdk, mode, protocol):
    poller, item = queued(
        tmp_path, sdk, params={"mode": mode, "target_language": "中文"}, protocol=protocol
    )
    sdk.acompletion.side_effect = lambda **kw: chat_response(
        translated(kw["messages"][-1]["content"])
    )
    sdk.aresponses.side_effect = lambda **kw: {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": translated(kw["input"])}],
            }
        ],
    }
    asyncio.run(poller.run_once())
    (result,) = poller.store.latest(10)
    assert (result.title, result.content, result.summary) == (item.title, item.content, item.summary)
    assert [artifact.model_dump() for artifact in result.artifacts] == [
        {
            "kind": "translation", "position": "lead", "format": "html",
            "body": translated(item.content), "action": "ai_translate", "action_index": 0,
        }
    ]
    assert action_records(poller.store) == [
        (
            "completed",
            {
                "provider": "chat",
                "model": "gpt-6.1-sol",
                "target_language": "中文",
                "mode": mode,
                "body_rewritten": False,
            },
        )
    ]
    method = sdk.aresponses if protocol == "openai-responses" else sdk.acompletion
    other = sdk.acompletion if protocol == "openai-responses" else sdk.aresponses
    assert method.await_count == 1
    other.assert_not_called()
    kwargs = method.call_args.kwargs
    assert kwargs["model"] == "openai/gpt-6.1-sol"
    assert kwargs["api_base"] == "https://cpa.example.net/v1"
    assert kwargs["api_key"] == "fixture-key"
    assert kwargs["timeout"] == 120 and kwargs["num_retries"] == 0
    prompt = kwargs.get("instructions") or kwargs["messages"][0]["content"]
    assert "中文" in prompt and "code" in prompt and "only" in prompt
    restarted = Poller(
        poller.workflow,
        Store(Database(poller.store.database.path), "tech"),
        poller.fetcher,
        poller.ai,
        poller.providers,
    )
    asyncio.run(restarted.run_once())
    assert restarted.store.latest(10) == [result]
    assert method.await_count == 1
    assert len(action_records(restarted.store)) == 1


@pytest.mark.parametrize(
    "content",
    [
        "<section>\r<p>Read\u2028the guide.\nRead the guide. R&D &#65 &amp;</p></section>",
        "<section>" + "".join(f"<p>Read the guide {i}.</p>" for i in range(900)) + "</section>",
        "<div><p>" + "Read the guide. " * 1700 + "</p></div>",
        "<p>" + "a" * 17000 + "&amp;" + "a" * 10000 + "</p>",
        "<p>" + "a" * 3998 + "&amp;" * 1500 + "a" * 5000 + "</p>",
        "<section><pre><code>"
        + 'const x = "unchanged";\n' * 800
        + "</code></pre><p>Read the guide.</p></section>",
    ],
)
def test_long_articles_reassemble_every_character_with_bounded_inputs(content):
    calls = []

    async def translate(_, source, language):
        calls.append(source)
        return source.replace("A title", "标题").replace("Read", "阅读").replace("guide", "指南")

    result = asyncio.run(
        run(article(content), Params(), context(SimpleNamespace(translate=translate)))
    )
    assert result.item.content == content
    assert result.artifacts[0].body == content.replace("Read", "阅读").replace("guide", "指南")
    assert all(len(source) <= MAX_CHUNK_CHARS for source in calls)
    assert not any("const x" in source for source in calls)
    if len(content) > MAX_CHUNK_CHARS and "<pre>" not in content:
        assert len(calls) > 2


@pytest.mark.parametrize("failure", [TimeoutError("fixture-private-value"), ValueError("private")])
def test_any_chunk_failure_is_atomic_passes_through_and_records_failed(tmp_path, sdk, failure):
    body = "<section>" + "<p>Read the guide.</p>" * 700 + "</section>"
    poller, original = queued(tmp_path, sdk, content=body)
    calls = 0

    async def generate(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise failure
        return chat_response(translated(kwargs["messages"][-1]["content"]))

    sdk.acompletion.side_effect = generate
    asyncio.run(poller.run_once(run_id="translation-failure"))
    assert poller.store.latest(10) == [original]
    assert calls == 3
    outcome, metadata = action_records(poller.store)[0]
    assert outcome == "failed"
    assert metadata == {
        "provider": "chat",
        "model": "gpt-6.1-sol",
        "target_language": "简体中文",
        "mode": "replace",
        "error": type(failure).__name__,
        "reason": "Action or provider timed out"
        if isinstance(failure, TimeoutError)
        else "Action failed (ValueError)",
    }
    assert "private" not in json.dumps(metadata)
    detail = poller.store.run_detail("translation-failure")
    assert detail["status"] == "partial" and detail["action_failed_count"] == 1
    asyncio.run(poller.run_once())
    assert calls == 3


@pytest.mark.parametrize(
    "reply",
    [
        chat_response("<p>译文</p>", "length"),
        chat_response("<p>译文</p>", "content_filter"),
        chat_response(""),
        chat_response("<div>译文</div>"),
        chat_response("<p>译文"),
        chat_response("<p></p>"),
        chat_response("```html\n<p>译文</p>\n```"),
    ],
)
def test_incomplete_or_changed_html_fails_without_partial_changes(tmp_path, sdk, reply):
    poller, original = queued(tmp_path, sdk)
    sdk.acompletion.return_value = reply
    asyncio.run(poller.run_once())
    assert poller.store.latest(10) == [original]
    assert action_records(poller.store)[0][0] == "failed"


@pytest.mark.parametrize(
    "field",
    [
        {"status": "incomplete"},
        {"status": "failed"},
        {"incomplete_details": {"reason": "max_output_tokens"}},
    ],
)
def test_responses_incomplete_translation_fails(tmp_path, sdk, field):
    poller, original = queued(tmp_path, sdk, protocol="openai-responses")
    sdk.aresponses.return_value = {
        **field,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "截断"}]}],
    }
    asyncio.run(poller.run_once())
    assert poller.store.latest(10) == [original]
    assert action_records(poller.store)[0][0] == "failed"


@pytest.mark.parametrize(
    "body,response",
    [
        (
            '<p>Read <a href="https://example.net/">the guide</a>.</p>',
            '<p>阅读<a href="https://changed.net/">指南</a>。</p>',
        ),
        (
            "<p>Read the guide.</p><pre><code>let x = 1</code></pre>",
            "<p>阅读指南。</p><pre><code>let x = 2</code></pre>",
        ),
        (
            '<p>Read the guide.</p><img src="https://example.net/a.png" '
            'width="1200" height="800">',
            '<p>阅读指南。</p><img src="https://example.net/a.png" '
            'width="1200" height="900">',
        ),
    ],
)
def test_changed_links_and_code_reject_entire_action(tmp_path, sdk, body, response):
    poller, original = queued(tmp_path, sdk, content=body)
    sdk.acompletion.return_value = chat_response(response)
    asyncio.run(poller.run_once())
    assert poller.store.latest(10) == [original]
    assert action_records(poller.store)[0][0] == "failed"


def test_empty_body_summary_fallback_and_same_language_still_calls_ai():
    ai = SimpleNamespace(translate=AsyncMock(side_effect=lambda _, source, lang: source))
    for item in [
        article("<p>简体中文正文</p>", "中文标题"),
        article("").model_copy(update={"summary": "<p>Read the guide.</p>"}),
    ]:
        result = asyncio.run(run(item, Params(), context(ai)))
        assert result.item == item
        assert result.artifacts[0].body == (item.content or item.summary)
    assert ai.translate.await_count == 2
    ai.translate.reset_mock()
    result = asyncio.run(run(article("").model_copy(update={"summary": ""}), Params(), context(ai)))
    assert result.item.content == ""
    ai.translate.assert_not_awaited()
    assert result.artifacts[0].body == ""


def test_first_fetch_bypasses_translation(tmp_path, sdk):
    settings = config(TECH, actions=[step()])
    workflow = settings.workflows[0]
    fetch = SourceResponses(**{TECH: [(200, {}, rss(("known", "Existing title")))]})
    store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetch, AIClients({}), {})
    asyncio.run(poller.run_once())
    assert store.latest(10)[0].title == "Existing title"
    assert action_records(store) == []
    sdk.acompletion.assert_not_called()


def test_interrupted_translation_is_not_billed_again_and_keeps_audit_metadata(tmp_path, sdk):
    poller, original = queued(tmp_path, sdk, params={"mode": "bilingual"})
    poller.store.begin_action(poller.store.pending()[0].row_id)
    asyncio.run(poller.run_once())
    sdk.acompletion.assert_not_called()
    assert poller.store.latest(10) == [original]
    assert action_records(poller.store) == [
        (
            "interrupted",
            {
                "provider": "chat",
                "model": "gpt-6.1-sol",
                "target_language": "简体中文",
                "mode": "bilingual",
                "error": "Interrupted",
                "reason": "Previous attempt interrupted",
            },
        )
    ]


def test_many_successful_requests_can_exceed_the_normal_action_deadline(tmp_path, sdk):
    poller, original = queued(tmp_path, sdk, content="<p>Read the guide.</p>" * 800)

    async def scenario():
        loop = asyncio.get_running_loop()
        original_clock = loop.time
        elapsed = 0

        async def generate(**kwargs):
            nonlocal elapsed
            elapsed += 12
            await asyncio.sleep(0)
            return chat_response(translated(kwargs["messages"][-1]["content"]))

        # Advance virtual time between requests, exercising actual asyncio
        # deadlines without slowing the suite by over half a minute.
        sdk.acompletion.side_effect = generate
        loop.time = lambda: time.monotonic() + elapsed
        try:
            await poller.run_once()
        finally:
            loop.time = original_clock
        assert elapsed > 30

    asyncio.run(scenario())
    assert poller.store.latest(10)[0].content == original.content
    assert poller.store.latest(10)[0].artifacts[0].body == translated(original.content)
    assert action_records(poller.store)[0][0] == "completed"


def test_translation_and_summary_use_current_full_text_without_ai_rewrites(tmp_path, monkeypatch):
    async def full_text(item, params, context):
        return ActionResult(item.model_copy(update={"content": "<p>Read the guide in full.</p>"}))

    monkeypatch.setitem(registry(), "full_text", Action("full_text", StrictModel, full_text))
    settings = config(
        TECH,
        actions=[
            {"type": "full_text"},
            step(),
            {
                "type": "ai_summary",
                "ai_config": step()["ai_config"],
                "params": {"lang": "zh"},
            },
        ],
    )
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    store.ingest(workflow.sources[0].key, [article()], {}, workflow.actions)
    ai = context().ai
    ai.summarize = AsyncMock(return_value="全文的摘要")
    poller = Poller(
        workflow,
        store,
        SourceResponses(**{TECH: [(304, {}, b"")]}),
        ai,
        {p.id: p for p in settings.ai.providers},
    )
    asyncio.run(poller.run_once())
    assert "in full" in ai.translate.call_args.args[1]
    assert ai.summarize.call_args.args[1] == "Read the guide in full."
    (item,) = store.latest(10)
    assert item.title == article().title and item.content == "<p>Read the guide in full.</p>"
    assert item.summary == article().summary
    assert [(a.kind, a.body) for a in item.artifacts] == [
        ("translation", "<p>阅读指南 in full.</p>"), ("summary", "全文的摘要"),
    ]
    assert "全文的摘要" not in item.content
