"""Monotone personal read sets, independent of configuration revisions and identity providers."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .auth import NO_STORE, fail, require_reader_subject
from .store import Database

router = APIRouter(prefix="/reader/api/read-state")
MAX_BODY = 262144
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE reader_read_state (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feed_id TEXT NOT NULL,
    guid TEXT NOT NULL,
    first_read_at_server INTEGER NOT NULL,
    change_seq INTEGER NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(user_id, feed_id, guid),
    UNIQUE(user_id, change_seq)
);
CREATE TABLE reader_read_ops (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    op_id TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, device_id, op_id)
);
CREATE TABLE reader_read_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
COMMIT;
"""


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op_id: UUID
    feed_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    guid: str = Field(min_length=1, max_length=2048)
    reason: Literal["open", "scroll_past", "scroll_center", "bulk", "guest_import"]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: UUID
    operations: list[Operation] = Field(min_length=1, max_length=100)


class ReadStateStore:
    def __init__(self, database: Database):
        self.database = database
        with closing(database.connect()) as db, db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reader_read_state'"
            ).fetchone():
                Database._backup(db, database.path, ".pre-read-state.bak")
                db.executescript(_SCHEMA)
            db.execute(
                "INSERT OR IGNORE INTO reader_read_meta VALUES ('cursor_secret', ?)",
                (secrets.token_hex(32),),
            )
            self.secret = (
                db.execute("SELECT value FROM reader_read_meta WHERE key='cursor_secret'")
                .fetchone()[0]
                .encode()
            )

    @staticmethod
    def _watermark(db, user_id):
        return db.execute(
            "SELECT coalesce(max(change_seq), 0) FROM reader_read_state WHERE user_id=?",
            (user_id,),
        ).fetchone()[0]

    def _cursor(self, user_id, after, upper):
        payload = json.dumps([1, user_id, after, upper], separators=(",", ":")).encode()
        signature = hmac.digest(self.secret, payload, "sha256")
        return base64.urlsafe_b64encode(signature + payload).decode().rstrip("=")

    def _decode(self, cursor, user_id):
        try:
            if len(cursor) > 2048:
                raise ValueError
            raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            signature, payload = raw[:32], raw[32:]
            if not hmac.compare_digest(signature, hmac.digest(self.secret, payload, "sha256")):
                raise ValueError
            version, owner, after, upper = json.loads(payload)
            if (
                version != 1
                or owner != user_id
                or type(after) is not int
                or after < 0
                or (upper is not None and (type(upper) is not int or upper < after))
            ):
                raise ValueError
            return after, upper
        except (ValueError, TypeError, UnicodeError):
            fail("cursor_reset_required", 409, "请重新同步已读记录，本机记录会保留")

    def pull(self, user_id, cursor=None, limit=500):
        after, upper = self._decode(cursor, user_id) if cursor else (0, None)
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN")
            watermark = self._watermark(db, user_id)
            if after > watermark or (upper is not None and upper > watermark):
                fail("cursor_reset_required", 409, "请重新同步已读记录")
            upper = watermark if upper is None else upper
            rows = db.execute(
                """SELECT feed_id,guid,change_seq FROM reader_read_state
                WHERE user_id=? AND change_seq>? AND change_seq<=?
                ORDER BY change_seq LIMIT ?""",
                (user_id, after, upper, limit + 1),
            ).fetchall()
            more = len(rows) > limit
            page = rows[:limit]
            end = page[-1]["change_seq"] if more else upper
            return {
                "reads": [{"feed_id": r["feed_id"], "guid": r["guid"]} for r in page],
                "next_cursor": self._cursor(user_id, end, upper if more else None),
                "has_more": more,
                "server_time": datetime.now(UTC).isoformat(),
            }

    def read_keys(self, user_id) -> set[tuple[str, str]]:
        """Return read identities for lightweight reader count aggregation."""
        with closing(self.database.connect()) as db:
            rows = db.execute(
                "SELECT feed_id, guid FROM reader_read_state WHERE user_id=?",
                (user_id,),
            ).fetchall()
        return {(row["feed_id"], row["guid"]) for row in rows}

    def apply(self, user_id, envelope, feeds):
        results = []
        now = int(time.time())
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            watermark = self._watermark(db, user_id)
            for op in envelope.operations:
                op_id = str(op.op_id)
                payload = json.dumps(op.model_dump(mode="json"), sort_keys=True).encode()
                digest = hashlib.sha256(payload).hexdigest()
                old = db.execute(
                    "SELECT payload_hash,result FROM reader_read_ops "
                    "WHERE user_id=? AND device_id=? AND op_id=?",
                    (user_id, str(envelope.device_id), op_id),
                ).fetchone()
                if old:
                    if old["payload_hash"] != digest:
                        error = HTTPException(409, "已读操作内容不一致，请查看同步详情", headers=NO_STORE)
                        error.code = "op_id_payload_mismatch"
                        error.op_id = op_id
                        raise error
                    results.append(json.loads(old["result"]))
                    continue
                result = {"op_id": op_id}
                if op.feed_id not in feeds or not feeds[op.feed_id]:
                    result.update(
                        status="rejected",
                        code=("feed_forbidden" if op.feed_id in feeds else "feed_unknown"),
                    )
                else:
                    row = db.execute(
                        "SELECT change_seq FROM reader_read_state "
                        "WHERE user_id=? AND feed_id=? AND guid=?",
                        (user_id, op.feed_id, op.guid),
                    ).fetchone()
                    if row:
                        result.update(status="already_read", change_seq=row[0])
                    else:
                        watermark += 1
                        db.execute(
                            "INSERT INTO reader_read_state VALUES (?,?,?,?,?,?)",
                            (user_id, op.feed_id, op.guid, now, watermark, op.reason),
                        )
                        result.update(status="inserted", change_seq=watermark)
                # Retain receipts; no silent expiry of reads or unacknowledged work.
                db.execute(
                    "INSERT INTO reader_read_ops VALUES (?,?,?,?,?,?)",
                    (user_id, str(envelope.device_id), op_id, digest, json.dumps(result), now),
                )
                results.append(result)
        return {"results": results, "server_watermark": watermark}


def _store(request):
    store = getattr(request.app.state, "read_state_store", None)
    if store is None:
        fail("read_state_unavailable", 503, "已读同步暂不可用，本机记录会保留")
    return store


@router.get("")
def pull(
    request: Request,
    cursor: str | None = None,
    limit: int = Query(500, ge=1, le=500),
    user=Depends(require_reader_subject),
):
    try:
        result = _store(request).pull(user["user_id"], cursor, limit)
    except sqlite3.Error:
        fail("read_state_unavailable", 503, "已读同步暂不可用")
    return JSONResponse(result, headers=NO_STORE)


@router.post("/operations")
async def operations(request: Request, user=Depends(require_reader_subject)):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            fail("read_batch_too_large", 413, "请缩小已读同步批次")
    try:
        envelope = Envelope.model_validate_json(body)
    except ValidationError:
        fail("invalid_read_operation", 400, "已读同步格式不正确")
    # All currently public workflow feeds are readable by every active reader.
    # Protected feeds need an explicit future authorization adapter; never expose tokens.
    feeds = {key: not wf.token_env for key, wf in request.app.state.workflows.items()}
    try:
        result = await asyncio.to_thread(_store(request).apply, user["user_id"], envelope, feeds)
    except HTTPException as error:
        if getattr(error, "code", None) != "op_id_payload_mismatch":
            raise
        return JSONResponse(
            {"code": error.code, "detail": error.detail, "op_id": error.op_id},
            status_code=409, headers=NO_STORE,
        )
    except sqlite3.Error:
        fail("read_state_unavailable", 503, "已读同步暂不可用")
    return JSONResponse(result, headers=NO_STORE)
