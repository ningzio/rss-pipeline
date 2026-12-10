"""SQLite configuration repository; YAML is an import/export format only."""

import json
import os
import sqlite3
from contextlib import closing

from .config import AIProvider, Config, SourceConfig, SubscriptionConfig, WorkflowConfig
from .config_file import (
    ConfigDocument,
    ConfigFile,
    InvalidConfig,
    StaleConfig,
    dump_yaml,
    read_yaml,
    validate_config,
)
from .migration import (
    migrate_ai_configs,
    migrate_full_text,
    migrate_reader_subscriptions,
    migrate_v1,
)
from .store import Database

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS config_state (
    id INTEGER PRIMARY KEY CHECK (id=1),
    revision INTEGER NOT NULL CHECK (revision > 0)
);
CREATE TABLE IF NOT EXISTS config_workflows (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    title TEXT,
    interval TEXT NOT NULL,
    keep_latest INTEGER NOT NULL CHECK (keep_latest BETWEEN 1 AND 1000),
    actions_json TEXT NOT NULL,
    source_title_prefix INTEGER NOT NULL CHECK (source_title_prefix IN (0, 1)),
    token_env TEXT,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS config_sources (
    workflow_id TEXT NOT NULL REFERENCES config_workflows(id) ON DELETE CASCADE,
    source_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    id TEXT,
    url TEXT NOT NULL,
    label TEXT,
    view TEXT NOT NULL CHECK (view IN ('article','social','picture','video','notification','podcast')),
    full_text TEXT NOT NULL CHECK (full_text IN ('off','on','auto')),
    pubdate_offset_hours REAL NOT NULL CHECK (pubdate_offset_hours BETWEEN -24 AND 24),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL,
    PRIMARY KEY (workflow_id, source_key)
);
CREATE TABLE IF NOT EXISTS config_ai_providers (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('builtin','custom')),
    builtin_id TEXT,
    api_base TEXT,
    protocol TEXT,
    models_json TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    legacy_api_key_env TEXT,
    legacy_id TEXT,
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);
COMMIT;
"""


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _projection(row: sqlite3.Row, data: dict, model) -> dict:
    # Preserve omitted optional fields and lexical URLs from the old admin API.
    # Only field names are metadata: actual values always come from SQL columns.
    # A newly changed nondefault column is exposed even if it was omitted on import.
    supplied = set(json.loads(row["fields_json"]))
    defaults = model.model_fields
    return {
        name: value for name, value in data.items()
        if name in supplied or defaults[name].is_required() or value != defaults[name].get_default(
            call_default_factory=True
        )
    }


class ConfigDB:
    def __init__(self, database: Database) -> None:
        self.database = database
        with closing(database.connect()) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='config_state'"
            ).fetchone()
            if not exists:
                Database._backup(db, database.path, ".pre-config-db.bak")
                db.executescript(_SCHEMA)
            if not any(row["name"] == "reader_ai_json" for row in db.execute(
                "PRAGMA table_info(config_state)"
            )):
                Database._backup(db, database.path, ".pre-reader-ai-config.bak")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if not any(row["name"] == "reader_ai_json" for row in db.execute(
                        "PRAGMA table_info(config_state)"
                    )):
                        # Global configuration, kept on the existing state row.
                        db.execute("ALTER TABLE config_state ADD COLUMN reader_ai_json TEXT")
            self._upgrade_reader(db)
            self._upgrade_podcast(db)

            if not any(row["name"] == "auth_json" for row in db.execute(
                "PRAGMA table_info(config_state)"
            )):
                Database._backup(db, database.path, ".pre-auth-config.bak")
                with db:
                    db.execute("ALTER TABLE config_state ADD COLUMN auth_json TEXT")

    def _upgrade_podcast(self, db: sqlite3.Connection) -> None:
        tables = ("config_sources", "config_subscriptions")
        old = [name for name in tables if "'podcast'" not in db.execute(
            "SELECT sql FROM sqlite_master WHERE name=?", (name,),
        ).fetchone()[0]]
        columns = {row["name"] for row in db.execute("PRAGMA table_info(config_sources)")}
        if not old and "media_public" in columns:
            return
        Database._backup(db, self.database.path, ".pre-podcast-config.bak")
        with db:
            db.execute("BEGIN IMMEDIATE")
            for name in old:
                sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
                if "'podcast'" in sql:
                    continue
                sql = sql.replace(name, name + "_podcast", 1).replace(
                    "'video','notification'", "'video','notification','podcast'",
                )
                db.execute(sql)
                db.execute(f"INSERT INTO {name}_podcast SELECT * FROM {name}")
                db.execute(f"DROP TABLE {name}")
                db.execute(f"ALTER TABLE {name}_podcast RENAME TO {name}")
            if "media_public" not in columns:
                db.execute("ALTER TABLE config_sources ADD COLUMN media_public INTEGER "
                           "NOT NULL DEFAULT 0 CHECK (media_public IN (0,1))")

    def _upgrade_reader(self, db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(config_state)")}
        if "reader_version" in columns:
            return
        # Back up the authoritative DB, including content and committed WAL pages,
        # before changing either schema or configuration. Never reopen cold YAML.
        Database._backup(db, self.database.path, ".pre-reader-config.bak")
        with db:
            db.execute("BEGIN IMMEDIATE")
            # Another repository may have completed the same upgrade meanwhile.
            if any(row["name"] == "reader_version" for row in db.execute(
                "PRAGMA table_info(config_state)"
            )):
                return
            db.execute("ALTER TABLE config_state ADD COLUMN reader_version INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE config_workflows ADD COLUMN view TEXT NOT NULL DEFAULT 'article'")
            db.execute("ALTER TABLE config_workflows ADD COLUMN kind TEXT NOT NULL DEFAULT 'aggregation'")
            db.execute("ALTER TABLE config_sources ADD COLUMN full_text_mode TEXT")
            db.execute("ALTER TABLE config_sources ADD COLUMN full_text_evidence_json TEXT")
            db.execute("ALTER TABLE config_sources ADD COLUMN media_public INTEGER NOT NULL "
                       "DEFAULT 0 CHECK (media_public IN (0,1))")
            # No workflow foreign key: deleting an aggregation leaves an invalid
            # subscription visible until the owner explicitly removes it.
            db.execute("""CREATE TABLE config_subscriptions (
                id TEXT PRIMARY KEY,
                position INTEGER NOT NULL,
                workflow_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                view TEXT NOT NULL CHECK (view IN ('article','social','picture','video','notification')),
                enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
                kind TEXT NOT NULL CHECK (kind IN ('aggregation','direct')),
                version INTEGER NOT NULL,
                fields_json TEXT NOT NULL
            )""")
            row = db.execute("SELECT revision FROM config_state WHERE id=1").fetchone()
            if row is not None:
                data = self._data(db)
                data = migrate_reader_subscriptions(data) or data
                settings = validate_config(data)
                revision = row["revision"] + 1
                self._replace(db, data, settings, revision)
                db.execute("UPDATE config_state SET revision=?, reader_version=1 WHERE id=1",
                           (revision,))

    def initialize(
        self, config_file: ConfigFile, seed: Config | None = None
    ) -> tuple[ConfigDocument, Config]:
        """Import once, without ever rewriting the original YAML.

        The marker and all rows commit together. A failed import leaves the file
        and content tables available to the explicit file-backend rollback path.
        A populated DB never even opens the YAML on subsequent startups.
        """
        if self.revision() is not None:
            return self.load()
        if seed is None:
            original = config_file.read()
            raw = read_yaml(original.text)
            migrated = migrate_v1(raw, os.getenv("CPA_BASE_URL"))
            if migrated is None:
                migrated = migrate_ai_configs(raw, os.getenv("CPA_BASE_URL"))
            full_text = migrate_full_text(migrated if migrated is not None else raw)
            if full_text is not None:
                migrated = full_text
            data = migrated if migrated is not None else raw
            data = migrate_reader_subscriptions(data) or data
            settings = validate_config(data)
            source_path = (
                config_file.destination if config_file.destination.exists() else config_file.seed
            )
            # The seed can be a read-only Docker mount. Keep its private copy
            # with the DB in the writable state directory, not beside the mount.
            backup = self.database.path.parent / (
                f"{source_path.name}.{original.etag[1:13]}.pre-config-db.bak"
            )
            if not backup.exists():
                ConfigFile._write(backup, original.text.encode(), preserve_mode=False)
        else:
            # Explicit in-memory fixtures use the same repository without a YAML dependency.
            settings = validate_config(seed.model_dump(mode="json"))
            data = settings.model_dump(mode="json")
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT revision FROM config_state WHERE id=1").fetchone() is None:
                if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in (
                    "config_workflows", "config_sources", "config_ai_providers",
                )):
                    raise InvalidConfig(["数据库配置缺少版本，请先恢复备份"])
                self._replace(db, data, settings, 1)
                defaults = data.get("ai", {}).get("reader_defaults")
                db.execute(
                    "INSERT INTO config_state(id, revision, reader_version, reader_ai_json) "
                    "VALUES(1,1,1,?)", (_json(defaults) if defaults is not None else None,),
                )
                if "auth" in data:
                    db.execute("UPDATE config_state SET auth_json=? WHERE id=1", (_json(data["auth"]),))
        return self.load()

    def revision(self) -> int | None:
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT revision FROM config_state WHERE id=1").fetchone()
            return row["revision"] if row else None

    @staticmethod
    def _data(db: sqlite3.Connection) -> dict:
        # Read-only exports must also accept the deployed T-69 schema, without
        # constructing a repository or triggering migrations.
        reader_schema = any(row["name"] == "reader_version" for row in db.execute(
            "PRAGMA table_info(config_state)"
        ))
        providers = []
        for row in db.execute("SELECT * FROM config_ai_providers ORDER BY position, id"):
            providers.append(_projection(row, {
                "id": row["id"], "name": row["name"], "source": row["source"],
                "builtin_id": row["builtin_id"], "api_base": row["api_base"],
                "protocol": row["protocol"], "models": json.loads(row["models_json"]),
                "legacy_api_key_env": row["legacy_api_key_env"], "legacy_id": row["legacy_id"],
            }, AIProvider))
        workflows = []
        for row in db.execute("SELECT * FROM config_workflows ORDER BY position, id"):
            sources = []
            for source in db.execute(
                "SELECT * FROM config_sources WHERE workflow_id=? ORDER BY position, source_key",
                (row["id"],),
            ):
                sources.append(_projection(source, {
                    "id": source["id"], "url": source["url"], "label": source["label"],
                    "view": source["view"], "full_text": source["full_text"],
                    "full_text_mode": (source["full_text_mode"] if reader_schema else None) or (
                        "auto" if source["full_text"] == "auto" else None
                    ),
                    "full_text_evidence": json.loads(source["full_text_evidence_json"])
                    if reader_schema and source["full_text_evidence_json"] else None,
                    "pubdate_offset_hours": source["pubdate_offset_hours"],
                    "enabled": bool(source["enabled"]),
                    "media_public": bool(source["media_public"])
                    if "media_public" in source.keys() else False,
                }, SourceConfig))
            workflows.append(_projection(row, {
                "id": row["id"], "title": row["title"], "sources": sources,
                "interval": row["interval"], "actions": json.loads(row["actions_json"]),
                "keep_latest": row["keep_latest"],
                "source_title_prefix": bool(row["source_title_prefix"]),
                "token_env": row["token_env"], "enabled": bool(row["enabled"]),
                "view": row["view"] if reader_schema else "article",
                "kind": row["kind"] if reader_schema else "aggregation",
            }, WorkflowConfig))
        data = {"ai": {"providers": providers}, "workflows": workflows}
        if any(row["name"] == "reader_ai_json" for row in db.execute(
            "PRAGMA table_info(config_state)"
        )):
            row = db.execute("SELECT reader_ai_json FROM config_state WHERE id=1").fetchone()
            if row and row["reader_ai_json"] is not None:
                data["ai"]["reader_defaults"] = json.loads(row["reader_ai_json"])
        if any(row["name"] == "auth_json" for row in db.execute("PRAGMA table_info(config_state)")):
            auth = db.execute("SELECT auth_json FROM config_state WHERE id=1").fetchone()
            if auth and auth["auth_json"] is not None:
                data["auth"] = json.loads(auth["auth_json"])
        reader = db.execute("SELECT reader_version FROM config_state WHERE id=1").fetchone() if reader_schema else None
        if reader and reader["reader_version"]:
            data["subscriptions"] = [_projection(row, {
                "id": row["id"], "workflow_id": row["workflow_id"], "title": row["title"],
                "view": row["view"], "enabled": bool(row["enabled"]), "kind": row["kind"],
            }, SubscriptionConfig) for row in db.execute(
                "SELECT * FROM config_subscriptions ORDER BY position, id"
            )]
        return data

    def read(self) -> ConfigDocument:
        with closing(self.database.connect()) as db, db:
            # One read transaction prevents a mixed-revision multi-table export.
            db.execute("BEGIN")
            row = db.execute("SELECT revision FROM config_state WHERE id=1").fetchone()
            if row is None:
                raise InvalidConfig(["数据库配置尚未初始化"])
            data = self._data(db)
            return ConfigDocument(dump_yaml(data), revision=row["revision"])

    def load(self) -> tuple[ConfigDocument, Config]:
        document = self.read()
        return document, validate_config(read_yaml(document.text))

    def save(self, document: ConfigDocument, expected_etag: str) -> ConfigDocument:
        data = read_yaml(document.text)
        settings = validate_config(data)
        # Older API clients may omit the newly introduced subscription list.
        # Preserve the current list, including an explicit empty list, on PUT.
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM config_state WHERE id=1").fetchone()
            if row is None or ConfigDocument("", revision=row["revision"]).etag != expected_etag:
                raise StaleConfig()
            current_revision = row["revision"]
            current_data = self._data(db)
            if "auth" in current_data and "auth" not in data:
                raise InvalidConfig(["auth_config_missing · 请重新读取配置后保存"])
            if "subscriptions" not in data:
                data["subscriptions"] = current_data.get("subscriptions", [])
                settings = validate_config(data)
            # A no-op PUT is idempotent and does not create a new row version.
            # This also keeps retrying an apply failure from manufacturing revisions.
            if current_data != data:
                revision = current_revision + 1
                self._replace(db, data, settings, revision)
                db.execute("UPDATE config_state SET revision=? WHERE id=1", (revision,))
            else:
                revision = current_revision
            # Return the committed projection/revision without a later read that
            # could observe another writer or fail after a successful save.
            saved = ConfigDocument(dump_yaml(self._data(db)), revision=revision)
        return saved

    def export_yaml(self) -> str:
        return self.read().text

    @staticmethod
    def _replace(db: sqlite3.Connection, data: dict, settings: Config, revision: int) -> None:
        defaults = data.get("ai", {}).get("reader_defaults")
        db.execute("UPDATE config_state SET reader_ai_json=? WHERE id=1",
                   (_json(defaults) if defaults is not None else None,))
        if "auth" in data:
            # The initial config_state row is inserted after this method returns.
            db.execute("UPDATE config_state SET auth_json=? WHERE id=1", (_json(data["auth"]),))
        db.execute("DELETE FROM config_subscriptions")
        db.execute("DELETE FROM config_sources")
        db.execute("DELETE FROM config_workflows")
        db.execute("DELETE FROM config_ai_providers")
        for position, provider in enumerate(settings.ai.providers):
            raw = data.get("ai", {}).get("providers", [])[position]
            db.execute(
                "INSERT INTO config_ai_providers "
                "(id, position, name, source, builtin_id, api_base, protocol, models_json, "
                "secret_name, legacy_api_key_env, legacy_id, version, fields_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (provider.id, position, provider.name, provider.source, provider.builtin_id,
                 raw.get("api_base", str(provider.api_base) if provider.api_base else None),
                 provider.protocol, _json(raw.get("models", [])), provider.secret_name,
                 provider.legacy_api_key_env, provider.legacy_id, revision, _json(list(raw))),
            )
        for position, workflow in enumerate(settings.workflows):
            raw = data["workflows"][position]
            db.execute(
                "INSERT INTO config_workflows "
                "(id, position, title, interval, keep_latest, actions_json, source_title_prefix, "
                "token_env, enabled, version, fields_json, view, kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (workflow.id, position, workflow.title, workflow.interval, workflow.keep_latest,
                 _json(raw.get("actions", [])), int(workflow.source_title_prefix),
                 raw.get("token_env", workflow.token_env), int(workflow.enabled), revision,
                 _json(list(raw)), workflow.view, workflow.kind),
            )
            for source_position, source in enumerate(workflow.sources):
                raw_source = raw["sources"][source_position]
                db.execute(
                    "INSERT INTO config_sources "
                    "(workflow_id, source_key, position, id, url, label, view, full_text, "
                    "pubdate_offset_hours, enabled, version, fields_json, full_text_mode, "
                    "full_text_evidence_json, media_public) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (workflow.id, source.key, source_position, source.id,
                     raw_source.get("url", str(source.url)), source.label, source.view,
                     source.full_text.value, source.pubdate_offset_hours,
                     int(source.enabled), revision, _json(list(raw_source)), source.full_text_mode,
                     _json(source.full_text_evidence) if source.full_text_evidence is not None else None,
                     int(source.media_public)),
                )
        for position, subscription in enumerate(settings.subscriptions):
            raw = data.get("subscriptions", [])[position]
            db.execute(
                "INSERT INTO config_subscriptions "
                "(id, position, workflow_id, title, view, enabled, kind, version, fields_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (subscription.id, position, subscription.workflow_id, subscription.title,
                 subscription.view, int(subscription.enabled), subscription.kind,
                 revision, _json(list(raw))),
            )
