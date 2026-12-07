import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_pipeline import TECH, SourceResponses, config, rss

from rss_pipeline.ai import AIClients
from rss_pipeline.items import parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


@pytest.fixture
def sdk(monkeypatch):
    sdk = SimpleNamespace(acompletion=AsyncMock(), aresponses=AsyncMock(), adecisions=AsyncMock())
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: sdk)
    return sdk


def actions():
    return [
        {
            "type": "ai_filter",
            "ai_config": {"provider": "decision", "model": "gemini-decision-1"},
            "params": {"criteria": "Drop articles that are clearly promotional."},
        },
        {"type": "full_text"},
        {
            "type": "ai_summary",
            "ai_config": {"provider": "chat", "model": "gpt-6.1-sol"},
            "params": {"lang": "zh", "max_input_chars": 6000},
        },
    ]


def test_drop_short_circuits_full_text_and_summary_and_persists_score(tmp_path, sdk):
    async def scenario():
        settings = config(TECH, actions=actions())
        workflow = settings.workflows[0]
        providers = {provider.id: provider for provider in settings.ai.providers}
        workflow.sources[0].full_text = "on"
        fetch = SourceResponses(
            **{TECH: [(200, {}, rss()), (200, {}, rss(("1", "A promotional article")))]}
        )
        sdk.adecisions.return_value = SimpleNamespace(
            answers=[SimpleNamespace(type="predicate", name="drop", probability=0.96)]
        )
        db = tmp_path / "_pipeline.sqlite3"
        store = Store(Database(db), workflow.id)
        ai = AIClients({"GEMINI_API_KEY": "google-key", "CHAT_API_KEY": "cpa-key"})
        poller = Poller(workflow, store, fetch, ai, providers)
        await poller.run_once()
        await poller.run_once()
        assert store.latest(10) == []
        kwargs = sdk.adecisions.call_args.kwargs
        assert kwargs["api_key"] == "google-key"
        assert kwargs["model"] == "gemini/gemini-decision-1"
        assert kwargs["questions"][0]["type"] == "predicate"
        assert "A promotional article" in kwargs["input"]
        sdk.acompletion.assert_not_called()
        assert [url for url, _ in fetch.requests] == [TECH, TECH]
        with closing(sqlite3.connect(db)) as connection:
            outcome, metadata = connection.execute(
                "SELECT outcome, metadata FROM action_runs"
            ).fetchone()
        assert outcome == "dropped"
        assert json.loads(metadata)["probability"] == 0.96

    asyncio.run(scenario())


def test_filter_timeout_allows_full_text_then_summary_and_repoll_does_not_rebill(tmp_path, sdk):
    async def scenario():
        settings = config(TECH, actions=actions())
        workflow = settings.workflows[0]
        providers = {provider.id: provider for provider in settings.ai.providers}
        workflow.sources[0].full_text = "on"
        new = rss(("1", "Benchmark notes"))
        article_url = "https://example.org/1"
        article = (
            b"<html><body><main><article><h1>Benchmark notes</h1><p>"
            b"The article measured SQLite read performance with a data set of one million rows. "
            b"A composite index brought the median response from 82 milliseconds to 12. "
            b"The report describes hardware, page sizes, cache settings and the benchmark method. "
            b'<a href="/method">Read the method</a>.</p></article></main></body></html>'
        )
        fetch = SourceResponses(
            **{
                TECH: [(200, {}, rss()), (200, {}, new), (200, {}, new)],
                article_url: [(200, {"content-type": "text/html"}, article)],
            }
        )
        sdk.adecisions.side_effect = TimeoutError("timeout")
        sdk.acompletion.return_value = {
            "choices": [{"message": {"content": "索引缩短了查询时间。"}}]
        }
        database = tmp_path / "_pipeline.sqlite3"
        store = Store(Database(database), workflow.id)
        ai = AIClients({"GEMINI_API_KEY": "google-key", "CHAT_API_KEY": "cpa-key"})
        poller = Poller(workflow, store, fetch, ai, providers)
        await poller.run_once()
        await poller.run_once()
        await Poller(
            workflow, Store(Database(database), workflow.id), fetch, ai, providers
        ).run_once()
        (item,) = store.latest(5)
        assert item.artifacts[0].body == "索引缩短了查询时间。"
        assert item.artifacts[0].kind == "summary"
        assert item.artifacts[0].action_index == 2
        assert "https://example.org/method" in item.content
        assert "composite index" in item.content
        assert "AI 摘要" not in item.content
        kwargs = sdk.acompletion.call_args.kwargs
        assert kwargs["api_key"] == "cpa-key"
        assert kwargs["model"] == "openai/gpt-6.1-sol"
        assert kwargs["api_base"] == "https://cpa.example.net/v1"
        assert "composite index" in kwargs["messages"][-1]["content"]
        sdk.adecisions.assert_awaited_once()
        sdk.acompletion.assert_awaited_once()

    asyncio.run(scenario())


def test_uncertain_ai_attempt_is_not_repeated_after_restart(tmp_path, sdk):
    async def scenario():
        settings = config(TECH, actions=[actions()[-1]])
        workflow = settings.workflows[0]
        providers = {provider.id: provider for provider in settings.ai.providers}
        source = workflow.sources[0]
        store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
        store.ingest(source.key, [], {}, workflow.actions)
        items = parse_feed(rss(("1", "In-flight article")), source, TECH)
        store.ingest(source.key, items, {"etag": "v2"}, workflow.actions)
        store.begin_action(store.pending()[0].row_id)
        fetch = SourceResponses(**{TECH: [(304, {}, b"")]})
        ai = AIClients({"CHAT_API_KEY": "cpa-key"})
        await Poller(
            workflow, Store(Database(store.database.path), workflow.id), fetch, ai, providers
        ).run_once()
        sdk.acompletion.assert_not_called()
        assert store.latest(5)[0].content == "Feed body"

    asyncio.run(scenario())


def test_responses_summary_writes_text_and_preserves_article(tmp_path, sdk):
    async def scenario():
        settings = config(TECH, actions=[actions()[-1]])
        provider = settings.ai.providers[1]
        provider.protocol = "openai-responses"
        workflow = settings.workflows[0]
        store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
        sdk.aresponses.return_value = SimpleNamespace(
            output=[
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(type="output_text", text="Response <summary>")],
                )
            ]
        )
        fetch = SourceResponses(**{TECH: [(200, {}, rss()), (200, {}, rss(("1", "Article")))]})
        ai = AIClients({"CHAT_API_KEY": "response-key"})
        poller = Poller(workflow, store, fetch, ai, {provider.id: provider})
        await poller.run_once()
        await poller.run_once()
        (item,) = store.latest(1)
        assert item.artifacts[0].body == "Response <summary>"
        assert item.artifacts[0].format == "text"
        assert item.content == "Feed body"
        assert sdk.aresponses.call_args.kwargs["model"] == "openai/gpt-6.1-sol"
        assert sdk.aresponses.call_args.kwargs["input"] == "Feed body"
        sdk.acompletion.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "probability,dropped",
    [
        (0.84, False),
        (0.85, True),
        (0.0, False),
        (1.0, True),
        (-0.1, False),
        (1.1, False),
        (True, False),
        (None, False),
    ],
)
def test_filter_compares_probability_and_allows_invalid_answers(
    tmp_path, sdk, probability, dropped
):
    async def scenario():
        settings = config(TECH, actions=[actions()[0]])
        workflow = settings.workflows[0]
        sdk.adecisions.return_value = {
            "answers": [{"type": "predicate", "name": "drop", "probability": probability}]
        }
        fetch = SourceResponses(**{TECH: [(200, {}, rss()), (200, {}, rss(("1", "Article")))]})
        store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
        poller = Poller(
            workflow,
            store,
            fetch,
            AIClients({"GEMINI_API_KEY": "key"}),
            {provider.id: provider for provider in settings.ai.providers},
        )
        await poller.run_once()
        await poller.run_once()
        assert (store.latest(1) == []) == dropped

    asyncio.run(scenario())
