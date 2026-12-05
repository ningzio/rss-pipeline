import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from .config import ActionStep
from .items import Item

PLAN = TypeAdapter(list[ActionStep])


@dataclass(frozen=True)
class Pending:
    row_id: int
    item: Item
    plan: list[ActionStep]
    full_text: bool
    next_action: int
    inflight: bool


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS source_state (
                    workflow_id TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    etag TEXT,
                    last_modified TEXT,
                    PRIMARY KEY (workflow_id, source_key)
                );
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    guid TEXT NOT NULL,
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
                CREATE TABLE IF NOT EXISTS action_runs (
                    entry_id INTEGER NOT NULL REFERENCES entries(id),
                    action_index INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    PRIMARY KEY (entry_id, action_index)
                );
                """
            )

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection


class Store:
    def __init__(self, database: Database, workflow_id: str) -> None:
        self.database = database
        self.workflow_id = workflow_id

    def validators(self, source_key: str) -> dict[str, str]:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT etag, last_modified FROM source_state WHERE workflow_id=? AND source_key=?",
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

    def ingest(
        self,
        source_key: str,
        items: list[Item],
        headers: Mapping[str, str],
        plan: list[ActionStep],
        *,
        full_text: bool = False,
    ) -> None:
        plan_json = PLAN.dump_json(plan).decode()
        now = datetime.now(UTC)
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            initialized = db.execute(
                "SELECT 1 FROM source_state WHERE workflow_id=? AND source_key=?",
                (self.workflow_id, source_key),
            ).fetchone()
            state = "pending" if initialized else "published"
            db.executemany(
                """
                INSERT INTO entries (workflow_id, guid, item, sort_date, state, plan, full_text)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id, guid) DO NOTHING
                """,
                (
                    (
                        self.workflow_id,
                        item.guid,
                        item.model_dump_json(),
                        (item.published or now).timestamp(),
                        state,
                        plan_json,
                        full_text,
                    )
                    for item in reversed(items)
                ),
            )
            db.execute(
                """
                INSERT INTO source_state (workflow_id, source_key, etag, last_modified)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(workflow_id, source_key) DO UPDATE SET
                    etag = excluded.etag, last_modified = excluded.last_modified
                """,
                (self.workflow_id, source_key, headers.get("etag"), headers.get("last-modified")),
            )

    def pending(self) -> list[Pending]:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT id, item, plan, full_text, next_action, inflight "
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
                db.execute(
                    "INSERT INTO action_runs VALUES (?, ?, ?, ?, ?)",
                    (row_id, index, name, outcome, json.dumps(metadata)),
                )

    def publish(self, row_id: int) -> None:
        with closing(self.database.connect()) as db, db:
            db.execute(
                "UPDATE entries SET state='published' WHERE workflow_id=? AND id=?",
                (self.workflow_id, row_id),
            )

    def latest(self, limit: int) -> list[Item]:
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT item FROM entries WHERE workflow_id=? AND state='published' "
                "ORDER BY sort_date DESC, id DESC LIMIT ?",
                (self.workflow_id, limit),
            ).fetchall()
        return [Item.model_validate_json(row["item"]) for row in rows]
