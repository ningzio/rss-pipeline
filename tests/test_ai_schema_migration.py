"""P1-2 contracts against isolated SQLite fixtures; no model or network calls."""

import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.store import Database, Store

AI_TABLES = {
    "entry_ai_artifacts", "ai_usage", "ai_price_versions", "ai_model_prices", "ai_price_state",
}
AI_INDEXES = {
    "entry_ai_artifacts_lookup", "ai_usage_user_created", "ai_usage_document", "ai_usage_request",
}
BACKUP = ".pre-ai-schema.bak"


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def legacy_database(path):
    """Remove the new schema from a bootstrap, leaving the P1-1 schema exactly."""
    database = Database(path)
    with closing(database.connect()) as db, db:
        db.execute("DROP INDEX IF EXISTS action_runs_entry")
        for table in ("ai_price_state", "ai_model_prices", "ai_price_versions",
                      "ai_usage", "entry_ai_artifacts", "schema_migrations"):
            db.execute(f"DROP TABLE IF EXISTS {table}")
        if "ai_legacy_replace" in {r["name"] for r in db.execute("PRAGMA table_info(entries)")}:
            db.execute("ALTER TABLE entries DROP COLUMN ai_legacy_replace")
    return database


def artifact(kind="summary", index=0, body="历史摘要", **changes):
    return {"kind": kind, "action": "ai_summary" if kind == "summary" else "ai_translate",
            "action_index": index, "position": "lead", "format": "text", "body": body,
            **changes}


def entry(db, guid="article", *, workflow="fixture", artifacts=(), plan=(), state="published"):
    payload = {
        "guid": guid, "title": "Original title", "link": "https://fixture.example/article",
        "published": None, "content": "<p>Source body</p>", "summary": "Source excerpt",
        "source": "https://fixture.example/feed", "artifacts": list(artifacts),
        "future_field": {"preserve": "原始值"},
    }
    return db.execute(
        "INSERT INTO entries(workflow_id,guid,item,sort_date,state,plan,full_text,fetched_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (workflow, guid, json.dumps(payload, ensure_ascii=False), 1700000000, state,
         json.dumps(plan), 0, 1700000010),
    ).lastrowid


def audit(db, row_id, index, action, metadata, *, artifacts=(), outcome="completed", created=1234):
    db.execute(
        "INSERT INTO action_runs(entry_id,action_index,action,outcome,metadata,artifacts,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (row_id, index, action, outcome, json.dumps(metadata), json.dumps(list(artifacts)), created),
    )


def contents(db):
    # Exclude only the new exception flag; old checkpoint/audit JSON stays byte-for-byte intact.
    return {
        "entries": [tuple(row) for row in db.execute(
            "SELECT id,workflow_id,guid,item,sort_date,state,plan,full_text,next_action,inflight,"
            "source_key,fetched_at,original_published,pubdate_offset_hours FROM entries ORDER BY id"
        )],
        "audits": [tuple(row) for row in db.execute("SELECT * FROM action_runs ORDER BY id")],
        "sources": [tuple(row) for row in db.execute("SELECT * FROM source_state ORDER BY rowid")],
    }


@pytest.mark.parametrize("preexisting", [False, True])
def test_empty_database_creates_complete_schema_without_backup(tmp_path, preexisting):
    path = tmp_path / "empty.sqlite3"
    if preexisting:
        path.touch()
    database = Database(path)
    with closing(database.connect()) as db:
        assert AI_TABLES <= tables(db)
        indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert AI_INDEXES <= indexes
        assert "reader_defaults" not in tables(db)
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        version = db.execute("PRAGMA data_version").fetchone()[0]
        Database(path)
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
    assert not list(tmp_path.glob("*.bak"))


@pytest.mark.parametrize("state", ["published", "pending", "dropped"])
def test_legacy_backfill_preserves_wal_backup_and_restart_is_noop(tmp_path, state):
    path = tmp_path / "legacy.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        summary = artifact()
        translation = artifact("translation", 1, "<p>译文</p>", format="html")
        note = artifact("note", 2, "Supplemental note", action="custom")
        row_id = entry(db, artifacts=[summary, translation, note], state=state)
        audit(db, row_id, 0, "ai_summary", {"provider": "p", "model": "s", "lang": "en"},
              artifacts=[summary])
        audit(db, row_id, 1, "ai_translate", {
            "provider": "p", "model": "t", "target_language": "简体中文", "mode": "bilingual",
        }, artifacts=[translation], created=1235)
        db.execute("INSERT INTO source_state(workflow_id,source_key,etag) VALUES('fixture','s','v1')")
        db.commit()
        before = contents(db)
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        Database(path)
        backup = path.with_name(path.name + BACKUP)
        saved_bytes, saved_stat = backup.read_bytes(), backup.stat()
        assert saved_stat.st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(backup)) as saved:
            assert contents(saved) == before
            assert not AI_TABLES.intersection(tables(saved))
            assert saved.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert contents(db) == before
        rows = db.execute("SELECT * FROM entry_ai_artifacts ORDER BY action_index").fetchall()
        assert len(rows) == 2
        assert [(r["kind"], r["language"], r["body"], r["model_id"], r["created_at"]) for r in rows] == [
            ("summary", "en", summary["body"], "s", 1234),
            ("translation", "zh", translation["body"], "t", 1235),
        ]
        assert all(r["origin"] == "preprocess" and r["provider_id"] == "p" for r in rows)
        details = json.loads(db.execute("SELECT details FROM schema_migrations").fetchone()[0])
        assert details == {"artifacts_backfilled": 2, "legacy_replace_entries": 0}
        assert db.execute("SELECT COUNT(*) FROM ai_usage").fetchone()[0] == 0
        version = db.execute("PRAGMA data_version").fetchone()[0]
        Database(path)
        Database(path)
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
        assert db.execute("SELECT * FROM entry_ai_artifacts ORDER BY action_index").fetchall() == rows
        assert contents(db) == before
        assert backup.read_bytes() == saved_bytes
        assert backup.stat().st_mtime_ns == saved_stat.st_mtime_ns
        assert backup.stat().st_ino == saved_stat.st_ino
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert Store(database, "fixture").validators("s") == {"If-None-Match": "v1"}


def test_backfill_uses_snapshot_params_without_guessing_unknown_language(tmp_path):
    path = tmp_path / "languages.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        unknown = artifact(body="Unknown language")
        # The summary default was never audited: do not invent zh from today's default.
        entry(db, "unknown", artifacts=[unknown], plan=[{"type": "ai_summary", "params": {}}])
        known = artifact(body="Explicit snapshot language")
        entry(db, "known", artifacts=[known], plan=[{
            "type": "ai_summary", "params": {"lang": "EN"},
            "ai_config": {"provider": "snapshot-p", "model": "snapshot-m"},
        }])
        # Identical GUIDs in two workflows remain different identities.
        entry(db, "known", workflow="other", artifacts=[known])
    Database(path)
    with closing(database.connect()) as db:
        rows = db.execute("SELECT * FROM entry_ai_artifacts ORDER BY feed_id,guid").fetchall()
        assert len(rows) == 3
        known = next(r for r in rows if r["guid"] == "known" and r["feed_id"] == "fixture")
        assert (known["language"], known["provider_id"], known["model_id"]) == (
            "en", "snapshot-p", "snapshot-m",
        )
        assert all(r["language"] == "" and r["variant_key"].startswith("legacy:")
                   for r in rows if r != known)


def test_backfill_matches_successful_artifact_audit_and_keeps_all_variants(tmp_path):
    path = tmp_path / "audits.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        first = artifact(body="First")
        second = artifact(index=1, body="Second")
        third = artifact(index=1, body="Another output from same step")
        row_id = entry(db, artifacts=[first, second, third, first])
        audit(db, row_id, 0, "ai_summary", {"lang": "de", "model": "old"},
              artifacts=[{**first, "body": "Superseded"}])
        audit(db, row_id, 0, "ai_summary", {"lang": "en", "model": "actual"}, artifacts=[first])
        audit(db, row_id, 0, "ai_summary", {"lang": "fr", "model": "failed"}, outcome="failed")
        audit(db, row_id, 1, "ai_summary", {"lang": "en"}, artifacts=[second, third])
        audit_only = entry(db, "audit-only")
        audit(db, audit_only, 0, "ai_summary", {"lang": "en"}, artifacts=[first])
    Database(path)
    with closing(database.connect()) as db:
        rows = db.execute("SELECT * FROM entry_ai_artifacts ORDER BY action_index,body").fetchall()
        assert len(rows) == 3  # Duplicate checkpoint output is idempotent; audit-only is not restored.
        first = next(r for r in rows if r["body"] == "First")
        assert (first["model_id"], first["language"]) == ("actual", "en")


def test_conflicting_retained_audit_does_not_mislabel_checkpoint_output(tmp_path):
    path = tmp_path / "conflicting-audit.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        kept = artifact(body="Checkpoint output whose audit was pruned")
        row_id = entry(db, artifacts=[kept])
        audit(db, row_id, 0, "ai_summary", {"lang": "fr", "provider": "wrong", "model": "wrong"},
              artifacts=[artifact(body="Different output from another attempt")])
    Database(path)
    with closing(database.connect()) as db:
        row = db.execute("SELECT * FROM entry_ai_artifacts").fetchone()
        assert row["body"] == kept["body"]
        assert (row["language"], row["provider_id"], row["model_id"]) == ("", None, None)


def test_original_backup_precedes_older_schema_upgrades(tmp_path):
    path = tmp_path / "pre-runs.sqlite3"
    database = legacy_database(path)
    summary = artifact()
    with closing(database.connect()) as db, db:
        row_id = entry(db, artifacts=[summary])
        db.executescript("""
            DROP TABLE action_runs;
            CREATE TABLE action_runs (
                entry_id INTEGER NOT NULL REFERENCES entries(id),
                action_index INTEGER NOT NULL, action TEXT NOT NULL,
                outcome TEXT NOT NULL, metadata TEXT NOT NULL,
                PRIMARY KEY(entry_id,action_index)
            );
        """)
        db.execute("INSERT INTO action_runs VALUES(?,0,'ai_summary','completed',?)",
                   (row_id, json.dumps({"lang": "en", "provider": "p", "model": "m"})))
    Database(path)
    backup = path.with_name(path.name + BACKUP)
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert not AI_TABLES.intersection(tables(db))
        assert "run_id" not in {r[1] for r in db.execute("PRAGMA table_info(action_runs)")}
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 1
    with closing(database.connect()) as db:
        result = db.execute("SELECT language,provider_id,model_id,body FROM entry_ai_artifacts").fetchone()
        assert tuple(result) == ("en", "p", "m", summary["body"])
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_backfill_runs_after_existing_inline_recovery_and_keeps_original_backup(tmp_path):
    path = tmp_path / "inline.sqlite3"
    database = legacy_database(path)
    original, translation = "<p>Original.</p>", "<p>完整译文。</p>"
    inline = ("<p><strong>AI 摘要</strong></p><p>Brief &amp; useful.</p><hr>" + original
              + "<hr><p><strong>AI 摘要</strong></p><p>简洁摘要。</p><hr>" + translation)
    with closing(database.connect()) as db, db:
        row_id = entry(db)
        payload = json.loads(db.execute("SELECT item FROM entries").fetchone()[0])
        payload.update(content=inline, summary=inline)
        db.execute("UPDATE entries SET item=?", (json.dumps(payload),))
        audit(db, row_id, 0, "ai_summary", {})
        audit(db, row_id, 1, "ai_translate", {"mode": "bilingual", "target_language": "zh"})
    Database(path)
    with closing(database.connect()) as db:
        assert json.loads(db.execute("SELECT item FROM entries").fetchone()[0])["content"] == original
        assert [tuple(row) for row in db.execute(
            "SELECT kind,body,language FROM entry_ai_artifacts ORDER BY action_index"
        )] == [("summary", "Brief & useful.", ""), ("translation", translation, "zh")]
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == 0
    with closing(sqlite3.connect(path.with_name(path.name + BACKUP))) as db:
        assert json.loads(db.execute("SELECT item FROM entries").fetchone()[0])["content"] == inline


def test_backfill_unique_keys_allow_replay_without_duplicate_rows_or_backup(tmp_path):
    path = tmp_path / "replay.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        entry(db, artifacts=[artifact()])
    Database(path)
    backup = path.with_name(path.name + BACKUP)
    saved_bytes = backup.read_bytes()
    with closing(database.connect()) as db, db:
        before = db.execute("SELECT * FROM entry_ai_artifacts").fetchall()
        db.execute("DELETE FROM schema_migrations")
    Database(path)
    with closing(database.connect()) as db:
        assert db.execute("SELECT * FROM entry_ai_artifacts").fetchall() == before
        assert json.loads(db.execute("SELECT details FROM schema_migrations").fetchone()[0]) == {
            "artifacts_backfilled": 0, "legacy_replace_entries": 0,
        }
    assert backup.read_bytes() == saved_bytes


def test_replace_uses_success_evidence_and_explicit_snapshot_when_audit_omits_mode(tmp_path):
    path = tmp_path / "replace-plan.sqlite3"
    database = legacy_database(path)
    plan = [{"type": "ai_translate", "params": {"mode": "replace"}}]
    with closing(database.connect()) as db, db:
        first = entry(db, "completed", plan=plan)
        audit(db, first, 0, "ai_translate", {})
        second = entry(db, "audit-wins", plan=plan)
        audit(db, second, 0, "ai_translate", {"mode": "bilingual"})
        entry(db, "unexecuted", plan=plan)
    Database(path)
    with closing(database.connect()) as db:
        assert dict(db.execute("SELECT guid,ai_legacy_replace FROM entries")) == {
            "completed": 1, "audit-wins": 0, "unexecuted": 0,
        }


@pytest.mark.parametrize("mode,outcome,expected", [
    ("replace", "completed", 1), ("bilingual", "completed", 0),
    ("replace", "failed", 0), ("replace", "interrupted", 0),
])
def test_replace_exception_is_durable_without_fabricating_original_or_artifact(
    tmp_path, mode, outcome, expected,
):
    path = tmp_path / "replace.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        row_id = entry(db)
        audit(db, row_id, 0, "ai_translate", {"mode": mode}, outcome=outcome)
        before = contents(db)
    Database(path)
    with closing(database.connect()) as db, db:
        assert contents(db) == before
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == expected
        assert db.execute("SELECT COUNT(*) FROM entry_ai_artifacts").fetchone()[0] == 0
        db.execute("DELETE FROM action_runs")  # Audit retention cannot erase the exception.
    Database(path)
    with closing(database.connect()) as db:
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == expected


def test_backup_failure_prevents_any_schema_or_data_writes(tmp_path, monkeypatch):
    path = tmp_path / "backup-failure.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        entry(db, artifacts=[artifact()])
        before = contents(db)
        schema = db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
    def fail(*args):
        raise OSError("fixture backup failure")
    monkeypatch.setattr(Database, "_backup", fail)
    with pytest.raises(OSError, match="fixture backup failure"):
        Database(path)
    with closing(database.connect()) as db:
        assert contents(db) == before
        assert db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall() == schema


def test_failed_backfill_rolls_back_ddl_flags_and_rows_and_backup_can_restore(tmp_path):
    path = tmp_path / "failure.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        row_id = entry(db, "first", artifacts=[artifact()])
        audit(db, row_id, 0, "ai_translate", {"mode": "replace"})
        entry(db, "bad", artifacts=[artifact(format="invalid")])
        before = contents(db)
        schema = db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        Database(path)
    backup = path.with_name(path.name + BACKUP)
    saved_bytes = backup.read_bytes()
    with closing(database.connect()) as db:
        assert contents(db) == before
        assert db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall() == schema
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    restored = tmp_path / "restored.sqlite3"
    with closing(sqlite3.connect(backup)) as source, closing(sqlite3.connect(restored)) as target:
        source.backup(target)
        assert contents(target) == before
        target.execute("DELETE FROM entries WHERE guid='bad'")
        target.commit()
    Database(restored)
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry_ai_artifacts").fetchone()[0] == 1
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == 1
    # Repairing a fixture and retrying does not overwrite the original backup.
    with closing(database.connect()) as db, db:
        db.execute("DELETE FROM entries WHERE guid='bad'")
    Database(path)
    assert backup.read_bytes() == saved_bytes


@pytest.mark.parametrize("legacy", [False, True])
def test_application_lifespan_starts_on_empty_and_legacy_database(tmp_path, legacy, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "file")
    path = tmp_path / "_pipeline.sqlite3"
    if legacy:
        database = legacy_database(path)
        with closing(database.connect()) as db, db:
            entry(db, artifacts=[artifact()])
    for _ in range(2):
        with TestClient(create_app(Config(), tmp_path)) as client:
            assert client.get("/reader").status_code == 200
            with closing(sqlite3.connect(path)) as db:
                assert AI_TABLES <= tables(db)
                assert db.execute("SELECT COUNT(*) FROM entry_ai_artifacts").fetchone()[0] == int(legacy)


def usage(db, identifier="one", **changes):
    values = {
        "usage_id": identifier, "request_id": "request-" + identifier, "actor_kind": "user",
        "user_id": "initiator", "feed_id": "fixture", "guid": "article", "kind": "summary",
        "provider_id": "p", "model_id": "m", "usage_quality": "provider", "status": "completed",
        "started_at": 1, "created_at": 2, **changes,
    }
    db.execute(f"INSERT INTO ai_usage ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
               tuple(values.values()))


@pytest.mark.parametrize("changes", [
    {"input_tokens": -1}, {"output_tokens": -1}, {"cache_read_tokens": -1},
    {"cache_write_tokens": -1}, {"cache_detail_known": 2}, {"usage_quality": "unknown"},
    {"status": "running"}, {"actor_kind": "anonymous"},
])
def test_usage_rejects_invalid_accounting_fields(tmp_path, changes):
    database = Database(tmp_path / "constraints.sqlite3")
    with closing(database.connect()) as db:
        with pytest.raises(sqlite3.IntegrityError):
            usage(db, **changes)


def test_usage_idempotency_price_snapshots_nullable_rates_and_artifact_cascade(tmp_path):
    database = Database(tmp_path / "relations.sqlite3")
    with closing(database.connect()) as db, db:
        entry(db)
        db.execute("INSERT INTO ai_price_versions VALUES('v1','fixture','rev1',1,1,'hash','active',NULL)")
        db.execute("INSERT INTO ai_model_prices VALUES('v1','p','m','source-m','USD',"
                   "'0.123456789','0.5',NULL,NULL,1000,100)")
        db.execute("INSERT INTO ai_price_state VALUES('active','v1')")
        usage(db, price_version_id="v1", input_usd_per_million="0.123456789", cost_usd="0.000000123456789")
        usage(db, "workflow", actor_kind="workflow", user_id=None, workflow_id="fixture")
        usage(db, "system", actor_kind="system", user_id=None)
        with pytest.raises(sqlite3.IntegrityError):
            usage(db, "duplicate", request_id="request-one")
        usage(db, "second-chunk", request_id="request-one", call_index=1)
        before = db.execute("SELECT * FROM ai_usage ORDER BY usage_id").fetchall()
        db.execute("UPDATE ai_price_versions SET status='superseded'")
        db.execute("INSERT INTO ai_price_versions VALUES('v2','fixture','rev2',2,2,'new','active',NULL)")
        db.execute("UPDATE ai_price_state SET price_version_id='v2'")
        assert db.execute("SELECT * FROM ai_usage ORDER BY usage_id").fetchall() == before
        assert db.execute("SELECT cache_write_usd_per_million FROM ai_model_prices").fetchone()[0] is None
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO ai_price_state VALUES('invalid','nonexistent')")
        db.execute("INSERT INTO entry_ai_artifacts VALUES('a','fixture','article','summary','en',"
                   "'runtime:en','realtime','text','Shared body','p','m',NULL,'v1',2)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO entry_ai_artifacts SELECT 'duplicate',feed_id,guid,kind,language,"
                       "variant_key,origin,format,body,provider_id,model_id,action_index,prompt_version,"
                       "created_at FROM entry_ai_artifacts")
        db.execute("DELETE FROM entries")
        assert db.execute("SELECT COUNT(*) FROM entry_ai_artifacts").fetchone()[0] == 0
        assert db.execute("SELECT * FROM ai_usage ORDER BY usage_id").fetchall() == before
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
