import json
import threading
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_pipeline import TECH, SourceResponses, UnusedAI, rss

from rss_pipeline.actions import Action, registry
from rss_pipeline.admin import schema_data
from rss_pipeline.app import create_app
from rss_pipeline.config import SourceConfig, StrictModel
from rss_pipeline.config_file import parse_config, read_yaml
from rss_pipeline.config_secrets import REDACTED, SecretStore
from rss_pipeline.items import parse_feed
from rss_pipeline.store import Database, Store

CONFIG_URL = "/admin/api/config"
YAML_URL = CONFIG_URL + "/yaml"
AUTH = {"Authorization": "Bearer admin-test-token"}
CONFIG = """ai:
  configs:
    - id: cpa-main
      kind: chat
      provider: openai-compatible
      base_url: https://cpa.example.net/v1
      api_key_env: CPA_API_KEY
      model: gpt-6.1-sol
workflows:
  - id: tech
    title: Original feed title
    sources:
      - url: https://example.org/tech.xml
    interval: 10m
    token_env: TEST_FEED_TOKEN
    actions:
      - type: ai_summary
        ai_config: cpa-main
        params: {}
"""


@pytest.fixture
def config_files(tmp_path, monkeypatch):
    seed = tmp_path / "config.yaml"
    seed.write_text(CONFIG, encoding="utf-8")
    destination = tmp_path / "state" / "config.yaml"
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(seed))
    monkeypatch.setenv("RSS_PIPELINE_EDITABLE_CONFIG", str(destination))
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("TEST_FEED_TOKEN", "feed-test-token")
    monkeypatch.setenv("CPA_API_KEY", "env-cpa-fixture")
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-fixture")
    return seed, destination


def admin_client(config_files, *, fetcher=None, ai=None):
    return TestClient(
        create_app(
            state_dir=config_files[1].parent,
            fetcher=fetcher or SourceResponses(**{TECH: [(304, {}, b"")]}),
            ai=ai if ai is not None else UnusedAI(),
        )
    )


def read_model(client):
    reply = client.get(CONFIG_URL, headers=AUTH)
    assert reply.status_code == 200
    data = reply.json()
    return {key: data[key] for key in ("ai", "workflows")}, reply.headers["etag"]


def test_admin_config_requires_an_independent_token(config_files, monkeypatch):
    with admin_client(config_files) as client:
        for url in (CONFIG_URL, YAML_URL, "/admin/api/schema", "/admin/api/secrets"):
            assert client.get(url).status_code == 401
            assert (
                client.get(url, headers={"Authorization": "Bearer feed-test-token"}).status_code
                == 401
            )
            assert client.get(url, headers=AUTH).headers["cache-control"] == "no-store"
        assert client.put(CONFIG_URL, json={}, headers={}).status_code == 401
        assert (
            client.put("/admin/api/secrets/CPA_API_KEY", json={"value": "irrelevant"}).status_code
            == 401
        )
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
    with admin_client(config_files) as client:
        assert client.get(CONFIG_URL, headers=AUTH).status_code == 503


def test_structured_edit_keeps_action_reference_and_activates_on_restart(config_files):
    seed, destination = config_files
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        original_actions = model["workflows"][0]["actions"]
        model["ai"]["configs"][0]["model"] = "new-model"
        model["workflows"][0]["title"] = "Updated feed title"
        assert client.post(CONFIG_URL + "/validate", headers=AUTH, json=model).json() == {
            "issues": []
        }
        reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 200
        assert reply.json()["restart_required"] is True
        assert reply.json()["workflows"][0]["actions"] == original_actions
        assert seed.read_text() == CONFIG
        saved = parse_config(destination.read_text())
        assert saved.ai.configs[0].model == "new-model"
        assert "Original feed title" in client.get("/feeds/tech.xml?token=feed-test-token").text

    with admin_client(config_files) as restarted:
        assert restarted.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False
        assert "Updated feed title" in restarted.get("/feeds/tech.xml?token=feed-test-token").text


@pytest.mark.parametrize(
    "base_url",
    ["http://cli-proxy-api:8317/v1", "http://localhost:8317/v1", "https://cpa.example.net/v1"],
)
def test_structured_edit_accepts_base_urls_used_by_runtime(config_files, base_url):
    seed, _ = config_files
    seed.write_text(CONFIG.replace("https://cpa.example.net/v1", base_url), encoding="utf-8")
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        assert model["ai"]["configs"][0]["base_url"] == base_url
        assert client.post(CONFIG_URL + "/validate", json=model, headers=AUTH).json() == {
            "issues": []
        }
        reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 200
        assert reply.json()["ai"]["configs"][0]["base_url"] == base_url
        reread, reread_etag = read_model(client)
        unchanged = client.put(
            CONFIG_URL, json=reread, headers={**AUTH, "If-Match": reread_etag}
        )
        assert unchanged.status_code == 200
        assert unchanged.json()["ai"]["configs"][0]["base_url"] == base_url


@pytest.mark.parametrize(
    "invalid", ["workflows: [", CONFIG.replace("10m", "bad"), CONFIG + "bad_date: 2026-99-01\n"]
)
def test_invalid_yaml_reports_issue_without_writing(config_files, invalid):
    with admin_client(config_files) as client:
        _, etag = read_model(client)
        assert client.post(YAML_URL + "/validate", content=invalid, headers=AUTH).status_code == 422
        reply = client.put(YAML_URL, content=invalid, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 422
        assert client.get(YAML_URL, headers=AUTH).headers["etag"] == etag
    assert not config_files[1].exists()


def test_etag_protects_both_yaml_and_structured_saves(config_files):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        assert client.put(CONFIG_URL, json=model, headers=AUTH).status_code == 428
        model["workflows"][0]["interval"] = "15m"
        headers = {**AUTH, "If-Match": etag}
        assert client.put(CONFIG_URL, json=model, headers=headers).status_code == 200
        assert client.put(YAML_URL, content=CONFIG, headers=headers).status_code == 412
        assert "interval: 15m" in client.get(YAML_URL, headers=AUTH).json()["text"]


def test_config_save_accepts_weak_etag_and_rejects_wrong_etag(config_files):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        model["workflows"][0]["interval"] = "15m"
        reply = client.put(
            CONFIG_URL, json=model, headers={**AUTH, "If-Match": f"W/{etag}"}
        )
        assert reply.status_code == 200
        assert reply.json()["workflows"][0]["interval"] == "15m"

        model["workflows"][0]["interval"] = "20m"
        wrong_etag = client.put(
            CONFIG_URL, json=model, headers={**AUTH, "If-Match": '"wrong-etag"'}
        )
        assert wrong_etag.status_code == 412
        assert "interval: 15m" in client.get(YAML_URL, headers=AUTH).json()["text"]


@pytest.mark.parametrize("change", ["missing", "wrong_kind", "plaintext", "unused"])
def test_config_rejects_invalid_references_and_plaintext(config_files, change):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        profile = model["ai"]["configs"][0]
        step = model["workflows"][0]["actions"][0]
        if change == "missing":
            model["ai"]["configs"].clear()
        if change == "wrong_kind":
            profile["kind"] = "decision"
            profile["provider"] = "gemini-decisions"
        if change == "plaintext":
            profile["api_key_env"] = "test-private-plain-value"
        if change == "unused":
            step["type"] = "full_text"
        before = client.post(CONFIG_URL + "/validate", json=model, headers=AUTH)
        assert before.status_code == 422
        assert "test-private-plain-value" not in before.text
        assert (
            client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag}).status_code
            == 422
        )


def test_admin_views_mask_secrets_and_restore_urls_in_both_edit_modes(config_files):
    seed, destination = config_files
    feed_secret = "rsshub-fixture%2Ftoken"
    original_url = TECH + f"?ACCESS_KEY={feed_secret}&limit=15"
    seed.write_text(
        CONFIG.replace(TECH, original_url).replace("Original feed title", "env-gemini-fixture")
    )
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        assert (
            REDACTED in model["workflows"][0]["sources"][0]["url"]
            or "%5BREDACTED%5D" in model["workflows"][0]["sources"][0]["url"]
        )
        assert model["workflows"][0]["title"] == REDACTED
        for url in (CONFIG_URL, YAML_URL, "/admin/api/schema", "/admin/api/secrets"):
            for value in ("env-cpa-fixture", "env-gemini-fixture", feed_secret, "feed-test-token"):
                assert value not in client.get(url, headers=AUTH).text
        model["workflows"][0]["interval"] = "30m"
        saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert saved.status_code == 200
        assert feed_secret not in saved.text
        yaml_view = client.get(YAML_URL, headers=AUTH)
        yaml_draft = yaml_view.json()["text"].replace("interval: 30m", "interval: 45m")
        after = client.put(
            YAML_URL, content=yaml_draft, headers={**AUTH, "If-Match": yaml_view.headers["etag"]}
        )
        assert after.status_code == 200
        result = read_yaml(destination.read_text())
        assert result["workflows"][0]["sources"][0]["url"] == original_url
        assert result["workflows"][0]["title"] == "env-gemini-fixture"
        assert REDACTED not in destination.read_text()
        assert "%5BREDACTED%5D" not in destination.read_text()


def test_key_rotation_is_write_only_private_and_pending_restart(config_files):
    secret = "replacement-cpa-fixture"
    with admin_client(config_files) as client:
        response = client.put(
            "/admin/api/secrets/CPA_API_KEY", json={"value": secret}, headers=AUTH
        )
        assert response.json() == {"name": "CPA_API_KEY", "set": True, "restart_required": True}
        assert (
            client.put(
                "/admin/api/secrets/UNKNOWN_KEY", json={"value": secret}, headers=AUTH
            ).status_code
            == 404
        )
        assert client.app.state.active_credentials["CPA_API_KEY"] == "env-cpa-fixture"
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is True
        for url in (CONFIG_URL, YAML_URL, "/admin/api/secrets"):
            assert secret not in client.get(url, headers=AUTH).text
        path = config_files[1].parent / "secrets.json"
        assert path.stat().st_mode & 0o777 == 0o600
        assert SecretStore(path).read() == {"CPA_API_KEY": secret}
    with admin_client(config_files) as client:
        assert client.app.state.active_credentials["CPA_API_KEY"] == secret
        assert client.get("/admin/api/secrets", headers=AUTH).json()["restart_required"] is False


def test_startup_migrates_config_backs_up_private_bytes_and_processes_v1_queue(
    config_files, monkeypatch
):
    seed, destination = config_files
    legacy = """workflows:
  - id: tech
    title: Legacy
    sources:
      - url: https://example.org/tech.xml
    interval: 10m
    output: {keep_latest: 12, token_env: TEST_FEED_TOKEN}
    actions:
      - ai_summary: {model: gpt-6.1-sol, lang: zh}
"""
    seed.write_text(legacy, encoding="utf-8")
    monkeypatch.setenv("CPA_BASE_URL", "http://cli-proxy-api:8317/v1")
    db = Database(destination.parent / "_pipeline.sqlite3")
    store = Store(db, "tech")
    source = SourceConfig(url=TECH)
    store.ingest(source.key, [], {}, [])
    store.ingest(
        source.key,
        parse_feed(rss(("legacy", "Queued article")), source, TECH),
        {"etag": "before"},
        [],
    )
    with closing(db.connect()) as connection, connection:
        connection.execute(
            "UPDATE entries SET plan=? WHERE workflow_id=?",
            (
                json.dumps(
                    [{"name": "ai_summary", "params": {"model": "gpt-6.1-sol", "lang": "zh"}}]
                ),
                "tech",
            ),
        )

    received = []
    saved = threading.Event()
    original_publish = Store.publish

    def signal_publish(self, row_id):
        original_publish(self, row_id)
        saved.set()

    monkeypatch.setattr(Store, "publish", signal_publish)

    def respond(request):
        received.append(
            (
                str(request.url),
                request.headers["authorization"],
                json.loads(request.content)["model"],
            )
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": "仍按旧模型摘要。"}}]})

    model_http = SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(respond), **kwargs
        )
    )
    monkeypatch.setattr("rss_pipeline.app.httpx", model_http)
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    with TestClient(create_app(state_dir=destination.parent, fetcher=fetcher)) as client:
        assert saved.wait(5)
        assert received == [
            (
                "http://cli-proxy-api:8317/v1/chat/completions",
                "Bearer env-cpa-fixture",
                "gpt-6.1-sol",
            )
        ]
        assert fetcher.requests == [(TECH, {"If-None-Match": "before"})]
        assert "仍按旧模型摘要。" in client.get("/feeds/tech.xml?token=feed-test-token").text
        files = list(destination.parent.glob("config.yaml.*.v1.bak"))
        assert len(files) == 1
        assert files[0].read_text() == legacy
        assert files[0].stat().st_mode & 0o777 == 0o600
        assert seed.read_text() == legacy
        assert parse_config(destination.read_text()).workflows[0].keep_latest == 12

        model, etag = read_model(client)
        action_chain = model["workflows"][0]["actions"]
        model["ai"]["configs"][0]["model"] = "replacement-model"
        reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 200
        assert reply.json()["workflows"][0]["actions"] == action_chain
        reply = client.put(
            "/admin/api/secrets/CPA_API_KEY", json={"value": "rotated-cpa-fixture"}, headers=AUTH
        )
        assert reply.status_code == 200

    saved.clear()
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("next", "Next article")))]})
    with TestClient(create_app(state_dir=destination.parent, fetcher=fetcher)) as client:
        assert saved.wait(5)
        assert received[-1] == (
            "http://cli-proxy-api:8317/v1/chat/completions",
            "Bearer rotated-cpa-fixture",
            "replacement-model",
        )
        assert len(received) == 2
        feed = client.get("/feeds/tech.xml?token=feed-test-token").text
        assert "Queued article" in feed and "Next article" in feed


def test_schema_drives_new_action_and_unknown_actions_remain_editable(config_files, monkeypatch):
    class Demo(StrictModel):
        instructions: str
        length: int = 80

    async def run(*args):
        raise AssertionError("schema validation must not run actions")

    monkeypatch.setitem(registry(), "demo", Action("demo", Demo, run, requires="chat"))
    schema_data.cache_clear()
    try:
        with admin_client(config_files) as client:
            actions = client.get("/admin/api/schema", headers=AUTH).json()["actions"]
            assert actions["demo"]["requires"] == "chat"
            assert set(actions["demo"]["schema"]["properties"]) == {"instructions", "length"}
            model, etag = read_model(client)
            model["workflows"][0]["actions"].extend(
                [
                    {"type": "demo", "ai_config": "cpa-main", "params": {"instructions": "Test"}},
                    {"type": "unknown", "params": {"value": "kept", "count": 2}},
                ]
            )
            reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
            assert reply.status_code == 200
            assert reply.json()["workflows"][0]["actions"][-1]["params"] == {
                "value": "kept",
                "count": 2,
            }
    finally:
        schema_data.cache_clear()


def test_admin_serves_page_only_with_script_policy(config_files):
    with admin_client(config_files) as client:
        page = client.get("/admin")
        assert page.status_code == 200
        assert 'id="config-editor"' in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"]
        assert client.get("/admin/assets/index.html").status_code == 404
        assert client.get("/admin/assets/admin.css").status_code == 200
        script = client.get("/admin/assets/admin.js")
        assert script.status_code == 200
        assert script.headers["cache-control"] == "no-store"
