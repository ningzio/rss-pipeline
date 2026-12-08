import re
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


def migrate_full_text(raw: object) -> dict | None:
    """Retire boolean switches and preserve implicit off in existing documents."""
    if not isinstance(raw, dict) or not isinstance(raw.get("workflows"), list):
        return None
    migrated = deepcopy(raw)
    changed = False
    for workflow in migrated["workflows"]:
        if not isinstance(workflow, dict) or not isinstance(workflow.get("sources"), list):
            continue
        for source in workflow["sources"]:
            if not isinstance(source, dict):
                continue
            mode = source.get("full_text", False)
            if type(mode) is bool:
                source["full_text"] = "auto" if mode else "off"
                changed = True
    return migrated if changed else None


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

    return migrate_ai_configs(
        {"ai": {"configs": list(profiles.values())}, "workflows": workflows}, cpa_base_url
    )


def migrate_ai_configs(raw: object, cpa_base_url: str | None = None) -> dict | None:
    """Replace profiles with providers; keep credential references as fallback aliases."""
    if not isinstance(raw, dict) or not isinstance(raw.get("ai"), dict):
        return None
    ai = raw["ai"]
    if "configs" not in ai or "providers" in ai or not isinstance(ai["configs"], list):
        return None
    migrated = deepcopy(raw)
    providers = []
    references = {}
    used_names = set()
    for profile in ai["configs"]:
        if not isinstance(profile, dict) or profile.get("provider") not in {
            "openai-compatible",
            "gemini-decisions",
        }:
            return None
        if profile.keys() - {"id", "kind", "provider", "base_url", "api_key_env", "model"}:
            return None
        if not all(
            isinstance(profile.get(key), str) and profile[key]
            for key in ("id", "model", "api_key_env")
        ):
            return None
        original_id = profile["id"]
        if original_id in references:
            return None
        identifier = re.sub(r"[^a-z0-9_-]", "-", original_id.lower())
        if not identifier[0].isalpha():
            identifier = "p-" + identifier
        identifier = identifier[:60]
        candidate, suffix = identifier, 1
        while candidate.upper().replace("-", "_") in used_names:
            suffix += 1
            candidate = f"{identifier}-{suffix}"
        used_names.add(candidate.upper().replace("-", "_"))
        decision = profile["provider"] == "gemini-decisions"
        model = "gemini-decision-1" if decision else profile["model"]
        provider = {
            "id": candidate,
            "name": original_id,
            "source": "builtin" if decision else "custom",
            "legacy_api_key_env": profile["api_key_env"],
            "models": [{"id": model}],
        }
        if candidate != original_id:
            provider["legacy_id"] = original_id
        if decision:
            provider["builtin_id"] = "google"
            if profile.get("base_url"):
                provider["api_base"] = profile["base_url"]
        else:
            provider.update(
                api_base=profile.get("base_url") or cpa_base_url or "https://api.openai.com/v1",
                protocol="openai-chat",
            )
        providers.append(provider)
        references[original_id] = {"provider": candidate, "model": model}
    migrated["ai"].pop("configs")
    migrated["ai"]["providers"] = providers
    for workflow in migrated.get("workflows", []):
        for action in workflow.get("actions", []):
            reference = action.get("ai_config")
            if isinstance(reference, str) and reference in references:
                action["ai_config"] = deepcopy(references[reference])
    return migrated


READER_VIEWS = {
    "x-subscriptions": "social", "photography": "picture", "articles-zh": "article",
    "articles-en": "article", "community": "social", "software-updates": "notification",
}


def migrate_reader_subscriptions(raw: object) -> dict | None:
    """Add the reader mapping without changing stable workflow/source identities.

    Software/blog splitting is deliberately a deployment operation: this migration
    never guesses a private source URL, moves history, or renames an existing ID.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("workflows"), list):
        return None
    if "subscriptions" in raw:
        return None
    migrated = deepcopy(raw)
    subscriptions = []
    for workflow in migrated["workflows"]:
        if not isinstance(workflow, dict) or not isinstance(workflow.get("id"), str):
            return None
        identifier = workflow["id"]
        sources = workflow.get("sources", [])
        if not isinstance(sources, list) or any(
            not isinstance(source, dict) or not isinstance(source.get("view", "article"), str)
            for source in sources
        ):
            return None
        source_views = {source.get("view", "article") for source in sources}
        default_view = next(iter(source_views)) if len(source_views) == 1 else "article"
        workflow.setdefault("view", READER_VIEWS.get(identifier, default_view))
        workflow.setdefault("enabled", True)
        workflow.setdefault("kind", "aggregation")
        subscriptions.append({
            "id": identifier, "workflow_id": identifier,
            "title": workflow.get("title") or identifier, "view": workflow["view"],
            "enabled": True, "kind": workflow["kind"],
        })
    migrated["subscriptions"] = subscriptions
    return migrated
