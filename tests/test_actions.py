import asyncio
import json
import sqlite3
from contextlib import closing

import httpx
from test_pipeline import TECH, SourceResponses, config, rss

from rss_pipeline.ai import AIClients
from rss_pipeline.items import parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

DECISIONS = "https://generativelanguage.googleapis.com/v1beta/decisions"
CPA = "https://cpa.example.net/v1/chat/completions"


def actions():
    return [
        {
            "type": "ai_filter",
            "ai_config": "decision",
            "params": {"criteria": "Drop articles that are clearly promotional."},
        },
        {"type": "full_text"},
        {
            "type": "ai_summary",
            "ai_config": "chat",
            "params": {"lang": "zh", "max_input_chars": 6000},
        },
    ]


def test_drop_short_circuits_full_text_and_summary_and_persists_score(tmp_path):
    async def scenario():
        settings = config(TECH, actions=actions())
        workflow = settings.workflows[0]
        profiles = {profile.id: profile for profile in settings.ai.configs}
        workflow.sources[0].full_text = True
        fetch = SourceResponses(
            **{TECH: [(200, {}, rss()), (200, {}, rss(("1", "A promotional article")))]}
        )
        db = tmp_path / "_pipeline.sqlite3"
        urls = []

        async def respond(request):
            urls.append(str(request.url))
            payload = json.loads(request.content)
            assert request.headers["x-goog-api-key"] == "google-key"
            assert payload["model"] == "models/gemini-decision-1"
            assert payload["questions"]["drop"]["type"] == "noul"
            assert "A promotional article" in payload["input"]
            return httpx.Response(
                200, json={"answers": {"drop": {"type": "noul", "noul": 0.96, "confidence": 0.96}}}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            store = Store(Database(db), workflow.id)
            ai = AIClients(http, {"GEMINI_API_KEY": "google-key", "CPA_API_KEY": "cpa-key"})
            poller = Poller(workflow, store, fetch, ai, profiles)
            await poller.run_once()
            await poller.run_once()
            assert store.latest(10) == []
            assert urls == [DECISIONS]
            assert [url for url, _ in fetch.requests] == [TECH, TECH]
            with closing(sqlite3.connect(db)) as connection:
                outcome, metadata = connection.execute(
                    "SELECT outcome, metadata FROM action_runs"
                ).fetchone()
            assert outcome == "dropped"
            assert json.loads(metadata)["probability"] == 0.96

    asyncio.run(scenario())


def test_filter_timeout_allows_full_text_then_summary_and_repoll_does_not_rebill(tmp_path):
    async def scenario():
        settings = config(TECH, actions=actions())
        workflow = settings.workflows[0]
        profiles = {profile.id: profile for profile in settings.ai.configs}
        workflow.sources[0].full_text = True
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
        calls = []

        async def respond(request):
            calls.append(str(request.url))
            if str(request.url) == DECISIONS:
                raise httpx.ReadTimeout("timeout")
            assert request.headers["authorization"] == "Bearer cpa-key"
            data = json.loads(request.content)
            assert "composite index" in data["messages"][-1]["content"]
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "索引缩短了查询时间。"}}]}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            database = tmp_path / "_pipeline.sqlite3"
            store = Store(Database(database), workflow.id)
            ai = AIClients(http, {"GEMINI_API_KEY": "google-key", "CPA_API_KEY": "cpa-key"})
            poller = Poller(workflow, store, fetch, ai, profiles)
            await poller.run_once()
            await poller.run_once()
            await Poller(
                workflow, Store(Database(database), workflow.id), fetch, ai, profiles
            ).run_once()
            (item,) = store.latest(5)
            assert "索引缩短了查询时间。" in item.content
            assert "https://example.org/method" in item.content
            assert item.content.index("AI 摘要") < item.content.index("composite index")
            assert calls == [DECISIONS, CPA]

    asyncio.run(scenario())


def test_uncertain_ai_attempt_is_not_repeated_after_restart(tmp_path):
    async def scenario():
        settings = config(TECH, actions=[{"type": "ai_summary", "ai_config": "chat"}])
        workflow = settings.workflows[0]
        profiles = {profile.id: profile for profile in settings.ai.configs}
        source = workflow.sources[0]
        store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
        store.ingest(source.key, [], {}, workflow.actions)
        items = parse_feed(rss(("1", "In-flight article")), source, TECH)
        store.ingest(source.key, items, {"etag": "v2"}, workflow.actions)
        store.begin_action(store.pending()[0].row_id)
        fetch = SourceResponses(**{TECH: [(304, {}, b"")]})
        calls = []

        async def respond(request):
            calls.append(request)
            return httpx.Response(500)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            ai = AIClients(http, {"GEMINI_API_KEY": "google-key", "CPA_API_KEY": "cpa-key"})
            await Poller(
                workflow, Store(Database(store.database.path), workflow.id), fetch, ai, profiles
            ).run_once()
        assert calls == []
        assert store.latest(5)[0].content == "Feed body"

    asyncio.run(scenario())
