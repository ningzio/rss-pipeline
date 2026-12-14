"""Reader AI article authorization and persisted-cache HTTP contracts."""

import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_reader_ai import ADMIN, URL, assert_error, login, payload, reference, save_defaults
from test_reader_ai import client as client

from rss_pipeline import auth
from rss_pipeline.ai_runtime.models import ReaderAIModels
from rss_pipeline.ai_runtime.policy import AIRequestContext
from rss_pipeline.ai_runtime.service import GenerationInput, prepare_generation
from rss_pipeline.config import ActionStep, SubscriptionConfig
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.store import Store
from rss_pipeline.users import Identity


def database(client):
    return client.app.state.pollers["fixture-feed"].store.database


def artifact(client, name="cached", *, feed="fixture-feed", guid="fixture-guid",
             kind="summary", language="zh", origin="preprocess", action_index=0,
             created_at=1, body="缓存正文\n\nevent: error\n中文 😀", version="summary-v1"):
    with closing(database(client).connect()) as db, db:
        db.execute(
            "INSERT INTO entry_ai_artifacts "
            "(artifact_id,feed_id,guid,kind,language,variant_key,origin,format,body,"
            "action_index,prompt_version,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, feed, guid, kind, language, name, origin,
             "html" if kind == "translation" else "text", body, action_index, version, created_at),
        )


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == "Cookie, Authorization"
    assert response.headers["x-accel-buffering"] == "no"
    result = []
    for frame in response.text.strip().split("\n\n"):
        name, data = frame.split("\n")
        result.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    assert [name for name, _ in result] == ["meta", "delta", "done"]
    return [data for _, data in result]


def snapshot(client):
    with closing(database(client).connect()) as db:
        return {name: [tuple(row) for row in db.execute(f"SELECT * FROM {name}")]
                for name in ("entries", "entry_ai_artifacts", "ai_usage", "action_runs")}


def forbid_models(monkeypatch):
    resolve = Mock(side_effect=AssertionError("A cache hit must not resolve or call a model"))
    monkeypatch.setattr(ReaderAIModels, "resolve", resolve)
    return resolve


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_preprocess_hit_uses_sse_contract_without_model_body_load_or_writes(
    client, monkeypatch, kind,
):
    headers = login(client)
    body = "缓存正文\n\nevent: error\n中文 😀" if kind == "summary" else "<p>完整译文 😀</p>"
    artifact(client, kind=kind, body=body)
    resolve = forbid_models(monkeypatch)
    monkeypatch.setattr(Store, "published_item", Mock(side_effect=AssertionError("cached body")))
    before = snapshot(client)
    meta, delta, done = events(client.post(URL, json=payload(kind), headers=headers))
    assert meta["cache"] == "preprocess" and meta["kind"] == kind and meta["request_id"]
    assert delta == {"text": body}
    assert done == {"artifact_id": "cached", "kind": kind, "language": "zh",
                    "origin": "preprocess", "usage": {"estimated": False}}
    assert snapshot(client) == before
    resolve.assert_not_called()


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_preprocessing_precedes_runtime_then_uses_first_action_in_requested_language(
    client, monkeypatch, kind,
):
    headers = login(client)
    artifact(client, "runtime", kind=kind, origin="realtime", created_at=100)
    artifact(client, "later-action", kind=kind, action_index=3, created_at=0)
    artifact(client, "unknown-action", kind=kind, action_index=None, created_at=0)
    artifact(client, "unknown-language", kind=kind, language="", action_index=0)
    artifact(client, "other-language", kind=kind, language="en", action_index=0)
    artifact(client, "other-kind", kind="translation" if kind == "summary" else "summary")
    artifact(client, "first-action", kind=kind, action_index=1, created_at=3)
    artifact(client, "same-action-later", kind=kind, action_index=1, created_at=4)
    forbid_models(monkeypatch)
    for _ in range(2):
        meta, _, done = events(client.post(URL, json=payload(kind), headers=headers))
        assert meta["cache"] == "preprocess" and done["artifact_id"] == "first-action"


@pytest.mark.parametrize("language", ["zh", "ZH_CN", "zh-Hans", "简体中文"])
def test_language_aliases_share_cached_artifact(client, monkeypatch, language):
    headers = login(client)
    artifact(client)
    forbid_models(monkeypatch)
    _, _, done = events(client.post(URL, json=payload(language=language), headers=headers))
    assert done["artifact_id"] == "cached" and done["language"] == "zh"


def test_runtime_cache_is_shared_between_accounts_without_new_usage(client, monkeypatch):
    headers = login(client)
    artifact(client, "runtime-old", origin="realtime", action_index=None)
    artifact(client, "runtime-current", origin="realtime", action_index=None, created_at=2)
    forbid_models(monkeypatch)
    before = snapshot(client)
    first = events(client.post(URL, json=payload(), headers=headers))
    token, user = client.app.state.user_store.login(
        Identity("google", "reader-ai-bob", "Bob"),
        ["google:reader-ai-bob"], [], "reader-ai-fixture",
    )
    client.cookies.set(auth.COOKIE_NAME, token)
    headers["X-Reader-Subject"] = user["user_id"]
    second = events(client.post(URL, json=payload(), headers=headers))
    assert first[0]["cache"] == second[0]["cache"] == "runtime"
    assert first[0]["request_id"] != second[0]["request_id"]
    assert first[2] == second[2] and first[2]["artifact_id"] == "runtime-current"
    assert first[2]["origin"] == "realtime"
    assert snapshot(client) == before


@pytest.mark.parametrize("case", [
    "unknown-feed", "unknown-guid", "pending", "dropped", "removed-source", "disabled-source",
    "recovered-disabled-source", "private", "unsubscribed", "other-feed-same-guid",
])
def test_invisible_articles_are_404_even_with_cached_artifacts(client, monkeypatch, case):
    headers = login(client)
    feed, guid = "fixture-feed", "fixture-guid"
    artifact(client)
    store = client.app.state.pollers[feed].store
    if case == "unknown-feed":
        feed = "absent"
    elif case == "unknown-guid":
        guid = "absent"
    elif case == "other-feed-same-guid":
        feed = "different-feed"
    elif case in {"pending", "dropped", "removed-source", "disabled-source",
                  "recovered-disabled-source"}:
        with closing(database(client).connect()) as db, db:
            if case in {"pending", "dropped"}:
                db.execute("UPDATE entries SET state=?", (case,))
            elif case == "recovered-disabled-source":
                item = store.published_item(guid).model_copy(update={
                    "link": "https://github.com/fixture/disabled/releases/tag/v1",
                })
                db.execute("UPDATE entries SET source_key=NULL,item=?", (item.model_dump_json(),))
            else:
                db.execute("UPDATE entries SET source_key=?",
                           ("disabled" if case == "disabled-source" else "removed",))
    else:
        current = client.app.state.workflows[feed]
        if case == "private":
            client.app.state.workflows = {feed: current.model_copy(update={"token_env": "PRIVATE"})}
        else:
            client.app.state.subscriptions = []
    forbid_models(monkeypatch)
    assert_error(client.post(URL, json=payload(feed_id=feed, guid=guid), headers=headers),
                 404, "article_not_found")


def test_unknown_null_source_keeps_existing_reader_visibility(client, monkeypatch):
    headers = login(client)
    artifact(client)
    with closing(database(client).connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL")
    forbid_models(monkeypatch)
    assert events(client.post(URL, json=payload(), headers=headers))[2]["artifact_id"] == "cached"


def test_public_cache_keeps_subject_and_origin_validation_for_authenticated_readers(
    client, monkeypatch,
):
    artifact(client)
    forbid_models(monkeypatch)
    anonymous = {"Origin": "https://testserver"}
    assert events(client.post(URL, json=payload(), headers=anonymous))[2]["artifact_id"] == "cached"
    assert_error(client.post(URL, content="invalid", headers=anonymous), 422, "invalid_request")
    assert events(client.post(URL, json=payload(), headers={**anonymous, **ADMIN}))[2][
        "artifact_id"] == "cached"
    headers = login(client)
    assert_error(client.post(URL, json=payload(), headers={**headers, "X-Reader-Subject": "other"}),
                 409, "identity_context_changed")
    assert client.post(URL, json=payload(), headers={**headers, "Origin": "https://other"}) \
        .status_code == 403


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_miss_is_language_and_kind_specific_before_model_resolution(client, kind):
    headers = login(client)
    artifact(client, kind=kind, language="")
    artifact(client, "wrong-language", kind=kind, language="en")
    artifact(client, "wrong-kind", kind="translation" if kind == "summary" else "summary")
    assert_error(client.post(URL, json=payload(kind), headers=headers),
                 503, "ai_model_unconfigured")
    assert save_defaults(client, {kind: reference()}).json()["applied"]
    context = AIRequestContext(headers["X-Reader-Subject"], "fixture-feed", "fixture-guid", kind, "zh")
    prepared = client.portal.call(prepare_generation, SimpleNamespace(app=client.app), context)
    assert isinstance(prepared, GenerationInput) and prepared.model.model == reference()["model"]


def test_cache_sqlite_error_is_safe_http_error_before_sse(client):
    headers = login(client)
    with closing(database(client).connect()) as db, db:
        db.execute("DROP TABLE entry_ai_artifacts")
    response = client.post(URL, json=payload(), headers=headers)
    assert_error(response, 503, "ai_provider_unavailable")
    assert response.headers["content-type"].startswith("application/json")
    assert "sqlite" not in response.text.lower() and "entry_ai_artifacts" not in response.text


def save_config(client, draft):
    etag = client.get("/admin/api/config", headers=ADMIN).headers["etag"]
    response = client.put("/admin/api/config", json=draft,
                          headers={**ADMIN, "If-Match": "W/" + etag})
    assert response.status_code == 200 and response.json()["applied"], response.text


def test_source_membership_hot_apply_hides_and_restores_cached_artifact(client, monkeypatch):
    headers = login(client)
    artifact(client)
    forbid_models(monkeypatch)
    original = client.get("/admin/api/config", headers=ADMIN).json()
    draft = {key: original[key] for key in ("auth", "ai", "workflows", "subscriptions")}
    before = snapshot(client)
    assert events(client.post(URL, json=payload(), headers=headers))[2]["artifact_id"] == "cached"
    draft["workflows"][0]["sources"][0]["enabled"] = False
    save_config(client, draft)
    assert_error(client.post(URL, json=payload(), headers=headers), 404, "article_not_found")
    draft["workflows"][0]["sources"][0]["enabled"] = True
    save_config(client, draft)
    assert events(client.post(URL, json=payload(), headers=headers))[2]["artifact_id"] == "cached"
    assert snapshot(client) == before


@pytest.mark.parametrize("provenance", ["current", "direct-sub", "fixture-feed"])
def test_paused_direct_subscription_keeps_its_published_cache_visible(
    client, monkeypatch, provenance,
):
    headers = login(client)
    artifact(client)
    original = client.get("/admin/api/config", headers=ADMIN).json()
    draft = {key: original[key] for key in ("auth", "ai", "workflows", "subscriptions")}
    workflow = draft["workflows"][0]
    workflow["kind"] = "direct"
    workflow["sources"] = [workflow["sources"][0]]
    workflow["sources"][0]["enabled"] = False
    draft["subscriptions"] = [{"id": "direct-sub", "workflow_id": "fixture-feed",
                               "title": "Paused direct", "kind": "direct", "enabled": False}]
    save_config(client, draft)
    with closing(database(client).connect()) as db, db:
        db.execute("UPDATE entries SET source_key=?", (provenance,))
    forbid_models(monkeypatch)
    assert events(client.post(URL, json=payload(), headers=headers))[2]["artifact_id"] == "cached"


def test_cache_and_article_identity_are_isolated_by_feed(client, monkeypatch):
    headers = login(client)
    artifact(client, body="first feed")
    workflow = client.app.state.workflows["fixture-feed"].model_copy(update={"id": "second-feed"})
    store = Store(database(client), workflow.id)
    original = client.app.state.pollers["fixture-feed"].store.published_item("fixture-guid")
    store.ingest("current", [original], {}, [])
    client.app.state.workflows = {**client.app.state.workflows, workflow.id: workflow}
    client.app.state.subscriptions = [*client.app.state.subscriptions, SubscriptionConfig(
        id=workflow.id, workflow_id=workflow.id, title="Second feed",
    )]
    client.app.state.pollers = {**client.app.state.pollers, workflow.id: SimpleNamespace(store=store)}
    artifact(client, "second-cache", feed=workflow.id, body="second feed")
    forbid_models(monkeypatch)
    assert events(client.post(URL, json=payload(), headers=headers))[1] == {"text": "first feed"}
    _, delta, done = events(client.post(URL, json=payload(feed_id=workflow.id), headers=headers))
    assert delta == {"text": "second feed"} and done["artifact_id"] == "second-cache"


def test_prepared_miss_captures_server_article_model_and_initiating_user(client):
    headers = login(client)
    assert save_defaults(client, {"summary": reference()}).json()["applied"]
    context = AIRequestContext(headers["X-Reader-Subject"], "fixture-feed", "fixture-guid",
                               "summary", "ZH_CN")
    prepared = client.portal.call(prepare_generation, SimpleNamespace(app=client.app), context)
    assert isinstance(prepared, GenerationInput)
    assert prepared.context.user_id == headers["X-Reader-Subject"]
    assert prepared.context.language == "zh"
    assert prepared.item.title == "Original title"
    assert prepared.item.content == "<p>Original fixture body.</p>"
    assert prepared.model.provider.id == "reader-fixture"
    assert prepared.model.model == "summary-v1"
    assert prepared.models is client.app.state.reader_ai_models
    assert not client.portal.call(client.app.state.state_lock.locked)
    assert save_defaults(client, {"summary": reference("summary-v2")}).json()["applied"]
    assert prepared.model.model == "summary-v1"
    assert prepared.models.resolve("summary").model == "summary-v1"


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_successful_preprocessing_action_is_immediately_queryable_without_another_model_call(
    client, monkeypatch, kind,
):
    headers = login(client)
    store = client.app.state.pollers["fixture-feed"].store
    original = store.published_item("fixture-guid").model_copy(update={"guid": "new-article"})
    step = ActionStep.model_validate({
        "type": "ai_summary" if kind == "summary" else "ai_translate", "ai_config": reference(),
        "params": {"lang": "zh_CN"} if kind == "summary" else {"target_language": "zh_CN"},
    })
    workflow = client.app.state.workflows["fixture-feed"].model_copy(update={"actions": [step]})
    store.ingest("current", [original], {}, [step])
    body = "预处理总结" if kind == "summary" else "<p>预处理译文</p>"
    ai = SimpleNamespace(summarize=AsyncMock(return_value=body), translate=AsyncMock(return_value=body))

    class NotModified:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    provider = client.app.state.config_store.load()[1].ai.providers[0]
    poller = Poller(workflow, store, NotModified(), ai, {provider.id: provider})
    client.portal.call(poller.run_once)
    assert len(store.published_item(original.guid).artifacts) == 1
    method = ai.summarize if kind == "summary" else ai.translate
    method.assert_awaited_once()
    before = snapshot(client)
    forbid_models(monkeypatch)
    meta, delta, done = events(client.post(URL, json=payload(kind, guid=original.guid), headers=headers))
    assert meta["cache"] == "preprocess" and delta == {"text": body}
    assert done["artifact_id"].startswith("preprocess-")
    assert snapshot(client) == before
    method.assert_awaited_once()
