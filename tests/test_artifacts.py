import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from test_ai_translate import article, translated
from test_ai_translate import step as translate_step
from test_pipeline import TECH, SourceResponses, config

from rss_pipeline.actions import Action, ActionResult, registry
from rss_pipeline.app import CONTENT_NS, _render_feed
from rss_pipeline.config import StrictModel
from rss_pipeline.items import Artifact, ArtifactOutput, Item
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, FeedEntry, Store


def summary_step():
    return {"type": "ai_summary", "ai_config": translate_step()["ai_config"]}


def fixture_ai():
    return SimpleNamespace(
        summarize=AsyncMock(return_value='A <summary> & "fact"'),
        translate=AsyncMock(side_effect=lambda _, source, language: translated(source)),
        decide=AsyncMock(return_value=0.1),
    )


def queue(tmp_path, steps, ai, item=None):
    settings = config(TECH, actions=steps)
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "artifacts.sqlite3"), workflow.id)
    source = workflow.sources[0]
    store.ingest(source.key, [], {}, workflow.actions)
    store.ingest(source.key, [item or article()], {"etag": "fixture-v2"}, workflow.actions)
    return Poller(
        workflow, store, SourceResponses(**{TECH: [(304, {}, b"")]}), ai,
        {provider.id: provider for provider in settings.ai.providers},
    )


def rendered_item(item, workflow=None):
    workflow = workflow or config(TECH).workflows[0]
    return ET.fromstring(_render_feed(
        workflow, "https://fixtures.example.net/feeds/tech.xml", [FeedEntry(item, None, None)]
    )).find("channel/item")


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_summary_then_translation_isolated_and_merged_once(tmp_path, mode):
    ai = fixture_ai()
    original = article()
    poller = queue(tmp_path, [summary_step(), translate_step(mode=mode)], ai, original)
    asyncio.run(poller.run_once(run_id="summary-translation"))
    (item,) = poller.store.latest(1)
    assert item.content == (original.content if mode == "bilingual" else translated(original.content))
    assert item.summary == (original.summary if mode == "bilingual" else translated(original.content))
    assert item.title == "标题"
    ai.summarize.assert_awaited_once()
    assert ai.summarize.call_args.args[1] == "Read the guide."
    assert [call.args[1] for call in ai.translate.await_args_list] == [
        original.title, original.content,
    ]
    assert item.artifacts[0] == Artifact(
        kind="summary", position="lead", format="text", body='A <summary> & "fact"',
        action="ai_summary", action_index=0,
    )
    if mode == "bilingual":
        assert item.artifacts[1] == Artifact(
            kind="translation", position="lead", format="html", body=translated(original.content),
            action="ai_translate", action_index=1,
        )
    else:
        assert len(item.artifacts) == 1
    expected = (
        "<p><strong>AI 摘要</strong></p><p>A &lt;summary&gt; &amp; &quot;fact&quot;</p><hr>"
        + ("<p><strong>AI 翻译</strong></p>" + translated(original.content) + "<hr>"
           if mode == "bilingual" else "")
        + "<p><strong>原文</strong></p>" + item.content
    )
    output = rendered_item(item)
    assert output.findtext("description") == expected
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == expected
    assert expected.count("AI 摘要") == 1
    assert expected.count("AI 翻译") == (1 if mode == "bilingual" else 0)
    assert expected.count("A &lt;summary&gt;") == 1
    detail = poller.store.run_detail("summary-translation")["items"][0]["actions"]
    assert detail[0]["artifacts"] == [item.artifacts[0].model_dump()]
    assert detail[1]["artifacts"] == [a.model_dump() for a in item.artifacts[1:]]


def test_translation_then_summary_preserves_lead_production_order(tmp_path):
    ai = fixture_ai()
    original = article()
    poller = queue(tmp_path, [translate_step(mode="bilingual"), summary_step()], ai, original)
    asyncio.run(poller.run_once())
    (item,) = poller.store.latest(1)
    assert [(a.kind, a.position) for a in item.artifacts] == [
        ("translation", "lead"), ("summary", "lead"),
    ]
    assert ai.summarize.call_args.args[1] == "Read the guide."
    assert rendered_item(item).findtext("description") == (
        "<p><strong>AI 翻译</strong></p>" + translated(original.content) + "<hr>"
        "<p><strong>AI 摘要</strong></p><p>A &lt;summary&gt; &amp; &quot;fact&quot;</p><hr>"
        + "<p><strong>原文</strong></p>" + original.content
    )


def test_two_summaries_append_in_chain_order_without_summarizing_each_other(tmp_path):
    ai = fixture_ai()
    ai.summarize.side_effect = ["First summary.", "Second summary."]
    original = article()
    poller = queue(tmp_path, [summary_step(), summary_step()], ai, original)
    asyncio.run(poller.run_once())
    (item,) = Store(Database(poller.store.database.path), poller.workflow.id).latest(1)
    assert item.content == original.content and item.summary == original.summary
    assert [call.args[1] for call in ai.summarize.await_args_list] == [
        "Read the guide.", "Read the guide.",
    ]
    assert [(a.body, a.action, a.action_index) for a in item.artifacts] == [
        ("First summary.", "ai_summary", 0), ("Second summary.", "ai_summary", 1),
    ]
    assert rendered_item(item).findtext("description") == (
        "<p><strong>AI 摘要</strong></p><p>First summary.</p><hr>"
        "<p><strong>AI 摘要</strong></p><p>Second summary.</p><hr>"
        "<p><strong>原文</strong></p>" + original.content
    )


def test_generic_outputs_append_and_consumers_must_declare_kinds(tmp_path, monkeypatch):
    async def produce(item, params, context):
        assert item.artifacts == []
        return ActionResult(item, artifacts=[
            ArtifactOutput(kind="summary", position="lead", format="text", body="Summary"),
            ArtifactOutput(kind="translation", position="trail", format="html", body="<p>译文</p>"),
        ])

    async def rewrite(item, params, context):
        assert item.artifacts == []
        return ActionResult(item.model_copy(update={"content": "<p>Rewritten body.</p>"}))

    async def consume(item, params, context):
        assert [a.kind for a in item.artifacts] == ["summary"]
        assert item.artifacts[0].action == "fixture_output"
        assert item.content == "<p>Rewritten body.</p>"
        return ActionResult(item, artifacts=[
            ArtifactOutput(kind="note", position="lead", format="text", body="Explicit consumer"),
        ])

    for action in (
        Action("fixture_output", StrictModel, produce),
        Action("fixture_rewrite", StrictModel, rewrite),
        Action("fixture_consumer", StrictModel, consume, consumes_artifacts=("summary",)),
    ):
        monkeypatch.setitem(registry(), action.name, action)
    poller = queue(tmp_path, [
        {"type": "fixture_output"}, {"type": "fixture_rewrite"},
        {"type": "fixture_consumer"}, {"type": "fixture_output"},
    ], fixture_ai())
    asyncio.run(poller.run_once(run_id="generic"))
    (item,) = poller.store.latest(1)
    assert [(a.kind, a.action_index) for a in item.artifacts] == [
        ("summary", 0), ("translation", 0), ("note", 2), ("summary", 3), ("translation", 3),
    ]
    assert item.content == "<p>Rewritten body.</p>"
    audits = poller.store.run_detail("generic")["items"][0]["actions"]
    assert [[a["action_index"] for a in step["artifacts"]] for step in audits] == [
        [0, 0], [], [2], [3, 3],
    ]


def interrupt_after_checkpoint(poller, monkeypatch, index=0):
    finish = poller.store.finish_action

    def checkpoint(*args, **kwargs):
        finish(*args, **kwargs)
        if args[1] == index:
            raise asyncio.CancelledError()

    monkeypatch.setattr(poller.store, "finish_action", checkpoint)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(poller.run_once(run_id="before-restart"))


@pytest.mark.parametrize("recovery", ["completed", "failed", "interrupted"])
def test_checkpoint_restores_artifacts_and_saved_plan_without_repeating_summary(
    tmp_path, monkeypatch, recovery
):
    ai = fixture_ai()
    poller = queue(tmp_path, [summary_step(), translate_step(mode="bilingual")], ai)
    interrupt_after_checkpoint(poller, monkeypatch)
    reopened = Store(Database(poller.store.database.path), poller.workflow.id)
    (pending,) = reopened.pending()
    assert pending.plan == poller.workflow.actions
    assert pending.next_action == 1 and not pending.inflight
    assert pending.item.content == article().content
    assert len(pending.item.artifacts) == 1
    assert reopened.latest(1) == []
    with closing(reopened.database.connect()) as db:
        checkpoint = json.loads(db.execute("SELECT item FROM entries").fetchone()[0])
        audit = json.loads(db.execute("SELECT artifacts FROM action_runs").fetchone()[0])
        assert checkpoint["artifacts"] == audit == [pending.item.artifacts[0].model_dump()]
    if recovery == "interrupted":
        reopened.begin_action(pending.row_id)
    elif recovery == "failed":
        # Title succeeds, body fails: neither title nor a partial artifact commits.
        ai.translate.side_effect = ["标题", TimeoutError("fixture-private-value")]
    restarted = Poller(
        # Changing the active chain must not alter the queued plan.
        poller.workflow.model_copy(update={"actions": []}), reopened,
        SourceResponses(**{TECH: [(304, {}, b""), (304, {}, b"")]}), ai, poller.providers,
    )
    asyncio.run(restarted.run_once(run_id="after-restart"))
    (result,) = reopened.latest(1)
    assert result.content == article().content
    assert result.artifacts[0] == pending.item.artifacts[0]
    assert len(result.artifacts) == (2 if recovery == "completed" else 1)
    assert result.title == ("标题" if recovery == "completed" else article().title)
    ai.summarize.assert_awaited_once()
    assert ai.translate.await_count == (0 if recovery == "interrupted" else 2)
    assert reopened.pending() == []
    (audit,) = reopened.run_detail("after-restart")["items"][0]["actions"]
    assert audit["action_index"] == 1 and audit["outcome"] == recovery
    assert audit["artifacts"] == [a.model_dump() for a in result.artifacts[1:]]
    assert "private" not in json.dumps(audit)
    asyncio.run(restarted.run_once())
    assert reopened.latest(1) == [result]
    assert ai.summarize.await_count == 1
    assert ai.translate.await_count == (0 if recovery == "interrupted" else 2)


def test_completed_chain_restores_artifacts_when_interrupted_before_publish(tmp_path, monkeypatch):
    ai = fixture_ai()
    poller = queue(tmp_path, [summary_step(), translate_step(mode="bilingual")], ai)
    interrupt_after_checkpoint(poller, monkeypatch, index=1)
    store = Store(Database(poller.store.database.path), poller.workflow.id)
    (pending,) = store.pending()
    assert pending.next_action == 2 and len(pending.item.artifacts) == 2
    assert store.latest(1) == []
    restarted = Poller(
        poller.workflow, store, SourceResponses(**{TECH: [(304, {}, b"")]}), ai, poller.providers
    )
    asyncio.run(restarted.run_once(run_id="publish-recovery"))
    assert store.latest(1) == [pending.item]
    ai.summarize.assert_awaited_once()
    assert ai.translate.await_count == 2
    assert store.run_detail("publish-recovery")["items"][0]["actions"] == []


def test_checkpoint_and_artifact_audit_commit_atomically(tmp_path):
    ai = fixture_ai()
    poller = queue(tmp_path, [summary_step()], ai)
    with closing(poller.store.database.connect()) as db, db:
        db.executescript("""
            CREATE TRIGGER reject_artifact_audit BEFORE INSERT ON action_runs
            BEGIN SELECT RAISE(ABORT, 'fixture audit failure'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="fixture audit failure"):
        asyncio.run(poller.run_once())
    reopened = Store(Database(poller.store.database.path), poller.workflow.id)
    (pending,) = reopened.pending()
    assert pending.item.artifacts == []
    assert pending.next_action == 0 and pending.inflight
    assert reopened.latest(1) == []
    with closing(reopened.database.connect()) as db:
        assert not db.execute("SELECT 1 FROM action_runs").fetchall()


def test_filter_and_later_summary_read_only_the_current_body(tmp_path):
    ai = fixture_ai()
    ai.summarize.side_effect = ["Initial summary", "Later summary"]
    poller = queue(tmp_path, [
        summary_step(), translate_step(mode="bilingual"),
        {"type": "ai_filter", "ai_config": {"provider": "decision", "model": "gemini-decision-1"}},
        summary_step(),
    ], ai)
    asyncio.run(poller.run_once())
    assert ai.decide.call_args.args[1] == {
        "title": "标题", "source": "Fixture", "excerpt": "Read the guide.",
    }
    assert [call.args[1] for call in ai.summarize.await_args_list] == [
        "Read the guide.", "Read the guide.",
    ]
    assert [a.body for a in poller.store.latest(1)[0].artifacts] == [
        "Initial summary", "<p>阅读指南.</p>", "Later summary",
    ]


def test_empty_body_uses_source_excerpt_without_putting_artifacts_into_body_fields(tmp_path):
    ai = fixture_ai()
    original = article("").model_copy(update={"summary": "<p>Read the guide.</p>"})
    poller = queue(tmp_path, [summary_step(), translate_step(mode="bilingual")], ai, original)
    asyncio.run(poller.run_once())
    (item,) = poller.store.latest(1)
    assert item.content == "" and item.summary == original.summary
    assert ai.summarize.call_args.args[1] == "Read the guide."
    assert ai.translate.call_args.args[1] == original.summary
    assert item.artifacts[1].body == translated(original.summary)
    assert rendered_item(item).findtext("description").endswith(
        "<hr><p><strong>AI 翻译</strong></p>" + translated(original.summary)
        + "<hr><p><strong>原文</strong></p>" + original.summary
    )


def test_empty_body_never_uses_an_artifact_as_summary_input(tmp_path):
    ai = fixture_ai()
    previous = Artifact(
        kind="translation", position="trail", format="html", body="<p>Artifact only</p>",
        action="ai_translate", action_index=0,
    )
    original = article("").model_copy(update={"summary": "", "artifacts": [previous]})
    poller = queue(tmp_path, [summary_step()], ai, original)
    asyncio.run(poller.run_once(run_id="empty-body"))
    (item,) = poller.store.latest(1)
    assert item.artifacts == [previous]
    ai.summarize.assert_not_called()
    audit = poller.store.run_detail("empty-body")["items"][0]["actions"][0]
    assert audit["outcome"] == "completed"
    assert audit["metadata"]["reason"] == "empty_article"
    assert audit["artifacts"] == []


@pytest.mark.parametrize("content", ["<p>Current body.</p>", ""])
def test_feed_merge_partitions_stably_and_escapes_text_once(content):
    item = article(content).model_copy(update={"summary": "<p>Source excerpt.</p>"})
    item.artifacts = [
        Artifact(kind="summary", position="lead", format="text", body="<tag> & data",
                 action="ai_summary", action_index=0),
        Artifact(kind="translation", position="trail", format="html", body="<p>First tail</p>",
                 action="ai_translate", action_index=1),
        Artifact(kind="note", position="lead", format="text", body="Second lead <text>",
                 action="fixture_note", action_index=2),
        Artifact(kind="translation", position="trail", format="html", body="<p>Second tail</p>",
                 action="ai_translate", action_index=3),
    ]
    expected = (
        "<p><strong>AI 摘要</strong></p><p>&lt;tag&gt; &amp; data</p><hr>"
        "<p>Second lead &lt;text&gt;</p><hr>"
        "<p><strong>原文</strong></p>" + (content or "<p>Source excerpt.</p>")
        + "<hr><p><strong>AI 翻译</strong></p><p>First tail</p>"
        "<hr><p><strong>AI 翻译</strong></p><p>Second tail</p>"
    )
    output = rendered_item(item)
    assert output.findtext("description") == output.findtext(f"{{{CONTENT_NS}}}encoded") == expected
    assert item.content == content
    assert [a.action_index for a in item.artifacts] == [0, 1, 2, 3]


@pytest.mark.parametrize("kind,label", [
    ("summary", "AI 摘要"), ("translation", "AI 翻译"), ("future-kind", None),
])
@pytest.mark.parametrize("format", ["text", "html"])
@pytest.mark.parametrize("position", ["lead", "trail"])
def test_artifact_labels_follow_kind_for_each_format_and_position(kind, label, format, position):
    item = article().model_copy(update={"artifacts": [
        Artifact(kind=kind, position=position, format=format, body="<p>Data &amp; text</p>",
                 action="fixture_output", action_index=0),
    ]})
    body = ("<p>&lt;p&gt;Data &amp;amp; text&lt;/p&gt;</p>" if format == "text"
            else "<p>Data &amp; text</p>")
    block = (f"<p><strong>{label}</strong></p>" if label else "") + body
    expected = (
        f"{block}<hr><p><strong>原文</strong></p>{item.content}" if position == "lead"
        else f"{item.content}<hr>{block}"
    )
    output = rendered_item(item)
    assert output.findtext("description") == output.findtext(f"{{{CONTENT_NS}}}encoded") == expected


def test_artifacts_without_a_body_do_not_add_empty_separators():
    item = article("").model_copy(update={"summary": "", "artifacts": [
        Artifact(kind="note", position="lead", format="text", body="Only lead",
                 action="fixture_note", action_index=0),
        Artifact(kind="note", position="trail", format="html", body="<p>Only tail</p>",
                 action="fixture_note", action_index=1),
    ]})
    assert rendered_item(item).findtext("description") == "<p>Only lead</p><hr><p>Only tail</p>"


@pytest.mark.parametrize("content", ["", " \n\t ", "<p><br></p>"])
def test_lead_artifacts_with_an_empty_body_do_not_add_original_label(content):
    item = article(content).model_copy(update={"summary": "", "artifacts": [
        Artifact(kind="summary", position="lead", format="text", body="Summary only",
                 action="ai_summary", action_index=0),
    ]})
    output = rendered_item(item)
    for tag in ("description", f"{{{CONTENT_NS}}}encoded"):
        assert "<strong>AI 摘要</strong>" in output.findtext(tag)
        assert "<strong>原文</strong>" not in output.findtext(tag)
    assert item.content == content and item.summary == ""
    assert len(item.artifacts) == 1


def test_image_only_body_receives_original_label_and_is_preserved():
    body = '<p><img src="https://example.org/photo.jpg" alt="Photo"></p>'
    item = article(body).model_copy(update={"artifacts": [
        Artifact(kind="summary", position="lead", format="text", body="A photo",
                 action="ai_summary", action_index=0),
    ]})
    output = rendered_item(item)
    expected = "<p><strong>AI 摘要</strong></p><p>A photo</p><hr>"
    expected += "<p><strong>原文</strong></p>" + body
    assert output.findtext("description") == output.findtext(f"{{{CONTENT_NS}}}encoded") == expected
    assert item.content == body


def test_empty_lead_that_renders_nothing_does_not_add_original_label():
    item = article().model_copy(update={"artifacts": [
        Artifact(kind="note", position="lead", format="html", body="",
                 action="fixture_note", action_index=0),
    ]})
    output = rendered_item(item)
    assert output.findtext("description") == item.content
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == item.content


@pytest.mark.parametrize("summary,description", [
    ("<p>Source excerpt.</p>", "Source excerpt."),
    ("", "AI 摘要 Old summary. Original."),
])
def test_legacy_inline_blocks_and_description_are_unchanged(summary, description):
    content = "<p><strong>AI 摘要</strong></p><p>Old summary.</p><hr><p>Original.</p>"
    legacy = {**article(content).model_dump(), "summary": summary}
    legacy.pop("artifacts")
    item = Item.model_validate_json(json.dumps(legacy))
    assert item.artifacts == []
    output = rendered_item(item)
    assert output.findtext("description") == description
    assert output.findtext(f"{{{CONTENT_NS}}}encoded") == content


def test_artifact_schema_migration_backs_up_once_and_preserves_legacy_data(tmp_path):
    settings = config(TECH, actions=[summary_step()])
    workflow = settings.workflows[0]
    path = tmp_path / "legacy.sqlite3"
    store = Store(Database(path), workflow.id)
    source = workflow.sources[0]
    legacy = article("<p><strong>AI 摘要</strong></p><p>Old summary.</p><hr><p>Original.</p>")
    store.ingest(source.key, [legacy], {"etag": "legacy-v1"}, [])
    pending = article().model_copy(update={"guid": "pending"})
    store.ingest(source.key, [pending], {"etag": "legacy-v2"}, workflow.actions)
    store.start_run("old-run", 1)
    store.record_pending("old-run", store.pending()[0])
    with closing(store.database.connect()) as db, db:
        db.execute("ALTER TABLE action_runs DROP COLUMN artifacts")
        db.execute(
            "INSERT INTO action_runs(entry_id,action_index,action,outcome,metadata,run_id,created_at) "
            "VALUES(2,0,'ai_summary','failed','{}','old-run',1)"
        )
        rows = db.execute("SELECT id,item FROM entries").fetchall()
        for row in rows:
            raw = json.loads(row["item"])
            raw.pop("artifacts")
            db.execute("UPDATE entries SET item=? WHERE id=?", (json.dumps(raw), row["id"]))
    original_feed = _render_feed(workflow, "https://example.net/feed", store.latest_entries(10))
    with closing(store.database.connect()) as db:
        original_items = [tuple(row) for row in db.execute("SELECT id,item,plan FROM entries")]
    reopened = Store(Database(path), workflow.id)
    backup = path.with_name(path.name + ".pre-artifacts.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    original_backup = backup.read_bytes()
    with closing(sqlite3.connect(backup)) as db:
        assert "artifacts" not in {row[1] for row in db.execute("PRAGMA table_info(action_runs)")}
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 1
    Database(path)
    assert backup.read_bytes() == original_backup
    with closing(reopened.database.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT id,item,plan FROM entries")] == original_items
        assert json.loads(db.execute("SELECT artifacts FROM action_runs").fetchone()[0]) == []
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert reopened.validators(source.key) == {"If-None-Match": "legacy-v2"}
    assert reopened.pending()[0].plan == workflow.actions
    assert reopened.pending()[0].item.artifacts == []
    assert reopened.run_detail("old-run")["items"][0]["actions"][0]["artifacts"] == []
    assert _render_feed(workflow, "https://example.net/feed", reopened.latest_entries(10)) == original_feed
