import json
import os
import sqlite3
import tempfile
import time
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from .ai_runtime import schema as ai_schema
from .ai_runtime.artifacts import save_preprocess_artifacts
from .config import ActionStep
from .github_images import normalize_github_images
from .items import Artifact, Item
from .legacy_content import recover_inline_artifacts
from .publication import PUBLICATION_COLUMNS, as_utc, clamp_publication, shift_publication

PLAN = TypeAdapter(list[ActionStep])
ARTIFACTS = TypeAdapter(list[Artifact])
RUN_RETENTION = 200


@dataclass(frozen=True)
class Pending:
    row_id: int
    item: Item
    plan: list[ActionStep]
    full_text: bool
    next_action: int
    inflight: bool
    source_key: str | None


@dataclass(frozen=True)
class FeedEntry:
    item: Item
    source_key: str | None
    feed_title: str | None
    # Keep ingestion metadata alongside the item so rendering can heal an
    # undated entry without rewriting its stored Item payload. ``sort_date``
    # remains a compatibility fallback for rows created before fetched_at was
    # recorded.
    fetched_at: datetime | None = None
    sort_date: datetime | None = None


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            has_existing_tables = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            if ai_schema.migration_pending(db) and has_existing_tables:
                # Take the original snapshot before even the older schema/data
                # upgrades run. SQLite's backup API includes committed WAL pages.
                self._backup(db, path, ai_schema.BACKUP_SUFFIX)
            if ai_schema.limits_migration_pending(db) and has_existing_tables:
                self._backup(db, path, ai_schema.LIMITS_BACKUP_SUFFIX)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(action_runs)")}
            migrate = bool(columns) and "run_id" not in columns
            add_artifacts = bool(columns) and "artifacts" not in columns
            entry_columns = {row["name"] for row in db.execute("PRAGMA table_info(entries)")}
            source_columns = {row["name"] for row in db.execute("PRAGMA table_info(source_state)")}
            add_source_key = bool(entry_columns) and "source_key" not in entry_columns
            add_feed_title = bool(source_columns) and "feed_title" not in source_columns
            add_feed_image = bool(source_columns) and "feed_image_url" not in source_columns
            add_full_text_status = bool(source_columns) and "full_text_status" not in source_columns
            add_audio_version = bool(source_columns) and "audio_version" not in source_columns
            add_publication = set(PUBLICATION_COLUMNS) - entry_columns if entry_columns else set()
            if migrate:
                self._backup(db, path, ".pre-runs.bak")
            if add_source_key or add_feed_title:
                self._backup(db, path, ".pre-source-labels.bak")
            if add_artifacts:
                self._backup(db, path, ".pre-artifacts.bak")
            if add_publication:
                self._backup(db, path, ".pre-publication-times.bak")
            if add_full_text_status:
                self._backup(db, path, ".pre-full-text-status.bak")
            if add_audio_version:
                self._backup(db, path, ".pre-audio-metadata.bak")
            if add_feed_image:
                self._backup(db, path, ".pre-source-images.bak")
            db.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS source_state (
                    workflow_id TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    etag TEXT,
                    last_modified TEXT,
                    feed_title TEXT,
                    feed_image_url TEXT,
                    full_text_status TEXT,
                    audio_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (workflow_id, source_key)
                );
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    guid TEXT NOT NULL,
                    source_key TEXT,
                    fetched_at REAL,
                    original_published TEXT,
                    pubdate_offset_hours REAL NOT NULL DEFAULT 0,
                    item TEXT NOT NULL,
                    sort_date REAL NOT NULL,
                    state TEXT NOT NULL,
                    plan TEXT NOT NULL,
                    full_text INTEGER NOT NULL,
                    next_action INTEGER NOT NULL DEFAULT 0,
                    inflight INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (workflow_id, guid)
                );
                CREATE INDEX IF NOT EXISTS entries_output
                    ON entries(workflow_id, state, sort_date DESC, id DESC);
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    scheduled_at REAL NOT NULL,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    status TEXT NOT NULL DEFAULT 'running',
                    sources TEXT NOT NULL DEFAULT '[]',
                    new_count INTEGER NOT NULL DEFAULT 0,
                    filtered_count INTEGER NOT NULL DEFAULT 0,
                    action_failed_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS runs_workflow
                    ON runs(workflow_id, started_at DESC, run_id DESC);
                CREATE TABLE IF NOT EXISTS run_entries (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    entry_id INTEGER NOT NULL REFERENCES entries(id),
                    title TEXT NOT NULL,
                    link TEXT,
                    state TEXT NOT NULL,
                    PRIMARY KEY (run_id, entry_id)
                );
                CREATE TABLE IF NOT EXISTS action_runs (
                    id INTEGER PRIMARY KEY,
                    entry_id INTEGER NOT NULL REFERENCES entries(id),
                    action_index INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    artifacts TEXT NOT NULL DEFAULT '[]',
                    run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
                    created_at REAL NOT NULL
                );
                """
            )
            if add_audio_version:
                db.execute("ALTER TABLE source_state ADD COLUMN audio_version INTEGER NOT NULL "
                           "DEFAULT 0")
            if migrate:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE action_runs RENAME TO action_runs_legacy;
                    CREATE TABLE action_runs (
                        id INTEGER PRIMARY KEY,
                        entry_id INTEGER NOT NULL REFERENCES entries(id),
                        action_index INTEGER NOT NULL,
                        action TEXT NOT NULL,
                        outcome TEXT NOT NULL,
                        metadata TEXT NOT NULL,
                        artifacts TEXT NOT NULL DEFAULT '[]',
                        run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
                        created_at REAL NOT NULL
                    );
                    INSERT INTO action_runs
                        (entry_id, action_index, action, outcome, metadata, created_at)
                    SELECT entry_id, action_index, action, outcome, metadata,
                        CAST(strftime('%s', 'now') AS REAL) FROM action_runs_legacy;
                    DROP TABLE action_runs_legacy;
                    COMMIT;
                """)
            elif add_artifacts:
                db.execute("ALTER TABLE action_runs ADD COLUMN artifacts TEXT NOT NULL DEFAULT '[]'")
            db.execute("CREATE INDEX IF NOT EXISTS action_runs_run ON action_runs(run_id, id)")
            if (add_source_key or add_feed_title or add_feed_image
                    or add_publication or add_full_text_status):
                db.execute("BEGIN IMMEDIATE")
                if add_source_key:
                    db.execute("ALTER TABLE entries ADD COLUMN source_key TEXT")
                if add_feed_title:
                    db.execute("ALTER TABLE source_state ADD COLUMN feed_title TEXT")
                if add_feed_image:
                    db.execute("ALTER TABLE source_state ADD COLUMN feed_image_url TEXT")
                if add_full_text_status:
                    db.execute("ALTER TABLE source_state ADD COLUMN full_text_status TEXT")
                for column, definition in PUBLICATION_COLUMNS.items():
                    if column in add_publication:
                        db.execute(f"ALTER TABLE entries ADD COLUMN {column} {definition}")
        # Schema upgrades must commit before backing up this data migration.
        self._migrate_translation_lead()
        self._migrate_inline_artifacts()
        self._migrate_github_images()
        with closing(self.connect()) as db:
            ai_schema.migrate(db)
            ai_schema.migrate_limits(db)

    def _migrate_github_images(self) -> None:
        with closing(self.connect()) as db, db:
            updates = []
            for table, column in (("entries", "item"), ("action_runs", "artifacts")):
                for row in db.execute(
                    f"SELECT id, {column} FROM {table} "
                    f"WHERE instr(lower({column}), 'private-user-images.githubusercontent.com')>0"
                ):
                    payload = json.loads(row[column])
                    previous = json.dumps(payload, ensure_ascii=False)
                    if table == "entries":
                        for field in ("content", "summary"):
                            payload[field] = normalize_github_images(payload[field])
                        artifacts = payload.get("artifacts", [])
                    else:
                        artifacts = payload
                    for artifact in artifacts:
                        if artifact["format"] == "html":
                            artifact["body"] = normalize_github_images(artifact["body"])
                    updated = json.dumps(payload, ensure_ascii=False)
                    if updated != previous:
                        updates.append((table, column, row["id"], updated))
            if not updates:
                return
            self._backup(db, self.path, ".pre-github-images.bak")
            db.execute("BEGIN IMMEDIATE")
            for table, column, row_id, updated in updates:
                db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (updated, row_id))

    def _migrate_inline_artifacts(self) -> None:
        # Require persisted action evidence as well as the old HTML envelope.
        # Never infer translated prose from its language or rewrite source HTML.
        with closing(self.connect()) as db, db:
            updates = []
            for row in db.execute("""
                SELECT id, item FROM entries
                WHERE state='published'
                  AND COALESCE(json_array_length(item, '$.artifacts'), 0)=0
                  AND instr(json_extract(item, '$.content'),
                            '<p><strong>AI 摘要</strong></p>')=1
            """):
                actions = db.execute(
                    "SELECT id, action_index, action, outcome, metadata FROM action_runs "
                    "WHERE entry_id=? ORDER BY action_index, id", (row["id"],),
                ).fetchall()
                if len(actions) < 2:
                    continue
                summary, translation = actions[-2:]
                if (
                    summary["action"] != "ai_summary" or summary["outcome"] != "completed"
                    or translation["action"] != "ai_translate"
                    or translation["outcome"] != "completed"
                    or translation["action_index"] != summary["action_index"] + 1
                    or json.loads(translation["metadata"]).get("mode") != "bilingual"
                ):
                    continue
                item = recover_inline_artifacts(
                    Item.model_validate_json(row["item"]),
                    summary["action_index"], translation["action_index"],
                )
                if item is not None:
                    updates.append((row["id"], item, summary["id"], translation["id"]))
            if not updates:
                return
            self._backup(db, self.path, ".pre-inline-artifacts.bak")
            db.execute("BEGIN IMMEDIATE")
            for entry_id, item, summary_id, translation_id in updates:
                db.execute("UPDATE entries SET item=? WHERE id=?", (item.model_dump_json(), entry_id))
                for audit_id, artifact in zip(
                    (summary_id, translation_id), item.artifacts, strict=True,
                ):
                    db.execute(
                        "UPDATE action_runs SET artifacts=? WHERE id=?",
                        (ARTIFACTS.dump_json([artifact]).decode(), audit_id),
                    )

    def _migrate_translation_lead(self) -> None:
        # The old position is the migration predicate: subsequent startups do
        # not rewrite rows or backups. Keep checkpoints and action audits aligned.
        targets = []
        for table, column, path in (
            ("entries", "item", "$.artifacts"),
            ("action_runs", "artifacts", "$"),
        ):
            query = f"""
                SELECT id, {column} FROM {table}
                WHERE EXISTS (
                    SELECT 1 FROM json_each({column}, '{path}')
                    WHERE json_extract(value, '$.kind') = 'translation'
                      AND json_extract(value, '$.position') = 'trail'
                )
            """
            targets.append((table, column, query))
        with closing(self.connect()) as db, db:
            if not any(db.execute(query + " LIMIT 1").fetchone() for _, _, query in targets):
                return
            self._backup(db, self.path, ".pre-translation-lead.bak")
            db.execute("BEGIN IMMEDIATE")
            for table, column, query in targets:
                for row in db.execute(query).fetchall():
                    payload = json.loads(row[column])
                    artifacts = payload["artifacts"] if column == "item" else payload
                    for artifact in artifacts:
                        if artifact["kind"] == "translation" and artifact["position"] == "trail":
                            artifact["position"] = "lead"
                    db.execute(
                        f"UPDATE {table} SET {column}=? WHERE id=?",
                        (json.dumps(payload, ensure_ascii=False), row["id"]),
                    )

    @staticmethod
    def _backup(db: sqlite3.Connection, path: Path, suffix: str) -> None:
        # Include committed WAL pages and publish only a complete, mode-0600
        # backup. Never replace the original on an idempotent startup.
        backup = path.with_name(path.name + suffix)
        if backup.exists():
            return
        fd, temporary = tempfile.mkstemp(prefix=backup.name + ".", dir=path.parent)
        os.close(fd)
        try:
            with closing(sqlite3.connect(temporary)) as target:
                db.backup(target)
            try:
                os.link(temporary, backup)
            except FileExistsError:
                pass
        finally:
            Path(temporary).unlink(missing_ok=True)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection


class Store:
    def __init__(self, database: Database, workflow_id: str) -> None:
        self.database = database
        self.workflow_id = workflow_id

    def full_text_status(self, source_key: str) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT full_text_status FROM source_state WHERE workflow_id=? AND source_key=?",
                (self.workflow_id, source_key),
            ).fetchone()
        return json.loads(row["full_text_status"]) if row and row["full_text_status"] else None

    def save_full_text_status(self, source_key: str, status: dict) -> None:
        # Update only after ingestion: creating a state row here would mark a
        # brand-new source initialized and accidentally run its existing items.
        with closing(self.database.connect()) as db, db:
            db.execute(
                "UPDATE source_state SET full_text_status=? WHERE workflow_id=? AND source_key=?",
                (json.dumps(status, ensure_ascii=False), self.workflow_id, source_key),
            )

    def validators(self, source_key: str) -> dict[str, str]:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT etag, last_modified, audio_version FROM source_state "
                "WHERE workflow_id=? AND source_key=?",
                (self.workflow_id, source_key),
            ).fetchone()
        if row is None:
            return {}
        return {
            header: row[column]
            for header, column in (
                ("If-None-Match", "etag"),
                ("If-Modified-Since", "last_modified"),
            )
            if row[column]
        }

    def needs_audio_refresh(self, source_key: str) -> bool:
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT audio_version FROM source_state "
                             "WHERE workflow_id=? AND source_key=?",
                             (self.workflow_id, source_key)).fetchone()
        return row is not None and not row["audio_version"]

    def ingest(
        self,
        source_key: str,
        items: list[Item],
        headers: Mapping[str, str],
        plan: list[ActionStep],
        *,
        full_text: bool = False,
        run_id: str | None = None,
        feed_title: str | None = None,
        feed_image_url: str | None = None,
        fetched_at: datetime | None = None,
        pubdate_offset_hours: float = 0,
    ) -> int:
        plan_json = PLAN.dump_json(plan).decode()
        now = as_utc(fetched_at or datetime.now(UTC))
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            initialized = db.execute(
                "SELECT 1 FROM source_state WHERE workflow_id=? AND source_key=?",
                (self.workflow_id, source_key),
            ).fetchone()
            state = "pending" if initialized else "published"
            inserted = 0
            for item in reversed(items):
                # Parsing has already applied the configured offset. Retain the
                # upstream date before clamping so backfills can recompute it.
                original = shift_publication(item.published, -pubdate_offset_hours)
                item = item.model_copy(update={"published": clamp_publication(item.published, now)})
                result = db.execute(
                    """
                INSERT INTO entries
                    (workflow_id, guid, item, sort_date, state, plan, full_text, source_key,
                     fetched_at, original_published, pubdate_offset_hours)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id, guid) DO NOTHING
                """,
                    (
                        self.workflow_id,
                        item.guid,
                        item.model_dump_json(),
                        (item.published or now).timestamp(),
                        state,
                        plan_json,
                        full_text,
                        source_key,
                        now.timestamp(),
                        original.isoformat() if original is not None else None,
                        pubdate_offset_hours,
                    ),
                )
                if result.rowcount:
                    inserted += 1
                    if run_id:
                        self._record_entry(db, run_id, result.lastrowid, item, state)
                else:
                    if item.audio or item.podcast:
                        db.execute(
                            "UPDATE entries SET item=json_set(item, '$.audio', json(?), "
                            "'$.podcast', json(?)) WHERE workflow_id=? AND guid=?",
                            (json.dumps([a.model_dump() for a in item.audio]),
                             item.podcast.model_dump_json() if item.podcast else 'null',
                             self.workflow_id, item.guid),
                        )
                    # An ordinary refetch can safely attribute a legacy entry by
                    # its existing, source-scoped GUID, without reprocessing it.
                    db.execute(
                        "UPDATE entries SET source_key=? "
                        "WHERE workflow_id=? AND guid=? AND source_key IS NULL",
                        (source_key, self.workflow_id, item.guid),
                    )
                    for field, metadata in (("video", item.video), ("enclosures", item.enclosures)):
                        if metadata:
                            payload = item.model_dump(mode="json")[field]
                            db.execute(
                                "UPDATE entries SET item=json_set(item, ?, json(?)) "
                                "WHERE workflow_id=? AND guid=? AND source_key=? "
                                "AND (json_extract(item, ?) IS NULL OR json_extract(item, ?)='[]')",
                                (f"$.{field}", json.dumps(payload), self.workflow_id, item.guid,
                                 source_key, f"$.{field}", f"$.{field}"),
                            )
            if run_id:
                db.execute(
                    "UPDATE runs SET new_count=new_count+? WHERE run_id=?", (inserted, run_id)
                )
            db.execute(
                """
                INSERT INTO source_state
                    (workflow_id, source_key, etag, last_modified, feed_title,
                     feed_image_url, audio_version)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(workflow_id, source_key) DO UPDATE SET
                    etag = excluded.etag, last_modified = excluded.last_modified,
                    feed_title = COALESCE(excluded.feed_title, source_state.feed_title),
                    feed_image_url = excluded.feed_image_url,
                    audio_version = 1
                """,
                (
                    self.workflow_id, source_key, headers.get("etag"),
                    headers.get("last-modified"), feed_title, feed_image_url,
                ),
            )

        return inserted

    @staticmethod
    def _record_entry(db, run_id, row_id, item, state):
        db.execute(
            "INSERT INTO run_entries VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(run_id, entry_id) DO UPDATE SET "
            "title=excluded.title, link=excluded.link, state=excluded.state",
            (run_id, row_id, item.title, item.link, state),
        )

    def record_pending(self, run_id: str, entry: Pending) -> None:
        with closing(self.database.connect()) as db, db:
            self._record_entry(db, run_id, entry.row_id, entry.item, "pending")

    def pending(self) -> list[Pending]:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT id, item, plan, full_text, next_action, inflight, source_key "
                "FROM entries WHERE workflow_id=? AND state='pending' ORDER BY id",
                (self.workflow_id,),
            ).fetchall()
        return [
            Pending(
                row["id"],
                Item.model_validate_json(row["item"]),
                PLAN.validate_json(row["plan"]),
                bool(row["full_text"]),
                row["next_action"],
                bool(row["inflight"]),
                row["source_key"],
            )
            for row in rows
        ]

    def begin_action(self, row_id: int) -> None:
        with closing(self.database.connect()) as db, db:
            db.execute(
                "UPDATE entries SET inflight=1 WHERE workflow_id=? AND id=?",
                (self.workflow_id, row_id),
            )

    def finish_action(
        self,
        row_id: int,
        index: int,
        name: str,
        item: Item,
        outcome: str,
        metadata: dict[str, Any],
        *,
        dropped: bool = False,
        run_id: str | None = None,
        artifacts: list[Artifact] | None = None,
    ) -> None:
        with closing(self.database.connect()) as db, db:
            entry = db.execute(
                """
                UPDATE entries SET item=?, next_action=?, inflight=0, state=?
                WHERE workflow_id=? AND id=?
                """,
                (
                    item.model_dump_json(),
                    index + 1,
                    "dropped" if dropped else "pending",
                    self.workflow_id,
                    row_id,
                ),
            )
            if entry.rowcount:
                created_at = time.time()
                db.execute(
                    "INSERT INTO action_runs "
                    "(entry_id, action_index, action, outcome, metadata, artifacts, run_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row_id, index, name, outcome, json.dumps(metadata),
                        ARTIFACTS.dump_json(artifacts or []).decode(), run_id, created_at,
                    ),
                )
                if outcome == "completed" and artifacts:
                    saved = db.execute(
                        "SELECT guid,plan FROM entries WHERE id=?", (row_id,),
                    ).fetchone()
                    plan = json.loads(saved["plan"])
                    step = plan[index] if 0 <= index < len(plan) else {}
                    save_preprocess_artifacts(
                        db, feed_id=self.workflow_id, guid=saved["guid"], action_index=index,
                        action=name, params=step.get("params", {}), metadata=metadata,
                        artifacts=artifacts, created_at=created_at,
                    )

                if run_id:
                    self._record_entry(
                        db, run_id, row_id, item, "dropped" if dropped else "pending"
                    )

    def publish(self, row_id: int) -> None:
        with closing(self.database.connect()) as db, db:
            db.execute(
                "UPDATE entries SET state='published' WHERE workflow_id=? AND id=?",
                (self.workflow_id, row_id),
            )

    def latest(self, limit: int) -> list[Item]:
        return [entry.item for entry in self.latest_entries(limit)]

    def published_item(self, guid: str) -> Item | None:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT item FROM entries WHERE workflow_id=? AND guid=? AND state='published'",
                (self.workflow_id, guid),
            ).fetchone()
        return Item.model_validate_json(row["item"]) if row else None

    def source_titles(self) -> dict[str, str]:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT source_key, feed_title FROM source_state WHERE workflow_id=?",
                (self.workflow_id,),
            ).fetchall()
        return {row["source_key"]: row["feed_title"] for row in rows if row["feed_title"]}

    def source_images(self) -> dict[str, str]:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT source_key, feed_image_url FROM source_state WHERE workflow_id=?",
                (self.workflow_id,),
            ).fetchall()
        return {row["source_key"]: row["feed_image_url"] for row in rows if row["feed_image_url"]}

    def initialized(self) -> bool:
        with closing(self.database.connect()) as db:
            return db.execute(
                "SELECT 1 FROM source_state WHERE workflow_id=? LIMIT 1", (self.workflow_id,),
            ).fetchone() is not None

    def latest_entries(
        self, limit: int, source_keys: set[str] | None = None,
    ) -> list[FeedEntry]:
        """Optionally apply current membership before the display limit; keep NULL provenance."""
        with closing(self.database.connect()) as db:
            source_filter = ""
            parameters: list = [self.workflow_id]
            if source_keys is not None:
                source_filter = " AND (e.source_key IS NULL"
                if source_keys:
                    source_filter += " OR e.source_key IN (" + ",".join(
                        "?" for _ in source_keys
                    ) + ")"
                source_filter += ")"
                parameters.extend(sorted(source_keys))
            parameters.append(limit)
            rows = db.execute(
                "SELECT e.item, e.source_key, s.feed_title, e.fetched_at, e.sort_date "
                "FROM entries e "
                "LEFT JOIN source_state s "
                "ON s.workflow_id=e.workflow_id AND s.source_key=e.source_key "
                "WHERE e.workflow_id=? AND e.state='published'" + source_filter + " "
                "ORDER BY e.sort_date DESC, e.id DESC LIMIT ?",
                parameters,
            ).fetchall()
        return [
            FeedEntry(
                Item.model_validate_json(row["item"]),
                row["source_key"],
                row["feed_title"],
                datetime.fromtimestamp(row["fetched_at"], UTC)
                if row["fetched_at"] is not None else None,
                datetime.fromtimestamp(row["sort_date"], UTC)
                if row["sort_date"] is not None else None,
            )
            for row in rows
        ]

    def start_run(self, run_id: str, scheduled_at: float) -> None:
        with closing(self.database.connect()) as db, db:
            db.execute(
                "INSERT INTO runs(run_id, workflow_id, scheduled_at, started_at) VALUES(?,?,?,?)",
                (run_id, self.workflow_id, scheduled_at, time.time()),
            )
            self._prune(db)

    def finish_run(self, run_id: str, sources: list[dict], error: str | None = None) -> None:
        with closing(self.database.connect()) as db, db:
            counts = db.execute(
                "SELECT COALESCE(SUM(outcome='dropped'),0), "
                "COALESCE(SUM(outcome IN ('failed','interrupted')),0) "
                "FROM action_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            failures = sum(bool(source.get("error")) for source in sources)
            status = (
                "error"
                if error or (sources and failures == len(sources))
                else "partial"
                if failures or counts[1]
                else "ok"
            )
            db.execute(
                "UPDATE runs SET finished_at=?, status=?, sources=?, filtered_count=?, "
                "action_failed_count=?, error=? WHERE run_id=? AND workflow_id=?",
                (
                    time.time(),
                    status,
                    json.dumps(sources),
                    *counts,
                    error,
                    run_id,
                    self.workflow_id,
                ),
            )
            db.execute(
                "UPDATE run_entries SET state='published' WHERE run_id=? AND state='pending' "
                "AND entry_id IN (SELECT id FROM entries WHERE state='published')",
                (run_id,),
            )
            self._prune(db)

    def _prune(self, db) -> None:
        db.execute(
            "DELETE FROM runs WHERE run_id IN (SELECT run_id FROM runs WHERE workflow_id=? "
            "ORDER BY started_at DESC, run_id DESC LIMIT -1 OFFSET ?)",
            (self.workflow_id, RUN_RETENTION),
        )
        # Historical audits predate run IDs. Bound these independently, too.
        db.execute(
            "DELETE FROM action_runs WHERE id IN (SELECT a.id FROM action_runs a "
            "JOIN entries e ON e.id=a.entry_id WHERE e.workflow_id=? AND a.run_id IS NULL "
            "ORDER BY a.created_at DESC,a.id DESC LIMIT -1 OFFSET ?)",
            (self.workflow_id, RUN_RETENTION),
        )

    @staticmethod
    def _run_data(row) -> dict:
        data = dict(row)
        data["sources"] = json.loads(data["sources"])
        return data

    def runs(self, limit: int = 20, offset: int = 0) -> dict:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE workflow_id=? "
                "ORDER BY started_at DESC,run_id DESC LIMIT ? OFFSET ?",
                (self.workflow_id, limit, offset),
            ).fetchall()
            total = db.execute(
                "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (self.workflow_id,)
            ).fetchone()[0]
        return {
            "runs": [self._run_data(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def run_detail(self, run_id: str) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT * FROM runs WHERE workflow_id=? AND run_id=?", (self.workflow_id, run_id)
            ).fetchone()
            if row is None:
                return None
            entries = db.execute(
                "SELECT entry_id,title,link,state FROM run_entries WHERE run_id=? ORDER BY entry_id",
                (run_id,),
            ).fetchall()
            actions = db.execute(
                "SELECT entry_id,action_index,action,outcome,metadata,artifacts,created_at "
                "FROM action_runs WHERE run_id=? ORDER BY entry_id,action_index,id",
                (run_id,),
            ).fetchall()
        by_entry = {entry["entry_id"]: {**dict(entry), "actions": []} for entry in entries}
        for action in actions:
            data = dict(action)
            data["metadata"] = json.loads(data["metadata"])
            data["artifacts"] = json.loads(data["artifacts"])
            by_entry[data["entry_id"]]["actions"].append(data)
        return {**self._run_data(row), "items": list(by_entry.values())}
