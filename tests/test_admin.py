import json
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_pipeline import TECH, SourceResponses, UnusedAI, rss

from rss_pipeline.actions import Action, registry
from rss_pipeline.admin import schema_data
from rss_pipeline.app import create_app
from rss_pipeline.config import SourceConfig, StrictModel, public_source_id
from rss_pipeline.config_file import dump_yaml, read_yaml
from rss_pipeline.config_secrets import REDACTED, SecretStore
from rss_pipeline.items import parse_feed
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

CONFIG_URL = "/admin/api/config"
YAML_URL = CONFIG_URL + "/yaml"
AUTH = {"Authorization": "Bearer admin-test-token"}
CONFIG = """ai:
  providers:
    - id: cpa-main
      name: CPA
      source: custom
      protocol: openai-chat
      api_base: https://cpa.example.net/v1
      models: [{id: gpt-6.1-sol}]
workflows:
  - id: tech
    title: Original feed title
    sources:
      - url: https://example.org/tech.xml
    interval: 10m
    token_env: TEST_FEED_TOKEN
    actions:
      - type: ai_summary
        ai_config: {provider: cpa-main, model: gpt-6.1-sol}
        params: {}
subscriptions:
  - id: tech
    workflow_id: tech
    title: Original feed title
    view: article
    enabled: true
    kind: aggregation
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
    monkeypatch.setenv("CPA_MAIN_API_KEY", "env-cpa-fixture")
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-fixture")
    return seed, destination


def admin_client(config_files, *, fetcher=None, ai=None, base_url="http://testserver"):
    return TestClient(
        create_app(
            state_dir=config_files[1].parent,
            fetcher=fetcher or SourceResponses(**{TECH: [(304, {}, b"")]}),
            ai=ai if ai is not None else UnusedAI(),
        ),
        base_url=base_url,
    )


def read_model(client):
    reply = client.get(CONFIG_URL, headers=AUTH)
    assert reply.status_code == 200
    data = reply.json()
    return {key: data[key] for key in ("ai", "workflows")}, reply.headers["etag"]


def test_source_publication_offset_saves_and_hot_applies(config_files):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        model["workflows"][0]["sources"][0]["pubdate_offset_hours"] = -8
        response = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert response.status_code == 200
        assert response.json()["applied"] is True
        saved, _ = read_model(client)
        assert saved["workflows"][0]["sources"][0]["pubdate_offset_hours"] == -8
        assert client.app.state.workflows["tech"].sources[0].pubdate_offset_hours == -8


def test_source_view_saves_and_hot_applies_without_changing_cached_identity(config_files):
    with admin_client(config_files) as client:
        poller = client.app.state.pollers["tech"]
        source = poller.workflow.sources[0]
        poller.store.ingest(
            source.key, parse_feed(rss(("cached", "Original")), source, TECH), {}, [],
            feed_title="Upstream",
        )
        path = "/feeds/tech.xml?token=feed-test-token"
        before = client.get(path)
        before_item = ET.fromstring(before.content).find("channel/item")
        model, etag = read_model(client)
        model["workflows"][0]["sources"][0]["view"] = "social"
        saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": "W/" + etag})
        assert saved.json()["applied"] is True
        assert saved.json()["restart_required"] is False
        assert client.app.state.pollers["tech"].store is poller.store
        after = client.get(path, headers={"If-None-Match": before.headers["etag"]})
        assert after.status_code == 200
        after_item = ET.fromstring(after.content).find("channel/item")
        assert after_item.findtext("guid") == before_item.findtext("guid")
        assert after_item.find("source").attrib["id"] == before_item.find("source").attrib["id"]
        assert after_item.find("source").attrib["view"] == "social"
        directory = client.get("/reader/api/feeds").json()[0]["sources"][0]
        assert directory["view"] == "social"
        assert directory["id"] == after_item.find("source").attrib["id"]
        persisted, _ = read_model(client)
        assert persisted["workflows"][0]["sources"][0]["view"] == "social"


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
            client.put("/admin/api/secrets/CPA_MAIN_API_KEY", json={"value": "irrelevant"}).status_code
            == 401
        )
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
    with admin_client(config_files) as client:
        assert client.get(CONFIG_URL, headers=AUTH).status_code == 503


def test_admin_feed_url_returns_the_complete_authenticated_url(config_files, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "feed token&value")
    with admin_client(config_files, base_url="https://feeds.example.test") as client:
        path = "/admin/api/workflows/tech/feed-url"
        assert client.get(path).status_code == 401
        response = client.get(path, headers=AUTH)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "url": "https://feeds.example.test/feeds/tech.xml?token=feed+token%26value"
        }
        assert client.get("/admin/api/workflows/missing/feed-url", headers=AUTH).status_code == 404


def test_admin_feed_url_omits_token_for_tokenless_workflows(config_files):
    seed, _ = config_files
    seed.write_text(CONFIG.replace("token_env: TEST_FEED_TOKEN", 'token_env: ""'))
    with admin_client(config_files) as client:
        assert client.get(CONFIG_URL, headers=AUTH).json()["workflows"][0]["token_env"] == ""
        response = client.get("/admin/api/workflows/tech/feed-url", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == {"url": "http://testserver/feeds/tech.xml"}


@pytest.mark.parametrize("as_yaml", [False, True])
def test_edit_keeps_action_reference_and_applies_without_restart(config_files, as_yaml):
    seed, destination = config_files
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        original_actions = model["workflows"][0]["actions"]
        model["ai"]["providers"][0]["models"].append({"id": "new-model"})
        model["workflows"][0]["title"] = "Updated feed title"
        assert client.post(CONFIG_URL + "/validate", headers=AUTH, json=model).json() == {
            "issues": []
        }
        reply = client.put(
            YAML_URL if as_yaml else CONFIG_URL,
            **({"content": dump_yaml(model)} if as_yaml else {"json": model}),
            headers={**AUTH, "If-Match": etag},
        )
        assert reply.status_code == 200
        assert reply.json()["applied"] is True
        assert reply.json()["restart_required"] is False
        assert read_model(client)[0]["workflows"][0]["actions"] == original_actions
        assert seed.read_text() == CONFIG
        assert not destination.exists()
        saved = client.app.state.config_store.load()[1]
        assert saved.ai.providers[0].models[-1].id == "new-model"
        feed = client.get("/feeds/tech.xml?token=feed-test-token")
        assert ET.fromstring(feed.content).findtext("channel/title") == "Updated feed title"
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False

    with admin_client(config_files) as restarted:
        assert restarted.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False
        assert "Updated feed title" in restarted.get("/feeds/tech.xml?token=feed-test-token").text


@pytest.mark.parametrize("as_yaml", [False, True])
@pytest.mark.parametrize("new_workflow", [False, True])
def test_new_source_defaults_to_auto_without_migration_or_stale_etag(
    config_files, as_yaml, new_workflow,
):
    _, destination = config_files
    source = {"id": "new-source", "url": "https://example.org/brand-new.xml"}
    fetcher = SourceResponses(**{url: [(304, {}, b"")] * 3 for url in (TECH, source["url"])})
    endpoint = YAML_URL if as_yaml else CONFIG_URL
    with admin_client(config_files, fetcher=fetcher) as client:
        model, etag = read_model(client)
        backups = set(destination.parent.glob("*.bak"))
        assert model["workflows"][0]["sources"][0]["full_text"] == "off"
        if new_workflow:
            model["workflows"].append({
                "id": "new-workflow", "interval": "30m", "sources": [source], "actions": [],
            })
        else:
            model["workflows"][0]["sources"].append(source)
        workflow_id = model["workflows"][-1]["id"]
        saved = client.put(
            endpoint, headers={**AUTH, "If-Match": etag},
            **({"content": dump_yaml(model)} if as_yaml else {"json": model}),
        )
        assert saved.status_code == 200
        assert saved.json()["applied"] is True
        persisted = read_yaml(client.app.state.config_store.load()[0].text)
        assert persisted["workflows"][-1]["sources"][-1]["full_text"] == "auto"
        assert client.app.state.pollers[workflow_id].workflow.sources[-1].full_text == "auto"
        sources = client.get(f"/admin/api/workflows/{workflow_id}/sources", headers=AUTH)
        assert sources.json()["sources"][-1]["full_text"] == "auto"
        assert saved.json()["restart_required"] is False
        assert set(destination.parent.glob("*.bak")) == backups
        reloaded, current_etag = read_model(client)
        assert reloaded["workflows"][-1]["sources"][-1]["full_text"] == "auto"
        assert current_etag == saved.headers["etag"]
        assert reloaded["workflows"][0]["sources"][0]["full_text"] == "off"

        # A real second edit must accept the revision returned by the first save.
        reloaded["workflows"][-1]["title"] = "Saved a second time"
        second = client.put(
            endpoint, headers={**AUTH, "If-Match": saved.headers["etag"]},
            **({"content": dump_yaml(reloaded)} if as_yaml else {"json": reloaded}),
        )
        assert second.status_code == 200
        assert second.json()["applied"] is True
        assert second.json()["restart_required"] is False
        assert read_model(client)[1] == second.headers["etag"]
        assert client.app.state.workflows[workflow_id].title == "Saved a second time"
        assert set(destination.parent.glob("*.bak")) == backups


@pytest.mark.parametrize(
    "base_url",
    ["http://cli-proxy-api:8317/v1", "http://localhost:8317/v1", "https://cpa.example.net/v1"],
)
def test_structured_edit_accepts_base_urls_used_by_runtime(config_files, base_url):
    seed, _ = config_files
    seed.write_text(CONFIG.replace("https://cpa.example.net/v1", base_url), encoding="utf-8")
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        assert model["ai"]["providers"][0]["api_base"] == base_url
        assert client.post(CONFIG_URL + "/validate", json=model, headers=AUTH).json() == {
            "issues": []
        }
        reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 200
        assert reply.json()["ai"]["providers"][0]["api_base"] == base_url
        reread, reread_etag = read_model(client)
        unchanged = client.put(
            CONFIG_URL, json=reread, headers={**AUTH, "If-Match": reread_etag}
        )
        assert unchanged.status_code == 200
        assert unchanged.json()["ai"]["providers"][0]["api_base"] == base_url


@pytest.mark.parametrize(
    "invalid", ["workflows: [", CONFIG.replace("10m", "bad"), CONFIG + "bad_date: 2026-99-01\n"]
)
def test_invalid_yaml_reports_issue_without_writing(config_files, invalid):
    with admin_client(config_files) as client:
        _, etag = read_model(client)
        # Startup materializes legacy full_text defaults before any save request.
        original = client.app.state.config_store.load()[0].text
        assert client.post(YAML_URL + "/validate", content=invalid, headers=AUTH).status_code == 422
        reply = client.put(YAML_URL, content=invalid, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 422
        assert client.get(YAML_URL, headers=AUTH).headers["etag"] == etag
        assert client.app.state.config_store.load()[0].text == original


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


@pytest.mark.parametrize("change", ["missing", "wrong_model", "plaintext", "unused"])
def test_config_rejects_invalid_references_and_plaintext(config_files, change):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        profile = model["ai"]["providers"][0]
        step = model["workflows"][0]["actions"][0]
        if change == "missing":
            model["ai"]["providers"].clear()
        if change == "wrong_model":
            step["ai_config"]["model"] = "not-in-catalog"
        if change == "plaintext":
            profile["api_key"] = "test-private-plain-value"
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
        exported = client.app.state.config_store.export_yaml()
        result = read_yaml(exported)
        assert result["workflows"][0]["sources"][0]["url"] == original_url
        assert result["workflows"][0]["title"] == "env-gemini-fixture"
        assert REDACTED not in exported
        assert "%5BREDACTED%5D" not in exported
        assert not destination.exists()


def test_key_rotation_is_write_only_private_and_applies_immediately(config_files):
    secret = "replacement-cpa-fixture"
    with admin_client(config_files) as client:
        response = client.put(
            "/admin/api/secrets/CPA_MAIN_API_KEY", json={"value": secret}, headers=AUTH
        )
        assert response.json() == {
            "name": "CPA_MAIN_API_KEY",
            "set": True,
            "restart_required": False,
            "applied": True,
        }
        assert (
            client.put(
                "/admin/api/secrets/UNKNOWN_KEY", json={"value": secret}, headers=AUTH
            ).status_code
            == 404
        )
        assert client.app.state.active_credentials["CPA_MAIN_API_KEY"] == secret
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False
        for url in (CONFIG_URL, YAML_URL, "/admin/api/secrets"):
            assert secret not in client.get(url, headers=AUTH).text
        path = config_files[1].parent / "secrets.json"
        assert path.stat().st_mode & 0o777 == 0o600
        assert SecretStore(path).read() == {"CPA_MAIN_API_KEY": secret}
    with admin_client(config_files) as client:
        assert client.app.state.active_credentials["CPA_MAIN_API_KEY"] == secret
        assert client.get("/admin/api/secrets", headers=AUTH).json()["restart_required"] is False


def test_add_and_remove_workflows_preserves_unchanged_polling_and_cached_output(config_files):
    added_polled = threading.Event()

    class Fetcher:
        async def get(self, url, **kwargs):
            if url.endswith("added.xml"):
                added_polled.set()
            return FetchResponse(304, {}, b"", url)

    with admin_client(config_files, fetcher=Fetcher()) as client:
        state = client.app.state
        original_poller = state.pollers["tech"]
        original_task = state.tasks["tech"]
        source = original_poller.workflow.sources[0]
        original_poller.store.ingest(
            source.key, parse_feed(rss(("cached", "Cached article")), source, TECH), {}, []
        )
        original_feed = client.get("/feeds/tech.xml?token=feed-test-token")
        assert "Cached article" in original_feed.text
        model, etag = read_model(client)
        added = deepcopy(model["workflows"][0])
        added.update(id="added", sources=[{"url": "https://example.org/added.xml"}])
        model["workflows"].append(added)
        saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert saved.json()["applied"] is True
        assert added_polled.wait(5)
        assert client.get("/feeds/added.xml?token=feed-test-token").status_code == 200
        assert state.pollers["tech"] is original_poller
        assert state.tasks["tech"] is original_task
        assert not original_task.done()
        assert client.get("/feeds/tech.xml?token=feed-test-token").content == original_feed.content

        added_task = state.tasks["added"]
        model, etag = read_model(client)
        model["workflows"] = [added]
        removed = client.put(CONFIG_URL, json=model, headers={
            **AUTH, "If-Match": etag, "X-Confirm-Subscriptions": "tech",
        })
        assert removed.json()["applied"] is True
        assert client.get("/feeds/tech.xml?token=feed-test-token").status_code == 404
        assert original_task.cancelled()
        assert state.tasks["added"] is added_task
        assert client.get("/feeds/added.xml?token=feed-test-token").status_code == 200


def test_source_labels_and_prefix_hot_apply_to_cached_feed(config_files):
    class Fetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    with admin_client(config_files, fetcher=Fetcher()) as client:
        original = client.app.state.pollers["tech"]
        store = original.store
        source = original.workflow.sources[0]
        store.ingest(
            source.key, parse_feed(rss(("cached", "Original title")), source, TECH), {}, [],
            feed_title="Upstream feed",
        )
        with closing(store.database.connect()) as db:
            cached = db.execute("SELECT item FROM entries").fetchone()[0]
        path = "/feeds/tech.xml?token=feed-test-token"
        before = client.get(path)
        assert ET.fromstring(before.content).findtext("channel/item/source") == "Upstream feed"
        model, etag = read_model(client)
        model["workflows"][0]["sources"][0]["label"] = "Editor & Tools"
        model["workflows"][0]["source_title_prefix"] = True
        saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": "W/" + etag})
        assert saved.status_code == 200
        assert saved.json()["applied"] is True
        assert saved.json()["restart_required"] is False
        assert client.app.state.pollers["tech"].store is store
        prefixed = client.get(path, headers={"If-None-Match": before.headers["etag"]})
        assert prefixed.status_code == 200
        item = ET.fromstring(prefixed.content).find("channel/item")
        assert item.findtext("title") == "[Editor & Tools] Original title"
        assert item.findtext("source") == "Editor & Tools"
        assert item.find("source").attrib == {
            "url": TECH, "view": "article",
            "id": public_source_id("tech", client.app.state.workflows["tech"].sources[0].key),
        }

        model, etag = read_model(client)
        assert model["workflows"][0]["sources"][0]["label"] == "Editor & Tools"
        assert model["workflows"][0]["source_title_prefix"] is True
        model["workflows"][0]["source_title_prefix"] = False
        saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert saved.json()["applied"] is True
        item = ET.fromstring(client.get(path).content).find("channel/item")
        assert item.findtext("title") == "Original title"
        assert item.findtext("source") == "Editor & Tools"
        with closing(store.database.connect()) as db:
            assert db.execute("SELECT item FROM entries").fetchone()[0] == cached
            assert not db.execute("SELECT * FROM action_runs").fetchall()


@pytest.mark.parametrize("stage", ["load", "read", "poller"])
def test_failed_apply_keeps_active_config_and_can_be_retried(config_files, monkeypatch, stage):
    with admin_client(config_files) as client:
        state = client.app.state
        original_pollers = state.pollers
        original_tasks = state.tasks
        original_etag = state.active_config_etag
        model, etag = read_model(client)
        model["workflows"][0]["title"] = "Saved but inactive"
        added = deepcopy(model["workflows"][0])
        added["id"] = "added"
        model["workflows"].insert(0, added)

        def fail(*args, **kwargs):
            raise RuntimeError("private source URL or env-cpa-fixture")

        with monkeypatch.context() as patch:
            if stage == "poller":
                def build_then_fail(workflow, *args):
                    return fail() if workflow.id == "tech" else Poller(workflow, *args)

                patch.setattr("rss_pipeline.app.Poller", build_then_fail)
            elif stage == "read":
                # Fail only after the draft has been written successfully.
                original_save = state.config_file.save

                def save_then_fail(*args):
                    result = original_save(*args)
                    patch.setattr(state.config_file, "read", fail)
                    return result

                patch.setattr(state.config_file, "save", save_then_fail)
            else:
                patch.setattr(state.config_file, stage, fail)
            saved = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
            assert saved.status_code == 200
            assert saved.json()["applied"] is False
            assert saved.json()["restart_required"] is True
            assert "RuntimeError" in saved.json()["apply_error"]
            assert "private source URL" not in saved.text
            assert "env-cpa-fixture" not in saved.text
            assert "Original feed title" in client.get("/feeds/tech.xml?token=feed-test-token").text
            assert client.get("/feeds/added.xml?token=feed-test-token").status_code == 404
            assert state.pollers is original_pollers
            assert state.tasks is original_tasks
            assert state.active_config_etag == original_etag
            assert not state.tasks["tech"].done()

        assert state.config_store.load()[1].workflows[0].title == "Saved but inactive"
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is True
        model, etag = read_model(client)
        retried = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert retried.json()["applied"] is True
        assert retried.json()["restart_required"] is False
        assert "Saved but inactive" in client.get("/feeds/tech.xml?token=feed-test-token").text
        assert client.get("/feeds/added.xml?token=feed-test-token").status_code == 200


def test_feed_token_rotation_takes_effect_without_restart(config_files):
    with admin_client(config_files) as client:
        response = client.put(
            "/admin/api/secrets/TEST_FEED_TOKEN", json={"value": "rotated-feed-token"}, headers=AUTH
        )
        assert response.json()["applied"] is True
        assert response.json()["restart_required"] is False
        assert client.get("/feeds/tech.xml?token=feed-test-token").status_code == 404
        assert client.get("/feeds/tech.xml?token=rotated-feed-token").status_code == 200


def test_failed_secret_apply_preserves_active_credentials(config_files, monkeypatch):
    with admin_client(config_files) as client:
        state = client.app.state
        original_poller = state.pollers["tech"]

        def fail(*args, **kwargs):
            raise RuntimeError("do not expose rotated-private-key")

        with monkeypatch.context() as patch:
            patch.setattr("rss_pipeline.app.Poller", fail)
            response = client.put(
                "/admin/api/secrets/CPA_MAIN_API_KEY",
                json={"value": "rotated-private-key"},
                headers=AUTH,
            )
        assert response.status_code == 200
        assert response.json()["applied"] is False
        assert response.json()["restart_required"] is True
        assert "rotated-private-key" not in response.text
        assert state.active_credentials["CPA_MAIN_API_KEY"] == "env-cpa-fixture"
        assert state.active_stored_secrets == {}
        assert state.pollers["tech"] is original_poller
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is True
        assert SecretStore(config_files[1].parent / "secrets.json").read() == {
            "CPA_MAIN_API_KEY": "rotated-private-key"
        }
        response = client.put(
            "/admin/api/secrets/CPA_MAIN_API_KEY", json={"value": "rotated-private-key"}, headers=AUTH
        )
        assert response.json()["applied"] is True
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False


def test_failed_reload_of_unchanged_bytes_still_requires_restart(config_files, monkeypatch):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        initial = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert initial.json()["applied"] is True

        def fail():
            raise OSError("configuration is unreadable")

        with monkeypatch.context() as patch:
            patch.setattr(client.app.state.config_file, "load", fail)
            response = client.put(
                CONFIG_URL, json=model, headers={**AUTH, "If-Match": initial.headers["etag"]}
            )
        assert response.status_code == 200
        assert response.headers["etag"] == initial.headers["etag"]
        assert response.json()["applied"] is False
        assert response.json()["restart_required"] is True
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is True


def test_hot_apply_uses_new_source_actions_profiles_and_ai_key(config_files, monkeypatch):
    requests = []
    published = threading.Event()
    original_publish = Store.publish

    def signal_publish(self, row_id):
        original_publish(self, row_id)
        published.set()

    async def completion(**kwargs):
        requests.append((kwargs["api_key"], kwargs["api_base"], kwargs))
        return {"choices": [{"message": {"content": "New summary"}}]}

    class Fetcher:
        async def get(self, url, **kwargs):
            title = "Cached article" if url == TECH else "New article"
            return FetchResponse(200, {}, rss(("cached" if url == TECH else "new", title)), url)

    monkeypatch.setattr(Store, "publish", signal_publish)
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: SimpleNamespace(acompletion=completion))
    with TestClient(create_app(state_dir=config_files[1].parent, fetcher=Fetcher())) as client:
        state = client.app.state
        # Finish initial ingestion and initialize the new source so its next item uses actions.
        client.portal.call(state.pollers["tech"].run_once)
        source = SourceConfig(url="https://example.org/new.xml")
        state.pollers["tech"].store.ingest(source.key, [], {}, [])
        rotated = client.put(
            "/admin/api/secrets/CPA_MAIN_API_KEY", json={"value": "live-model-key"}, headers=AUTH
        )
        assert rotated.json()["applied"] is True
        original_task = state.tasks["tech"]
        original_store = state.pollers["tech"].store
        model, etag = read_model(client)
        model["ai"]["providers"][0].update(
            id="cpa-main", models=[{"id": "new-model"}], api_base="http://new-model:8317/v1"
        )
        model["workflows"][0].update(
            interval="1s",
            sources=[{"url": str(source.url)}],
            actions=[
                {"type": "ai_summary", "ai_config": {"provider": "cpa-main", "model": "new-model"}, "params": {"lang": "en"}}
            ],
        )
        response = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert response.json()["applied"] is True
        assert published.wait(5)
        assert requests[0][:2] == (
            "live-model-key", "http://new-model:8317/v1"
        )
        assert requests[0][2]["model"] == "openai/new-model"
        assert "language en" in requests[0][2]["messages"][0]["content"]
        assert original_task.cancelled()
        assert state.pollers["tech"].store is original_store
        feed = client.get("/feeds/tech.xml?token=feed-test-token")
        # Replacing the configured source hides its cached history from public
        # output while the newly configured source remains visible.
        assert "New article" in feed.text and "Cached article" not in feed.text
        assert "New summary" not in feed.text
        with closing(original_store.database.connect()) as db:
            (artifact,) = db.execute("SELECT * FROM entry_ai_artifacts").fetchall()
            assert (artifact["body"], artifact["language"], artifact["provider_id"],
                    artifact["model_id"]) == ("New summary", "en", "cpa-main", "new-model")
        assert ET.fromstring(feed.content).findtext("channel/ttl") == "1"


def test_apply_waits_for_affected_writes_while_other_workflows_and_feeds_continue(
    config_files, monkeypatch
):
    entered = threading.Event()
    release = threading.Event()
    prepared = threading.Event()
    original_ingest = Poller._ingest
    seed, _ = config_files
    model = read_yaml(seed.read_text())
    stable = deepcopy(model["workflows"][0])
    stable.update(id="stable", actions=[], sources=[{"url": "https://example.org/stable.xml"}])
    model["workflows"].append(stable)
    seed.write_text(dump_yaml(model))

    def blocking_ingest(self, source, reply, fetched_at):
        if self.workflow.id == "tech" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original_ingest(self, source, reply, fetched_at)

    def signal_prepared(*args):
        result = Poller(*args)
        prepared.set()
        return result

    class Fetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(200, {}, rss(("cached", "Completed in-flight article")), url)

    monkeypatch.setattr(Poller, "_ingest", blocking_ingest)
    with admin_client(config_files, fetcher=Fetcher()) as client:
        try:
            assert entered.wait(5)
            stable_task = client.app.state.tasks["stable"]
            original_task = client.app.state.tasks["tech"]
            model, etag = read_model(client)
            model["workflows"][0]["title"] = "Applied after the write"
            monkeypatch.setattr("rss_pipeline.app.Poller", signal_prepared)
            with ThreadPoolExecutor() as pool:
                pending = pool.submit(
                    client.put, CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag}
                )
                try:
                    assert prepared.wait(5)
                    assert not pending.done()
                    assert "Original feed title" in client.get(
                        "/feeds/tech.xml?token=feed-test-token"
                    ).text
                    assert client.get("/feeds/stable.xml?token=feed-test-token").status_code == 200
                    assert client.app.state.tasks["stable"] is stable_task
                    assert not stable_task.done()
                finally:
                    release.set()
                assert pending.result(timeout=5).json()["applied"] is True
            assert original_task.cancelled()
            assert client.app.state.tasks["stable"] is stable_task
            feed = client.get("/feeds/tech.xml?token=feed-test-token")
            assert "Applied after the write" in feed.text
            assert "Completed in-flight article" in feed.text
        finally:
            release.set()


def test_concurrent_saves_keep_active_config_consistent_with_the_winning_etag(config_files):
    with admin_client(config_files) as client:
        model, etag = read_model(client)
        drafts = [deepcopy(model), deepcopy(model)]
        for index, draft in enumerate(drafts):
            draft["workflows"][0]["title"] = f"Concurrent title {index}"
        with ThreadPoolExecutor() as pool:
            results = list(
                pool.map(
                    lambda draft: client.put(
                        CONFIG_URL, json=draft, headers={**AUTH, "If-Match": etag}
                    ),
                    drafts,
                )
            )
        assert sorted(result.status_code for result in results) == [200, 412]
        winner = next(result.json() for result in results if result.status_code == 200)
        assert winner["applied"] is True
        feed = client.get("/feeds/tech.xml?token=feed-test-token")
        assert ET.fromstring(feed.content).findtext("channel/title") == winner["workflows"][0]["title"]
        assert client.get(CONFIG_URL, headers=AUTH).json()["restart_required"] is False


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
    monkeypatch.setenv("CPA_API_KEY", "env-cpa-fixture")
    monkeypatch.delenv("CPA_MAIN_API_KEY")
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

    async def completion(**kwargs):
        received.append((kwargs["api_base"], kwargs["api_key"], kwargs["model"]))
        return {"choices": [{"message": {"content": "仍按旧模型摘要。"}}]}

    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda name: SimpleNamespace(acompletion=completion))
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    with TestClient(create_app(state_dir=destination.parent, fetcher=fetcher)) as client:
        assert saved.wait(5)
        assert received == [
            (
                "http://cli-proxy-api:8317/v1",
                "env-cpa-fixture",
                "openai/gpt-6.1-sol",
            )
        ]
        assert fetcher.requests == [(TECH, {"If-None-Match": "before"})]
        feed = client.get("/feeds/tech.xml?token=feed-test-token").text
        assert "Queued article" in feed and "仍按旧模型摘要。" not in feed
        assert store.latest(1)[0].artifacts[0].body == "仍按旧模型摘要。"
        with closing(db.connect()) as connection:
            (artifact,) = connection.execute("SELECT * FROM entry_ai_artifacts").fetchall()
            assert (artifact["body"], artifact["model_id"], artifact["language"]) == (
                "仍按旧模型摘要。", "gpt-6.1-sol", "zh",
            )
        files = list(destination.parent.glob("config.yaml.*.pre-config-db.bak"))
        assert len(files) == 1
        assert files[0].read_text() == legacy
        assert files[0].stat().st_mode & 0o777 == 0o600
        assert seed.read_text() == legacy
        assert not destination.exists()
        assert client.app.state.config_store.load()[1].workflows[0].keep_latest == 12

        model, etag = read_model(client)
        action_chain = deepcopy(model["workflows"][0]["actions"])
        model["ai"]["providers"][0]["models"].append({"id": "replacement-model"})
        model["workflows"][0]["actions"][0]["ai_config"]["model"] = "replacement-model"
        reply = client.put(CONFIG_URL, json=model, headers={**AUTH, "If-Match": etag})
        assert reply.status_code == 200
        assert reply.json()["workflows"][0]["actions"][0]["ai_config"]["provider"] == action_chain[0]["ai_config"]["provider"]
        reply = client.put(
            "/admin/api/secrets/CPA_MAIN_API_KEY", json={"value": "rotated-cpa-fixture"}, headers=AUTH
        )
        assert reply.status_code == 200

    saved.clear()
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("next", "Next article")))]})
    with TestClient(create_app(state_dir=destination.parent, fetcher=fetcher)) as client:
        assert saved.wait(5)
        assert received[-1] == (
            "http://cli-proxy-api:8317/v1",
            "rotated-cpa-fixture",
            "openai/replacement-model",
        )
        assert len(received) == 2
        with closing(db.connect()) as connection:
            assert [row[0] for row in connection.execute(
                "SELECT model_id FROM entry_ai_artifacts ORDER BY created_at,rowid",
            )] == ["gpt-6.1-sol", "replacement-model"]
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
                    {"type": "demo", "ai_config": {"provider": "cpa-main", "model": "gpt-6.1-sol"}, "params": {"instructions": "Test"}},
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


def test_admin_redirects_to_authenticated_reader_settings(config_files):
    with admin_client(config_files) as client:
        page = client.get("/admin", follow_redirects=False)
        assert page.status_code == 302
        assert page.headers["location"] == "/reader/settings/aggregations"
        mapped = client.get("/admin?workflow=tech", follow_redirects=False)
        assert mapped.headers["location"] == "/reader/settings/aggregations/tech"
        invalid = client.get("/admin?workflow=https://outside.example", follow_redirects=False)
        assert invalid.headers["location"] == "/reader/settings/aggregations"
        assert client.get("/admin/assets/index.html").status_code == 404
        assert client.get("/admin/assets/admin.css").status_code == 200
        script = client.get("/admin/assets/admin.js")
        assert script.status_code == 200
        assert script.headers["cache-control"] == "no-store"
