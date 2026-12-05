from copy import deepcopy

import pytest

from rss_pipeline.migration import migrate_v1

CPA = "http://cli-proxy-api:8317/v1"


def legacy_workflow(workflow_id, actions=()):
    return {
        "id": workflow_id,
        "title": "中文技术资讯",
        "interval": "30m",
        "sources": [
            {
                "id": "example",
                "url": "https://example.org/feed?access_key=fixture",
                "full_text": True,
            }
        ],
        "output": {"token_env": "TECH_NEWS_FEED_TOKEN"},
        "actions": list(actions),
    }


def test_migration_preserves_workflow_order_model_and_sources():
    workflow = legacy_workflow(
        "tech",
        [
            {"ai_filter": {"criteria": "source notes", "threshold": 0.85}},
            "full_text",
            {"ai_summary": {"model": "gpt-6.1-sol", "lang": "zh"}},
        ],
    )
    raw = {"workflows": [workflow]}
    snapshot = deepcopy(raw)

    migrated = migrate_v1(raw, CPA)

    assert raw == snapshot
    assert migrated == {
        "ai": {
            "configs": [
                {
                    "id": "gemini-decision",
                    "kind": "decision",
                    "provider": "gemini-decisions",
                    "api_key_env": "GEMINI_API_KEY",
                    "model": "gemini-decision-1",
                },
                {
                    "id": "cpa-main",
                    "kind": "chat",
                    "provider": "openai-compatible",
                    "base_url": CPA,
                    "api_key_env": "CPA_API_KEY",
                    "model": "gpt-6.1-sol",
                },
            ],
        },
        "workflows": [
            {
                "id": "tech",
                "title": "中文技术资讯",
                "interval": "30m",
                "keep_latest": 50,
                "token_env": "TECH_NEWS_FEED_TOKEN",
                "sources": workflow["sources"],
                "actions": [
                    {
                        "type": "ai_filter",
                        "ai_config": "gemini-decision",
                        "params": {"criteria": "source notes", "threshold": 0.85},
                    },
                    {"type": "full_text", "params": {}},
                    {"type": "ai_summary", "ai_config": "cpa-main", "params": {"lang": "zh"}},
                ],
            },
        ],
    }
    assert migrate_v1(migrated, CPA) is None


def test_migration_keeps_shared_models_shared_and_other_actions_generic():
    shared_params = {"model": "gpt-6.1-sol"}
    raw = {
        "workflows": [
            legacy_workflow("daily", [{"ai_summary": shared_params}, "ai_summary"]),
            legacy_workflow(
                "weekly",
                [
                    {"ai_summary": shared_params},
                    {"experimental": {"model": "private-model", "options": ["x"]}},
                    {"ai_filter": {"model": "gemini-decision-1", "criteria": "scope"}},
                ],
            ),
        ]
    }
    raw["workflows"][1]["output"]["keep_latest"] = 15

    migrated = migrate_v1(raw, None)

    assert migrated == migrate_v1(raw, None)
    profiles = migrated["ai"]["configs"]
    assert [(profile["id"], profile["model"]) for profile in profiles] == [
        ("cpa-main", "gpt-6.1-sol"),
        ("cpa-main-2", "gemini-flash-lite-latest"),
        ("gemini-decision", "gemini-decision-1"),
    ]
    assert all("base_url" not in profile for profile in profiles)
    daily, weekly = migrated["workflows"]
    assert [action["ai_config"] for action in daily["actions"]] == ["cpa-main", "cpa-main-2"]
    assert weekly["keep_latest"] == 15
    assert weekly["actions"][0]["ai_config"] == "cpa-main"
    assert weekly["actions"][1] == {
        "type": "experimental",
        "params": {"model": "private-model", "options": ["x"]},
    }
    assert shared_params == {"model": "gpt-6.1-sol"}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"other": ["configuration"]},
        {"workflows": []},
        {"workflows": [legacy_workflow("x", [{"ai_summary": "invalid"}])]},
        {"workflows": [legacy_workflow("x", [{"ai_summary": {"model": None}}])]},
        {"workflows": [legacy_workflow("x"), {"id": "flat", "token_env": "FLAT_TOKEN"}]},
        {"workflows": [{"id": "x", "output": {"keep_latest": 20}}]},
        {"workflows": [{"id": "x", "output": {"token_env": "TOKEN", "source": "unsupported"}}]},
    ],
)
def test_migration_leaves_nonlegacy_or_invalid_shapes_for_validation(raw):
    assert migrate_v1(raw, CPA) is None
