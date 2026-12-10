"""Audio persistence. The temporary library is instance-owner scoped, not a user ID.

T-96 can replace the authentication adapter and add owner keys without changing
the public asset contract. Audio files never live in a public static directory.
"""

import hashlib
import json
import secrets
import time
from contextlib import closing

from .store import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS audio_assets (
    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, guid TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('native','tts')), title TEXT NOT NULL,
    source TEXT NOT NULL, link TEXT NOT NULL, published TEXT, metadata TEXT NOT NULL,
    upstream TEXT, mime TEXT NOT NULL, state TEXT NOT NULL, storage_key TEXT,
    duration REAL, byte_length INTEGER, created_at REAL NOT NULL,
    last_access REAL NOT NULL, protect_until REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS audio_parent ON audio_assets(workflow_id,guid);
CREATE TABLE IF NOT EXISTS audio_jobs (
    id TEXT PRIMARY KEY, asset_id TEXT NOT NULL UNIQUE REFERENCES audio_assets(id),
    text_snapshot TEXT NOT NULL, segments TEXT NOT NULL, ai TEXT NOT NULL,
    state TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
    error TEXT, usage TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL,
    user_id TEXT
);
CREATE TABLE IF NOT EXISTS audio_library (
    asset_id TEXT PRIMARY KEY REFERENCES audio_assets(id), added_at REAL NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audio_progress (
    asset_id TEXT PRIMARY KEY REFERENCES audio_assets(id), position REAL NOT NULL,
    completed INTEGER NOT NULL, version INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audio_queue (
    id INTEGER PRIMARY KEY CHECK(id=1), items TEXT NOT NULL,
    version INTEGER NOT NULL, auto_next INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS podcast_tokens (
    hash TEXT PRIMARY KEY, created_at REAL NOT NULL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS podcast_episodes (
    asset_id TEXT PRIMARY KEY REFERENCES audio_assets(id), released_at REAL NOT NULL,
    retired_at REAL
);
"""


class AudioStore:
    def __init__(self, database: Database):
        self.database = database
        with closing(database.connect()) as db, db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='audio_assets'").fetchone():
                Database._backup(db, database.path, ".pre-audio.bak")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(audio_jobs)")}
            if columns and "user_id" not in columns:
                Database._backup(db, database.path, ".pre-audio-usage.bak")
            db.executescript(SCHEMA)
            if columns and "user_id" not in columns:
                db.execute("ALTER TABLE audio_jobs ADD COLUMN user_id TEXT")
            db.execute("UPDATE audio_jobs SET state='failed',error='interrupted' "
                       "WHERE state IN ('queued','generating','encoding')")

    def asset(self, asset_id: str) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT * FROM audio_assets WHERE id=?", (asset_id,)).fetchone()
        return dict(row) if row else None

    def assets(self) -> list[dict]:
        with closing(self.database.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM audio_assets ORDER BY created_at DESC,id",
            )]

    def source_keys(self, asset_id: str | None = None) -> dict[tuple[str, str], str | None]:
        """Stored provenance for cached parents, including those outside the RSS window."""
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT a.workflow_id, a.guid, e.source_key FROM audio_assets a "
                "JOIN entries e ON e.workflow_id=a.workflow_id AND e.guid=a.guid "
                "WHERE e.state='published'" + (" AND a.id=?" if asset_id else ""),
                (asset_id,) if asset_id else (),
            )
            return {(row["workflow_id"], row["guid"]): row["source_key"] for row in rows}

    def put_asset(self, asset: dict) -> None:
        keys = list(asset)
        with closing(self.database.connect()) as db, db:
            db.execute(
                f"INSERT INTO audio_assets ({','.join(keys)}) "
                f"VALUES ({','.join('?' for _ in keys)}) ON CONFLICT(id) DO NOTHING",
                tuple(asset.values()),
            )

    def update_asset(self, asset_id: str, **values) -> None:
        assert set(values) <= {"upstream", "storage_key", "state", "mime", "duration",
                               "byte_length", "last_access", "protect_until", "metadata"}
        with closing(self.database.connect()) as db, db:
            db.execute(f"UPDATE audio_assets SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), asset_id))

    def job(self, job_id: str) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT * FROM audio_jobs WHERE id=? OR asset_id=?",
                             (job_id, job_id)).fetchone()
        return dict(row) if row else None

    def create_job(self, job: dict) -> None:
        with closing(self.database.connect()) as db, db:
            db.execute("INSERT INTO audio_jobs "
                       "(id,asset_id,text_snapshot,segments,ai,state,user_id,updated_at) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       (*(job.get(key) for key in (
                           "id", "asset_id", "text_snapshot", "segments", "ai", "state", "user_id",
                       )), time.time()))

    def update_job(self, job_id: str, **values):
        assert set(values) <= {"state", "completed", "error", "usage", "user_id"}
        values["updated_at"] = time.time()
        with closing(self.database.connect()) as db, db:
            db.execute(f"UPDATE audio_jobs SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), job_id))

    def library(self) -> dict:
        with closing(self.database.connect()) as db:
            entries = [dict(row) for row in db.execute(
                "SELECT * FROM audio_library ORDER BY added_at DESC,asset_id",
            )]
            progress = {row["asset_id"]: dict(row) for row in db.execute(
                "SELECT * FROM audio_progress",
            )}
            queue = db.execute("SELECT * FROM audio_queue WHERE id=1").fetchone()
            token = db.execute("SELECT created_at FROM podcast_tokens "
                               "WHERE revoked_at IS NULL").fetchone()
        return {"entries": entries, "progress": progress,
                "queue": json.loads(queue["items"]) if queue else [],
                "queue_version": queue["version"] if queue else 0,
                "auto_next": bool(queue["auto_next"]) if queue else True,
                "feed_enabled": bool(token), "feed_created_at": token[0] if token else None}

    def in_library(self, asset_id: str) -> bool:
        with closing(self.database.connect()) as db:
            return bool(db.execute("SELECT 1 FROM audio_library WHERE asset_id=?",
                                   (asset_id,)).fetchone())

    def set_library(self, asset_id: str, present: bool, pinned: bool = False):
        with closing(self.database.connect()) as db, db:
            if present:
                db.execute("INSERT INTO audio_library VALUES(?,?,?) ON CONFLICT(asset_id) "
                           "DO UPDATE SET pinned=excluded.pinned", (asset_id, time.time(), pinned))
            else:
                db.execute("DELETE FROM audio_library WHERE asset_id=?", (asset_id,))
                db.execute("UPDATE audio_assets SET protect_until=? WHERE id=?",
                           (time.time() + 7 * 86400, asset_id))
                queue = db.execute("SELECT items FROM audio_queue WHERE id=1").fetchone()
                if queue and asset_id in (items := json.loads(queue["items"])):
                    db.execute("UPDATE audio_queue SET items=?,version=version+1 WHERE id=1",
                               (json.dumps([item for item in items if item != asset_id]),))

    def save_progress(self, asset_id: str, position: float, completed: bool, version: int) -> bool:
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT version FROM audio_progress WHERE asset_id=?",
                                 (asset_id,)).fetchone()
            if (current[0] if current else 0) != version:
                return False
            db.execute("INSERT INTO audio_progress VALUES(?,?,?,?,?) ON CONFLICT(asset_id) "
                       "DO UPDATE SET position=excluded.position,completed=excluded.completed,"
                       "version=excluded.version,updated_at=excluded.updated_at",
                       (asset_id, position, completed, version + 1, time.time()))
        return True

    def save_queue(self, items: list[str], auto_next: bool, version: int) -> bool:
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT version FROM audio_queue WHERE id=1").fetchone()
            if (current[0] if current else 0) != version:
                return False
            db.execute("INSERT INTO audio_queue VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                       "items=excluded.items,version=excluded.version,auto_next=excluded.auto_next",
                       (json.dumps(items), version + 1, auto_next))
        return True

    def rotate_token(self) -> str:
        token = secrets.token_urlsafe(32)
        with closing(self.database.connect()) as db, db:
            db.execute("UPDATE podcast_tokens SET revoked_at=? WHERE revoked_at IS NULL",
                       (time.time(),))
            db.execute("INSERT INTO podcast_tokens VALUES(?,?,NULL)",
                       (hashlib.sha256(token.encode()).hexdigest(), time.time()))
        return token

    def revoke_token(self):
        with closing(self.database.connect()) as db, db:
            db.execute("UPDATE podcast_tokens SET revoked_at=? WHERE revoked_at IS NULL",
                       (time.time(),))
            db.execute("UPDATE audio_assets SET protect_until=? WHERE id IN "
                       "(SELECT asset_id FROM audio_library)", (time.time() + 7 * 86400,))

    def valid_token(self, token: str) -> bool:
        if len(token) != 43:
            return False
        with closing(self.database.connect()) as db:
            return bool(db.execute("SELECT 1 FROM podcast_tokens WHERE hash=? AND revoked_at IS NULL",
                                   (hashlib.sha256(token.encode()).hexdigest(),)).fetchone())

    def sync_episodes(self):
        """Stable release times and seven-day leases for already fetched XML."""
        now = time.time()
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            enabled = db.execute("SELECT 1 FROM podcast_tokens WHERE revoked_at IS NULL").fetchone()
            entries = db.execute("SELECT l.*, a.storage_key FROM audio_library l "
                                 "JOIN audio_assets a ON a.id=l.asset_id "
                                 "ORDER BY l.added_at DESC,l.asset_id LIMIT 100").fetchall()
            eligible = {row["asset_id"] for row in entries if row["storage_key"]
                        and (row["pinned"] or row["added_at"] >= now - 90 * 86400)} if enabled else set()
            for asset_id in eligible:
                db.execute("INSERT INTO podcast_episodes VALUES(?,?,NULL) ON CONFLICT(asset_id) "
                           "DO UPDATE SET retired_at=NULL", (asset_id, now))
            for row in db.execute("SELECT asset_id FROM podcast_episodes WHERE retired_at IS NULL"):
                if row["asset_id"] not in eligible:
                    db.execute("UPDATE podcast_episodes SET retired_at=? WHERE asset_id=?",
                               (now, row["asset_id"]))
                    db.execute("UPDATE audio_assets SET protect_until=MAX(protect_until,?) WHERE id=?",
                               (now + 7 * 86400, row["asset_id"]))

    def episode(self, asset_id: str) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT * FROM podcast_episodes WHERE asset_id=?",
                             (asset_id,)).fetchone()
        return dict(row) if row else None
