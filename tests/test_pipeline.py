import asyncio
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.items import parse_feed
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.store import Store

TECH = "https://example.org/tech.xml"
BLOG = "https://example.com/blog.xml"


def rss(*entries):
    rows = "".join(
        f"<item><guid isPermaLink='false'>{guid}</guid><title>{title}</title>"
        f"<link>https://example.org/{guid}</link><description>Feed body</description></item>"
        for guid, title in entries
    )
    return f'<rss version="2.0"><channel><title>Example</title>{rows}</channel></rss>'.encode()


def config(*urls, actions=(), keep_latest=10):
    return Config.model_validate(
        {
            "workflows": [
                {
                    "id": "tech",
                    "sources": [{"url": url} for url in urls],
                    "interval": "10m",
                    "actions": list(actions),
                    "output": {"keep_latest": keep_latest, "token_env": "TEST_FEED_TOKEN"},
                }
            ]
        }
    )


class SourceResponses:
    def __init__(self, **responses):
        self.responses = responses
        self.requests = []

    async def get(self, url, *, headers=None, max_bytes):
        self.requests.append((url, dict(headers or {})))
        reply = self.responses[url].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return FetchResponse(reply[0], reply[1], reply[2], url)


class UnusedAI:
    async def decide(self, *args):
        raise AssertionError("unexpected AI call")

    async def summarize(self, *args):
        raise AssertionError("unexpected AI call")


def test_first_success_is_per_source_and_guids_do_not_collide(tmp_path):
    workflow = config(TECH, BLOG).workflows[0]
    fetcher = SourceResponses(
        **{
            TECH: [(200, {"etag": "t1"}, rss(("same", "Tech"))), (304, {}, b"")],
            BLOG: [OSError("offline"), (200, {"etag": "b1"}, rss(("same", "Blog")))],
        }
    )
    store = Store(tmp_path / "tech.sqlite3")
    poller = Poller(workflow, store, fetcher, UnusedAI())
    asyncio.run(poller.run_once())
    assert [item.title for item in store.latest(10)] == ["Tech"]
    asyncio.run(poller.run_once())
    items = store.latest(10)
    assert {item.title for item in items} == {"Tech", "Blog"}
    assert len({item.guid for item in items}) == 2
    assert fetcher.requests[2:] == [(TECH, {"If-None-Match": "t1"}), (BLOG, {})]


def test_304_drains_a_durable_queue_after_restart(tmp_path):
    workflow = config(TECH).workflows[0]
    database = tmp_path / "tech.sqlite3"
    source = workflow.sources[0]
    store = Store(database)
    store.ingest(source.key, [], {}, [])
    items = parse_feed(rss(("new", "New article")), source, TECH)
    store.ingest(source.key, items, {"etag": "t2", "last-modified": "yesterday"}, [])
    assert store.latest(10) == []

    restarted = Store(database)
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    asyncio.run(Poller(workflow, restarted, fetcher, UnusedAI()).run_once())
    assert fetcher.requests == [(TECH, {"If-None-Match": "t2", "If-Modified-Since": "yesterday"})]
    assert [item.title for item in restarted.latest(10)] == ["New article"]


def test_invalid_response_leaves_source_validators_intact(tmp_path):
    workflow = config(TECH).workflows[0]
    fetcher = SourceResponses(
        **{
            TECH: [
                (200, {"etag": "t1"}, rss(("1", "Original"))),
                (200, {"etag": "bad"}, b"<html>proxy error</html>"),
                (304, {}, b""),
            ],
        }
    )
    store = Store(tmp_path / "tech.sqlite3")
    poller = Poller(workflow, store, fetcher, UnusedAI())
    for _ in range(3):
        asyncio.run(poller.run_once())
    assert fetcher.requests[-1] == (TECH, {"If-None-Match": "t1"})
    assert [item.title for item in store.latest(5)] == ["Original"]


def test_rss_endpoint_checks_token_and_only_serves_latest(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    settings = config(TECH, keep_latest=1)
    fetcher = SourceResponses(
        **{TECH: [(200, {}, rss(("2", "New &amp; noteworthy"), ("1", "Older")))]}
    )
    store = Store(tmp_path / "tech.sqlite3")
    asyncio.run(Poller(settings.workflows[0], store, fetcher, UnusedAI()).run_once())
    app = create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())
    with TestClient(app) as client:
        assert client.get("/feeds/tech.xml?token=wrong").status_code == 404
        path = "/feeds/tech.xml?token=sample-token"
        reply = client.get(path)
        assert reply.status_code == 200
        assert reply.headers["content-type"].startswith("application/rss+xml")
        items = ET.fromstring(reply.content).findall("channel/item")
        assert [item.findtext("title") for item in items] == ["New & noteworthy"]
        assert items[0].findtext("guid").startswith("urn:rss-pipeline:")
        assert client.get(path, headers={"If-None-Match": reply.headers["etag"]}).status_code == 304


def test_window_eviction_does_not_make_an_item_new_again(tmp_path):
    workflow = config(TECH, keep_latest=1).workflows[0]
    old = ("1", "Original")
    fetcher = SourceResponses(
        **{
            TECH: [
                (200, {}, rss(old)),
                (200, {}, rss(old, ("2", "New"))),
                (200, {}, rss(("1", "Changed upstream"))),
            ]
        }
    )
    store = Store(tmp_path / "tech.sqlite3")
    poller = Poller(workflow, store, fetcher, UnusedAI())
    for _ in range(3):
        asyncio.run(poller.run_once())
    assert [item.title for item in store.latest(1)] == ["New"]


def test_broken_workflow_database_does_not_block_other_feeds(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    settings = config(TECH)
    workflow = settings.workflows[0]
    good = workflow.model_copy(update={"id": "good"})
    settings = Config(workflows=[workflow, good])
    (tmp_path / "tech.sqlite3").write_text("damaged SQLite file")
    initial = SourceResponses(**{TECH: [(200, {}, rss(("1", "Healthy feed")))]})
    asyncio.run(Poller(good, Store(tmp_path / "good.sqlite3"), initial, UnusedAI()).run_once())
    fetch = SourceResponses(**{TECH: [(304, {}, b"")]})
    with TestClient(create_app(settings, tmp_path, fetcher=fetch, ai=UnusedAI())) as client:
        assert client.get("/feeds/tech.xml?token=sample-token").status_code == 503
        reply = client.get("/feeds/good.xml?token=sample-token")
        assert reply.status_code == 200
        assert "Healthy feed" in reply.text


def test_atom_plain_text_preserves_literal_angle_brackets():
    source = config(TECH).workflows[0].sources[0]
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <title type="text">Example</title>
      <entry>
        <id>urn:entry:one</id>
        <title type="text">How &lt;component&gt; works</title>
        <summary type="text">Use &lt;component&gt; directly.</summary>
        <updated>2026-01-02T03:04:05Z</updated>
      </entry>
    </feed>"""
    (item,) = parse_feed(atom, source, TECH)
    assert item.title == "How <component> works"
    assert item.content == "Use &lt;component&gt; directly."


def test_rss_without_a_channel_is_not_a_successful_empty_feed():
    source = config(TECH).workflows[0].sources[0]
    with pytest.raises(ValueError, match="invalid RSS or Atom document"):
        parse_feed(b'<rss version="2.0"/>', source, TECH)
    assert parse_feed(rss(), source, TECH) == []


def test_sqlite_writer_wait_does_not_block_the_async_scheduler(tmp_path):
    async def scenario():
        workflow = config(TECH).workflows[0]
        store = Store(tmp_path / "tech.sqlite3")
        fetcher = SourceResponses(**{TECH: [(200, {}, rss(("1", "Published after unlock")))]})
        poller = Poller(workflow, store, fetcher, UnusedAI())

        with closing(sqlite3.connect(store.path)) as busy_writer:
            busy_writer.execute("BEGIN IMMEDIATE")

            async def release_writer():
                await asyncio.sleep(0.05)
                busy_writer.rollback()

            await asyncio.gather(poller.run_once(), release_writer())
        assert [item.title for item in store.latest(5)] == ["Published after unlock"]

    asyncio.run(scenario())


def test_an_undated_newest_first_feed_preserves_source_order(tmp_path):
    workflow = config(TECH, keep_latest=1).workflows[0]
    store = Store(tmp_path / "tech.sqlite3")
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("2", "Newer"), ("1", "Older")))]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    assert [item.title for item in store.latest(1)] == ["Newer"]
