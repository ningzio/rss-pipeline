"""Current source membership for public reader output, without changing storage."""

from collections.abc import Iterable

from .config import SubscriptionConfig, WorkflowConfig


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
