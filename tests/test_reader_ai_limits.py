"""Durable IP/day and concurrent limits for anonymous reader AI generation."""

import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime

import pytest

from rss_pipeline.ai_runtime import limits
from rss_pipeline.ai_runtime.limits import GenerationLimiter, GenerationLimitExceeded
from rss_pipeline.ai_runtime.schema import LIMITS_BACKUP_SUFFIX, LIMITS_MIGRATION
from rss_pipeline.store import Database


@pytest.fixture
def limiter(tmp_path):
    return GenerationLimiter(Database(tmp_path / "limits.sqlite3"))


def test_ip_and_global_daily_quotas_count_only_reserved_generations(limiter, monkeypatch):
    monkeypatch.setattr(limits, "DAILY_PER_IP", 2)
    monkeypatch.setattr(limits, "DAILY_GLOBAL", 3)
    monkeypatch.setattr(limits, "CONCURRENT_PER_IP", 10)
    monkeypatch.setattr(limits, "CONCURRENT_GLOBAL", 10)
    now = int(datetime(2026, 12, 14, 12, tzinfo=UTC).timestamp())

    for index in range(2):
        generation_id = f"ip-a-{index}"
        limiter.reserve(generation_id, "192.0.2.1", now)
        limiter.finish(generation_id, now)
    with pytest.raises(GenerationLimitExceeded):
        limiter.reserve("ip-a-limit", "192.0.2.1", now)

    limiter.reserve("ip-b", "192.0.2.2", now)
    limiter.finish("ip-b", now)
    with pytest.raises(GenerationLimitExceeded):
        limiter.reserve("global-limit", "192.0.2.3", now)

    # A completed artifact is served before reserve() and does not add a row.
    with closing(limiter.database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM reader_ai_generations").fetchone()[0] == 3
        assert all("192.0.2." not in row[0] for row in db.execute(
            "SELECT ip_hash FROM reader_ai_generations"
        ))


def test_concurrency_limits_are_transactional_and_stale_flights_expire(limiter, monkeypatch):
    monkeypatch.setattr(limits, "DAILY_PER_IP", 20)
    monkeypatch.setattr(limits, "DAILY_GLOBAL", 20)
    monkeypatch.setattr(limits, "CONCURRENT_PER_IP", 1)
    monkeypatch.setattr(limits, "CONCURRENT_GLOBAL", 2)
    now = int(datetime(2026, 12, 14, 12, tzinfo=UTC).timestamp())

    limiter.reserve("first", "2001:db8::1", now)
    with pytest.raises(GenerationLimitExceeded):
        limiter.reserve("same-ip", "2001:db8::1", now + 1)
    limiter.reserve("other-ip", "2001:db8::2", now + 1)
    with pytest.raises(GenerationLimitExceeded):
        limiter.reserve("global-concurrency", "2001:db8::3", now + 1)

    # A process crash cannot hold an active slot forever; stale rows still count
    # toward their original daily quota after their concurrency lease expires.
    limiter.reserve("after-lease", "2001:db8::1", now + limits.ACTIVE_LEASE_SECONDS + 1)
    with closing(limiter.database.connect()) as db:
        first = db.execute(
            "SELECT status FROM reader_ai_generations WHERE generation_id='first'",
        ).fetchone()
        assert first["status"] == "finished"
        assert db.execute("SELECT COUNT(*) FROM reader_ai_generations").fetchone()[0] == 3


def test_limit_schema_migration_makes_private_backup_and_is_idempotent(tmp_path):
    path = tmp_path / "state.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db, db:
        db.execute(
            "DELETE FROM schema_migrations WHERE name=?", (LIMITS_MIGRATION,),
        )
        db.execute("DROP TABLE reader_ai_generations")
        db.execute("DROP TABLE reader_ai_limit_state")

    Database(path)
    backup = path.with_name(path.name + LIMITS_BACKUP_SUFFIX)
    assert backup.exists()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reader_ai_generations'",
        ).fetchone()
    with closing(Database(path).connect()) as db:
        assert db.execute(
            "SELECT 1 FROM schema_migrations WHERE name=?", (LIMITS_MIGRATION,),
        ).fetchone()
