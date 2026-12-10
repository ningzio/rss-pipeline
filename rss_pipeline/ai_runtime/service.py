"""Authorize article access and prepare a cache hit or server-selected generation."""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from types import SimpleNamespace

from fastapi import Request

from ..ai import ResolvedAI
from ..auth import fail
from ..config import SubscriptionConfig, WorkflowConfig
from ..entry_visibility import active_source_keys, entry_is_visible
from ..items import Item
from ..store import Store
from .artifacts import CachedArtifact, find_preferred, normalize_language
from .models import ReaderAIModels
from .policy import AIRequestContext


@dataclass(frozen=True)
class GenerationInput:
    context: AIRequestContext
    item: Item
    models: ReaderAIModels
    model: ResolvedAI


def _authorized_cache(
    store: Store, workflow: WorkflowConfig, subscriptions: tuple[SubscriptionConfig, ...],
    context: AIRequestContext,
) -> CachedArtifact | None:
    with closing(store.database.connect()) as db, db:
        # Check publication/provenance and the cache in one read snapshot. Avoid
        # loading the original body on hits, and never look up hidden artifacts.
        db.execute("BEGIN")
        row = db.execute(
            "SELECT source_key,json_extract(item,'$.link') AS link FROM entries "
            "WHERE workflow_id=? AND guid=? AND state='published'",
            (context.feed_id, context.guid),
        ).fetchone()
        entry = SimpleNamespace(source_key=row["source_key"], item=SimpleNamespace(
            link=row["link"] or "",
        )) if row else None
        if entry is None or not entry_is_visible(
            workflow, entry, active_source_keys(workflow, subscriptions),
        ):
            fail("article_not_found", 404, "文章不存在或不可见")
        return find_preferred(
            db, feed_id=context.feed_id, guid=context.guid,
            kind=context.kind, language=context.language,
        )


async def prepare_generation(
    request: Request, context: AIRequestContext,
) -> CachedArtifact | GenerationInput:
    context = replace(context, language=normalize_language(context.language))
    state = request.app.state
    # Capture config, membership and the model/credential snapshot together.
    # No config lock or database transaction spans a future model call.
    async with state.state_lock:
        workflow = state.workflows.get(context.feed_id)
        subscriptions = tuple(state.subscriptions)
        if (workflow is None or workflow.token_env or not any(
            sub.workflow_id == context.feed_id for sub in subscriptions
        )):
            fail("article_not_found", 404, "文章不存在或不可见")
        poller = state.pollers.get(context.feed_id)
        models = state.reader_ai_models
    if poller is None:
        fail("ai_provider_unavailable", 503, "AI 生成服务暂不可用")
    try:
        cached = await asyncio.to_thread(
            _authorized_cache, poller.store, workflow, subscriptions, context,
        )
        if cached is not None:
            return cached
        # Cached results remain readable without any online model or secret.
        model = models.resolve(context.kind)
        item = await asyncio.to_thread(poller.store.published_item, context.guid)
        if item is None:
            fail("article_not_found", 404, "文章不存在或不可见")
    except sqlite3.Error:
        fail("ai_provider_unavailable", 503, "AI 生成服务暂不可用")
    return GenerationInput(context, item, models, model)
