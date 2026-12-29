"""Metered realtime producers; success becomes visible only after one commit."""

import asyncio
import sqlite3
import time
from contextlib import closing

from ..test_access import TestAccessError
from .artifacts import find_preferred, save_realtime_artifact
from .limits import GenerationLimiter, GenerationLimitExceeded
from .usage import UsageStore, error_code, insert_usage, usage_scope

GENERATION_TIMEOUT_SECONDS = 175
SUMMARY_INPUT_CHARS = 6000
MAX_TRANSLATION_CHARS = 1_000_000


class GenerationUsage(UsageStore):
    """Defer call records until the flight's short final transaction.

    AIClients still owns per-call usage capture and immutable price snapshots.
    On failure/cancellation records are flushed without any partial artifact.
    """

    def __init__(self, store):
        super().__init__(store.database)
        self.records: list[dict] = []

    async def persist(self, record):
        self.records.append(record)

    def _write(self, save):
        for attempt in range(4):
            try:
                with closing(self.database.connect()) as db, db:
                    db.execute("PRAGMA busy_timeout=200")
                    db.execute("BEGIN IMMEDIATE")
                    result = save(db) if save is not None else None
                    for record in self.records:
                        insert_usage(db, record)
                return result
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if attempt == 3:
                    raise
                time.sleep(0.02 * 2**attempt)

    async def commit(self, save=None):
        task = asyncio.create_task(asyncio.to_thread(self._write, save))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        result = task.result()
        if cancelled:
            raise asyncio.CancelledError
        return result


def _cached(database, context):
    with closing(database.connect()) as db:
        return find_preferred(
            db, feed_id=context.feed_id, guid=context.guid,
            kind=context.kind, language=context.language,
        )


def done_data(artifact, estimated):
    return {"artifact_id": artifact.artifact_id, "kind": artifact.kind,
            "language": artifact.language, "origin": artifact.origin,
            "usage": {"estimated": estimated}}


async def produce(prepared, store, flight, *, limiter: GenerationLimiter | None,
                  client_ip: str, call_guard=None):
    # Imports stay local: AIClients imports the streaming/metering primitives,
    # while the existing action helpers themselves depend on AIClients.
    from ..actions import ActionContext
    from ..actions._translation import has_translation_text, iter_translate_html
    from ..ai import SUMMARY_REQUEST_TIMEOUT_SECONDS
    from ..items import clean_html, plain_text

    context = prepared.context
    pending = GenerationUsage(store)
    committed = False
    failure = None
    reserved = False
    try:
        cached = await asyncio.to_thread(_cached, store.database, context)
        if cached is not None:
            flight.emit("meta", {
                "request_id": flight.request_id, "kind": context.kind,
                "cache": "preprocess" if cached.origin == "preprocess" else "runtime",
            })
            await flight.delta(cached.body)
            flight.emit("done", done_data(cached, False))
            return
        if limiter is None:
            raise RuntimeError("reader AI limiter unavailable")
        reserve_task = asyncio.create_task(asyncio.to_thread(
            limiter.reserve, flight.request_id, client_ip,
        ))
        try:
            await asyncio.shield(reserve_task)
            reserved = True
        except asyncio.CancelledError:
            # A cancelled await does not stop its worker thread. Wait for the
            # transaction, then release any slot it successfully acquired.
            try:
                await asyncio.shield(reserve_task)
            except GenerationLimitExceeded:
                pass
            else:
                await asyncio.to_thread(limiter.finish, flight.request_id)
            raise
        flight.emit("meta", {"request_id": flight.request_id, "kind": context.kind,
                             "cache": "miss"})

        deadline = asyncio.get_running_loop().time() + GENERATION_TIMEOUT_SECONDS
        with usage_scope(
            pending, actor_kind="user" if context.user_id else "system",
            user_id=context.user_id, feed_id=context.feed_id,
            guid=context.guid, kind=context.kind, request_id=flight.request_id, deadline=deadline,
            call_guard=call_guard,
        ):
            async with asyncio.timeout_at(deadline):
                if context.kind == "summary":
                    article = plain_text(prepared.item.body)[:SUMMARY_INPUT_CHARS]
                    if not article:
                        raise ValueError("empty summary source")
                    body = await prepared.models.clients.summarize(
                        prepared.model, article, context.language, on_delta=flight.delta,
                        request_timeout=SUMMARY_REQUEST_TIMEOUT_SECONDS,
                    )
                else:
                    parts = []
                    action = ActionContext(
                        fetcher=None, ai=prepared.models.clients, full_text=False,
                        ai_config=prepared.model,
                    )
                    streamed_chars = 0

                    async def preview_delta(text):
                        # Bound the entire flight before buffering deltas for replay.
                        nonlocal streamed_chars
                        streamed_chars += len(text)
                        if streamed_chars > MAX_TRANSLATION_CHARS:
                            raise ValueError("translation output too long")
                        flight.emit("delta", {"text": text, "provisional": True})

                    async for part in iter_translate_html(
                        prepared.item.body, context.language, action,
                        on_delta=preview_delta, restore_structure=False,
                    ):
                        parts.append(part)
                    # Clean in document context (chunks can be rows of a larger table).
                    body = clean_html("".join(parts), prepared.item.link)
                    if len(body) > MAX_TRANSLATION_CHARS or not has_translation_text(plain_text(body)):
                        raise ValueError("empty or oversized translation")

        def save(db):
            return save_realtime_artifact(
                db, feed_id=context.feed_id, guid=context.guid, kind=context.kind,
                language=context.language, body=body, provider_id=prepared.model.provider.id,
                model_id=prepared.model.model,
            )

        artifact = await pending.commit(save)
        committed = True
        if context.kind == "translation":
            # Replace the browser's text-only preview with the sanitized artifact.
            flight.emit("verified", {"html": body})
        flight.emit("done", done_data(artifact, any(
            record["usage_quality"] != "provider" for record in pending.records
        )))
    except asyncio.CancelledError:
        raise
    except TestAccessError as exc:
        failure = {"code": exc.code, "retryable": False}
    except GenerationLimitExceeded:
        failure = {"code": "quota_exceeded", "retryable": True}
    except Exception as exc:
        # The finalizer below persists every real call even when artifact
        # validation/storage failed. Never relay upstream exception messages.
        code = "ai_timeout" if error_code(exc) == "provider_timeout" else "ai_provider_unavailable"
        failure = {"code": code, "retryable": True}
    finally:
        try:
            if not committed and pending.records:
                await pending.commit()
        finally:
            if reserved:
                await asyncio.to_thread(limiter.finish, flight.request_id)
    if failure is not None:
        flight.emit("error", failure)
