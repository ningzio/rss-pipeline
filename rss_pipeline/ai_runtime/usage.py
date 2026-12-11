"""Content-free, per-model-call accounting shared by all AI entry points.

Scopes belong to the producer, so a task created for a shared reader flight
inherits its initiator's identity. Joining a flight or reading an artifact never
opens a model call. Only numeric usage and stable error codes reach SQLite.
"""

import asyncio
import math
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Literal
from uuid import uuid4

from .pricing import PriceSnapshot, PriceStore


def _value(value, key, default=None):
    fields = getattr(value, "model_fields_set", None)
    if fields is not None and key in type(value).model_fields and key not in fields:
        # SDK defaults (notably Decisions' zero counters/default cache details)
        # are not evidence that the provider actually supplied that dimension.
        return default
    return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)


def _count(value):
    # bool, strings, negative/non-finite counts and SQLite-overflowing integers
    # are not provider token counts. Missing dimensions use explicit estimates.
    if type(value) in (int, float) and 0 <= value <= 2**63 - 1 and math.isfinite(value):
        if value == int(value):
            return int(value)
    return None


def _first(value, *keys):
    return next((n for key in keys if (n := _count(_value(value, key))) is not None), None)


def _characters(text: str) -> tuple[int, int]:
    cjk = sum(
        '\u3400' <= c <= '\u9fff' or '\uf900' <= c <= '\ufaff'
        or '\u3040' <= c <= '\u30ff' or '\uac00' <= c <= '\ud7af'
        or '\U00020000' <= c <= '\U000323af'
        for c in text
    )
    return len(text), cjk


def estimate_tokens(text: str) -> int:
    length, cjk = _characters(text)
    return cjk + (length - cjk + 3) // 4


@dataclass(frozen=True)
class NormalizedUsage:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cache_detail_known: bool
    usage_quality: str


def normalize_usage(
    usage, *, protocol: str, input_estimate: int = 0, output_estimate: int = 0,
    incomplete: bool = False,
) -> NormalizedUsage:
    """Normalize LiteLLM Chat/Responses/Decisions, Anthropic and Gemini usage.

    Chat prompt_tokens, Responses input_tokens and Gemini promptTokenCount
    include cache reads. Native Anthropic input_tokens excludes cache reads and
    writes. The ledger's input_tokens always means ordinary uncached input.
    """
    prompt = _first(usage, "prompt_tokens")
    inputs = prompt if prompt is not None else _first(
        usage, "input_tokens", "promptTokenCount", "prompt_token_count",
    )
    outputs = _first(usage, "completion_tokens", "output_tokens")
    if outputs is None:
        candidates = _first(usage, "candidatesTokenCount", "candidates_token_count")
        if candidates is not None:
            outputs = candidates + (_first(usage, "thoughtsTokenCount", "thoughts_token_count") or 0)
    details = _value(usage, "prompt_tokens_details") or _value(usage, "input_tokens_details")
    reads = _first(details, "cached_tokens", "cache_read_tokens")
    if reads is None:
        reads = _first(usage, "cache_read_input_tokens", "cached_tokens", "prompt_cache_hit_tokens",
                       "cachedContentTokenCount", "cached_content_token_count")
    writes = _first(details, "cache_creation_tokens", "cache_write_tokens")
    if writes is None:
        writes = _first(usage, "cache_creation_input_tokens", "cache_creation_tokens",
                        "cache_write_tokens")
    cache_known = reads is not None or writes is not None
    reads, writes = reads or 0, writes or 0
    native_anthropic = prompt is None and protocol == "anthropic" and details is None
    if inputs is not None and not native_anthropic:
        if reads + writes > inputs:
            # Inconsistent provider cache counters must not create negative input
            # or charge more tokens than the provider reported in total.
            reads = writes = 0
            cache_known = False
        inputs -= reads + writes
    complete = inputs is not None and outputs is not None
    quality = "provider" if complete else (
        "partial_estimated" if incomplete or inputs is not None or outputs is not None or cache_known
        else "estimated"
    )
    return NormalizedUsage(
        inputs if inputs is not None else max(0, input_estimate - reads - writes),
        outputs if outputs is not None else output_estimate,
        reads, writes, cache_known, quality,
    )


# Capture an allowlist, never a provider response, prompt or arbitrary metadata.
_COUNTERS = (
    "prompt_tokens", "completion_tokens", "input_tokens", "output_tokens",
    "cache_read_input_tokens", "cache_creation_input_tokens", "cache_creation_tokens",
    "cache_write_tokens", "prompt_cache_hit_tokens",
    "cached_tokens", "promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount",
    "cachedContentTokenCount", "prompt_token_count", "candidates_token_count",
    "thoughts_token_count", "cached_content_token_count",
)
_DETAILS = ("prompt_tokens_details", "input_tokens_details")


def _numeric_usage(usage) -> dict:
    result = {key: n for key in _COUNTERS if (n := _count(_value(usage, key))) is not None}
    for key in _DETAILS:
        detail = _value(usage, key)
        counts = {name: n for name in (
            "cached_tokens", "cache_read_tokens", "cache_creation_tokens", "cache_write_tokens",
        ) if (n := _count(_value(detail, name))) is not None}
        if counts:
            result[key] = counts
    return result


def error_code(exc: BaseException) -> str:
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    name = type(exc).__name__.lower()
    if isinstance(exc, TimeoutError) or "timeout" in name:
        return "provider_timeout"
    status = _value(exc, "status_code")
    if status in (401, 403):
        return "provider_auth"
    if status == 429:
        return "provider_rate_limited"
    if isinstance(exc, (ValueError, TypeError, KeyError, IndexError)):
        return "provider_protocol_error"
    return "provider_unavailable"


def insert_usage(db: sqlite3.Connection, record: dict) -> None:
    """Insert without committing, for callers composing a short transaction.

    No content columns exist in ai_usage. ON CONFLICT makes finalization replay
    idempotent without ever overwriting an earlier completed audit.
    """
    columns = tuple(record)
    db.execute(
        f"INSERT INTO ai_usage ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
        "ON CONFLICT(request_id,call_index) DO NOTHING", tuple(record.values()),
    )


class UsageStore:
    def __init__(self, database):
        self.database = database

    def price_snapshot(self, config) -> PriceSnapshot:
        return PriceStore(self.database).snapshot(config)

    def write(self, record: dict) -> None:
        # Bounded retries run in a worker thread; never hold a transaction over
        # provider I/O and never silently turn a failed ledger commit into success.
        for attempt in range(4):
            try:
                with closing(self.database.connect()) as db, db:
                    db.execute("PRAGMA busy_timeout=200")
                    insert_usage(db, record)
                return
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if attempt == 3:
                    raise
                time.sleep(0.02 * 2**attempt)

    async def persist(self, record: dict) -> None:
        task = asyncio.create_task(asyncio.to_thread(self.write, record))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # A second disconnect/shutdown cancellation cannot strand the
                # only finalizer. Await durable completion before propagating it.
                cancelled = True
        task.result()
        if cancelled:
            raise asyncio.CancelledError


@dataclass
class UsageScope:
    store: UsageStore
    actor_kind: Literal["user", "workflow", "system"] = "system"
    user_id: str | None = None
    workflow_id: str | None = None
    feed_id: str | None = None
    guid: str | None = None
    kind: str | None = None
    session_id: str | None = None
    deadline: float | None = field(default=None, repr=False)
    call_guard: Callable[["ModelCall"], Awaitable[dict]] | None = field(default=None, repr=False)
    request_id: str = field(default_factory=lambda: uuid4().hex)
    _next_index: int = field(default=0, init=False, repr=False)

    def __post_init__(self):
        if self.actor_kind == "user" and not self.user_id:
            raise ValueError("user usage requires an authenticated user ID")
        if self.actor_kind != "user" and self.user_id is not None:
            raise ValueError("non-user usage cannot impersonate a user")

    def next_index(self) -> int:
        index = self._next_index
        self._next_index += 1
        return index


_scope: ContextVar[UsageScope | None] = ContextVar("ai_usage_scope", default=None)


@contextmanager
def usage_scope(store: UsageStore, **identity):
    """Bind one producer/request identity; child tasks inherit this same scope."""
    scope = UsageScope(store, **identity)
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


class ModelCall:
    """One provider invocation, including validation and cancellation finalization.

    Streaming adapters may call capture() on cumulative usage chunks and
    add_output() on text deltas. No strings are retained by this object.
    """

    def __init__(self, config, kind: str, inputs: tuple[str, ...], store: UsageStore | None):
        self.scope = _scope.get() or (UsageScope(store) if store is not None else None)
        self.config = config
        self.kind = kind
        self.call_index = self.scope.next_index() if self.scope else 0
        self.started_at = int(time.time())
        self.input_estimate = sum(estimate_tokens(text) for text in inputs)
        self.output_characters = self.output_cjk = 0
        self.counters: dict = {}
        self.price = PriceSnapshot()
        self.arguments: dict = {}

    def capture(self, response) -> None:
        usage = next((value for key in ("usage", "usageMetadata", "usage_metadata")
                      if (value := _value(response, key)) is not None), None)
        for key, value in _numeric_usage(usage).items():
            if isinstance(value, dict):
                self.counters.setdefault(key, {}).update(value)
            else:
                self.counters[key] = value

    def add_output(self, text: str) -> None:
        length, cjk = _characters(text)
        self.output_characters += length
        self.output_cjk += cjk

    async def __aenter__(self):
        if self.scope is not None:
            self.price = await asyncio.to_thread(self.scope.store.price_snapshot, self.config)
            if self.scope.call_guard is not None:
                self.arguments = await self.scope.call_guard(self)
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        if self.scope is None:
            return
        if exc is not None:
            self.capture(exc)
        cancelled = isinstance(exc, asyncio.CancelledError)
        timed_out = cancelled and self.scope.deadline is not None and (
            asyncio.get_running_loop().time() >= self.scope.deadline
        )
        usage = normalize_usage(
            self.counters, protocol=self.config.provider.effective_protocol,
            input_estimate=self.input_estimate,
            output_estimate=self.output_cjk + (
                self.output_characters - self.output_cjk + 3
            ) // 4,
            incomplete=cancelled,
        )
        scope = self.scope
        record = {
            "usage_id": uuid4().hex, "request_id": scope.request_id, "call_index": self.call_index,
            "actor_kind": scope.actor_kind, "user_id": scope.user_id,
            "workflow_id": scope.workflow_id, "feed_id": scope.feed_id, "guid": scope.guid,
            "kind": scope.kind or self.kind, "session_id": scope.session_id,
            "provider_id": self.config.provider.id, "model_id": self.config.model,
            **asdict(usage),
            "status": "aborted" if cancelled and not timed_out else "failed" if exc else "completed",
            "started_at": self.started_at, "created_at": int(time.time()),
            "error_code": "provider_timeout" if timed_out else error_code(exc) if exc else None,
        }
        await scope.store.persist(self.price.apply(record))
