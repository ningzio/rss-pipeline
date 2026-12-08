import asyncio
import gzip
import socket
import xml.etree.ElementTree as ET

import aiohttp
import pytest
from aiohttp import web
from fastapi.testclient import TestClient
from test_pipeline import UnusedAI
from yarl import URL

from rss_pipeline.app import create_app
from rss_pipeline.config import Config, SourceConfig, WorkflowConfig
from rss_pipeline.network import PublicFetcher, PublicResolver
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

FEED_URL = "https://fixture.example/rss"
FEED_LIMIT = 16 << 20
AUTH = {"Authorization": "Bearer fixture-token"}


class StreamResponse:
    def __init__(self, body, url, *, status=200, headers=None):
        self.body = body
        self.url = url
        self.status = status
        self.headers = headers or {}
        self.content = self
        self.bytes_read = 0
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            chunk = self.body[offset:offset + size]
            self.bytes_read += len(chunk)
            yield chunk


class StreamSession:
    """Replace only upstream I/O; keep PublicFetcher validation/accounting real."""

    def __init__(self, body, *, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers
        self.responses = []

    def get(self, url, *, headers=None, allow_redirects):
        assert allow_redirects is False
        response = StreamResponse(self.body, str(url), status=self.status, headers=self.headers)
        self.responses.append(response)
        return response


def podcast_feed(size):
    entries = "".join(
        f'<item><guid isPermaLink="false">episode-{i}</guid><title>Episode {i}</title>'
        f'<enclosure url="https://cdn.fixture.example/{i}.mp3" '
        'type="audio/mpeg" length="20000"/></item>'
        for i in range(439)
    ).encode()
    prefix = b'<rss version="2.0"><channel><title>Large podcast</title><!--'
    suffix = b'-->' + entries + b'</channel></rss>'
    return prefix + b'x' * (size - len(prefix) - len(suffix)) + suffix


def workflow():
    return WorkflowConfig(
        id="show", enabled=False, interval="1d", keep_latest=439,
        sources=[SourceConfig(url=FEED_URL, media_public=True)],
    )


@pytest.mark.parametrize("size", [(4 << 20) + 1, FEED_LIMIT])
def test_poller_ingests_large_feed_and_publishes_every_audio(tmp_path, size):
    settings = Config(workflows=[workflow()])
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), "show")
    fetcher = PublicFetcher(StreamSession(podcast_feed(size)))
    asyncio.run(Poller(settings.workflows[0], store, fetcher, UnusedAI()).run_once())
    items = store.latest(500)
    assert len(items) == 439
    assert {item.audio[0].url for item in items} == {
        f"https://cdn.fixture.example/{i}.mp3" for i in range(439)
    }
    assert all(len(item.audio) == 1 and item.audio[0].byte_length == 20000 for item in items)
    run = store.runs()["runs"][0]
    assert run["sources"][0]["item_count"] == 439
    assert "error" not in run["sources"][0]
    with TestClient(create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())) as client:
        output = client.get("/feeds/show.xml")
        assert output.status_code == 200
        enclosures = ET.fromstring(output.content).findall("channel/item/enclosure")
        assert len(enclosures) == 439
        assert all(e.attrib["type"] == "audio/mpeg" for e in enclosures)


@pytest.mark.parametrize("size", [(4 << 20) + 1, FEED_LIMIT])
def test_inspect_parses_large_feed_with_every_audio(tmp_path, monkeypatch, size):
    from rss_pipeline import subscriptions

    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-token")
    parse = subscriptions.parse_source_feed
    parsed_feeds = []

    def capture_parse(*args):
        parsed = parse(*args)
        parsed_feeds.append(parsed)
        return parsed

    monkeypatch.setattr(subscriptions, "parse_source_feed", capture_parse)
    fetcher = PublicFetcher(StreamSession(podcast_feed(size)))
    with TestClient(create_app(Config(workflows=[]), tmp_path,
                               fetcher=fetcher, ai=UnusedAI())) as client:
        response = client.post("/reader/api/settings/inspect", headers=AUTH,
                               json={"url": FEED_URL, "sample_full_text": False})
    assert response.status_code == 200, response.text
    assert response.json() == {"title": "Large podcast", "full_text": None}
    parsed, = parsed_feeds
    assert len(parsed.items) == 439
    assert all(len(item.audio) == 1 for item in parsed.items)


@pytest.mark.parametrize("size,headers", [
    (FEED_LIMIT - 1, {}), (FEED_LIMIT, {}), (FEED_LIMIT + 1, {}),
    (FEED_LIMIT + (2 << 20), {"Content-Length": "1"}),
])
def test_fetcher_enforces_streamed_feed_boundary_and_closes_response(size, headers):
    session = StreamSession(b"x" * size, headers=headers)

    async def fetch():
        return await PublicFetcher(session).get(FEED_URL, max_bytes=FEED_LIMIT)

    if size <= FEED_LIMIT:
        reply = asyncio.run(fetch())
        assert reply.body == b"x" * size
    else:
        with pytest.raises(ValueError, match="HTTP response exceeds size limit"):
            asyncio.run(fetch())
    response, = session.responses
    assert response.closed
    assert response.bytes_read <= FEED_LIMIT + 65536
    if size > FEED_LIMIT + 65536:
        assert response.bytes_read < size


def test_oversized_feed_leaves_store_uninitialized_and_inspect_returns_safe_error(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-token")
    fetcher = PublicFetcher(StreamSession(podcast_feed(FEED_LIMIT + 1)))
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), "show")
    asyncio.run(Poller(workflow(), store, fetcher, UnusedAI()).run_once())
    assert store.latest(500) == []
    assert not store.initialized()
    assert store.runs()["runs"][0]["sources"][0]["error"] == "ValueError"
    with TestClient(create_app(Config(workflows=[]), tmp_path,
                               fetcher=fetcher, ai=UnusedAI())) as client:
        response = client.post("/reader/api/settings/inspect", headers=AUTH,
                               json={"url": FEED_URL, "sample_full_text": False})
    assert response.status_code == 502
    assert "fixture.example" not in response.text


@pytest.mark.parametrize("redirect", [False, True])
def test_feed_fetcher_rejects_private_url_even_after_redirect(redirect):
    session = StreamSession(b"", status=302, headers={"Location": "http://127.0.0.1/rss"})
    url = FEED_URL if redirect else "http://127.0.0.1/rss"
    with pytest.raises(ValueError, match="non-public address"):
        asyncio.run(PublicFetcher(session).get(url, max_bytes=FEED_LIMIT))
    assert len(session.responses) == int(redirect)


def test_feed_resolver_rejects_private_dns_answer(monkeypatch):
    async def scenario():
        async def addresses(*args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", addresses)
        with pytest.raises(ValueError, match="non-public address"):
            await PublicResolver().resolve("fixture.example", 443)

    asyncio.run(scenario())


def test_feed_limit_counts_decompressed_gzip_bytes():
    async def scenario():
        compressed = gzip.compress(b"x" * (FEED_LIMIT + 1))

        async def serve(request):
            return web.Response(body=compressed, headers={"Content-Encoding": "gzip"})

        application = web.Application()
        application.router.add_get("/rss", serve)
        runner = web.AppRunner(application)
        await runner.setup()
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        await web.SockSite(runner, server).start()
        port = server.getsockname()[1]

        class FixtureResolver(aiohttp.abc.AbstractResolver):
            async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
                return [{"hostname": host, "host": "127.0.0.1", "port": port,
                         "family": socket.AF_INET, "proto": 6, "flags": 0}]

            async def close(self):
                pass

        try:
            async with aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=FixtureResolver()),
            ) as session:
                with pytest.raises(ValueError, match="HTTP response exceeds size limit"):
                    await PublicFetcher(session).get(
                        str(URL(f"http://fixture.example:{port}/rss")), max_bytes=FEED_LIMIT,
                    )
        finally:
            await runner.cleanup()

    asyncio.run(scenario())
