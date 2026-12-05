from collections import Counter
from copy import deepcopy
from typing import Any

_LEGACY_PROVIDERS = {
    "ai_summary": (
        "cpa-main",
        "chat",
        "openai-compatible",
        "CPA_API_KEY",
        "gemini-flash-lite-latest",
    ),
    "ai_filter": (
        "gemini-decision",
        "decision",
        "gemini-decisions",
        "GEMINI_API_KEY",
        "gemini-decision-1",
    ),
}


def _legacy_action(entry: object) -> tuple[str, dict] | None:
    if isinstance(entry, str) and entry:
        return entry, {}
    if not isinstance(entry, dict) or len(entry) != 1:
        return None
    name, params = next(iter(entry.items()))
    if (
        not isinstance(name, str)
        or not name
        or (params is not None and not isinstance(params, dict))
    ):
        return None
    return name, deepcopy(params) if params is not None else {}


def migrate_v1(raw: object, cpa_base_url: str | None) -> dict[str, Any] | None:
    """Convert a legacy configuration, leaving other documents for normal validation."""
    if not isinstance(raw, dict) or raw.keys() != {"workflows"}:
        return None
    legacy_workflows = raw["workflows"]
    if not isinstance(legacy_workflows, list) or not legacy_workflows:
        return None

    profiles: dict[tuple[str, str], dict[str, str]] = {}
    profile_counts: Counter[str] = Counter()
    workflows = []
    for legacy in legacy_workflows:
        if not isinstance(legacy, dict) or {"keep_latest", "token_env"}.intersection(legacy):
            return None
        output = legacy.get("output")
        if (
            not isinstance(output, dict)
            or not isinstance(output.get("token_env"), str)
            or output.keys() - {"token_env", "keep_latest"}
        ):
            return None
        entries = legacy.get("actions", [])
        if not isinstance(entries, list):
            return None

        actions = []
        for entry in entries:
            parsed = _legacy_action(entry)
            if parsed is None:
                return None
            name, params = parsed
            action = {"type": name, "params": params}
            provider_details = _LEGACY_PROVIDERS.get(name)
            if provider_details is not None:
                prefix, kind, provider, api_key_env, default_model = provider_details
                model = params.pop("model", default_model)
                if not isinstance(model, str) or not model:
                    return None
                profile_key = (kind, model)
                if profile_key not in profiles:
                    profile_counts[kind] += 1
                    count = profile_counts[kind]
                    profile = {
                        "id": prefix if count == 1 else f"{prefix}-{count}",
                        "kind": kind,
                        "provider": provider,
                        "api_key_env": api_key_env,
                        "model": model,
                    }
                    if kind == "chat" and cpa_base_url:
                        profile["base_url"] = cpa_base_url
                    profiles[profile_key] = profile
                action["ai_config"] = profiles[profile_key]["id"]
            actions.append(action)

        workflow = {
            key: deepcopy(value)
            for key, value in legacy.items()
            if key not in {"output", "actions"}
        }
        workflow.update(
            keep_latest=output.get("keep_latest", 50),
            token_env=output["token_env"],
            actions=actions,
        )
        workflows.append(workflow)

    return {"ai": {"configs": list(profiles.values())}, "workflows": workflows}
