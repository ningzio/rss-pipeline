"""Reader AI configuration and request boundary, using isolated state and fake keys."""

import asyncio
import sqlite3
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from rss_pipeline import auth
from rss_pipeline.ai_runtime.policy import AIRequestContext, ReaderAIPolicy
from rss_pipeline.ai_runtime.routes import authorize_generation
from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import ConfigDocument, ConfigFile, dump_yaml, parse_config, read_yaml
from rss_pipeline.export_config import export_config
from rss_pipeline.items import Item
from rss_pipeline.store import Database
from rss_pipeline.users import Identity

URL = "/reader/api/ai/generate"
ADMIN = {"Authorization": "Bearer reader-ai-fixture-admin"}
PROVIDERS = [
    {
        "id": "reader-fixture",
        "name": "Reader fixture",
        "source": "custom",
        "api_base": "https://reader-model.example/v1",
        "protocol": "openai-chat",
        "models": [{"id": "summary-v1"}, {"id": "translation-v1"}, {"id": "summary-v2"}],
    },
    {
        "id": "reader-fixture-new",
        "name": "Reader fixture new",
        "source": "builtin",
        "builtin_id": "anthropic",
        "models": [{"id": "summary-v3"}],
    },
]


def reference(model="summary-v1", provider="reader-fixture"):
    return {"provider": provider, "model": model}


def payload(kind="summary", **changes):
    return {"feed_id": "fixture-feed", "guid": "fixture-guid", "kind": kind,
            "language": "zh", **changes}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "reader-ai-fixture-admin")
    monkeypatch.setenv("READER_FIXTURE_API_KEY", "reader-fixture-key-v1")
    monkeypatch.setenv("READER_FIXTURE_NEW_API_KEY", "reader-fixture-key-v3")
    app = create_app(Config(ai={"providers": deepcopy(PROVIDERS)}, workflows=[{
        "id": "fixture-feed", "enabled": False, "interval": "1d",
        "sources": [
            {"id": "current", "url": "https://fixture.example/current.xml"},
            {"id": "disabled", "url": "https://fixture.example/disabled.xml", "enabled": False},
            {"id": "legacy-disabled", "enabled": False,
             "url": "https://github.com/fixture/disabled/releases.atom"},
        ],
    }]), tmp_path)

    @app.post("/fixture/ai-call")
    async def call(request: Request, context: AIRequestContext = Depends(authorize_generation)):
        # A test-only downstream consumer of the P1-1 foundation. The real article,
        # artifact and SSE service is a later unit and must not be bypassed in production.
        models = request.app.state.reader_ai_models
        model = models.resolve(context.kind)
        if context.kind == "summary":
            result = await models.clients.summarize(model, "fixture body", context.language)
        else:
            result = await models.clients.translate(model, "<p>fixture body</p>", context.language)
        return JSONResponse({"text": result}, headers=auth.NO_STORE)

    with TestClient(app, base_url="https://testserver") as result:
        app.state.pollers["fixture-feed"].store.ingest("current", [Item(
            guid="fixture-guid", title="Original title", content="<p>Original fixture body.</p>",
            link="https://fixture.example/article", published=None, summary="", source="fixture",
        )], {}, [])
        yield result


def login(client):
    token, user = client.app.state.user_store.login(
        Identity("google", "reader-ai-alice", "Alice"), ["google:reader-ai-alice"], [],
        "reader-ai-fixture",
    )
    client.cookies.set(auth.COOKIE_NAME, token)
    return {"Origin": "https://testserver", "X-Reader-Subject": user["user_id"]}


def save_defaults(client, defaults, change=None):
    response = client.get("/admin/api/config", headers=ADMIN)
    draft = {key: response.json()[key] for key in ("auth", "ai", "workflows", "subscriptions")
             if key in response.json()}
    draft["ai"]["reader_defaults"] = defaults
    if change:
        change(draft)
    return client.put(
        "/admin/api/config", json=draft,
        headers={**ADMIN, "If-Match": "W/" + response.headers["etag"]},
    )


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == "Cookie, Authorization"


def test_reader_model_references_are_explicit_and_independent():
    defaults = {"summary": reference(), "translation": reference("translation-v1")}
    settings = Config(ai={"providers": deepcopy(PROVIDERS), "reader_defaults": defaults})
    assert settings.ai.reader_defaults.summary.model_dump() == defaults["summary"]
    assert settings.ai.reader_defaults.translation.model_dump() == defaults["translation"]
    assert Config().ai.reader_defaults.summary is None
    assert Config().ai.reader_defaults.translation is None


@pytest.mark.parametrize("kind", ["summary", "translation"])
@pytest.mark.parametrize(
    "ref,message",
    [(reference(provider="unknown"), "unknown AI provider"),
     (reference(model="unknown"), "unknown provider model"),
     ({"provider": "reader-fixture"}, "model")],
)
def test_reader_model_references_are_validated(kind, ref, message):
    with pytest.raises(ValidationError, match=message):
        Config(ai={"providers": deepcopy(PROVIDERS), "reader_defaults": {kind: ref}})


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_unconfigured_model_does_not_fall_back_to_registry_or_other_kind(client, kind):
    headers = login(client)
    for _ in range(2):
        assert_error(client.post(URL, json=payload(kind), headers=headers),
                     503, "ai_model_unconfigured")
    other = "translation" if kind == "summary" else "summary"
    saved = save_defaults(client, {other: reference()})
    assert saved.status_code == 200 and saved.json()["applied"], saved.text
    assert_error(client.post(URL, json=payload(kind), headers=headers),
                 503, "ai_model_unconfigured")


def test_ai_requires_reader_session_before_parsing_request(client):
    origin = {"Origin": "https://testserver"}
    assert_error(client.post(URL, json=payload()), 401, "authentication_required")
    assert_error(client.post(URL, content="not json", headers=origin), 401, "authentication_required")
    assert_error(client.post(URL, json=payload(), headers={**origin, **ADMIN}),
                 401, "reader_identity_required")
    assert client.post("/reader/api/auth/login", json={"token": "reader-ai-fixture-admin"},
                       headers=origin).status_code == 200
    assert_error(client.post(URL, json=payload(), headers=origin), 401, "reader_identity_required")


def test_ai_rejects_bearer_credentials_even_without_admin_token(client, monkeypatch):
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
    assert_error(client.post(URL, json=payload(), headers={
        "Origin": "https://testserver", **ADMIN,
    }), 401, "reader_identity_required")


def test_expired_reader_session_is_rejected_before_model_resolution(client):
    headers = login(client)
    client.app.state.user_store.revoke(headers["X-Reader-Subject"])
    assert_error(client.post(URL, json=payload(), headers=headers),
                 401, "session_expired")


def test_ai_request_preserves_reader_subject_and_same_origin_guards(client):
    headers = login(client)
    assert_error(client.post(URL, json=payload(), headers={"Origin": "https://testserver"}),
                 409, "identity_context_changed")
    assert_error(client.post(URL, json=payload(), headers={**headers, "X-Reader-Subject": "other"}),
                 409, "identity_context_changed")
    response = client.post(URL, json=payload(), headers={**headers, "Origin": "https://other"})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("extra", [
    {"provider": "reader-fixture-new"}, {"model": "summary-v3"},
    {"ai_config": reference()}, {"prompt": "client instructions"},
    {"content": "client article"}, {"user_id": "other"},
])
def test_client_cannot_choose_model_or_supply_private_generation_fields(client, extra):
    headers = login(client)
    assert_error(client.post(URL, json=payload(**extra), headers=headers), 422, "invalid_request")


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_hot_reload_switches_fixed_models_provider_settings_and_secrets(client, monkeypatch, kind):
    calls = []

    async def complete(**kwargs):
        calls.append(kwargs)
        return {"choices": [{"message": {"content": "fixture result"}, "finish_reason": "stop"}]}

    async def respond(**kwargs):
        calls.append(kwargs)
        return {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": "fixture result"},
        ]}]}

    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda _: SimpleNamespace(
        acompletion=complete, aresponses=respond,
    ))
    headers = login(client)
    defaults = {"summary": reference(), "translation": reference("translation-v1")}
    saved = save_defaults(client, defaults)
    assert saved.status_code == 200 and saved.json()["applied"], saved.text
    first_snapshot = client.app.state.reader_ai_models
    assert client.post("/fixture/ai-call", json=payload(kind), headers=headers).json() == {
        "text": "fixture result",
    }
    assert calls[-1]["model"] == "openai/" + defaults[kind]["model"]
    assert calls[-1]["api_key"] == "reader-fixture-key-v1"
    assert calls[-1]["api_base"] == "https://reader-model.example/v1"

    # A key update applies to reader calls without any config revision change.
    key_saved = client.put("/admin/api/secrets/READER_FIXTURE_API_KEY", headers=ADMIN,
                           json={"value": "reader-fixture-key-v2"})
    assert key_saved.status_code == 200 and key_saved.json()["applied"], key_saved.text
    assert client.app.state.reader_ai_models is not first_snapshot
    assert client.post("/fixture/ai-call", json=payload(kind), headers=headers).status_code == 200
    assert calls[-1]["api_key"] == "reader-fixture-key-v2"

    # Model ID, endpoint and protocol are one new snapshot, with no process restart.
    defaults[kind] = reference("summary-v2")

    def change(draft):
        draft["ai"]["providers"][0].update(
            api_base="https://reader-model-next.example/v1", protocol="openai-responses",
        )

    saved = save_defaults(client, defaults, change)
    assert saved.status_code == 200 and saved.json()["applied"], saved.text
    assert client.post("/fixture/ai-call", json=payload(kind), headers=headers).status_code == 200
    assert calls[-1]["model"] == "openai/summary-v2"
    assert calls[-1]["api_key"] == "reader-fixture-key-v2"
    assert calls[-1]["api_base"] == "https://reader-model-next.example/v1"
    assert "input" in calls[-1] and "messages" not in calls[-1]

    defaults[kind] = reference("summary-v3", "reader-fixture-new")
    saved = save_defaults(client, defaults)
    assert saved.status_code == 200 and saved.json()["applied"], saved.text
    assert client.post("/fixture/ai-call", json=payload(kind), headers=headers).status_code == 200
    assert calls[-1]["model"] == "anthropic/summary-v3"
    assert calls[-1]["api_key"] == "reader-fixture-key-v3"
    assert calls[-1]["api_base"] == "https://api.anthropic.com"

    # An already captured invocation keeps its original provider and credentials.
    model = first_snapshot.resolve(kind)
    client.portal.call(first_snapshot.clients.summarize, model, "older fixture body", "zh")
    assert calls[-1]["model"] == "openai/" + ("summary-v1" if kind == "summary" else "translation-v1")
    assert calls[-1]["api_key"] == "reader-fixture-key-v1"
    assert calls[-1]["api_base"] == "https://reader-model.example/v1"
    assert "messages" in calls[-1]


def test_invalid_model_save_keeps_active_snapshot_and_persisted_config(client):
    assert save_defaults(client, {"summary": reference()}).json()["applied"]
    snapshot = client.app.state.reader_ai_models
    document = client.app.state.config_store.read()
    response = save_defaults(client, {"summary": reference(model="missing")})
    assert response.status_code == 422
    assert "unknown provider model" in response.text
    assert client.app.state.reader_ai_models is snapshot
    assert client.app.state.config_store.read() == document


def test_failed_hot_apply_keeps_last_reader_model_snapshot(client, monkeypatch):
    assert save_defaults(client, {"summary": reference()}).json()["applied"]
    previous = client.app.state.reader_ai_models

    def fail():
        raise OSError("fixture load failure")

    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.config_store, "load", fail)
        saved = save_defaults(client, {"summary": reference("summary-v2")})
        assert saved.status_code == 200 and saved.json()["applied"] is False
        assert client.app.state.reader_ai_models is previous
        assert previous.resolve("summary").model == "summary-v1"
    # Reconciliation applies the already persisted selection once storage recovers.
    client.portal.call(client.app.state.apply_config)
    assert client.app.state.reader_ai_models.resolve("summary").model == "summary-v2"


def test_reader_ai_rejects_unavailable_usage_store_before_generation(client):
    saved = save_defaults(client, {"summary": reference()})
    assert saved.status_code == 200 and saved.json()["applied"]
    headers = login(client)
    client.app.state.ai_usage_store = None
    assert_error(client.post(URL, json=payload(), headers=headers), 503, "ai_provider_unavailable")


def test_missing_provider_credential_is_distinct_from_missing_model(client, monkeypatch):
    headers = login(client)
    monkeypatch.delenv("READER_FIXTURE_API_KEY")
    saved = save_defaults(client, {"summary": reference()})
    assert saved.status_code == 200 and saved.json()["applied"], saved.text
    assert_error(client.post(URL, json=payload(), headers=headers), 503, "ai_provider_unavailable")
    assert_error(client.post(URL, json=payload("translation"), headers=headers),
                 503, "ai_model_unconfigured")


def test_policy_hook_is_reached_only_for_authenticated_valid_requests(client):
    checks = []

    class QuotaPolicy(ReaderAIPolicy):
        async def check(self, context):
            checks.append(context)
            auth.fail("quota_exceeded", 429, "fixture quota decision")

    context = AIRequestContext("user", "feed", "guid", "summary", "zh")
    assert asyncio.run(ReaderAIPolicy().check(context)) is None
    client.app.state.reader_ai_policy = QuotaPolicy()
    assert_error(client.post(URL, json=payload(), headers={"Origin": "https://testserver"}),
                 401, "authentication_required")
    headers = login(client)
    assert_error(client.post(URL, json=payload(model="override"), headers=headers),
                 422, "invalid_request")
    assert checks == []
    assert_error(client.post(URL, json=payload(), headers=headers), 429, "quota_exceeded")
    assert checks == [AIRequestContext(headers["X-Reader-Subject"], "fixture-feed",
                                       "fixture-guid", "summary", "zh")]


@pytest.mark.parametrize("changes", [
    {"feed_id": "invalid/feed"}, {"guid": ""}, {"guid": "x" * 2049}, {"kind": "chat"},
    {"kind": "paragraph_translation"}, {"language": None},
])
def test_invalid_generate_request_is_rejected(client, changes):
    headers = login(client)
    response = client.post(URL, json=payload(**changes), headers=headers)
    assert response.status_code == 422
    assert response.json()["code"] in {"invalid_request", "unsupported_language"}


def test_generate_request_language_defaults_and_malformed_bodies(client):
    headers = login(client)
    summary = payload()
    del summary["language"]
    assert_error(client.post(URL, json=summary, headers=headers), 503, "ai_model_unconfigured")
    summary["kind"] = "translation"
    assert_error(client.post(URL, json=summary, headers=headers), 422, "invalid_request")
    for language in ("", "zh ", "x" * 65):
        assert_error(client.post(URL, json=payload(language=language), headers=headers),
                     422, "unsupported_language")
    for body in ("not json", "[]", "null", "{" + " " * 8192):
        assert_error(client.post(URL, content=body, headers=headers), 422, "invalid_request")


@pytest.mark.parametrize("backend", ["db", "file"])
def test_fixed_config_survives_import_save_export_and_restart(tmp_path, monkeypatch, backend):
    seed = tmp_path / "fixture.yaml"
    defaults = {"summary": reference(), "translation": reference("translation-v1")}
    raw = {"ai": {"providers": deepcopy(PROVIDERS), "reader_defaults": defaults},
           "workflows": [], "subscriptions": []}
    seed.write_text(dump_yaml(raw))
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", backend)
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(seed))
    monkeypatch.setenv("RSS_PIPELINE_EDITABLE_CONFIG", str(seed))
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "reader-ai-fixture-admin")
    directory = tmp_path / "state"
    with TestClient(create_app(state_dir=directory)) as client:
        repository = client.app.state.config_store
        assert repository.load()[1].ai.reader_defaults.model_dump() == defaults
        defaults["translation"] = reference("summary-v2")
        saved = save_defaults(client, defaults)
        assert saved.status_code == 200 and saved.json()["applied"], saved.text
        assert saved.json()["ai"]["reader_defaults"] == defaults
        exported = client.get("/admin/api/config/yaml", headers=ADMIN).json()["text"]
        assert parse_config(exported).ai.reader_defaults.model_dump() == defaults
        document = repository.read()
        repository.save(document, document.etag)
        assert repository.read() == document
        if backend == "db":
            # Offline read-only export also retains the fixed model selection.
            output = tmp_path / "export.yaml"
            export_config(repository.database.path, output)
            assert parse_config(output.read_text()).ai.reader_defaults.model_dump() == defaults
            seed.unlink()
    with TestClient(create_app(state_dir=directory)) as client:
        assert client.app.state.config_store.load()[1].ai.reader_defaults.model_dump() == defaults
        with closing(Database(directory / "_pipeline.sqlite3").connect()) as db:
            assert not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reader_defaults'"
            ).fetchone()


def test_old_database_upgrade_preserves_configuration_and_is_idempotent(tmp_path):
    database = Database(tmp_path / "fixture.sqlite3")
    repository = ConfigDB(database)
    original, _ = repository.initialize(ConfigFile(tmp_path / "unused", tmp_path / "unused"),
                                        seed=Config(ai={"providers": deepcopy(PROVIDERS)}))
    with closing(database.connect()) as db, db:
        db.execute("ALTER TABLE config_state DROP COLUMN reader_ai_json")
        db.execute("CREATE TABLE fixture_content(value TEXT)")
        db.execute("INSERT INTO fixture_content VALUES('existing WAL data')")
    original = repository.read()
    backup = database.path.with_name(database.path.name + ".pre-reader-ai-config.bak")
    backup.unlink()
    upgraded = ConfigDB(database)
    assert upgraded.read() == original
    assert upgraded.load()[1].ai.reader_defaults.summary is None
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("SELECT value FROM fixture_content").fetchone()[0] == "existing WAL data"
        assert "reader_ai_json" not in {row[1] for row in db.execute("PRAGMA table_info(config_state)")}
    before = backup.read_bytes()
    before_mtime = backup.stat().st_mtime_ns
    assert ConfigDB(database).read() == original
    assert backup.read_bytes() == before and backup.stat().st_mtime_ns == before_mtime
    draft = read_yaml(original.text)
    draft["ai"]["reader_defaults"] = {"summary": reference()}
    document = upgraded.save(ConfigDocument(dump_yaml(draft)), original.etag)
    assert ConfigDB(database).load()[1].ai.reader_defaults.summary.model_dump() == reference()
    assert document.revision == original.revision + 1
