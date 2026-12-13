"""Current source membership for public reader output, without changing storage."""

import re
from collections.abc import Iterable

from .config import SourceConfig, SubscriptionConfig, WorkflowConfig

_X_POST = re.compile(r"https://(?:x\.com|twitter\.com)/([^/]+)/status/[0-9]+(?:[?#].*)?")


def _x_sources(sources: Iterable[SourceConfig], username: str) -> list[SourceConfig]:
    feed = re.compile(r"https?://[^/]+/twitter/user/" + re.escape(username), re.I)
    return [source for source in sources if feed.fullmatch(str(source.url).split("?", 1)[0])]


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
    elif match := _X_POST.fullmatch(entry.item.link):
        candidates = _x_sources(sources.values(), match[1])
    else:
        return None
    return candidates[0] if len(candidates) == 1 else None


def entry_is_visible(
    workflow: WorkflowConfig, entry, active_keys: set[str],
    historical_keys: set[str] | None = None,
) -> bool:
    if entry.source_key is not None:
        return source_is_visible(entry.source_key, active_keys)
    # Current configuration takes precedence over stored history, including when
    # a source was added again under another key.
    source = identify_entry_source({source.key: source for source in workflow.sources}, entry)
    if source:
        return source_is_visible(source.key, active_keys)
    if match := _X_POST.fullmatch(entry.item.link):
        username = match[1].casefold()
        configured = _x_sources(workflow.sources, username) + [
            source for source in workflow.sources if source.key.casefold() == username
        ]
        if configured:
            return any(source.key in active_keys for source in configured)
        if any(key.casefold() == username for key in active_keys):
            return True
        # A historical key is evidence only in this workflow and only for an
        # exact X username. Opaque hashes and unrelated legacy links stay visible.
        if re.fullmatch(r"[a-z0-9_]{1,15}", username) and any(
            key.casefold() == username for key in historical_keys or ()
        ):
            return False
    # No reliable provenance: do not silently hide or rewrite the legacy row.
    return True
