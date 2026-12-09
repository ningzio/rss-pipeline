import asyncio
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_pipeline import SourceResponses, UnusedAI, rss

from rss_pipeline.app import create_app
from rss_pipeline.config import Config, SourceConfig, WorkflowConfig
from rss_pipeline.config_file import ConfigFile, InvalidConfig, dump_yaml, read_yaml
from rss_pipeline.items import Item
from rss_pipeline.migration import migrate_reader_subscriptions
from rss_pipeline.network import FetchResponse, LimitedFetcher
from rss_pipeline.subscriptions import (
    guard_deleted_aggregations,
    sample_full_text,
    sync_aggregate_subscriptions,
)

AUTH = {"Authorization": "Bearer fixture-token"}
URL = "https://fixture.example/rss"
API = "/reader/api/settings/subscriptions"


@pytest.fixture
def client(tmp_path, monkeypatch):
    config = {"workflows": [{"id": "original", "title": "Original", "interval": "1d",
                              "sources": [{"url": URL}], "view": "social"}]}
    path = tmp_path / "config.yaml"
    path.write_text(dump_yaml(config))
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(path))
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-token")
    fetcher = SourceResponses(**{URL: [(200, {}, rss(("one", "Existing")))]})
    with TestClient(create_app(state_dir=tmp_path, fetcher=fetcher, ai=UnusedAI())) as value:
        yield value


def revision(client):
    response = client.get(API, headers=AUTH)
    assert response.status_code == 200
    return response.headers["etag"]


def write_headers(client):
    return {**AUTH, "If-Match": revision(client)}


def test_subscription_directory_is_public_minimal_and_preserves_feed_ids(client):
    response = client.get("/reader/api/subscriptions")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    subscription = response.json()["subscriptions"][0]
    assert subscription["title"] == "Original"
    assert subscription["view"] == "social"
    assert subscription["url"] == "http://testserver/feeds/original.xml"
    assert subscription["workflow_id"] == "original"
    assert "fixture.example" not in response.text
    assert "sources" not in subscription
    assert client.get(API).status_code == 401
    assert client.post(API, json={}).status_code == 401
    assert client.patch(API + "/original", json={}).status_code == 401
    assert client.delete(API + "/original").status_code == 401
    assert client.post("/reader/api/settings/inspect", json={"url": URL}).status_code == 401


def test_public_view_counts_are_lightweight_and_include_entry_ids(client):
    workflow = client.app.state.workflows["original"]
    store = client.app.state.pollers["original"].store
    store.ingest(workflow.sources[0].key, [Item(
        guid="count-guid", title="Count", link="https://fixture.example/count",
        published=None, content="<p>body</p>", summary="", source="fixture",
    )], {}, [], feed_title="Original")
    response = client.get("/reader/api/view-counts")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["server_read"] is False
    assert set(body["views"]) == {"article", "social", "picture", "video", "notification", "podcast"}
    assert body["views"]["social"]["total"] == 1
    assert body["views"]["social"]["entries"] == [{"feed_id": "original", "guid": "count-guid"}]
    assert "<p>body</p>" not in response.text


def test_direct_subscription_uses_one_zero_action_workflow_and_immediate_pull(client):
    response = client.post(API, headers=write_headers(client), json={
        "url": URL, "title": "Direct", "view": "picture",
    })
    assert response.status_code == 200, response.text
    assert response.json()["applied"] is True
    subscription = response.json()["subscriptions"][-1]
    workflow = client.app.state.workflows[subscription["workflow_id"]]
    assert workflow.kind == "direct"
    assert workflow.actions == []
    assert len(workflow.sources) == 1
    assert str(workflow.sources[0].url) == URL
    assert workflow.sources[0].view == "picture"
    assert subscription["workflow_id"] in client.app.state.tasks
    assert client.get(subscription["url"]).status_code == 200


def test_subscription_edit_syncs_aggregate_presentation_and_pause_scope(client):
    response = client.patch(API + "/original", headers=write_headers(client), json={
        "title": "Renamed", "view": "notification", "enabled": False,
    })
    assert response.status_code == 200, response.text
    workflow = client.app.state.workflows["original"]
    assert workflow.title == "Renamed"
    assert workflow.view == "notification"
    assert workflow.enabled is True  # The public producer keeps running.
    assert "original" in client.app.state.tasks
    assert response.json()["subscriptions"][0]["status"] == "paused"
    assert client.get("/feeds/original.xml").status_code == 200


def test_direct_pause_stops_fetch_schedule_but_keeps_public_feed(client):
    created = client.post(API, headers=write_headers(client), json={
        "url": URL, "title": "Direct", "view": "article",
    }).json()["subscriptions"][-1]
    identifier = created["id"]
    response = client.patch(API + "/" + identifier, headers=write_headers(client),
                            json={"enabled": False})
    assert response.status_code == 200
    assert identifier not in client.app.state.tasks
    assert client.get(created["url"]).status_code == 200
    response = client.patch(API + "/" + identifier, headers=write_headers(client),
                            json={"enabled": True})
    assert response.status_code == 200
    assert identifier in client.app.state.tasks


def test_delete_subscription_preserves_aggregate_and_does_not_recreate_on_reload(client):
    response = client.delete(API + "/original", headers=write_headers(client))
    assert response.status_code == 200
    assert response.json()["subscriptions"] == []
    assert "original" in client.app.state.workflows
    assert client.get("/feeds/original.xml").status_code == 200
    model = client.get("/admin/api/config", headers=AUTH).json()
    draft = {key: model[key] for key in ("ai", "workflows", "subscriptions")}
    assert sync_aggregate_subscriptions(draft, draft)["subscriptions"] == []
    assert sync_aggregate_subscriptions(draft, draft, "original")["subscriptions"][0]["id"] == "original"


def test_subscription_writes_require_fresh_etag_and_validate_view(client):
    assert client.post(API, headers=AUTH, json={}).status_code == 428
    assert client.post(API, headers={**AUTH, "If-Match": '"old"'}, json={}).status_code == 412
    response = client.post(API, headers=write_headers(client), json={
        "url": URL, "title": "Bad view", "view": ["article", "social"],
    })
    assert response.status_code == 422
    etag = revision(client)
    response = client.patch(API + "/original", headers={**AUTH, "If-Match": "W/" + etag},
                            json={"title": "Weak ETag accepted"})
    assert response.status_code == 200


def test_deleting_aggregate_requires_exact_affected_ids_and_leaves_invalid_subscription(client):
    response = client.get("/admin/api/config", headers=AUTH)
    draft = {key: response.json()[key] for key in ("ai", "workflows", "subscriptions")}
    previous = deepcopy(draft)
    draft["workflows"] = []
    with pytest.raises(InvalidConfig):
        guard_deleted_aggregations(previous, draft, set())
    with pytest.raises(InvalidConfig):
        guard_deleted_aggregations(previous, draft, {"stale"})
    guard_deleted_aggregations(previous, draft, {"original"})
    result = client.put("/admin/api/config", json=draft, headers={
        **AUTH, "If-Match": response.headers["etag"], "X-Confirm-Subscriptions": "original",
    })
    assert result.status_code == 200, result.text
    subscription = client.get("/reader/api/subscriptions").json()["subscriptions"][0]
    assert subscription["status"] == "invalid"
    assert client.get("/feeds/original.xml").status_code == 404


def test_legacy_reader_migration_is_automatic_idempotent_and_backs_up_original(tmp_path):
    data = {"workflows": [{"id": identifier, "title": identifier, "interval": "1h",
                            "sources": [{"url": URL, "id": "keep-source"}]} for identifier in (
        "x-subscriptions", "photography", "articles-zh", "articles-en", "community",
        "software-updates",
    )]}
    path = tmp_path / "config.yaml"
    original = dump_yaml(data)
    path.write_text(original)
    file = ConfigFile(path, path)
    document, settings = file.load()
    assert [s.view for s in settings.subscriptions] == [
        "social", "picture", "article", "article", "social", "notification",
    ]
    assert [w.id for w in settings.workflows] == [w["id"] for w in data["workflows"]]
    assert all(w.sources[0].id == "keep-source" for w in settings.workflows)
    backup, = tmp_path.glob("*.reader.bak")
    assert backup.read_text() == original
    assert backup.stat().st_mode & 0o777 == 0o600
    assert file.load()[0] == document
    assert migrate_reader_subscriptions(read_yaml(document.text)) is None
    assert len(list(tmp_path.glob("*.bak"))) == 1


def test_direct_model_invariant_and_empty_installation():
    assert Config(workflows=[], subscriptions=[]).workflows == []
    with pytest.raises(ValueError):
        WorkflowConfig(id="direct", kind="direct", sources=[{"url": URL}], interval="1h")
        Config(workflows=[{
            "id": "direct", "kind": "direct", "sources": [{"url": URL}], "interval": "1h",
            "actions": [{"type": "full_text"}],
        }])
    assert SourceConfig(url=URL, full_text=True, full_text_mode="off").extract_full_text is False
    assert SourceConfig(url=URL, full_text=False, full_text_mode="on").extract_full_text is True
    assert SourceConfig(url=URL, full_text=True, full_text_mode="auto").extract_full_text is True


def test_fetcher_concurrency_is_bounded_across_all_callers():
    async def scenario():
        active = maximum = 0

        class Fetcher:
            async def get(self, url, **kwargs):
                nonlocal active, maximum
                active += 1
                maximum = max(maximum, active)
                await asyncio.sleep(0.001)
                active -= 1
                return FetchResponse(200, {}, b"", url)

        limited = LimitedFetcher(Fetcher(), limit=2)
        await asyncio.gather(*(limited.get(URL, max_bytes=10) for _ in range(12)))
        assert maximum == 2

    asyncio.run(scenario())


def test_inspect_feed_gets_title_without_leaking_upstream_url_in_errors(client):
    response = client.post("/reader/api/settings/inspect", headers=AUTH, json={"url": URL})
    assert response.status_code == 200
    assert "title" in response.json()
    assert client.post("/reader/api/settings/inspect", headers=AUTH,
                       json={"url": "file:///private"}).status_code == 422


def test_full_text_sampling_distinguishes_summary_full_body_and_unknown(monkeypatch):
    from rss_pipeline.items import Item

    item = Item(guid="a", title="Title", link="https://fixture.example/article", content="x" * 100,
                summary="", source="Fixture", published=None)

    class Fetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(200, {}, b"<article>fixture</article>", url)

    monkeypatch.setattr("rss_pipeline.subscriptions._extract_html", lambda body, url: "x" * 900)
    result = asyncio.run(sample_full_text([item], Fetcher()))
    assert result["decision"] is True
    assert result["samples"] == 1
    result = asyncio.run(sample_full_text([item.model_copy(update={"content": "x" * 900})], Fetcher()))
    assert result["decision"] is False
    monkeypatch.setattr("rss_pipeline.subscriptions._extract_html", lambda body, url: "Short post")
    result = asyncio.run(sample_full_text([item], Fetcher()))
    assert result["decision"] is None
    assert result["status"] == "unknown"


def test_empty_first_success_is_ready_but_unfetched_source_is_preparing(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(dump_yaml({"workflows": [{
        "id": "empty", "title": "Empty", "interval": "1d", "sources": [{"url": URL}],
    }]}))
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(path))

    class FailingFetch:
        async def get(self, url, **kwargs):
            return FetchResponse(503, {}, b"", url)

    with TestClient(create_app(state_dir=tmp_path, fetcher=FailingFetch(), ai=UnusedAI())) as client:
        subscriptions = client.get("/reader/api/subscriptions").json()["subscriptions"]
        assert subscriptions[0]["status"] == "preparing"
        workflow = client.app.state.workflows["empty"]
        store = client.app.state.pollers["empty"].store
        store.ingest(workflow.sources[0].key, [], {}, [], feed_title=None)
        subscriptions = client.get("/reader/api/subscriptions").json()["subscriptions"]
        assert subscriptions[0]["status"] == "ready"
        assert client.get("/feeds/empty.xml").status_code == 200


def test_jitter_phase_spreads_future_rounds_and_keeps_first_round_immediate():
    from rss_pipeline.scheduler import TimingWheel

    async def scenario():
        now = 0
        wheel = TimingWheel(clock=lambda: now, wall_clock=lambda: now)
        calls = []

        async def callback(planned):
            calls.append(planned)

        first = wheel.add("first", 10, callback, phase=0.5)
        second = wheel.add("second", 10, callback, phase=0.9)
        await asyncio.gather(first.task, second.task)
        assert calls == [0, 0]
        assert first.deadline == 10.5
        assert second.deadline == 10.9
        now = 11
        wheel.advance()
        await asyncio.gather(first.task, second.task)
        assert sorted(calls[2:]) == [10.5, 10.9]
        await wheel.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("payload", [None, [], "invalid", {"workflows": None}])
def test_malformed_setting_config_cannot_crash_normalization(client, payload):
    response = client.put("/admin/api/config", headers=write_headers(client), json=payload)
    assert response.status_code == 422


def test_malformed_subscription_json_is_rejected_without_exception(client):
    response = client.post(API, content="{", headers=write_headers(client))
    assert response.status_code == 422
    response = client.patch(API + "/original", content="{", headers=write_headers(client))
    assert response.status_code == 422


def test_advanced_yaml_subscription_presentation_stays_shared_with_aggregate():
    previous = {"workflows": [{"id": "feed", "title": "Old", "view": "article"}],
                "subscriptions": [{"id": "feed", "workflow_id": "feed", "title": "Old",
                                   "view": "article", "kind": "aggregation"}]}
    draft = deepcopy(previous)
    draft["subscriptions"][0].update(title="Updated in YAML", view="picture")
    normalized = sync_aggregate_subscriptions(previous, draft)
    assert normalized["workflows"][0]["title"] == "Updated in YAML"
    assert normalized["workflows"][0]["view"] == "picture"
    assert previous["workflows"][0]["title"] == "Old"


def test_subscription_kind_cannot_mislabel_an_existing_producer():
    with pytest.raises(ValueError):
        Config(workflows=[{"id": "feed", "interval": "1h", "sources": [{"url": URL}]}],
               subscriptions=[{"id": "feed", "workflow_id": "feed", "title": "Feed",
                               "kind": "direct"}])
