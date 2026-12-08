import pytest
from fastapi.testclient import TestClient

from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.network import FetchResponse


class FixtureFetcher:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


@pytest.fixture
def reader_client(tmp_path):
    settings = Config.model_validate({"workflows": [{
        "id": "x-subscriptions", "interval": "1d",
        "sources": [{"url": "https://fixtures.example.org/rss.xml"}],
    }]})
    with TestClient(create_app(settings, tmp_path, fetcher=FixtureFetcher())) as client:
        yield client


@pytest.mark.parametrize("resource", [
    "x-subscriptions/entries/046290995e62",
    "x-subscriptions/entries/" + "a" * 64,
    "x-subscriptions/entries/046290995e62/",
    "unknown-feed/entries/missing",
    "x-subscriptions",
    "",
])
def test_reader_resource_paths_serve_the_same_spa(reader_client, resource):
    root = reader_client.get("/reader")
    response = reader_client.get("/reader/feeds/" + resource)
    assert response.status_code == 200
    assert response.content == root.content
    for header in ("content-type", "cache-control", "content-security-policy", "referrer-policy"):
        assert response.headers[header] == root.headers[header]


def test_reader_resource_fallback_does_not_capture_feed_or_api(reader_client):
    feed = reader_client.get("/feeds/x-subscriptions.xml")
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("application/rss+xml")
    directory = reader_client.get("/reader/api/feeds")
    assert directory.status_code == 200
    assert directory.json()[0]["id"] == "x-subscriptions"
    for path in ("/feeds/missing.xml", "/reader/api/missing", "/reader/missing"):
        assert reader_client.get(path).status_code == 404
