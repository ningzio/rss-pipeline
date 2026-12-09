"""Current source membership for public reader output, without changing storage."""

import re
from collections.abc import Iterable

from .config import SourceConfig, SubscriptionConfig, WorkflowConfig


def active_source_keys(
    workflow: WorkflowConfig, subscriptions: Iterable[SubscriptionConfig] = (),
) -> set[str]:
    keys = {source.key for source in workflow.sources if source.enabled}
    for subscription in subscriptions:
        if subscription.kind == "direct" and subscription.workflow_id == workflow.id:
            # Direct subscriptions can identify entries by their subscription or
            # producer ID, without a matching config_sources row. Pausing a
            # subscription stops updates but keeps its published history.
            keys.update(source.key for source in workflow.sources)
            keys.update((subscription.id, subscription.workflow_id))
    return keys


def source_is_visible(source_key: str | None, active_keys: set[str]) -> bool:
    if source_key is None:
        # Legacy NULL provenance cannot reliably identify a removed source.
        # Keep these entries visible pending an explicit provenance audit.
        return True
    return source_key in active_keys


def identify_entry_source(sources: dict[str, SourceConfig], entry) -> SourceConfig | None:
    """Resolve stored provenance or the existing exact legacy link identities."""
    if entry.source_key is not None:
        return sources.get(entry.source_key)
    match = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/releases/tag/.+", entry.item.link)
    if match:
        feed_url = f"https://github.com/{match[1]}/releases.atom".casefold()
        candidates = [
            source for source in sources.values()
            if str(source.url).split("?", 1)[0].casefold() == feed_url
        ]
    elif match := re.fullmatch(
        r"https://(?:x\.com|twitter\.com)/([^/]+)/status/[0-9]+(?:[?#].*)?", entry.item.link,
    ):
        feed = re.compile(r"https?://[^/]+/twitter/user/" + re.escape(match[1]), re.I)
        candidates = [
            source for source in sources.values()
            if feed.fullmatch(str(source.url).split("?", 1)[0])
        ]
    else:
        return None
    return candidates[0] if len(candidates) == 1 else None


def entry_is_visible(workflow: WorkflowConfig, entry, active_keys: set[str]) -> bool:
    if entry.source_key is not None:
        return source_is_visible(entry.source_key, active_keys)
    # Preserve NULL rows unless existing exact link recovery identifies a configured source.
    source = identify_entry_source({source.key: source for source in workflow.sources}, entry)
    return source_is_visible(source.key, active_keys) if source else True
