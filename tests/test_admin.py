from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_pipeline import TECH, SourceResponses, UnusedAI

from rss_pipeline.app import create_app

CONFIG_URL = "/admin/api/config"
AUTH = {"Authorization": "Bearer admin-test-token"}
CONFIG = """# An original comment
workflows:
  - id: tech
    title: Original feed title
    sources:
      - url: https://example.org/tech.xml
    interval: 10m
    output:
      token_env: TEST_FEED_TOKEN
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
    return seed, destination


def admin_client(config_files):
    state = config_files[1].parent
    return TestClient(
        create_app(
            state_dir=state, fetcher=SourceResponses(**{TECH: [(304, {}, b"")]}), ai=UnusedAI()
        )
    )


def test_admin_config_rejects_an_rss_token_and_is_disabled_without_admin_token(
    config_files, monkeypatch
):
    with admin_client(config_files) as client:
        assert client.get(CONFIG_URL).status_code == 401
        feed_auth = {"Authorization": "Bearer feed-test-token"}
        assert client.get(CONFIG_URL, headers=feed_auth).status_code == 401
        assert client.put(CONFIG_URL, content=CONFIG, headers=feed_auth).status_code == 401
        assert client.get(CONFIG_URL, headers=AUTH).status_code == 200
        assert "no-store" in client.get(CONFIG_URL, headers=AUTH).headers["cache-control"]
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
    with admin_client(config_files) as client:
        assert client.get(CONFIG_URL, headers=AUTH).status_code == 503


def test_config_save_preserves_original_yaml_and_is_applied_on_next_start(config_files):
    seed, destination = config_files
    new_text = CONFIG.replace("Original", "Updated") + "# Saved through the editor\n"
    with admin_client(config_files) as client:
        initial = client.get(CONFIG_URL, headers=AUTH)
        assert initial.json()["text"] == CONFIG
        assert initial.json()["workflows"][0]["id"] == "tech"
        assert initial.json()["restart_required"] is False
        reply = client.put(
            CONFIG_URL, content=new_text, headers={**AUTH, "If-Match": initial.headers["etag"]}
        )
        assert reply.status_code == 200
        assert reply.json()["restart_required"] is True
        assert reply.headers["etag"] != initial.headers["etag"]
        assert seed.read_text(encoding="utf-8") == CONFIG
        assert destination.read_text(encoding="utf-8") == new_text
        rss = client.get("/feeds/tech.xml?token=feed-test-token")
        assert "Original feed title" in rss.text

    with admin_client(config_files) as restarted:
        reply = restarted.get(CONFIG_URL, headers=AUTH)
        assert reply.json()["text"] == new_text
        assert reply.json()["restart_required"] is False
        rss = restarted.get("/feeds/tech.xml?token=feed-test-token")
        assert "Updated feed title" in rss.text


@pytest.mark.parametrize(
    "invalid",
    ["workflows: [", CONFIG.replace("10m", "bad-interval"), CONFIG + "bad_date: 2026-99-01\n"],
)
def test_invalid_config_reports_problem_without_writing(config_files, invalid):
    with admin_client(config_files) as client:
        before = client.get(CONFIG_URL, headers=AUTH)
        headers = {**AUTH, "If-Match": before.headers["etag"]}
        validation = client.post(f"{CONFIG_URL}/validate", content=invalid, headers=AUTH)
        save = client.put(CONFIG_URL, content=invalid, headers=headers)
        assert validation.status_code == save.status_code == 422
        assert save.json()["detail"]
        assert client.get(CONFIG_URL, headers=AUTH).headers["etag"] == before.headers["etag"]
    assert not config_files[1].exists()


def test_config_save_requires_current_version(config_files):
    with admin_client(config_files) as client:
        initial = client.get(CONFIG_URL, headers=AUTH)
        assert client.put(CONFIG_URL, content=CONFIG, headers=AUTH).status_code == 428
        first = CONFIG.replace("10m", "15m")
        headers = {**AUTH, "If-Match": initial.headers["etag"]}
        assert client.put(CONFIG_URL, content=first, headers=headers).status_code == 200
        second = CONFIG.replace("10m", "20m")
        assert client.put(CONFIG_URL, content=second, headers=headers).status_code == 412
        assert client.get(CONFIG_URL, headers=AUTH).json()["text"] == first


def test_failed_replace_preserves_config_and_removes_temporary_file(config_files, monkeypatch):
    seed, destination = config_files
    monkeypatch.delenv("RSS_PIPELINE_EDITABLE_CONFIG")

    def fail_replace(source, target):
        raise PermissionError("read-only destination")

    with admin_client(config_files) as client:
        before = client.get(CONFIG_URL, headers=AUTH)
        monkeypatch.setattr("rss_pipeline.config_file.os.replace", fail_replace)
        headers = {**AUTH, "If-Match": before.headers["etag"]}
        reply = client.put(CONFIG_URL, content=CONFIG.replace("10m", "15m"), headers=headers)
        assert reply.status_code == 503
    assert seed.read_text(encoding="utf-8") == CONFIG
    assert sorted(path.name for path in Path(seed.parent).iterdir()) == [
        seed.name,
        destination.parent.name,
    ]


def test_admin_html_and_assets_are_available_with_script_policy(config_files):
    with admin_client(config_files) as client:
        page = client.get("/admin")
        assert page.status_code == 200
        assert 'id="config-editor"' in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"]
        assert client.get("/admin/assets/index.html").status_code == 404
        assert client.get("/admin/assets/admin.css").status_code == 200
        assert client.get("/admin/assets/admin.js").status_code == 200


def test_direct_save_preserves_config_permissions(config_files, monkeypatch):
    seed, _ = config_files
    seed.chmod(0o640)
    monkeypatch.delenv("RSS_PIPELINE_EDITABLE_CONFIG")
    with admin_client(config_files) as client:
        before = client.get(CONFIG_URL, headers=AUTH)
        headers = {**AUTH, "If-Match": before.headers["etag"]}
        reply = client.put(CONFIG_URL, content=CONFIG.replace("10m", "15m"), headers=headers)
        assert reply.status_code == 200
    assert seed.stat().st_mode & 0o777 == 0o640
