"""Keep the standalone browser fixture aligned with the public reader contract."""

from collections import Counter
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient
from reader_views_fixture import build_fixture, fixture_guid


def test_browser_fixture_uses_subscription_views_and_stable_entry_routes(tmp_path, monkeypatch):
    for name in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG",
                 "RSS_PIPELINE_STATE_DIR", "RSS_PIPELINE_ADMIN_TOKEN"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    expected = {
        "articles-zh": ("小众软件", "article", 18),
        "solidot": ("Solidot 奇客", "article", 2),
        "empty": ("阮一峰", "article", 0),
        "articles-en": ("Anthropic Engineering", "article", 2),
        "openai": ("OpenAI News", "article", 1),
        "antigravity-blog": ("Antigravity", "article", 1),
        "software-updates": ("Release notes", "notification", 2),
        "stash": ("Stash", "social", 1),
        "x-subscriptions": ("Antigravity", "social", 2),
        "community": ("V2EX", "social", 1),
        "photography": ("Bing 每日壁纸", "picture", 2),
        "legacy": ("旧条目", "article", 1),
    }
    with TestClient(build_fixture(tmp_path, 8000)) as client:
        response = client.get("/reader/api/subscriptions")
        assert response.status_code == 200
        subscriptions = response.json()["subscriptions"]
        assert {s["workflow_id"] for s in subscriptions} == expected.keys()
        counts = Counter()
        identities = set()
        for subscription in subscriptions:
            identifier = subscription["workflow_id"]
            title, view, count = expected[identifier]
            assert subscription["title"] == title
            assert subscription["view"] == view
            assert subscription["status"] == "ready"
            feed = client.get(subscription["url"])
            assert feed.status_code == 200
            items = ET.fromstring(feed.content).findall("channel/item")
            assert len(items) == count
            counts[view] += len(items)
            identities.update((identifier, item.findtext("guid")) for item in items)
            if identifier == "legacy":
                assert items[0].find("source") is None
                assert items[0].findtext("guid") == fixture_guid("legacy")
            if identifier == "articles-zh":
                assert items[0].findtext("guid") == fixture_guid("appinn-0")
                assert items[-1].findtext("guid") == fixture_guid("appinn-17")
            if identifier == "x-subscriptions":
                # Preserve the authorless X case used by the resource route test.
                assert items[0].findtext("guid") == fixture_guid("account-0")
                assert items[0].findtext("title") == "引用与媒体顺序验证"
                assert items[0].find("author") is None
                assert items[0].find("{http://purl.org/dc/elements/1.1/}creator") is None
            if view != "article":
                # Old XML metadata cannot be used to classify this fixture.
                assert all(item.find("source").get("view") == "article" for item in items)
        assert counts == {"article": 25, "social": 4, "picture": 2, "notification": 2}
        assert len(identities) == 33
