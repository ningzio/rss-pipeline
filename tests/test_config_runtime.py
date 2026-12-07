import asyncio
import sqlite3
import time
from collections import Counter
from contextlib import closing
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest
from config_db_fixture import FixtureFeeds, six_workflow_config
from fastapi.testclient import TestClient
from test_pipeline import UnusedAI

from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import ConfigDocument, ConfigFile, dump_yaml, parse_config
from rss_pipeline.store import Database

AUTH = {"Authorization": "Bearer fixture-db-admin"}


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    seed = tmp_path / "config.yaml"
    seed.write_text(dump_yaml(six_workflow_config()), encoding="utf-8")
    monkeypatch.setenv("RSS_PIPELINE_CONFIG", str(seed))
    monkeypatch.setenv("RSS_PIPELINE_EDITABLE_CONFIG", str(seed))
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-db-admin")
    monkeypatch.setenv("FIXTURE_FEED_TOKEN", "fixture-feed-token")
    monkeypatch.delenv("RSS_PIPELINE_CONFIG_BACKEND", raising=False)
    return seed


def feed_titles(client):
    result = {}
    for index in range(6):
        suffix = "?token=fixture-feed-token" if index == 0 else ""
        response = client.get(f"/feeds/fixture-{index}.xml{suffix}")
        assert response.status_code == 200
        result[f"fixture-{index}"] = [
            item.findtext("title")
            for item in ET.fromstring(response.content).findall("channel/item")
        ]
    return result


def wait_for(client, condition):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if condition():
            return
        # Sleeping via the test client's portal yields to real app tasks.
        client.portal.call(asyncio.sleep, 0.05)
    raise AssertionError("Configuration or fixture polling did not become current")


def wait_for_initial_feeds(client):
    wait_for(
        client,
        lambda: all(len(titles) == 3 + index % 2 for index, titles in enumerate(
            feed_titles(client).values()
        )),
    )


def test_six_workflow_migration_preserves_ordered_feed_titles_and_roundtrips(
    configuration, tmp_path, monkeypatch,
):
    original = configuration.read_bytes()
    original_settings = parse_config(original.decode())
    directory = tmp_path / "state"
    with monkeypatch.context() as environment:
        environment.setenv("RSS_PIPELINE_CONFIG_BACKEND", "file")
        with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())) as app:
            wait_for_initial_feeds(app)
            before = feed_titles(app)
    # File-backend fallback also performs the idempotent T-68 reader migration.
    backup, = configuration.parent.glob("config.yaml.*.reader.bak")
    assert backup.read_bytes() == original
    assert backup.stat().st_mode & 0o777 == 0o600
    original = configuration.read_bytes()
    database = Database(directory / "_pipeline.sqlite3")
    with closing(database.connect()) as connection:
        original_entries = [tuple(row) for row in connection.execute("SELECT * FROM entries ORDER BY id")]

    # Import config into the same content database used by the file backend.
    with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())) as app:
        wait_for_initial_feeds(app)
        assert feed_titles(app) == before
        repository = app.app.state.config_store
        first_revision = repository.revision()
        exported = repository.export_yaml()
        assert parse_config(exported) == original_settings
        assert configuration.read_bytes() == original
        with closing(database.connect()) as connection:
            assert [tuple(row) for row in connection.execute("SELECT * FROM entries ORDER BY id")] == original_entries

    with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())) as app:
        assert feed_titles(app) == before
        assert app.app.state.config_store.revision() == first_revision
        assert len(app.app.state.config_store.load()[1].workflows) == 6
        assert configuration.read_bytes() == original

    exported_seed = tmp_path / "export.yaml"
    exported_seed.write_text(exported, encoding="utf-8")
    reimported = ConfigDB(Database(tmp_path / "roundtrip" / "_pipeline.sqlite3"))
    reimported.initialize(ConfigFile(exported_seed, exported_seed))
    assert reimported.load()[1] == original_settings


@pytest.mark.parametrize("yaml_change", ["deleted", "invalid", "different"])
def test_imported_db_remains_authoritative_after_yaml_changes(
    configuration, tmp_path, yaml_change,
):
    directory = tmp_path / "state"
    with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())) as app:
        wait_for_initial_feeds(app)
        before = feed_titles(app)
        model_response = app.get("/admin/api/config", headers=AUTH)
        model = {key: model_response.json()[key] for key in ("ai", "workflows")}
        model["workflows"][0]["title"] = "Authoritative DB title"
        saved = app.put(
            "/admin/api/config", json=model,
            headers={**AUTH, "If-Match": "W/" + model_response.headers["etag"]},
        )
        assert saved.status_code == 200
        assert saved.json()["applied"] is True
        revision = saved.headers["etag"]

    if yaml_change == "deleted":
        configuration.unlink()
    elif yaml_change == "invalid":
        configuration.write_text("workflows: [", encoding="utf-8")
    else:
        replacement = six_workflow_config()
        replacement["workflows"][0]["title"] = "Cold YAML title"
        configuration.write_text(dump_yaml(replacement), encoding="utf-8")

    with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())) as app:
        assert feed_titles(app) == before
        response = app.get("/admin/api/config", headers=AUTH)
        assert response.headers["etag"] == revision
        assert response.json()["workflows"][0]["title"] == "Authoritative DB title"
        assert app.app.state.workflows["fixture-0"].title == "Authoritative DB title"


def test_out_of_band_db_save_hot_applies_workflow_and_source_enabled_flags(
    configuration, tmp_path,
):
    directory = tmp_path / "state"
    fetcher = FixtureFeeds()
    with TestClient(create_app(state_dir=directory, fetcher=fetcher, ai=UnusedAI())) as app:
        wait_for_initial_feeds(app)
        old_etag = app.get("/admin/api/config", headers=AUTH).headers["etag"]
        previous_counts = Counter(fetcher.requests)
        repository = ConfigDB(Database(directory / "_pipeline.sqlite3"))
        document, settings = repository.load()
        draft = deepcopy(settings.model_dump(mode="json"))
        draft["workflows"][0].update(title="Edited directly in DB", interval="1s")
        draft["workflows"][0]["sources"][0]["enabled"] = False
        draft["workflows"][1]["enabled"] = False
        repository.save(ConfigDocument(dump_yaml(draft)), document.etag)

        wait_for(
            app,
            lambda: app.app.state.active_config_etag != old_etag
            and "fixture-1" not in app.app.state.tasks
            and app.app.state.workflows["fixture-0"].title == "Edited directly in DB",
        )
        remaining_source = draft["workflows"][0]["sources"][1]["url"]
        wait_for(app, lambda: Counter(fetcher.requests)[remaining_source] > previous_counts[remaining_source])
        counts = Counter(fetcher.requests)
        disabled_source = draft["workflows"][0]["sources"][0]["url"]
        assert counts[disabled_source] == previous_counts[disabled_source]
        for source in draft["workflows"][1]["sources"]:
            assert counts[source["url"]] == previous_counts[source["url"]]
        # Pausing stops production while the last published feed remains readable.
        assert app.get("/feeds/fixture-1.xml").status_code == 200
        assert not app.app.state.workflows["fixture-0"].sources[0].enabled
        assert Config.model_validate(draft) == repository.load()[1]
        assert parse_config(configuration.read_text()).workflows[0].title != "Edited directly in DB"


def test_unreadable_authoritative_database_does_not_implicitly_use_cold_yaml(
    configuration, tmp_path,
):
    directory = tmp_path / "state"
    directory.mkdir()
    path = directory / "_pipeline.sqlite3"
    path.write_text("damaged SQLite file")
    with pytest.raises(sqlite3.DatabaseError):
        with TestClient(create_app(state_dir=directory, fetcher=FixtureFeeds(), ai=UnusedAI())):
            pass
    assert path.read_text() == "damaged SQLite file"
    assert parse_config(configuration.read_text()).workflows


def test_failed_hot_apply_keeps_polling_previous_configuration_and_retries(
    configuration, tmp_path, monkeypatch,
):
    original = six_workflow_config()
    original["workflows"][0]["interval"] = "1s"
    configuration.write_text(dump_yaml(original))
    fetcher = FixtureFeeds()
    with TestClient(create_app(state_dir=tmp_path / "state", fetcher=fetcher, ai=UnusedAI())) as app:
        wait_for_initial_feeds(app)
        response = app.get("/admin/api/config", headers=AUTH)
        model = {key: response.json()[key] for key in ("ai", "workflows")}
        model["workflows"][0]["title"] = "Retry after apply failure"
        old_poller = app.app.state.pollers["fixture-0"]
        url = str(old_poller.workflow.sources[0].url)
        previous_count = Counter(fetcher.requests)[url]

        def fail():
            raise RuntimeError("fixture apply failure")

        with monkeypatch.context() as patch:
            patch.setattr(app.app.state.config_store, "load", fail)
            saved = app.put(
                "/admin/api/config", json=model,
                headers={**AUTH, "If-Match": response.headers["etag"]},
            )
            assert saved.status_code == 200
            assert saved.json()["applied"] is False
            assert app.app.state.pollers["fixture-0"] is old_poller
            # Invoke the next scheduled cycle deterministically, independent of
            # the timing wheel's wall-clock tick alignment.
            app.portal.call(app.app.state.tasks["fixture-0"].callback, time.time())
            assert Counter(fetcher.requests)[url] > previous_count
            assert app.app.state.active_config_etag == response.headers["etag"]

        wait_for(app, lambda: app.app.state.active_config_etag == saved.headers["etag"])
        assert app.app.state.workflows["fixture-0"].title == "Retry after apply failure"
        assert not app.app.state.apply_failed
