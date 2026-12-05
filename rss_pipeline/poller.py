import asyncio
import logging
import sqlite3

from .actions import ActionContext, registry
from .ai import AIClients
from .config import AIProfile, SourceConfig, WorkflowConfig
from .items import parse_feed
from .network import Fetcher, FetchResponse
from .store import Pending, Store

logger = logging.getLogger(__name__)


class Poller:
    def __init__(
        self,
        workflow: WorkflowConfig,
        store: Store,
        fetcher: Fetcher,
        ai: AIClients,
        profiles: dict[str, AIProfile] | None = None,
    ):
        self.workflow = workflow
        self.store = store
        self.fetcher = fetcher
        self.ai = ai
        self.profiles = profiles or {}
        self.lock = asyncio.Lock()

    async def run_once(self) -> None:
        async with self.lock:
            for source in self.workflow.sources:
                try:
                    reply = await self.fetcher.get(
                        str(source.url),
                        headers=await asyncio.to_thread(self.store.validators, source.key),
                        max_bytes=4 << 20,
                    )
                    if reply.status == 304:
                        continue
                    if reply.status != 200:
                        logger.warning(
                            "workflow=%s source=%s HTTP status=%d",
                            self.workflow.id,
                            source.key,
                            reply.status,
                        )
                        continue
                    await asyncio.to_thread(self._ingest, source, reply)
                except Exception as exc:
                    # Source URLs can contain credentials in their query string.
                    logger.warning(
                        "workflow=%s source=%s poll failed (%s)",
                        self.workflow.id,
                        source.key,
                        type(exc).__name__,
                    )
            for entry in await asyncio.to_thread(self.store.pending):
                await self._process(entry)

    def _ingest(self, source: SourceConfig, reply: FetchResponse) -> None:
        items = parse_feed(reply.body, source, reply.url)
        headers = {name.lower(): value for name, value in reply.headers.items()}
        self.store.ingest(
            source.key, items, headers, self.workflow.actions, full_text=source.full_text
        )

    async def _process(self, entry: Pending) -> None:
        item = entry.item
        actions = registry()
        for index in range(entry.next_action, len(entry.plan)):
            step = entry.plan[index]
            dropped = False
            metadata = {}
            if index == entry.next_action and entry.inflight:
                outcome = "interrupted"
            else:
                try:
                    action = actions[step.type]
                    values = dict(step.params)
                    profile = self.profiles.get(step.ai_config) if step.ai_config else None
                    if action.requires and profile is None and not step.ai_config:
                        # A pending v1 entry already carries the model it was queued with.
                        old_model = values.pop("model", None)
                        profile = next(
                            (
                                p
                                for p in self.profiles.values()
                                if p.kind == action.requires and p.model == old_model
                            ),
                            None,
                        )
                    if action.requires and (profile is None or profile.kind != action.requires):
                        raise ValueError("AI profile is unavailable for this action")
                    params = action.schema.model_validate(values)
                    context = ActionContext(self.fetcher, self.ai, entry.full_text, profile)
                    if action.requires:
                        await asyncio.to_thread(self.store.begin_action, entry.row_id)
                    async with asyncio.timeout(30):
                        result = await action.run(item, params, context)
                except sqlite3.Error:
                    raise
                except Exception as exc:
                    outcome = "failed"
                    metadata = {"error": type(exc).__name__}
                else:
                    item = result.item
                    dropped = result.dropped
                    metadata = result.metadata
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
            )
            if dropped:
                return
        await asyncio.to_thread(self.store.publish, entry.row_id)
