import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_admin import AUTH, admin_client
from test_admin import config_files as config_files

from rss_pipeline.actions.ai_filter import DEFAULT_CRITERIA, Params
from rss_pipeline.ai_catalog import supports_chat
from rss_pipeline.config_file import dump_yaml, read_yaml
from rss_pipeline.config_secrets import SecretStore

URL = "/admin/api/ai/optimize-prompt"
TEXT = "只看有数据的技术分析。广告丢弃，拿不准就留下。"
RESULT = "保留\n有数据的技术分析。\n丢弃\n广告。\n判定要点\n拿不准时保留。"
PAYLOAD = {"provider": "cpa-main", "model": "gpt-6.1-sol", "text": TEXT}


def chat_response(text=RESULT, finish_reason="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish_reason}]}


def responses_response(**changes):
    return {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": RESULT}]}],
        **changes,
    }


@pytest.fixture
def sdk(monkeypatch):
    sdk = SimpleNamespace(
        acompletion=AsyncMock(return_value=chat_response()),
        aresponses=AsyncMock(return_value=responses_response()),
        adecisions=AsyncMock(),
    )
    monkeypatch.setattr("rss_pipeline.ai.import_module", lambda _: sdk)
    return sdk


def test_filter_default_is_versioned_and_exposed_as_editable_schema(config_files):
    assert Params().criteria == DEFAULT_CRITERIA
    assert DEFAULT_CRITERIA.startswith("保留\n")
    assert "\n\n丢弃\n" in DEFAULT_CRITERIA
    assert "\n\n判定要点\n" in DEFAULT_CRITERIA
    assert Params(criteria="我的现有规则").criteria == "我的现有规则"
    with admin_client(config_files) as client:
        response = client.get("/admin/api/schema", headers=AUTH)
        assert response.status_code == 200
        schema = response.json()["actions"]["ai_filter"]["schema"]
        criteria = schema["properties"]["criteria"]
        assert criteria["default"] == DEFAULT_CRITERIA
        assert criteria["format"] == "multiline"
        assert criteria["x-prompt-assist"] is True
        assert "criteria" not in schema.get("required", [])
        assert response.json()["non_chat_model_pattern"]


@pytest.mark.parametrize(
    "protocol,prefix", [("openai-chat", "openai/"), ("openai-responses", "openai/"),
                        ("anthropic", "anthropic/"), ("gemini", "gemini/")],
)
def test_optimize_uses_registry_litellm_and_fixed_instructions(
    config_files, sdk, protocol, prefix,
):
    seed = config_files[0]
    raw = read_yaml(seed.read_text())
    raw["ai"]["providers"][0]["protocol"] = protocol
    seed.write_text(dump_yaml(raw))
    original = seed.read_bytes()
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == 200
    assert response.json() == {"text": RESULT}
    assert response.headers["cache-control"] == "no-store"
    assert seed.read_bytes() == original
    method = sdk.aresponses if protocol == "openai-responses" else sdk.acompletion
    other = sdk.acompletion if protocol == "openai-responses" else sdk.aresponses
    method.assert_awaited_once()
    other.assert_not_called()
    sdk.adecisions.assert_not_called()
    kwargs = method.call_args.kwargs
    assert kwargs["model"] == prefix + PAYLOAD["model"]
    assert kwargs["api_key"] == "env-cpa-fixture"
    assert kwargs["api_base"] == "https://cpa.example.net/v1"
    assert kwargs["timeout"] == 60 and kwargs["num_retries"] == 0
    if protocol == "openai-responses":
        assert kwargs["input"] == TEXT
        instructions = kwargs["instructions"]
    else:
        assert kwargs["messages"][1] == {"role": "user", "content": TEXT}
        assert kwargs["messages"][0]["role"] == "system"
        instructions = kwargs["messages"][0]["content"]
    for requirement in ("language", "Chinese", "never invent, add, remove", "no explanation"):
        assert requirement in instructions


def test_optimize_requires_admin_even_with_invalid_body(config_files, sdk, monkeypatch):
    with admin_client(config_files) as client:
        for headers in ({}, {"Authorization": "Bearer feed-test-token"}):
            response = client.post(URL, headers=headers, content="invalid json")
            assert response.status_code == 401
        monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN")
        assert client.post(URL, headers=AUTH, json=PAYLOAD).status_code == 503
    sdk.acompletion.assert_not_called()


@pytest.mark.parametrize("payload", [
    {}, [], None, {**PAYLOAD, "text": ""}, {**PAYLOAD, "text": " \n "},
    {**PAYLOAD, "text": "a" * 10001}, {**PAYLOAD, "text": 123},
    {**PAYLOAD, "provider": "missing"}, {**PAYLOAD, "model": "unregistered"},
    {**PAYLOAD, "model": ""}, {**PAYLOAD, "extra": "fixture-secret"},
])
def test_invalid_optimize_input_is_rejected(config_files, sdk, payload):
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=payload)
    assert response.status_code == 422
    assert "fixture-secret" not in response.text
    sdk.acompletion.assert_not_called()


@pytest.mark.parametrize("model", [
    "gemini-decision-1", "gemini/gemini-decision-2", "DECISIONS-only", "text-embedding-3-small",
    "dall-e-3", "gpt-image-1", "whisper-1", "tts-1", "imagen-4", "rerank-v3",
])
def test_non_chat_model_families_rejected_by_endpoint_and_picker_rule(config_files, sdk, model):
    assert not supports_chat(model)
    raw = read_yaml(config_files[0].read_text())
    raw["ai"]["providers"][0]["models"].append({"id": model})
    config_files[0].write_text(dump_yaml(raw))
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json={**PAYLOAD, "model": model})
    assert response.status_code == 422
    sdk.acompletion.assert_not_called()


def test_missing_credential_errors_and_saved_key_takes_precedence(config_files, sdk, monkeypatch):
    monkeypatch.delenv("CPA_MAIN_API_KEY")
    with admin_client(config_files) as client:
        assert client.post(URL, headers=AUTH, json=PAYLOAD).status_code == 422
        sdk.acompletion.assert_not_called()
        SecretStore(config_files[1].parent / "secrets.json").write(
            "CPA_MAIN_API_KEY", "stored-fixture-key"
        )
        monkeypatch.setenv("CPA_MAIN_API_KEY", "other-fixture-key")
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == 200
    assert sdk.acompletion.call_args.kwargs["api_key"] == "stored-fixture-key"
    assert "fixture-key" not in response.text


@pytest.mark.parametrize("reply", [
    chat_response(""), chat_response(" \n "), chat_response(None), {"choices": []},
    chat_response(finish_reason="length"), chat_response(finish_reason="content_filter"),
])
def test_empty_or_incomplete_output_is_an_error(config_files, sdk, reply):
    sdk.acompletion.return_value = reply
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == 502
    assert "失败" in response.json()["detail"]
    assert "text" not in response.json()


@pytest.mark.parametrize("changes", [
    {"status": "incomplete"}, {"status": "failed"}, {"status": "cancelled"},
    {"incomplete_details": {"reason": "max_output_tokens"}},
    {"error": "fixture-secret"}, {"output": []},
])
def test_incomplete_responses_output_is_an_error(config_files, sdk, changes):
    raw = read_yaml(config_files[0].read_text())
    raw["ai"]["providers"][0]["protocol"] = "openai-responses"
    config_files[0].write_text(dump_yaml(raw))
    sdk.aresponses.return_value = responses_response(**changes)
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == 502
    assert "fixture-secret" not in response.text


@pytest.mark.parametrize("error,status", [
    (RuntimeError("fixture-secret"), 502), (TimeoutError("fixture-secret"), 504),
    (type("APITimeoutError", (Exception,), {})("fixture-secret"), 504),
])
def test_upstream_errors_are_explicit_and_do_not_leak(config_files, sdk, error, status):
    sdk.acompletion.side_effect = error
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == status
    assert response.json()["detail"]
    assert "fixture-secret" not in response.text
    assert "text" not in response.json()
    assert response.headers["cache-control"] == "no-store"


def test_overall_timeout_bounds_an_unresponsive_upstream(config_files, sdk, monkeypatch):
    async def hang(**kwargs):
        await asyncio.sleep(10)

    sdk.acompletion.side_effect = hang
    monkeypatch.setattr("rss_pipeline.admin.PROMPT_OPTIMIZE_TIMEOUT", 0.01)
    with admin_client(config_files) as client:
        response = client.post(URL, headers=AUTH, json=PAYLOAD)
    assert response.status_code == 504
    assert "超时" in response.json()["detail"]
