import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy

import pytest

from rss_pipeline.config import FullTextMode
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import (
    ConfigDocument,
    ConfigFile,
    InvalidConfig,
    StaleConfig,
    dump_yaml,
    parse_config,
    read_yaml,
)
from rss_pipeline.migration import (
    migrate_ai_configs,
    migrate_full_text,
    migrate_reader_subscriptions,
    migrate_v1,
)
from rss_pipeline.store import Database


@pytest.fixture
def source(tmp_path):
    raw = {
        "ai": {"providers": [{
            "id": "chat", "name": "Fixture provider", "source": "custom",
            "api_base": "https://ai.example.test/v1", "protocol": "openai-chat",
            "models": [{"id": "fixture-model", "name": "Fixture model"}],
            "legacy_api_key_env": "OLD_CHAT_KEY",
        }]},
        "workflows": [{
            "id": "fixture", "title": "Fixture workflow", "interval": "10m",
            "sources": [{"url": "https://feeds.example.test/rss"}],
            "token_env": "", "actions": [{
                "type": "ai_summary", "ai_config": {"provider": "chat", "model": "fixture-model"},
            }],
        }],
    }
    path = tmp_path / "config.yaml"
    path.write_text(dump_yaml(raw), encoding="utf-8")
    return ConfigFile(path, path), raw


def repository(source):
    config_file, _ = source
    return ConfigDB(Database(config_file.seed.parent / "_pipeline.sqlite3"))


def draft(title, document):
    raw = read_yaml(document.text)
    raw["workflows"][0]["title"] = title
    return ConfigDocument(dump_yaml(raw))


def test_independent_repositories_serialize_compare_and_swap(source):
    first = repository(source)
    initial, _ = first.initialize(source[0])
    second = repository(source)
    barrier = threading.Barrier(2)

    def save(repo, title):
        barrier.wait(timeout=5)
        try:
            repo.save(draft(title, initial), initial.etag)
            return title
        except StaleConfig:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save, repo, title) for repo, title in ((first, "One"), (second, "Two"))]
        winners = [result for future in futures if (result := future.result(timeout=10))]
    assert len(winners) == 1
    document, current = first.load()
    assert current.workflows[0].title == winners[0]
    assert document.revision == initial.revision + 1
    assert document == second.read()



def test_save_of_unchanged_data_keeps_current_revision(source):
    repo = repository(source)
    original, settings = repo.initialize(source[0])
    result = repo.save(ConfigDocument(original.text), original.etag)
    assert result == original
    assert repo.load() == (original, settings)


def test_same_content_cannot_reuse_an_old_revision_after_aba(source):
    repo = repository(source)
    original, _ = repo.initialize(source[0])
    repo.save(draft("Different", original), original.etag)
    changed = repo.read()
    repo.save(original, changed.etag)
    restored = repo.read()
    assert restored.text == original.text
    assert restored.etag != original.etag
    with pytest.raises(StaleConfig):
        repo.save(draft("Lost update", original), original.etag)
    assert repo.read() == restored


def test_import_backups_are_private_complete_and_original_is_untouched(source):
    config_file, _ = source
    original_bytes = config_file.seed.read_bytes()
    db = Database(config_file.seed.parent / "_pipeline.sqlite3")
    with closing(db.connect()) as connection, connection:
        connection.execute("CREATE TABLE fixture_content (value TEXT NOT NULL)")
        connection.execute("INSERT INTO fixture_content VALUES ('existing content')")
    repo = ConfigDB(db)
    document, settings = repo.initialize(config_file)
    assert document.revision == 1
    migrated = migrate_full_text(read_yaml(original_bytes.decode()))
    migrated = migrate_reader_subscriptions(migrated) or migrated
    assert settings == parse_config(dump_yaml(migrated))
    assert config_file.seed.read_bytes() == original_bytes
    yaml_backups = list(config_file.seed.parent.glob("config.yaml.*.pre-config-db.bak"))
    assert len(yaml_backups) == 1
    assert yaml_backups[0].read_bytes() == original_bytes
    sqlite_backup = db.path.with_name(db.path.name + ".pre-config-db.bak")
    for path in [*yaml_backups, sqlite_backup]:
        assert path.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(sqlite_backup)) as backup:
        assert backup.execute("SELECT value FROM fixture_content").fetchone() == ("existing content",)
        assert not backup.execute("SELECT 1 FROM sqlite_master WHERE name='config_state'").fetchone()
    config_file.seed.unlink()
    assert repository(source).initialize(config_file) == (document, settings)
    assert len(list(config_file.seed.parent.glob("config.yaml.*.pre-config-db.bak"))) == 1



def test_readonly_seed_backup_uses_writable_state_directory(source):
    original_file, _ = source
    destination = original_file.seed.parent / "state" / "config.yaml"
    config_file = ConfigFile(original_file.seed, destination)
    repo = ConfigDB(Database(destination.parent / "_pipeline.sqlite3"))
    original = original_file.seed.read_bytes()
    repo.initialize(config_file)
    assert not destination.exists()
    assert original_file.seed.read_bytes() == original
    backups = list(destination.parent.glob("config.yaml.*.pre-config-db.bak"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    assert backups[0].stat().st_mode & 0o777 == 0o600


def _interrupt_source_insert(repo):
    with closing(repo.database.connect()) as db, db:
        db.execute("""
            CREATE TRIGGER interrupt_config_insert BEFORE INSERT ON config_sources
            BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END
        """)


def _remove_interruption(repo):
    with closing(repo.database.connect()) as db, db:
        db.execute("DROP TRIGGER interrupt_config_insert")


def test_failed_import_rolls_back_all_configuration_and_can_retry(source):
    repo = repository(source)
    original_bytes = source[0].seed.read_bytes()
    _interrupt_source_insert(repo)
    with pytest.raises(sqlite3.IntegrityError, match="fixture interruption"):
        repo.initialize(source[0])
    assert repo.revision() is None
    with closing(repo.database.connect()) as db:
        for table in ("config_workflows", "config_sources", "config_ai_providers"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert source[0].seed.read_bytes() == original_bytes
    # The original file remains a usable rollback source.
    migrated = migrate_full_text(read_yaml(original_bytes.decode()))
    assert source[0].load()[1] == parse_config(dump_yaml(migrated))
    _remove_interruption(repo)
    assert repo.initialize(source[0])[0].revision == 1


def test_failed_save_preserves_previous_rows_and_revision(source):
    repo = repository(source)
    original, settings = repo.initialize(source[0])
    _interrupt_source_insert(repo)
    with pytest.raises(sqlite3.IntegrityError, match="fixture interruption"):
        repo.save(draft("Must roll back", original), original.etag)
    assert repo.load() == (original, settings)
    with closing(repo.database.connect()) as db:
        assert db.execute("SELECT version FROM config_workflows").fetchone()[0] == 1
        assert db.execute("SELECT version FROM config_ai_providers").fetchone()[0] == 1
    _remove_interruption(repo)
    repo.save(draft("Retry succeeds", original), original.etag)
    assert repo.load()[1].workflows[0].title == "Retry succeeds"


def test_missing_revision_cannot_overwrite_existing_configuration(source):
    repo = repository(source)
    document, settings = repo.initialize(source[0])
    with closing(repo.database.connect()) as db, db:
        db.execute("DELETE FROM config_state")
    with pytest.raises(InvalidConfig, match="缺少版本"):
        repo.initialize(source[0])
    with closing(repo.database.connect()) as db, db:
        db.execute("INSERT INTO config_state(id, revision, reader_version) VALUES(1, ?, 1)",
                   (document.revision,))
    assert repo.load() == (document, settings)


def test_yaml_backup_failure_prevents_import(source, monkeypatch):
    repo = repository(source)
    original = source[0].seed.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("fixture backup unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ConfigFile, "_write", fail)
        with pytest.raises(OSError, match="fixture backup unavailable"):
            repo.initialize(source[0])
    assert repo.revision() is None
    assert source[0].seed.read_bytes() == original
    assert repo.initialize(source[0])[0].revision == 1


def test_sqlite_backup_failure_prevents_schema_migration(source, monkeypatch):
    db = Database(source[0].seed.parent / "_pipeline.sqlite3")

    def fail(*args, **kwargs):
        raise OSError("fixture SQLite backup unavailable")

    monkeypatch.setattr(Database, "_backup", fail)
    with pytest.raises(OSError, match="fixture SQLite backup unavailable"):
        ConfigDB(db)
    with closing(db.connect()) as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='config_state'").fetchone()


@pytest.mark.parametrize("legacy_kind", ["v1", "profiles"])
def test_legacy_formats_import_in_memory_once_without_rewriting_yaml(source, legacy_kind):
    config_file, _ = source
    workflow = {
        "id": "legacy", "sources": [{"url": "https://feeds.example.test/rss", "full_text": True}],
        "interval": "20m",
    }
    if legacy_kind == "v1":
        workflow.update(output={"token_env": "LEGACY_FEED_TOKEN"}, actions=[{"ai_summary": {"model": "fixture-model"}}])
        raw = {"workflows": [workflow]}
        expected = migrate_v1(raw, None)
    else:
        workflow.update(token_env="LEGACY_FEED_TOKEN", actions=[{"type": "ai_summary", "ai_config": "old-chat"}])
        raw = {
            "ai": {"configs": [{"id": "old-chat", "kind": "chat", "provider": "openai-compatible",
                                "api_key_env": "LEGACY_KEY", "model": "fixture-model"}]},
            "workflows": [workflow],
        }
        expected = migrate_ai_configs(raw)
    config_file.seed.write_text(dump_yaml(raw), encoding="utf-8")
    original = config_file.seed.read_bytes()
    repo = repository(source)
    document, settings = repo.initialize(config_file)
    full_text = migrate_full_text(expected)
    expected_config = parse_config(dump_yaml(full_text if full_text is not None else expected))
    for workflow in expected_config.workflows:
        for item in workflow.sources:
            if item.full_text == FullTextMode.AUTO and item.full_text_mode is None:
                item.full_text_mode = "auto"
    assert settings == expected_config
    assert config_file.seed.read_bytes() == original
    assert parse_config(repo.export_yaml()) == settings
    config_file.seed.write_text("invalid: [", encoding="utf-8")
    assert repository(source).initialize(config_file) == (document, settings)
    backups = list(config_file.seed.parent.glob("config.yaml.*.pre-config-db.bak"))
    assert len(backups) == 1 and backups[0].read_bytes() == original


def test_source_modes_views_enabled_and_secret_references_are_sql_fields(source, monkeypatch):
    config_file, raw = source
    raw = deepcopy(raw)
    raw["workflows"][0]["enabled"] = False
    raw["workflows"][0]["sources"] = [
        {"id": f"s{i}", "url": f"https://feeds.example.test/{i}", "view": view,
         "full_text": bool(i % 2), "pubdate_offset_hours": -8 + i, "enabled": i != 2,
         "media_public": view == "podcast"}
        for i, view in enumerate(("article", "social", "picture", "video", "notification", "podcast"))
    ]
    config_file.seed.write_text(dump_yaml(raw), encoding="utf-8")
    secret_value = "fixture-value-never-in-SQLite"
    monkeypatch.setenv("CHAT_API_KEY", secret_value)
    monkeypatch.setenv("OLD_CHAT_KEY", secret_value)
    repo = repository(source)
    document, settings = repo.initialize(config_file)
    migrated = migrate_full_text(raw)
    expected = parse_config(dump_yaml(migrated if migrated is not None else raw))
    for workflow in expected.workflows:
        for item in workflow.sources:
            if item.full_text == FullTextMode.AUTO and item.full_text_mode is None:
                item.full_text_mode = "auto"
    assert settings == expected
    assert read_yaml(document.text)["workflows"][0]["token_env"] == ""
    assert read_yaml(document.text)["ai"]["providers"][0]["api_base"] == "https://ai.example.test/v1"
    with closing(repo.database.connect()) as db, db:
        sources = db.execute("SELECT view, full_text, enabled, media_public FROM config_sources ORDER BY position").fetchall()
        assert [(row["view"], row["full_text"], row["enabled"], row["media_public"])
                for row in sources] == [
            (view, "auto" if i % 2 else "off", int(i != 2), int(view == "podcast"))
            for i, view in enumerate(("article", "social", "picture", "video", "notification", "podcast"))
        ]
        assert db.execute("SELECT enabled FROM config_workflows").fetchone()[0] == 0
        provider = db.execute("SELECT secret_name, legacy_api_key_env FROM config_ai_providers").fetchone()
        assert tuple(provider) == ("CHAT_API_KEY", "OLD_CHAT_KEY")
        assert secret_value not in "\n".join(db.iterdump())
        db.execute("UPDATE config_sources SET full_text='auto' WHERE position=0")
    _, loaded = repo.load()
    auto = loaded.workflows[0].sources[0]
    assert auto.full_text == FullTextMode.AUTO
    assert auto.full_text_mode == "auto"
    assert auto.extract_full_text is False  # No evidence to enable extraction yet.


@pytest.mark.parametrize("existing", ["neither", "auth", "podcast"])
def test_account_and_podcast_upgrades_preserve_each_others_config(source, existing):
    config_file, raw = source
    raw = deepcopy(raw)
    if existing == "auth":
        raw["auth"] = {
            "allowlist": ["google_email:reader@example.test"],
            "providers": {"google": {
                "client_id_env": "FIXTURE_GOOGLE_ID",
                "client_secret_env": "FIXTURE_GOOGLE_SECRET",
            }},
        }
    if existing == "podcast":
        raw["workflows"][0]["sources"][0].update(view="podcast", media_public=True)
    config_file.seed.write_text(dump_yaml(raw), encoding="utf-8")
    repo = repository(source)
    original = repo.initialize(config_file)
    database = repo.database
    # Recreate the schemas that shipped before either feature, or with only one.
    for suffix in (".pre-auth-config.bak", ".pre-podcast-config.bak"):
        database.path.with_name(database.path.name + suffix).unlink(missing_ok=True)
    with closing(database.connect()) as db, db:
        if existing != "auth":
            db.execute("ALTER TABLE config_state DROP COLUMN auth_json")
        if existing != "podcast":
            db.execute("ALTER TABLE config_sources DROP COLUMN media_public")
            for table in ("config_sources", "config_subscriptions"):
                sql = db.execute(
                    "SELECT sql FROM sqlite_master WHERE name=?", (table,),
                ).fetchone()[0]
                sql = sql.replace(table, table + "_old", 1).replace(",'podcast'", "")
                db.execute(sql)
                db.execute(f"INSERT INTO {table}_old SELECT * FROM {table}")
                db.execute(f"DROP TABLE {table}")
                db.execute(f"ALTER TABLE {table}_old RENAME TO {table}")

    upgraded = ConfigDB(database)
    assert upgraded.load() == original
    document, settings = upgraded.load()
    data = read_yaml(document.text)
    data["auth"] = {"allowlist": ["google:fixture-reader"]}
    data["workflows"][0]["sources"][0].update(view="podcast", media_public=True)
    data["subscriptions"][0]["view"] = "podcast"
    saved = upgraded.save(ConfigDocument(dump_yaml(data)), document.etag)
    reopened = ConfigDB(database)
    assert reopened.read() == saved
    current = reopened.load()[1]
    assert current.auth.allowlist == ["google:fixture-reader"]
    assert current.workflows[0].sources[0].view == "podcast"
    assert current.workflows[0].sources[0].media_public
    assert current.subscriptions[0].view == "podcast"
    assert current.ai == settings.ai
    expected = {"auth", "podcast"} - ({existing} if existing != "neither" else set())
    for feature in {"auth", "podcast"} - expected:
        assert not database.path.with_name(database.path.name + f".pre-{feature}-config.bak").exists()
    for feature in expected:
        backup = database.path.with_name(database.path.name + f".pre-{feature}-config.bak")
        assert backup.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(backup)) as db:
            if feature == "auth":
                assert "auth_json" not in {row[1] for row in db.execute("PRAGMA table_info(config_state)")}
            else:
                assert "media_public" not in {row[1] for row in db.execute("PRAGMA table_info(config_sources)")}
        before = backup.read_bytes()
        modified = backup.stat().st_mtime_ns
        ConfigDB(database)
        assert backup.read_bytes() == before and backup.stat().st_mtime_ns == modified
