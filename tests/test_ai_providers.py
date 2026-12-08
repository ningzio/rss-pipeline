import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_pipeline import TECH, SourceResponses, UnusedAI, config, rss

from rss_pipeline.ai import AIClients, ResolvedAI
from rss_pipeline.ai_catalog import BUILTINS
from rss_pipeline.ai_models import fetch_models
from rss_pipeline.app import create_app
from rss_pipeline.config import ActionStep, AIProvider, Config
from rss_pipeline.config_file import ConfigFile, dump_yaml
from rss_pipeline.config_secrets import SecretStore, resolve_secret
from rss_pipeline.items import parse_feed
from rss_pipeline.migration import migrate_ai_configs
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

AUTH = {"Authorization": "Bearer admin-fixture"}
MODELS_URL = "/admin/api/ai/models"


def custom(**overrides):
    return {
        "id": "private",
        "name": "Private API",
        "source": "custom",
        "api_base": "https://models.example/v1",
        "protocol": "openai-chat",
        "models": [{"id": "chat-1"}],
        **overrides,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "Upper"},
        {"id": "1invalid"},
        {"id": "has space"},
        {"name": ""},
        {"source": "other"},
        {"protocol": "unknown"},
        {"api_base": None},
        {"api_base": "https://user:password@example.com"},
        {"api_base": "https://example.com?key=secret"},
        {"api_base": "file:///tmp/api"},
        {"builtin_id": "openai"},
        {"models": [{"id": "x"}, {"id": "x"}]},
        {"models": [{"id": " "}]},
    ],
)
def test_provider_rejects_invalid_connections_and_models(changes):
    with pytest.raises(ValidationError):
        AIProvider.model_validate(custom(**changes))


def test_provider_registry_checks_unique_ids_keys_and_model_references():
    raw = config(TECH).model_dump(mode="json", exclude_none=True)
    raw["ai"]["providers"] = [custom(), custom()]
    with pytest.raises(ValidationError, match="unique"):
        Config.model_validate(raw)
    raw["ai"]["providers"] = [custom(id="same-key"), custom(id="same_key")]
    with pytest.raises(ValidationError, match="distinct secret"):
        Config.model_validate(raw)
    raw["ai"]["providers"] = [custom()]
    raw["workflows"][0]["actions"] = [
        {"type": "ai_summary", "ai_config": {"provider": "private", "model": "missing"}}
    ]
    with pytest.raises(ValidationError, match="unknown provider model"):
        Config.model_validate(raw)
    raw["workflows"][0]["actions"][0]["ai_config"] = "private"
    with pytest.raises(ValidationError, match="provider and model"):
        Config.model_validate(raw)


@pytest.mark.parametrize(
    "builtin_id,prefix,key",
    [
        ("openai", "openai/", "OPENAI_API_KEY"),
        ("anthropic", "anthropic/", "ANTHROPIC_API_KEY"),
        ("google", "gemini/", "GEMINI_API_KEY"),
        ("deepseek", "deepseek/", "DEEPSEEK_API_KEY"),
        ("kimi", "moonshot/", "MOONSHOT_API_KEY"),
        ("openrouter", "openrouter/", "OPENROUTER_API_KEY"),
        ("xai", "xai/", "XAI_API_KEY"),
        ("mistral", "mistral/", "MISTRAL_API_KEY"),
        ("bedrock", "bedrock/", "AWS_BEARER_TOKEN_BEDROCK"),
    ],
)
def test_builtin_catalog_drives_runtime_model_and_credentials(builtin_id, prefix, key):
    provider = AIProvider(id="account", name="Account", source="builtin", builtin_id=builtin_id)
    arguments = AIClients({key: "catalog-key"})._arguments(ResolvedAI(provider, "model-1"))
    assert arguments["model"] == prefix + "model-1"
    assert arguments["api_key"] == "catalog-key"
    assert (
        AIClients({key: "catalog-key", "ACCOUNT_API_KEY": "own-key"})._arguments(
            ResolvedAI(provider, "model-1")
        )["api_key"]
        == "own-key"
    )


@pytest.mark.parametrize(
    "protocol,prefix",
    [
        ("openai-chat", "openai/"),
        ("openai-responses", "openai/"),
        ("anthropic", "anthropic/"),
        ("gemini", "gemini/"),
    ],
)
def test_custom_protocol_maps_to_litellm(protocol, prefix):
    provider = AIProvider.model_validate(custom(protocol=protocol))
    arguments = AIClients({"PRIVATE_API_KEY": "key"})._arguments(ResolvedAI(provider, "chat-1"))
    assert arguments["model"] == prefix + "chat-1"
    assert arguments["api_base"] == "https://models.example/v1"


OLD_CONFIG = {
    "ai": {
        "configs": [
            {
                "id": "cpa-main",
                "kind": "chat",
                "provider": "openai-compatible",
                "base_url": "http://cli-proxy-api:8317/v1",
                "api_key_env": "CPA_PRIVATE",
                "model": "gpt-6.1-sol",
            },
            {
                "id": "gemini-decision",
                "kind": "decision",
                "provider": "gemini-decisions",
                "api_key_env": "GOOGLE_PRIVATE",
                "model": "gemini-decision-1",
            },
        ]
    },
    "workflows": [
        {
            "id": "tech-news-cn",
            "interval": "30m",
            "sources": [{"url": TECH}],
            "actions": [
                {
                    "type": "ai_filter",
                    "ai_config": "gemini-decision",
                    "params": {"criteria": "Only skip promotion", "threshold": 0.91},
                },
                {"type": "ai_summary", "ai_config": "cpa-main", "params": {"lang": "zh"}},
            ],
        }
    ],
}


def test_profile_migration_backs_up_resolves_old_keys_and_processes_queued_actions(
    tmp_path, monkeypatch
):
    original = dump_yaml(OLD_CONFIG)
    path = tmp_path / "config.yaml"
    path.write_text(original)
    file = ConfigFile(path, path)
    secrets = SecretStore(tmp_path / "secrets.json")
    secrets.write("CPA_PRIVATE", "saved-cpa-key")
    monkeypatch.setenv("GOOGLE_PRIVATE", "env-google-key")
    document, settings = file.load()
    assert "configs:" not in document.text
    cpa, google = settings.ai.providers
    assert (cpa.source, cpa.protocol, str(cpa.api_base)) == (
        "custom",
        "openai-chat",
        "http://cli-proxy-api:8317/v1",
    )
    assert (google.source, google.builtin_id) == ("builtin", "google")
    workflow = settings.workflows[0]
    assert workflow.sources[0].full_text == "off"
    assert workflow.actions[0].ai_config.model == "gemini-decision-1"
    assert workflow.actions[0].ai_config.provider == google.id
    assert workflow.actions[0].params["threshold"] == 0.91
    assert workflow.actions[1].ai_config.provider == cpa.id
    credentials = {
        name: value
        for name in settings.secret_names
        if (value := resolve_secret(name, secrets.read()))
    }
    assert (
        AIClients(credentials)._arguments(ResolvedAI(cpa, "gpt-6.1-sol"))["api_key"]
        == "saved-cpa-key"
    )
    assert (
        AIClients(credentials)._arguments(ResolvedAI(google, "gemini-decision-1"))["api_key"]
        == "env-google-key"
    )
    (backup,) = tmp_path.glob("config.yaml.*.full-text.bak")
    assert backup.read_text() == original
    assert backup.stat().st_mode & 0o777 == 0o600
    assert file.load()[0] == document
    assert list(tmp_path.glob("*.bak")) == [backup]
    assert secrets.read() == {"CPA_PRIVATE": "saved-cpa-key"}

    sdk = SimpleNamespace(
        adecisions=AsyncMock(
            return_value={"answers": [{"type": "predicate", "name": "drop", "probability": 0.1}]}
        ),
        acompletion=AsyncMock(return_value={"choices": [{"message": {"content": "迁移后摘要"}}]}),
    )
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: sdk)
    store = Store(Database(tmp_path / "pipeline.sqlite3"), workflow.id)
    source = workflow.sources[0]
    store.ingest(source.key, [], {}, [])
    # Existing SQLite plans still contain string profile references after config migration.
    old_actions = [
        ActionStep.model_validate(action) for action in OLD_CONFIG["workflows"][0]["actions"]
    ]
    store.ingest(
        source.key, parse_feed(rss(("1", "Technical article")), source, TECH), {}, old_actions
    )
    poller = Poller(
        workflow,
        store,
        SourceResponses(**{TECH: [(304, {}, b"")]}),
        AIClients(credentials),
        {p.id: p for p in settings.ai.providers},
    )
    asyncio.run(poller.run_once())
    assert store.latest(1)[0].artifacts[0].body == "迁移后摘要"
    assert store.latest(1)[0].content == "Feed body"
    assert sdk.adecisions.call_args.kwargs["model"] == "gemini/gemini-decision-1"
    assert sdk.adecisions.call_args.kwargs["api_key"] == "env-google-key"
    assert sdk.acompletion.call_args.kwargs["api_key"] == "saved-cpa-key"


def test_migration_is_detached_and_normalizes_old_ids_without_key_collisions():
    raw = deepcopy(OLD_CONFIG)
    raw["ai"]["configs"][0]["id"] = "CPA_Main"
    raw["workflows"][0]["actions"][1]["ai_config"] = "CPA_Main"
    raw["ai"]["configs"].append({**raw["ai"]["configs"][0], "id": "cpa-main"})
    original = deepcopy(raw)
    migrated = migrate_ai_configs(raw)
    assert raw == original
    providers = migrated["ai"]["providers"]
    assert [p["id"] for p in providers] == ["cpa_main", "gemini-decision", "cpa-main-2"]
    assert providers[0]["legacy_id"] == "CPA_Main"
    assert migrated["workflows"][0]["actions"][1]["ai_config"]["provider"] == "cpa_main"
    assert migrate_ai_configs(migrated) is None
    Config.model_validate(migrated)


@pytest.fixture
def admin(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    raw = config(TECH).model_dump(mode="json", exclude_none=True)
    raw["workflows"][0].pop("token_env", None)
    path.write_text(dump_yaml(raw))
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(path))
    monkeypatch.delenv("RSS_PIPELINE_EDITABLE_CONFIG", raising=False)
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "admin-fixture")
    for key in ("CHAT_API_KEY", "PRIVATE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    fetcher = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status=304)))
    with TestClient(create_app(state_dir=tmp_path, fetcher=fetcher, ai=UnusedAI())) as client:
        yield client


@pytest.mark.parametrize(
    "draft,url,header,payload,expected",
    [
        (
            {"source": "builtin", "builtin_id": "openai"},
            "https://api.openai.com/v1/models",
            "authorization",
            {"data": [{"id": "chat-1"}]},
            [{"id": "chat-1", "name": "chat-1"}],
        ),
        (
            {"source": "builtin", "builtin_id": "google"},
            "https://generativelanguage.googleapis.com/v1beta/models",
            "x-goog-api-key",
            {"models": [{"name": "models/gemini-decision-1", "displayName": "Decision"}]},
            [{"id": "gemini-decision-1", "name": "Decision"}],
        ),
        (
            {"source": "builtin", "builtin_id": "anthropic"},
            "https://api.anthropic.com/v1/models",
            "x-api-key",
            {"data": [{"id": "claude-1", "display_name": "Claude"}]},
            [{"id": "claude-1", "name": "Claude"}],
        ),
        (
            custom(protocol="openai-responses"),
            "https://models.example/v1/models",
            "authorization",
            {"data": [{"id": "response-1"}]},
            [{"id": "response-1", "name": "response-1"}],
        ),
        (
            custom(protocol="gemini", api_base="https://gemini.example/v1beta"),
            "https://gemini.example/v1beta/models",
            "x-goog-api-key",
            {"models": [{"name": "models/custom-1"}]},
            [{"id": "custom-1", "name": "custom-1"}],
        ),
        (
            custom(protocol="anthropic"),
            "https://models.example/v1/models",
            "x-api-key",
            {"data": [{"id": "custom-1"}]},
            [{"id": "custom-1", "name": "custom-1"}],
        ),
    ],
)
def test_model_discovery_protocols_authentication_and_ephemeral_keys(
    admin, monkeypatch, draft, url, header, payload, expected
):
    before = admin.get("/admin/api/config", headers=AUTH).headers["etag"]

    async def get(request_url, **kwargs):
        assert request_url == url
        assert kwargs["timeout"] == 15
        assert kwargs["headers"][header] == (
            "Bearer one-off-key" if header == "authorization" else "one-off-key"
        )
        if header == "x-api-key":
            assert kwargs["headers"]["anthropic-version"] == "2023-06-01"
        return httpx.Response(200, request=httpx.Request("GET", request_url), json=payload)

    monkeypatch.setattr(admin.app.state, "model_http", SimpleNamespace(get=get))
    assert admin.post(MODELS_URL, json={**draft, "api_key": "one-off-key"}).status_code == 401
    response = admin.post(MODELS_URL, json={**draft, "api_key": "one-off-key"}, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    assert admin.get("/admin/api/config", headers=AUTH).headers["etag"] == before
    assert not admin.app.state.secret_store.path.exists()
    assert "one-off-key" not in response.text


@pytest.mark.parametrize(
    "failure,expected",
    [("http", "HTTP 401"), ("timeout", "15 秒"), ("format", "格式无效"), ("connect", "无法连接")],
)
def test_model_discovery_errors_are_explicit_and_hide_upstream_secrets(
    admin, monkeypatch, failure, expected
):
    async def get(url, **kwargs):
        request = httpx.Request("GET", url)
        if failure == "timeout":
            raise httpx.ReadTimeout("secret-upstream-key", request=request)
        if failure == "connect":
            raise httpx.ConnectError("secret-upstream-key", request=request)
        return httpx.Response(
            401 if failure == "http" else 200,
            request=request,
            json={"error": "secret-upstream-key"},
        )

    monkeypatch.setattr(admin.app.state, "model_http", SimpleNamespace(get=get))
    response = admin.post(
        MODELS_URL, headers=AUTH, json={"provider": custom(), "api_key": "secret-upstream-key"}
    )
    assert response.status_code == 502
    assert expected in response.text
    assert "secret-upstream-key" not in response.text


def test_discovery_uses_saved_key_and_provider_status_tracks_builtin_environment(
    admin, monkeypatch
):
    assert admin.post(MODELS_URL, headers=AUTH, json={"provider_id": "missing"}).status_code == 404
    assert admin.post(MODELS_URL, headers=AUTH, json={"provider_id": "chat"}).status_code == 422
    response = admin.put(
        "/admin/api/secrets/CHAT_API_KEY", headers=AUTH, json={"value": "stored-key"}
    )
    assert response.json()["applied"]

    async def get(url, **kwargs):
        assert kwargs["headers"]["authorization"] == "Bearer stored-key"
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": []})

    monkeypatch.setattr(admin.app.state, "model_http", SimpleNamespace(get=get))
    assert admin.post(MODELS_URL, headers=AUTH, json={"provider_id": "chat"}).json() == []
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini")
    statuses = admin.get("/admin/api/secrets", headers=AUTH).json()
    assert {item["id"]: item["set"] for item in statuses["providers"]} == {
        "decision": True,
        "chat": True,
    }
    assert "env-gemini" not in str(statuses)
    assert "stored-key" not in str(statuses)
    catalog = admin.get("/admin/api/schema", headers=AUTH).json()["ai_providers"]
    assert {item["id"] for item in catalog} == set(BUILTINS)


def test_bedrock_discovery_offers_manual_addition(admin):
    response = admin.post(
        MODELS_URL,
        headers=AUTH,
        json={
            "source": "builtin",
            "builtin_id": "bedrock",
            "api_key": "bedrock-key",
        },
    )
    assert response.status_code == 502
    assert "手动添加" in response.text


def test_catalog_pagination_and_deduplication():
    async def scenario():
        pages = []

        def respond(request):
            pages.append(str(request.url))
            payload = {"models": [{"name": "models/m1"}], "nextPageToken": "page2"}
            if request.url.params.get("pageToken"):
                payload = {"models": [{"name": "models/m1"}, {"name": "models/m2"}]}
            return httpx.Response(200, json=payload)

        provider = AIProvider(id="google", name="Google", source="builtin", builtin_id="google")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            assert await fetch_models(http, provider, "key") == [
                {"id": "m1", "name": "m1"},
                {"id": "m2", "name": "m2"},
            ]
        assert len(pages) == 2 and "pageToken=page2" in pages[-1]

    asyncio.run(scenario())


def test_provider_keys_are_staged_then_applied_with_the_saved_config(admin):
    state = admin.app.state
    response = admin.get("/admin/api/config", headers=AUTH)
    revision = response.headers["etag"]
    draft = {key: response.json()[key] for key in ("auth", "ai", "workflows")}
    provider = custom()
    draft["ai"]["providers"].append(provider)
    draft["workflows"][0]["actions"] = [
        {"type": "ai_summary", "ai_config": {"provider": "private", "model": "chat-1"}}
    ]
    assert admin.post("/admin/api/config/validate", headers=AUTH, json=draft).status_code == 200
    previous_task = state.tasks["tech"]
    staged = admin.put(
        "/admin/api/secrets/PRIVATE_API_KEY",
        headers={**AUTH, "If-Match": revision},
        json={
            "value": "new-provider-key",
            "provider": provider,
            "defer_apply": True,
        },
    )
    assert staged.status_code == 200 and staged.json()["deferred"]
    assert "PRIVATE_API_KEY" not in state.active_credentials
    assert state.tasks["tech"] is previous_task
    assert state.secret_store.read()["PRIVATE_API_KEY"] == "new-provider-key"
    saved = admin.put("/admin/api/config", headers={**AUTH, "If-Match": revision}, json=draft)
    assert saved.status_code == 200 and saved.json()["applied"]
    assert saved.json()["restart_required"] is False
    assert state.active_credentials["PRIVATE_API_KEY"] == "new-provider-key"
    assert state.pollers["tech"].providers["private"].models[0].id == "chat-1"
    assert state.tasks["tech"] is not previous_task
    assert "new-provider-key" not in saved.text


def test_staged_keys_require_matching_provider_and_current_revision(admin):
    provider = custom()
    revision = admin.get("/admin/api/config", headers=AUTH).headers["etag"]
    data = {"value": "key", "provider": provider, "defer_apply": True}
    assert (
        admin.put("/admin/api/secrets/PRIVATE_API_KEY", headers=AUTH, json=data).status_code == 412
    )
    assert (
        admin.put(
            "/admin/api/secrets/OTHER_API_KEY", headers={**AUTH, "If-Match": revision}, json=data
        ).status_code
        == 422
    )
    assert (
        admin.put(
            "/admin/api/secrets/PRIVATE_API_KEY",
            headers=AUTH,
            json={"value": "key", "defer_apply": True},
        ).status_code
        == 422
    )
    assert not admin.app.state.secret_store.path.exists()


def test_non_ai_startup_and_saves_do_not_import_litellm(admin, monkeypatch):
    def no_import(name):
        raise AssertionError(f"unexpected import: {name}")

    monkeypatch.setattr("rss_pipeline.ai.import_module", no_import)
    response = admin.get("/admin/api/config", headers=AUTH)
    draft = {key: response.json()[key] for key in ("auth", "ai", "workflows")}
    saved = admin.put(
        "/admin/api/config", headers={**AUTH, "If-Match": response.headers["etag"]}, json=draft
    )
    assert saved.json()["applied"]
