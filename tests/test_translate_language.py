import asyncio
import json
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from test_ai_translate import (
    action_records,
    article,
    chat_response,
    context,
    queued,
    step,
    translated,
)
from test_ai_translate import (
    sdk as transport_fixture,
)
from test_artifacts import queue, rendered_item, summary_step
from test_pipeline import TECH, config

from rss_pipeline.actions.ai_translate import Params, run
from rss_pipeline.ai import LANGUAGE_DETECTION_TIMEOUT, LanguageDetection
from rss_pipeline.items import Artifact, Item
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

sdk = transport_fixture


def clients(language="zh-Hans", matches_target=True):
    return SimpleNamespace(
        detect_language=AsyncMock(return_value=LanguageDetection(
            language=language, matches_target=matches_target,
        )),
        translate=AsyncMock(side_effect=lambda _, source, lang: translated(source)),
        summarize=AsyncMock(return_value="An English summary"),
    )


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
@pytest.mark.parametrize("target", ["zh", "简体中文"])
def test_chinese_skips_both_modes_without_translation_or_artifact(tmp_path, mode, target, caplog):
    ai = clients()
    original = article("<p>这是一篇中文文章，介绍 API 和 Python 的实际用法。</p>", "An English title")
    poller = queue(tmp_path, [step(
        mode=mode, target_language=target, skip_if_same_language=True,
    )], ai, original)
    with caplog.at_level("INFO", logger="rss_pipeline.poller"):
        asyncio.run(poller.run_once(run_id="chinese"))
    (item,) = poller.store.latest(1)
    assert item.model_dump(exclude={"action_state"}) == original.model_dump(exclude={"action_state"})
    assert rendered_item(item).findtext("description") == original.summary
    ai.translate.assert_not_called()
    ai.detect_language.assert_awaited_once()
    outcome, metadata = action_records(poller.store)[0]
    assert outcome == "skipped"
    assert metadata["translation_status"] == "skipped"
    assert metadata["detected_language"] == "zh-Hans"
    assert metadata["reason"] == "same_language"
    assert "outcome=skipped language=zh-Hans" in caplog.text
    detail = poller.store.run_detail("chinese")
    assert detail["status"] == "ok" and detail["action_failed_count"] == 0
    assert detail["items"][0]["actions"][0]["artifacts"] == []


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_english_translates_and_ignores_chinese_title_or_summary_artifact(tmp_path, mode):
    ai = clients("en", False)
    original = article().model_copy(update={"title": "中文标题"})
    poller = queue(tmp_path, [summary_step(), step(
        mode=mode, skip_if_same_language=True,
    )], ai, original)
    asyncio.run(poller.run_once())
    (item,) = poller.store.latest(1)
    assert item.content == (original.content if mode == "bilingual" else translated(original.content))
    assert [a.kind for a in item.artifacts] == (
        ["summary", "translation"] if mode == "bilingual" else ["summary"]
    )
    assert "summary" not in ai.detect_language.call_args.args[1]["body"]
    assert ai.detect_language.call_args.args[1] == {
        "title": "中文标题", "body": "Read the guide.",
    }
    assert ai.translate.await_count == 2
    assert action_records(poller.store)[1][1]["translation_status"] == "translated"
    assert action_records(poller.store)[1][1]["reason"] == "different_language"


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
def test_disabled_option_does_not_detect_even_for_chinese(mode):
    ai = clients()
    original = article("<p>中文正文</p>")
    result = asyncio.run(run(original, Params(mode=mode), context(ai)))
    ai.detect_language.assert_not_called()
    assert ai.translate.await_count == 2
    assert result.metadata == {} and not result.skipped
    assert result.item.action_state == {}


@pytest.mark.parametrize("limit", [40, 2200])
def test_bounded_current_body_fallback_and_empty_body(limit):
    ai = clients("en", False)
    artifact = Artifact(
        kind="summary", position="lead", format="text", body="SHOULD NOT BE SENT",
        action="ai_summary", action_index=0,
    )
    original = article("", "T" * 500).model_copy(update={
        "summary": "<p>" + "Read the guide. " * 900 + "TAIL_SECRET</p>",
        "artifacts": [artifact],
    })
    asyncio.run(run(original, Params(
        skip_if_same_language=True, detection_max_input_chars=limit,
    ), context(ai)))
    sent = ai.detect_language.call_args.args[1]
    assert len(sent["title"]) == 300 and len(sent["body"]) == limit
    assert "TAIL_SECRET" not in json.dumps(sent)
    assert "SHOULD NOT BE SENT" not in json.dumps(sent)
    ai.detect_language.reset_mock()
    result = asyncio.run(run(
        article("").model_copy(update={"summary": ""}),
        Params(skip_if_same_language=True), context(ai),
    ))
    ai.detect_language.assert_not_called()
    assert result.metadata["reason"] == "uncertain_language" and not result.skipped


@pytest.mark.parametrize("mode", ["replace", "bilingual"])
@pytest.mark.parametrize("failure,reason", [
    (TimeoutError("fixture-private-key"), "detection_timeout"),
    (RuntimeError("fixture-private-key"), "detection_failed"),
    (LanguageDetection(), "uncertain_language"),
    (LanguageDetection(language="en"), "uncertain_language"),
])
def test_detection_failure_timeout_or_uncertainty_translates(tmp_path, mode, failure, reason):
    ai = clients()
    if isinstance(failure, Exception):
        ai.detect_language.side_effect = failure
    else:
        ai.detect_language.return_value = failure
    poller = queue(tmp_path, [step(mode=mode, skip_if_same_language=True)], ai)
    asyncio.run(poller.run_once())
    ai.translate.assert_awaited()
    outcome, metadata = action_records(poller.store)[0]
    assert outcome == "completed" and metadata["translation_status"] == "translated"
    assert metadata["reason"] == reason
    assert "fixture-private-key" not in json.dumps(metadata)
    assert poller.store.latest(1)[0].title == "标题"


def test_detection_has_real_short_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr("rss_pipeline.actions.ai_translate.LANGUAGE_DETECTION_TIMEOUT", 0.01)
    ai = clients()
    cancelled = False

    async def blocked(*args):
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        finally:
            cancelled = True

    ai.detect_language.side_effect = blocked
    poller = queue(tmp_path, [step(skip_if_same_language=True)], ai)
    asyncio.run(poller.run_once())
    assert cancelled
    assert action_records(poller.store)[0][1]["reason"] == "detection_timeout"
    assert ai.translate.await_count == 2


@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
def test_custom_detection_reference_uses_litellm_and_short_budget(tmp_path, sdk, protocol):
    poller, _ = queued(tmp_path, sdk)
    provider = poller.providers["chat"].model_copy(update={
        "id": "cheap", "protocol": protocol,
    })
    poller.providers["cheap"] = provider
    poller.ai.credentials = {"CHAT_API_KEY": "translate-key", "CHEAP_API_KEY": "detect-key"}
    poller.workflow.actions[0].params = {
        "skip_if_same_language": True,
        "detection_ai_config": {"provider": "cheap", "model": provider.models[0].id},
    }
    # The plan in SQLite, rather than later workflow edits, drives pending work.
    with closing(poller.store.database.connect()) as db, db:
        db.execute("UPDATE entries SET plan=?", (json.dumps([
            s.model_dump(mode="json") for s in poller.workflow.actions
        ]),))
    response = '{"language":"zh-Hans","matches_target":true}'
    sdk.acompletion.return_value = chat_response(response)
    sdk.aresponses.return_value = {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": response}]}],
    }
    asyncio.run(poller.run_once())
    method = sdk.aresponses if protocol == "openai-responses" else sdk.acompletion
    method.assert_awaited_once()
    kwargs = method.call_args.kwargs
    assert kwargs["api_key"] == "detect-key" and kwargs["timeout"] == LANGUAGE_DETECTION_TIMEOUT < 60
    assert kwargs["num_retries"] == 0
    assert kwargs.get("max_output_tokens", kwargs.get("max_tokens")) == 256
    prompt = kwargs.get("instructions") or kwargs["messages"][0]["content"]
    assert "dominant" in prompt and "BODY" in prompt and "mixed-language" in prompt
    assert "Simplified/Traditional" in prompt and "ignore code" in prompt
    assert action_records(poller.store)[0][1]["detection_provider"] == "cheap"
    assert action_records(poller.store)[0][0] == "skipped"


@pytest.mark.parametrize("reply", [
    "not JSON", "{}", '{"language":"unknown","matches_target":true}',
    '{"language":"zh","matches_target":"true"}',
    '{"language":null,"matches_target":true}',
    '{"language":"zh","matches_target":null}',
    '{"language":"und","matches_target":true}',
    '{"language":"mul","matches_target":true}',
    '{"language":"zxx","matches_target":true}',
    '```json\n{"language":"zh","matches_target":true}\n```',
])
def test_malformed_or_ambiguous_detection_reply_never_skips(tmp_path, sdk, reply):
    poller, _ = queued(tmp_path, sdk, params={"skip_if_same_language": True})
    sdk.acompletion.side_effect = [chat_response(reply), chat_response("标题"), chat_response("<p>阅读指南。</p>")]
    asyncio.run(poller.run_once())
    assert sdk.acompletion.await_count == 3
    assert poller.store.latest(1)[0].content == "<p>阅读指南。</p>"
    assert action_records(poller.store)[0][1]["translation_status"] == "translated"


@pytest.mark.parametrize("reference", [
    {"provider": "missing", "model": "x"},
    {"provider": "chat", "model": "missing"},
    "chat", {"provider": "chat"},
    {"provider": "decision", "model": "gemini-decision-1"},
])
def test_secondary_reference_validation(reference):
    with pytest.raises(ValidationError, match="detection_ai_config"):
        config(TECH, actions=[step(skip_if_same_language=True, detection_ai_config=reference)])


@pytest.mark.parametrize("limit", [0, 50_001])
def test_detection_sample_limit_validation(limit):
    with pytest.raises(ValidationError):
        Params(detection_max_input_chars=limit)


@pytest.mark.parametrize("failure", [False, True])
def test_detection_checkpoint_reused_across_failure_restart_and_rerun(tmp_path, failure):
    ai = clients("en", False)
    if failure:
        ai.detect_language.side_effect = RuntimeError("private")
    ai.translate.side_effect = RuntimeError("translation-private")
    poller = queue(tmp_path, [step(skip_if_same_language=True)], ai)
    asyncio.run(poller.run_once())
    assert action_records(poller.store)[0][0] == "failed"
    assert action_records(poller.store)[0][1]["translation_status"] == "failed"
    # Requeue the same checkpoint explicitly, including a fresh Database/Store.
    with closing(poller.store.database.connect()) as db, db:
        saved = Item.model_validate_json(db.execute("SELECT item FROM entries").fetchone()[0])
        assert saved.action_state and saved.content == article().content
        db.execute("UPDATE entries SET state='pending',next_action=0,inflight=0")
    ai.translate.side_effect = lambda _, source, lang: translated(source)
    restarted = Poller(
        poller.workflow, Store(Database(poller.store.database.path), "tech"),
        poller.fetcher, ai, poller.providers,
    )
    restarted.fetcher.responses[TECH].append((304, {}, b""))
    asyncio.run(restarted.run_once())
    ai.detect_language.assert_awaited_once()
    metadata = action_records(restarted.store)[1][1]
    assert metadata["detection_cached"] and metadata["translation_status"] == "translated"
    assert metadata["reason"] == ("detection_failed" if failure else "different_language")


def test_cached_skip_survives_restart_and_artifacts_remain_separate(tmp_path):
    ai = clients()
    poller = queue(tmp_path, [summary_step(), step(skip_if_same_language=True)], ai)
    asyncio.run(poller.run_once())
    before = poller.store.latest(1)[0]
    with closing(poller.store.database.connect()) as db, db:
        db.execute("UPDATE entries SET state='pending',next_action=1,inflight=0")
    poller.store = Store(Database(poller.store.database.path), "tech")
    poller.fetcher.responses[TECH].append((304, {}, b""))
    asyncio.run(poller.run_once())
    assert poller.store.latest(1) == [before]
    assert [a.kind for a in before.artifacts] == ["summary"]
    ai.translate.assert_not_called()
    ai.detect_language.assert_awaited_once()
    assert action_records(poller.store)[2][1]["detection_cached"]


def test_unavailable_detection_provider_fails_open_for_queued_plan():
    ai = clients()
    result = asyncio.run(run(article(), Params(
        skip_if_same_language=True, detection_ai_config={"provider": "removed", "model": "cheap"},
    ), replace(context(ai), providers={})))
    ai.detect_language.assert_not_called()
    assert ai.translate.await_count == 2
    assert result.metadata["reason"] == "detection_failed"


def test_detection_is_on_disk_before_translation_is_attempted(tmp_path):
    ai = clients("en", False)
    poller = queue(tmp_path, [step(skip_if_same_language=True)], ai)

    async def interrupted(*args):
        # A process interruption here must leave the detection result on disk,
        # even though finish_action has not run and no translated output exists.
        with closing(poller.store.database.connect()) as db:
            row = db.execute("SELECT item,next_action,inflight FROM entries").fetchone()
        saved = Item.model_validate_json(row["item"])
        assert saved.action_state["ai_translate.language_detection"]["简体中文"]["detected_language"] == "en"
        assert saved.content == article().content and saved.artifacts == []
        assert row["next_action"] == 0 and row["inflight"] == 1
        raise asyncio.CancelledError

    ai.translate.side_effect = interrupted
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(poller.run_once())
    assert action_records(poller.store) == []
    ai.detect_language.assert_awaited_once()


def test_skipped_translation_continues_the_chain_with_original_body(tmp_path):
    ai = clients()
    original = article("<p>这是一篇中文文章。</p>")
    poller = queue(tmp_path, [step(skip_if_same_language=True), summary_step()], ai, original)
    asyncio.run(poller.run_once())
    ai.translate.assert_not_called()
    ai.summarize.assert_awaited_once()
    assert ai.summarize.call_args.args[1] == "这是一篇中文文章。"
    assert [record[0] for record in action_records(poller.store)] == ["skipped", "completed"]
    assert [a.kind for a in poller.store.latest(1)[0].artifacts] == ["summary"]
