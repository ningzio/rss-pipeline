"""Preprocessing keeps source bodies and commits queryable AI output with its audit."""

import asyncio
import json
import sqlite3
from contextlib import closing
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_ai_schema_migration import audit, entry, legacy_database
from test_ai_translate import step as translate_step
from test_artifacts import article, fixture_ai, queue, summary_step
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.app import CONTENT_NS, _render_feed, create_app
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_both_translation_modes_keep_the_source_and_commit_queryable_artifacts(tmp_path, mode):
    ai = fixture_ai()
    original = article()
    poller = queue(tmp_path, [summary_step(), translate_step(mode=mode)], ai, original)
    asyncio.run(poller.run_once(run_id="preprocess"))
    (item,) = poller.store.latest(1)
    assert (item.title, item.summary, item.content) == (
        original.title, original.summary, original.content,
    )
    assert [call.args[1] for call in ai.translate.await_args_list] == [original.content]
    assert [a.kind for a in item.artifacts] == ["summary", "translation"]
    with closing(poller.store.database.connect()) as db:
        rows = db.execute("SELECT * FROM entry_ai_artifacts ORDER BY action_index").fetchall()
        audits = db.execute("SELECT * FROM action_runs ORDER BY action_index").fetchall()
        assert len(rows) == len(audits) == 2
        for row, audit, artifact in zip(rows, audits, item.artifacts, strict=True):
            assert row["feed_id"] == "tech" and row["guid"] == original.guid
            assert row["kind"] == artifact.kind and row["language"] == "zh"
            assert row["body"] == artifact.body and row["format"] == artifact.format
            assert row["origin"] == "preprocess"
            assert row["provider_id"] == "chat" and row["model_id"] == "gpt-6.1-sol"
            assert row["action_index"] == audit["action_index"]
            assert row["prompt_version"] != "legacy-v1"
            assert row["created_at"] == int(audit["created_at"])
            assert json.loads(audit["artifacts"]) == [artifact.model_dump()]
        assert json.loads(audits[0]["metadata"])["lang"] == "zh"
        assert json.loads(audits[0]["metadata"])["max_input_chars"] == 6000
        # Replaying the migration must not misclassify a compatible mode name
        # as evidence that this modern action overwrote the original body.
        db.execute("DELETE FROM schema_migrations WHERE name='reader-ai-v1'")
        db.commit()
    reopened = Store(Database(poller.store.database.path), "tech")
    assert reopened.latest(1) == [item]
    with closing(reopened.database.connect()) as db:
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == 0


@pytest.mark.parametrize("table", ["action_runs", "entry_ai_artifacts"])
def test_failed_commit_rolls_back_checkpoint_audit_and_unified_artifacts(tmp_path, table):
    poller = queue(tmp_path, [summary_step()], fixture_ai())
    with closing(poller.store.database.connect()) as db, db:
        db.execute(f"CREATE TRIGGER reject_write BEFORE INSERT ON {table} "
                   "BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="fixture write failure"):
        asyncio.run(poller.run_once())
    with closing(poller.store.database.connect()) as db:
        entry = db.execute("SELECT * FROM entries").fetchone()
        assert json.loads(entry["item"])["artifacts"] == []
        assert entry["next_action"] == 0 and entry["inflight"]
        assert entry["state"] == "pending"
        assert not db.execute("SELECT 1 FROM action_runs").fetchall()
        assert not db.execute("SELECT 1 FROM entry_ai_artifacts").fetchall()


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_external_feed_http_excludes_both_ai_outputs(tmp_path, mode):
    settings = config(TECH, actions=[summary_step(), translate_step(mode=mode)])
    workflow = settings.workflows[0]
    workflow.token_env = None
    original = article()
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    source = workflow.sources[0]
    store.ingest(source.key, [], {}, workflow.actions)
    store.ingest(source.key, [original], {}, workflow.actions)
    asyncio.run(Poller(
        workflow, store, SourceResponses(**{TECH: [(304, {}, b"")]}), fixture_ai(),
        {provider.id: provider for provider in settings.ai.providers},
    ).run_once())
    app = create_app(settings, tmp_path,
                     fetcher=SourceResponses(**{TECH: [(304, {}, b"")]}), ai=fixture_ai())
    with TestClient(app) as client:
        response = client.get("/feeds/tech.xml")
        assert response.status_code == 200
        output = ET.fromstring(response.content).find("channel/item")
        assert output.findtext("title") == original.title
        assert output.findtext("description") == original.summary
        assert output.findtext(f"{{{CONTENT_NS}}}encoded") == original.content
        for tag in ("description", f"{{{CONTENT_NS}}}encoded"):
            value = output.findtext(tag)
            assert all(ai_text not in value for ai_text in (
                "AI 摘要", "AI 翻译", "原文", "A <summary>", "阅读指南",
            ))
    assert len(store.latest(1)[0].artifacts) == 2


def test_artifact_identity_preserves_steps_languages_and_workflow_scope(tmp_path):
    steps = [
        {**summary_step(), "params": {"lang": "EN", "max_input_chars": 4}},
        translate_step(target_language="繁體中文"),
        {**summary_step(), "params": {"lang": "zh_CN"}},
    ]
    ai = fixture_ai()
    poller = queue(tmp_path, steps, ai)
    asyncio.run(poller.run_once())
    assert [call.args[1] for call in ai.summarize.await_args_list] == [
        "Read", "Read the guide.",
    ]
    other_workflow = poller.workflow.model_copy(update={"id": "other"})
    other_store = Store(poller.store.database, other_workflow.id)
    key = other_workflow.sources[0].key
    other_store.ingest(key, [], {}, other_workflow.actions)
    other_store.ingest(key, [article()], {}, other_workflow.actions)
    asyncio.run(Poller(
        other_workflow, other_store, SourceResponses(**{TECH: [(304, {}, b"")]}),
        fixture_ai(), poller.providers,
    ).run_once())
    with closing(poller.store.database.connect()) as db:
        rows = db.execute("SELECT * FROM entry_ai_artifacts ORDER BY feed_id,action_index").fetchall()
        assert len({row["artifact_id"] for row in rows}) == 6
        assert [(row["feed_id"], row["guid"], row["kind"], row["language"], row["action_index"])
                for row in rows] == [
            (feed, article().guid, kind, language, index)
            for feed in ("other", "tech") for index, (kind, language) in enumerate([
                ("summary", "en"), ("translation", "zh-hant"), ("summary", "zh"),
            ])
        ]
        original = [tuple(row) for row in rows]
    Database(poller.store.database.path)
    with closing(poller.store.database.connect()) as db:
        assert [tuple(row) for row in db.execute(
            "SELECT * FROM entry_ai_artifacts ORDER BY feed_id,action_index",
        )] == original


def test_replayed_action_completion_does_not_duplicate_queryable_output(tmp_path):
    poller = queue(tmp_path, [summary_step()], fixture_ai())
    asyncio.run(poller.run_once())
    (item,) = poller.store.latest(1)
    with closing(poller.store.database.connect()) as db:
        (row_id,) = db.execute("SELECT id FROM entries").fetchone()
        before = dict(db.execute("SELECT * FROM entry_ai_artifacts").fetchone())
        metadata = json.loads(db.execute("SELECT metadata FROM action_runs").fetchone()[0])
    # Equivalent explicit defaults/language aliases and a different model do
    # not create cache shards. A successful replay still retains its own audit.
    with closing(poller.store.database.connect()) as db, db:
        plan = [{**summary_step(), "params": {"lang": "zh_CN", "max_input_chars": 6000}}]
        db.execute("UPDATE entries SET plan=? WHERE id=?", (json.dumps(plan), row_id))
    metadata.update(lang="zh_CN", model="replacement-model")
    poller.store.finish_action(
        row_id, 0, "ai_summary", item, "completed", metadata, artifacts=item.artifacts,
    )
    with closing(poller.store.database.connect()) as db:
        (after,) = db.execute("SELECT * FROM entry_ai_artifacts").fetchall()
        assert after["artifact_id"] == before["artifact_id"]
        assert after["variant_key"] == before["variant_key"] and after["body"] == before["body"]
        assert after["model_id"] == "replacement-model"
        assert db.execute("SELECT count(*) FROM action_runs").fetchone()[0] == 2


@pytest.mark.parametrize("action", [summary_step(), translate_step(mode="replace"),
                                  translate_step(mode="bilingual")])
@pytest.mark.parametrize("interrupted", [False, True])
def test_unsuccessful_actions_keep_audits_without_queryable_or_partial_output(
    tmp_path, action, interrupted,
):
    ai = fixture_ai()
    ai.summarize.side_effect = TimeoutError("fixture-only")
    ai.translate.side_effect = TimeoutError("fixture-only")
    poller = queue(tmp_path, [action], ai)
    if interrupted:
        poller.store.begin_action(poller.store.pending()[0].row_id)
    asyncio.run(poller.run_once())
    assert poller.store.latest(1) == [article()]
    with closing(poller.store.database.connect()) as db:
        (audit_row,) = db.execute("SELECT * FROM action_runs").fetchall()
        assert audit_row["outcome"] == ("interrupted" if interrupted else "failed")
        assert json.loads(audit_row["artifacts"]) == []
        assert not db.execute("SELECT 1 FROM entry_ai_artifacts").fetchall()


def test_legacy_replace_stays_marked_without_refetch_or_fake_original(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    database = legacy_database(path)
    with closing(database.connect()) as db, db:
        row_id = entry(db, workflow="tech", guid=article().guid)
        old = article("<p>无法恢复原文的历史译文。</p>", "旧译标题").model_copy(update={
            "summary": "历史译文摘要",
        })
        db.execute("UPDATE entries SET item=? WHERE id=?", (old.model_dump_json(), row_id))
        audit(db, row_id, 0, "ai_translate", {"mode": "replace"})
    store = Store(Database(path), "tech")
    assert store.latest(1) == [old]
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT ai_legacy_replace FROM entries").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM entry_ai_artifacts").fetchall()
    output = ET.fromstring(_render_feed(
        config(TECH).workflows[0], TECH, store.latest_entries(1),
    )).find("channel/item")
    assert output.findtext("title") == old.title
    assert output.findtext("description") == old.summary
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == old.content
    assert "<strong>原文</strong>" not in ET.tostring(output, encoding="unicode")
