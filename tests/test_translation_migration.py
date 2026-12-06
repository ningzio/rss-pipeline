import json
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest
from test_ai_translate import article
from test_artifacts import rendered_item

from rss_pipeline.app import CONTENT_NS
from rss_pipeline.items import Artifact
from rss_pipeline.store import Database, Store


def legacy_rows(db, state="published"):
    artifacts = [
        Artifact(kind=kind, position=position, format="html", body=body,
                 action="fixture", action_index=index).model_dump()
        for index, (kind, position, body) in enumerate([
            ("summary", "lead", "<p>Summary</p>"),
            ("translation", "trail", "<p>First translation</p>"),
            ("note", "trail", "<p>Unchanged note</p>"),
            ("translation", "lead", "<p>Already lead</p>"),
            ("translation", "trail", "<p>Second translation</p>"),
        ])
    ]
    item = article().model_dump(mode="json")
    item.update(artifacts=artifacts, future_field={"preserve": "原始值"})
    untouched = {**item, "artifacts": [artifacts[2], artifacts[3]]}
    legacy = article().model_dump(mode="json")
    legacy.pop("artifacts")
    for index, payload in enumerate([item, untouched, legacy], 1):
        db.execute(
            "INSERT INTO entries(id,workflow_id,guid,item,sort_date,state,plan,full_text,"
            "next_action,inflight,source_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (index, "fixture-artifacts" if index == 1 else "other-workflow", str(index),
             json.dumps(payload, ensure_ascii=False), index, state, "[]", 1, 5, 1, "fixture-source"),
        )
    db.execute(
        "INSERT INTO action_runs(entry_id,action_index,action,outcome,metadata,artifacts,created_at) "
        "VALUES(1,0,'fixture','completed','{\"preserve\": true}',?,1)",
        (json.dumps(artifacts, ensure_ascii=False),),
    )
    db.execute(
        "INSERT INTO source_state(workflow_id,source_key,etag,feed_title) "
        "VALUES('fixture-artifacts','fixture-source','fixture-etag','Fixture title')"
    )
    db.commit()


def snapshot(db):
    return {
        table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in ("entries", "action_runs", "source_state", "runs", "run_entries")
    }


def migrated(before):
    expected = deepcopy(before)
    for table, column in (("entries", "item"), ("action_runs", "artifacts")):
        for row in expected[table]:
            payload = json.loads(row[column])
            artifacts = payload.get("artifacts", []) if column == "item" else payload
            changed = False
            for artifact in artifacts:
                if artifact["kind"] == "translation" and artifact["position"] == "trail":
                    artifact["position"] = "lead"
                    changed = True
            if changed:
                row[column] = json.dumps(payload, ensure_ascii=False)
    return expected


@pytest.mark.parametrize("state", ["published", "pending", "dropped"])
def test_translation_migration_preserves_wal_backup_and_is_idempotent(tmp_path, state):
    path = tmp_path / "legacy.sqlite3"
    database = Database(path)
    # Keep a connection open so committed fixture rows remain in the WAL.
    with closing(database.connect()) as db:
        legacy_rows(db, state)
        before = snapshot(db)
        reopened = Database(path)
        backup = path.with_name(path.name + ".pre-translation-lead.bak")
        assert backup.stat().st_mode & 0o777 == 0o600
        original_backup = backup.read_bytes()
        original_stat = backup.stat()
        with closing(sqlite3.connect(backup)) as saved:
            saved.row_factory = sqlite3.Row
            assert snapshot(saved) == before
        assert snapshot(db) == migrated(before)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        version = db.execute("PRAGMA data_version").fetchone()[0]
        Database(path)
        Database(path)
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
        assert snapshot(db) == migrated(before)
        assert backup.read_bytes() == original_backup
        assert backup.stat().st_mtime_ns == original_stat.st_mtime_ns
        assert backup.stat().st_ino == original_stat.st_ino
        assert Store(reopened, "fixture-artifacts").validators("fixture-source") == {
            "If-None-Match": "fixture-etag",
        }
        if state == "published":
            (item,) = Store(reopened, "fixture-artifacts").latest(1)
            output = rendered_item(item)
            expected = (
                "<p><strong>AI 摘要</strong></p><p>Summary</p><hr>"
                "<p><strong>AI 翻译</strong></p><p>First translation</p><hr>"
                "<p><strong>AI 翻译</strong></p><p>Already lead</p><hr>"
                "<p><strong>AI 翻译</strong></p><p>Second translation</p><hr>"
                "<p><strong>原文</strong></p>" + article().content + "<hr><p>Unchanged note</p>"
            )
            assert output.findtext("description") == expected
            assert output.findtext(f"{{{CONTENT_NS}}}encoded") == expected
        elif state == "pending":
            (pending,) = Store(reopened, "fixture-artifacts").pending()
            assert pending.next_action == 5 and pending.inflight
            assert [a.position for a in pending.item.artifacts] == [
                "lead", "lead", "trail", "lead", "lead",
            ]


def test_translation_migration_without_old_translations_does_not_backup_or_rewrite(tmp_path):
    path = tmp_path / "current.sqlite3"
    database = Database(path)
    assert not list(tmp_path.glob("*.bak"))
    with closing(database.connect()) as db:
        legacy_rows(db)
        expected = migrated(snapshot(db))
        for table, column in (("entries", "item"), ("action_runs", "artifacts")):
            for row in expected[table]:
                db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (row[column], row["id"]))
        db.commit()
        version = db.execute("PRAGMA data_version").fetchone()[0]
        Database(path)
        assert snapshot(db) == expected
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
        assert not list(tmp_path.glob("*.bak"))


def test_translation_migration_also_handles_audit_only_legacy_artifacts(tmp_path):
    path = tmp_path / "audit.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db:
        legacy_rows(db)
        db.execute("DELETE FROM entries WHERE id != 1")
        db.execute("UPDATE entries SET item=?", (article().model_dump_json(),))
        db.commit()
        before = snapshot(db)
        Database(path)
        assert snapshot(db) == migrated(before)
        assert path.with_name(path.name + ".pre-translation-lead.bak").exists()


def test_translation_migration_aborts_before_writes_if_backup_fails(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db:
        legacy_rows(db)
        before = snapshot(db)

        def failed_backup(*args):
            raise OSError("fixture backup failure")

        monkeypatch.setattr(Database, "_backup", failed_backup)
        with pytest.raises(OSError, match="fixture backup failure"):
            Database(path)
        assert snapshot(db) == before


def test_translation_migration_rolls_back_checkpoint_and_audit_together(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db:
        legacy_rows(db)
        db.executescript("""
            CREATE TRIGGER reject_migration BEFORE UPDATE ON action_runs
            BEGIN SELECT RAISE(ABORT, 'fixture migration failure'); END;
        """)
        before = snapshot(db)
        with pytest.raises(sqlite3.IntegrityError, match="fixture migration failure"):
            Database(path)
        assert snapshot(db) == before
        backup = path.with_name(path.name + ".pre-translation-lead.bak")
        original_backup = backup.read_bytes()
        db.execute("DROP TRIGGER reject_migration")
        db.commit()
        Database(path)
        assert snapshot(db) == migrated(before)
        assert backup.read_bytes() == original_backup
