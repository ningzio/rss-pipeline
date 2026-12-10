import asyncio
import logging
import sqlite3
import time
from datetime import UTC, datetime
from uuid import uuid4

from .actions import ActionContext, registry
from .ai import AIClients, ResolvedAI
from .ai_runtime.usage import UsageStore, usage_scope
from .config import AIProvider, AIReference, FullTextMode, SourceConfig, WorkflowConfig
from .full_text_detection import current_status, needs_check, sample_source
from .items import Artifact, parse_source_feed
from .network import MAX_FEED_BYTES, Fetcher, FetchResponse
from .store import Pending, Store

logger = logging.getLogger(__name__)


class Poller:
    def __init__(
        self,
        workflow: WorkflowConfig,
        store: Store,
        fetcher: Fetcher,
        ai: AIClients,
        providers: dict[str, AIProvider] | None = None,
    ):
        self.workflow = workflow
        self.store = store
        self.fetcher = fetcher
        self.ai = ai
        self.providers = providers or {}
        self.lock = asyncio.Lock()
        self._full_text_enabled: dict[str, bool] = {}

    async def run_once(self, scheduled_at: float | None = None, run_id: str | None = None) -> None:
        async with self.lock:
            self._run_id = run_id or str(uuid4())
            await asyncio.to_thread(
                self.store.start_run,
                self._run_id,
                scheduled_at if scheduled_at is not None else time.time(),
            )
            sources = []
            error = None
            cancelled = False
            try:
                for source in self.workflow.sources:
                    if not source.enabled:
                        continue
                    result = {"source_key": source.key, "http_status": None, "item_count": 0}
                    sources.append(result)
                    try:
                        uses_full_text = any(
                            step.type == "full_text" for step in self.workflow.actions
                        )
                        status = current_status(source, await asyncio.to_thread(
                            self.store.full_text_status, source.key
                        ))
                        due = uses_full_text and needs_check(source, status, time.time())
                        audio_refresh = await asyncio.to_thread(
                            self.store.needs_audio_refresh, source.key,
                        )
                        if uses_full_text:
                            result["full_text_status"] = status
                        reply = await self.fetcher.get(
                            str(source.url),
                            # A 304 has no article samples. Refresh the feed when a
                            # periodic check is due, even if the feed is unchanged.
                            headers={} if due or audio_refresh else await asyncio.to_thread(
                                self.store.validators, source.key
                            ),
                            max_bytes=MAX_FEED_BYTES,
                        )
                        result["http_status"] = reply.status
                        if reply.status == 304:
                            continue
                        if reply.status != 200:
                            result["error"] = f"HTTP {reply.status}"
                            continue
                        fetched_at = datetime.now(UTC)
                        if due:
                            parsed = await asyncio.to_thread(
                                parse_source_feed, reply.body, source, reply.url
                            )
                            status = await sample_source(
                                source, parsed.items, self.fetcher, status,
                                now=fetched_at.timestamp(),
                            )
                            result["full_text_status"] = status
                        self._full_text_enabled[source.key] = status["enabled"]
                        result["item_count"] = await asyncio.to_thread(
                            self._ingest, source, reply, fetched_at,
                        )
                        if due:
                            await asyncio.to_thread(
                                self.store.save_full_text_status, source.key, status
                            )
                    except Exception as exc:
                        # Never persist exception messages: URLs and AI errors can contain keys.
                        result["error"] = type(exc).__name__
                        logger.warning(
                            "workflow=%s source=%s poll failed (%s)",
                            self.workflow.id,
                            source.key,
                            type(exc).__name__,
                        )
                for entry in await asyncio.to_thread(self.store.pending):
                    await asyncio.to_thread(self.store.record_pending, self._run_id, entry)
                    await self._process(entry)
            except asyncio.CancelledError:
                cancelled = True
                raise
            except Exception as exc:
                error = type(exc).__name__
                raise
            finally:
                # Cancellation/crashes may leave a running row, which is never a lock.
                if not cancelled:
                    await asyncio.to_thread(self.store.finish_run, self._run_id, sources, error)

    def _ingest(
        self, source: SourceConfig, reply: FetchResponse, fetched_at: datetime,
    ) -> int:
        parsed = parse_source_feed(reply.body, source, reply.url)
        headers = {name.lower(): value for name, value in reply.headers.items()}
        self.store.ingest(
            source.key,
            parsed.items,
            headers,
            self.workflow.actions,
            full_text=self._full_text_enabled.get(source.key, False),
            run_id=self._run_id,
            feed_title=parsed.title,
            feed_image_url=parsed.image_url,
            fetched_at=fetched_at,
            pubdate_offset_hours=source.pubdate_offset_hours,
        )
        return len(parsed.items)

    async def _process(self, entry: Pending) -> None:
        item = entry.item
        full_text = entry.full_text
        source = next((source for source in self.workflow.sources
                       if source.key == entry.source_key), None)
        if source is not None and source.full_text != FullTextMode.AUTO:
            # Manual overrides apply even to work queued before the config save.
            full_text = source.full_text == FullTextMode.ON
        actions = registry()
        for index in range(entry.next_action, len(entry.plan)):
            step = entry.plan[index]
            dropped = False
            metadata = {}
            artifacts = []
            action = actions.get(step.type)
            if action:
                if action.requires and isinstance(step.ai_config, AIReference):
                    metadata.update(
                        provider=step.ai_config.provider, model=step.ai_config.model
                    )
                for key in action.audit_params:
                    metadata[key] = step.params.get(key, action.schema.model_fields[key].default)
            if index == entry.next_action and entry.inflight:
                outcome = "interrupted"
                metadata.update(error="Interrupted", reason="Previous attempt interrupted")
            else:
                try:
                    action = actions[step.type]
                    values = dict(step.params)
                    reference = step.ai_config
                    provider = None
                    model = None
                    if isinstance(reference, AIReference):
                        provider = self.providers.get(reference.provider)
                        model = reference.model
                    elif isinstance(reference, str):
                        # Old ai.configs plans already persisted in SQLite.
                        provider = self.providers.get(reference) or next(
                            (p for p in self.providers.values() if p.legacy_id == reference), None
                        )
                        model = provider.models[0].id if provider and provider.models else None
                    if action.requires and not reference:
                        # A pending v1 entry already carries the model it was queued with.
                        old_model = values.pop("model", None)
                        provider = next(
                            (
                                p
                                for p in self.providers.values()
                                if any(m.id == old_model for m in p.models)
                            ),
                            None,
                        )
                        model = old_model
                    if action.requires and (
                        provider is None or model not in {m.id for m in provider.models}
                    ):
                        raise ValueError("AI provider or model is unavailable for this action")
                    resolved = ResolvedAI(provider, model) if provider and model else None
                    if action.requires and resolved:
                        metadata.update(provider=provider.id, model=model)
                    params = action.schema.model_validate(values)
                    context = ActionContext(self.fetcher, self.ai, full_text, resolved)
                    # A consumer must explicitly name the artifact kinds it reads.
                    # The runner retains the full channel, even if an action returns
                    # a fresh Item or the filtered input object.
                    action_item = item.model_copy(update={
                        "artifacts": [
                            artifact for artifact in item.artifacts
                            if artifact.kind in action.consumes_artifacts
                        ]
                    })
                    if action.requires:
                        await asyncio.to_thread(self.store.begin_action, entry.row_id)
                    async with asyncio.timeout(action.timeout) as timeout:
                        with usage_scope(
                            UsageStore(self.store.database), actor_kind="workflow",
                            workflow_id=self.workflow.id, feed_id=self.workflow.id,
                            guid=item.guid, kind=step.type, deadline=timeout.when(),
                        ):
                            result = await action.run(action_item, params, context)
                    produced = [
                        Artifact.model_validate({
                            **artifact.model_dump(), "action": step.type, "action_index": index
                        })
                        for artifact in result.artifacts
                    ]
                    updated = result.item.model_copy(update={
                        "artifacts": [*item.artifacts, *produced],
                        "audio": item.audio, "podcast": item.podcast,
                    })
                except sqlite3.Error:
                    raise
                except Exception as exc:
                    outcome = "failed"
                    metadata.update({
                        "error": type(exc).__name__,
                        "reason": "Action or provider timed out"
                        if isinstance(exc, TimeoutError)
                        else f"Action failed ({type(exc).__name__})",
                    })
                else:
                    item = updated
                    artifacts = produced
                    dropped = result.dropped
                    metadata.update(result.metadata)
                    outcome = "dropped" if dropped else "completed"
            if outcome in {"failed", "interrupted"}:
                logger.warning(
                    "workflow=%s item=%s action=%s outcome=%s error=%s",
                    self.workflow.id,
                    item.guid,
                    step.type,
                    outcome,
                    metadata.get("error", "-"),
                )
            await asyncio.to_thread(
                self.store.finish_action,
                entry.row_id,
                index,
                step.type,
                item,
                outcome,
                metadata,
                dropped=dropped,
                run_id=self._run_id,
                artifacts=artifacts,
            )
            if dropped:
                return
        await asyncio.to_thread(self.store.publish, entry.row_id)
