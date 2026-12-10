import asyncio
import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rss_pipeline.ai import AIClients, ResolvedAI
from rss_pipeline.ai_runtime.usage import (
    ModelCall,
    UsageStore,
    estimate_tokens,
    normalize_usage,
    usage_scope,
)
from rss_pipeline.config import AIProvider
from rss_pipeline.store import Database


def model(protocol="openai-chat"):
    return ResolvedAI(AIProvider.model_validate({
        "id": "fixture", "name": "Fixture", "source": "custom", "protocol": protocol,
        "api_base": "https://fixture.example/v1", "models": [{"id": "model"}],
    }), "model")


def rows(database):
    with closing(database.connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM ai_usage ORDER BY call_index")]


@pytest.fixture
def ledger(tmp_path):
    database = Database(tmp_path / "usage.sqlite3")
    return database, UsageStore(database)


@pytest.fixture
def sdk(monkeypatch):
    response = {"choices": [{"message": {"content": "generated output"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 12,
                          "prompt_tokens_details": {"cached_tokens": 30}}}
    sdk = SimpleNamespace(
        acompletion=AsyncMock(return_value=response),
        aresponses=AsyncMock(return_value={
            "status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "generated output"}]}],
            "usage": {"input_tokens": 100, "output_tokens": 12,
                      "input_tokens_details": {"cached_tokens": 30}},
        }),
        adecisions=AsyncMock(return_value={
            "answers": [{"name": "drop", "type": "predicate", "probability": 0.1}],
            "usage": {"input_tokens": 100, "output_tokens": 12,
                      "input_tokens_details": {"cached_tokens": 30}},
        }),
        aspeech=AsyncMock(return_value={"content": b"fixture-audio", "usage": {
            "input_tokens": 100, "output_tokens": 12,
            "input_tokens_details": {"cached_tokens": 30}}}),
    )
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda _: sdk)
    return sdk


@pytest.mark.parametrize("usage,protocol,expected", [
    ({"prompt_tokens": 100, "completion_tokens": 9,
      "prompt_tokens_details": {"cached_tokens": 20, "cache_creation_tokens": 10}},
     "openai-chat", (70, 9, 20, 10, True, "provider")),
    ({"input_tokens": 100, "output_tokens": 9,
      "input_tokens_details": {"cached_tokens": 20}},
     "openai-responses", (80, 9, 20, 0, True, "provider")),
    ({"input_tokens": 70, "output_tokens": 9, "cache_read_input_tokens": 20,
      "cache_creation_input_tokens": 10},
     "anthropic", (70, 9, 20, 10, True, "provider")),
    ({"promptTokenCount": 100, "candidatesTokenCount": 7, "thoughtsTokenCount": 2,
      "cachedContentTokenCount": 20},
     "gemini", (80, 9, 20, 0, True, "provider")),
    ({"prompt_tokens": 100, "completion_tokens": 9},
     "openai-chat", (100, 9, 0, 0, False, "provider")),
    ({"prompt_tokens": 0, "completion_tokens": 0},
     "openai-chat", (0, 0, 0, 0, False, "provider")),
    ({}, "openai-chat", (11, 3, 0, 0, False, "estimated")),
    ({"input_tokens": 7}, "openai-responses", (7, 3, 0, 0, False, "partial_estimated")),
    ({"input_tokens": -1, "output_tokens": True, "total_tokens": 99},
     "openai-chat", (11, 3, 0, 0, False, "estimated")),
])
def test_normalization(usage, protocol, expected):
    result = normalize_usage(usage, protocol=protocol, input_estimate=11, output_estimate=3)
    assert (result.input_tokens, result.output_tokens, result.cache_read_tokens,
            result.cache_write_tokens, result.cache_detail_known, result.usage_quality) == expected


def test_estimator_accounts_for_cjk_and_latin():
    assert estimate_tokens("中文汉字abcd") == 5
    assert estimate_tokens("") == 0


@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
def test_every_client_operation_has_one_row_and_no_content(ledger, sdk, protocol):
    database, store = ledger
    clients = AIClients({"FIXTURE_API_KEY": "credential-must-not-persist"}, usage_store=store)

    async def run():
        with usage_scope(store, actor_kind="user", user_id="initiator", feed_id="feed",
                         guid="guid", kind="translation", request_id="request"):
            await clients.summarize(model(protocol), "private article", "zh")
            await clients.translate(model(protocol), "private article", "zh")
            await clients.optimize_prompt(model(protocol), "private prompt")
            await clients.decide(model(protocol), {"excerpt": "private article"}, "private rules")
            await clients.synthesize(model(protocol), "private article")
    asyncio.run(run())
    records = rows(database)
    assert len(records) == 5
    assert [row["call_index"] for row in records] == list(range(5))
    assert len({row["usage_id"] for row in records}) == 5
    for row in records:
        assert (row["actor_kind"], row["user_id"], row["feed_id"], row["guid"]) == (
            "user", "initiator", "feed", "guid")
        assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"]) == (70, 12, 30)
        assert row["status"] == "completed" and row["usage_quality"] == "provider"
        assert row["cost_usd"] is None and row["price_version_id"] is None
    encoded = json.dumps(records)
    for text in ("private article", "private prompt", "private rules", "generated output",
                 "credential-must-not-persist", "Summarize", "Faithfully translate"):
        assert text not in encoded


@pytest.mark.parametrize("failure", ["provider", "invalid", "cancel"])
def test_failures_and_cancellation_finalize_once(ledger, sdk, failure):
    database, store = ledger
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=store)

    async def run():
        if failure == "provider":
            sdk.acompletion.side_effect = TimeoutError("private prompt and credential")
        elif failure == "invalid":
            sdk.acompletion.return_value["choices"] = []
        else:
            async def cancel(**kwargs):
                raise asyncio.CancelledError
            sdk.acompletion.side_effect = cancel
        with usage_scope(store, actor_kind="workflow", workflow_id="feed", feed_id="feed",
                         guid="guid", kind="ai_summary", request_id="failed-request"):
            with pytest.raises(asyncio.CancelledError if failure == "cancel" else Exception):
                await clients.summarize(model(), "private article", "zh")
    asyncio.run(run())
    record, = rows(database)
    assert record["status"] == ("aborted" if failure == "cancel" else "failed")
    assert record["usage_quality"] == {
        "provider": "estimated", "invalid": "provider", "cancel": "partial_estimated",
    }[failure]
    assert record["error_code"] in {"provider_timeout", "provider_protocol_error", "cancelled"}
    assert "private" not in json.dumps(record)
    assert record["user_id"] is None


def test_missing_credentials_do_not_create_phantom_calls(ledger, sdk):
    database, store = ledger
    with pytest.raises(ValueError, match="credential"):
        asyncio.run(AIClients({}, usage_store=store).summarize(model(), "text", "zh"))
    assert rows(database) == []
    sdk.acompletion.assert_not_called()


def test_real_sdk_usage_objects_keep_cache_write_and_missing_dimensions_distinct(ledger):
    from litellm import ModelResponse, Usage
    from litellm.types.decisions import DecisionsUsage, OpenAIDecisionUsage

    database, store = ledger
    inputs = [
        ModelResponse(usage=Usage(prompt_tokens=100, completion_tokens=12,
                                  cache_read_input_tokens=20, cache_creation_input_tokens=10)),
        {"usage": OpenAIDecisionUsage(input_tokens=100, output_tokens=12, total_tokens=112,
                                     input_tokens_details={"cached_tokens": 20,
                                                           "cache_write_tokens": 10})},
        {"usage": DecisionsUsage(input_tokens=100, output_tokens=12, cached_tokens=20,
                                 cache_write_tokens=10)},
        {"usage": DecisionsUsage(input_tokens=100)},
    ]

    async def run():
        with usage_scope(store, request_id="sdk-objects"):
            for response in inputs:
                async with ModelCall(model(), "ai_filter", ("input",), store) as call:
                    call.capture(response)
                    call.add_output("中文abcd")
    asyncio.run(run())
    records = rows(database)
    assert len(records) == 4
    assert all((r["input_tokens"], r["output_tokens"], r["cache_read_tokens"],
                r["cache_write_tokens"], r["usage_quality"]) == (70, 12, 20, 10, "provider")
               for r in records[:3])
    assert (records[3]["input_tokens"], records[3]["output_tokens"],
            records[3]["cache_detail_known"], records[3]["usage_quality"]) == (
        100, 3, 0, "partial_estimated",
    )


@pytest.mark.parametrize("mode", ["provider", "missing_final", "abort"])
def test_streaming_boundary_captures_final_usage_or_estimates_deltas(ledger, mode):
    database, store = ledger

    async def run():
        with usage_scope(store, actor_kind="user", user_id="alice", request_id="stream"):
            try:
                async with ModelCall(model(), "summary", ("private input",), store) as call:
                    for text in ("中文", "abcd", "efgh"):
                        call.add_output(text)
                    if mode == "provider":
                        response = {"usage": {"prompt_tokens": 20, "completion_tokens": 10}}
                        call.capture(response)
                        call.capture(response)  # Cumulative chunks replace, never sum.
                    if mode == "abort":
                        raise asyncio.CancelledError
            except asyncio.CancelledError:
                pass
    asyncio.run(run())
    record, = rows(database)
    assert record["usage_quality"] == {
        "provider": "provider", "missing_final": "estimated", "abort": "partial_estimated",
    }[mode]
    assert record["output_tokens"] == (10 if mode == "provider" else 4)
    assert record["status"] == ("aborted" if mode == "abort" else "completed")
