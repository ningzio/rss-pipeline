"""Durable IP/day and concurrent limits for reader AI cache misses."""

import hashlib
import hmac
import ipaddress
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

DAILY_PER_IP = 50
DAILY_GLOBAL = 200
CONCURRENT_PER_IP = 2
CONCURRENT_GLOBAL = 5
ACTIVE_LEASE_SECONDS = 300
HISTORY_DAYS = 8


class GenerationLimitExceeded(Exception):
    """A bounded anonymous generation quota or concurrency limit was reached."""


class GenerationLimiter:
    """Reserve generation attempts transactionally without persisting client IPs."""

    def __init__(self, database):
        self.database = database

    @staticmethod
    def _canonical_ip(value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("client IP is unavailable")
        candidate = value.strip()
        try:
            return ipaddress.ip_address(candidate).compressed
        except ValueError:
            # Starlette's in-process TestClient uses this fixed peer name. Real
            # ASGI socket/proxy peers are IP literals and remain strictly parsed.
            if candidate == "testclient":
                return "127.0.0.1"
            raise

    def reserve(self, generation_id: str, client_ip: str, now: int | None = None) -> None:
        """Count one actual cache-miss producer and hold its concurrency slot."""
        timestamp = int(time.time()) if now is None else int(now)
        today = datetime.fromtimestamp(timestamp, UTC).date()
        day = today.isoformat()
        cutoff_day = (today - timedelta(days=HISTORY_DAYS - 1)).isoformat()
        canonical_ip = self._canonical_ip(client_ip)

        with closing(self.database.connect()) as db:
            db.execute("PRAGMA busy_timeout=2000")
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "UPDATE reader_ai_generations SET status='finished',finished_at=? "
                    "WHERE status='active' AND started_at<?",
                    (timestamp, timestamp - ACTIVE_LEASE_SECONDS),
                )
                db.execute(
                    "DELETE FROM reader_ai_generations WHERE day<? AND status='finished'",
                    (cutoff_day,),
                )
                secret = db.execute(
                    "SELECT value FROM reader_ai_limit_state WHERE name='ip_hash_key'"
                ).fetchone()
                if secret is None:
                    raise sqlite3.OperationalError("reader AI quota schema unavailable")
                ip_hash = hmac.new(
                    bytes.fromhex(secret["value"]), canonical_ip.encode(), hashlib.sha256,
                ).hexdigest()

                daily_ip = db.execute(
                    "SELECT COUNT(*) FROM reader_ai_generations WHERE day=? AND ip_hash=?",
                    (day, ip_hash),
                ).fetchone()[0]
                daily_global = db.execute(
                    "SELECT COUNT(*) FROM reader_ai_generations WHERE day=?", (day,),
                ).fetchone()[0]
                active_ip = db.execute(
                    "SELECT COUNT(*) FROM reader_ai_generations "
                    "WHERE status='active' AND ip_hash=?", (ip_hash,),
                ).fetchone()[0]
                active_global = db.execute(
                    "SELECT COUNT(*) FROM reader_ai_generations WHERE status='active'"
                ).fetchone()[0]
                if (daily_ip >= DAILY_PER_IP or daily_global >= DAILY_GLOBAL
                        or active_ip >= CONCURRENT_PER_IP or active_global >= CONCURRENT_GLOBAL):
                    db.commit()  # Keep stale-flight cleanup even when this request is denied.
                    raise GenerationLimitExceeded
                db.execute(
                    "INSERT INTO reader_ai_generations "
                    "(generation_id,ip_hash,day,status,started_at) VALUES(?,?,?,'active',?)",
                    (generation_id, ip_hash, day, timestamp),
                )
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise

    def finish(self, generation_id: str, now: int | None = None) -> None:
        timestamp = int(time.time()) if now is None else int(now)
        with closing(self.database.connect()) as db, db:
            db.execute(
                "UPDATE reader_ai_generations SET status='finished',finished_at=? "
                "WHERE generation_id=? AND status='active'",
                (timestamp, generation_id),
            )
