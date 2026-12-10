"""Models.dev flat USD/token prices, validated before an atomic version switch.

No price lookup uses display names. Relay aliases name a complete Models.dev
provider/model ID. Usage copies immutable rates before provider I/O; neither
activation nor alias edits ever update the ledger.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from uuid import uuid4

import httpx

MODELS_DEV_URL = "https://models.dev/api.json"
SOURCE = "models.dev"
SYNC_INTERVAL = 86400
RATE_NAMES = ("input", "output", "cache_read", "cache_write")
RATE_COLUMNS = tuple(f"{name}_usd_per_million" for name in RATE_NAMES)
# Refuse a snapshot losing over 20% of previously priced model identities.
MIN_PRICE_COVERAGE = Decimal("0.8")
logger = logging.getLogger(__name__)


class PricingError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _decimal_text(value: Decimal) -> str:
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def price_status(record) -> str:
    """Expose missing prices independently of invocation status/usage quality."""
    return "missing_rate" if record["cost_usd"] is None else "priced"


@dataclass(frozen=True)
class PriceSnapshot:
    price_version_id: str | None = None
    price_source: str | None = None
    price_currency: str | None = None
    input_usd_per_million: str | None = None
    output_usd_per_million: str | None = None
    cache_read_usd_per_million: str | None = None
    cache_write_usd_per_million: str | None = None

    def apply(self, record: dict) -> dict:
        result = {**record, **asdict(self), "cost_usd": None}
        if (self.price_currency != "USD" or self.input_usd_per_million is None
                or self.output_usd_per_million is None):
            return result
        # Import bounds rates to 40 significant digits and counters fit int64.
        # Use our own context so callers' Decimal settings cannot round costs.
        with localcontext() as ctx:
            ctx.prec = 100
            total = Decimal(0)
            for dimension, column in zip(RATE_NAMES, RATE_COLUMNS, strict=True):
                count = record.get(f"{dimension}_tokens", 0)
                rate = getattr(self, column)
                if count and rate is None:
                    return result
                if count:
                    total += Decimal(count) * Decimal(rate)
            result["cost_usd"] = _decimal_text(total / Decimal(1000000))
        return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _identifier(value) -> str:
    if (not isinstance(value, str) or not value or len(value) > 512
            or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError("invalid identifier")
    return value


def _rate(value) -> str:
    if type(value) not in (int, Decimal):
        raise ValueError("invalid price")
    number = Decimal(value)
    if (not number.is_finite() or number < 0 or number > Decimal("1e12")
            or len(number.as_tuple().digits) > 40 or number.as_tuple().exponent < -30):
        raise ValueError("invalid price")
    return _decimal_text(number)


def _limit(value):
    if value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1):
        raise ValueError("invalid token limit")
    return value


def _cost_rates(cost: dict) -> list[str | None]:
    scalar_fields = {*RATE_NAMES, "reasoning", "input_audio", "output_audio"}
    if not isinstance(cost, dict) or set(cost) - scalar_fields:
        raise ValueError("unknown rate fields")
    for name, value in cost.items():
        _rate(value)
    if "input" not in cost or "output" not in cost:
        raise ValueError("missing primary rate")
    return [_rate(cost[name]) if name in cost else None for name in RATE_NAMES]


def normalize_models_dev(body: bytes) -> list[tuple]:
    """v1 provider -> models; cost numbers are already USD per million tokens.

    Validate identity and billing fields, allowing unrelated catalog metadata.
    The ledger cannot represent context tiers or modality/reasoning surcharges;
    retain those identities with NULL rates instead of flattening their prices.
    """
    def invalid_constant(_):
        raise ValueError("non-finite number")

    try:
        data = json.loads(body, parse_float=Decimal, parse_constant=invalid_constant,
                          object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or not data:
            raise ValueError("empty catalog")
        result = []
        for provider_id, provider in data.items():
            _identifier(provider_id)
            if "/" in provider_id or provider["id"] != provider_id:
                raise ValueError("provider identity changed")
            models = provider["models"]
            if not isinstance(models, dict):
                raise ValueError("invalid model map")
            for model_id, model in models.items():
                _identifier(model_id)
                if model["id"] != model_id:
                    raise ValueError("model identity changed")
                rates = [None] * 4
                if "cost" in model:
                    cost = model["cost"]
                    allowed = {*RATE_NAMES, "reasoning", "input_audio", "output_audio",
                               "context_over_200k", "tiers"}
                    if not isinstance(cost, dict) or set(cost) - allowed:
                        raise ValueError("unknown cost schema")
                    rates = _cost_rates({k: v for k, v in cost.items()
                                         if k not in {"context_over_200k", "tiers"}})
                    if "context_over_200k" in cost:
                        _cost_rates(cost["context_over_200k"])
                    if "tiers" in cost:
                        if not isinstance(cost["tiers"], list):
                            raise ValueError("invalid price tiers")
                        sizes = set()
                        for tier in cost["tiers"]:
                            boundary = tier["tier"]
                            if (set(boundary) - {"type", "size"}
                                    or boundary.get("type", "context") != "context"):
                                raise ValueError("unknown tier boundary")
                            size = _limit(boundary["size"])
                            if size is None or size in sizes:
                                raise ValueError("invalid tier boundary")
                            sizes.add(size)
                            _cost_rates({k: v for k, v in tier.items() if k != "tier"})
                    if set(cost) - set(RATE_NAMES):
                        rates = [None] * 4
                limits = model.get("limit", {})
                result.append((provider_id, model_id, f"{provider_id}/{model_id}", "USD",
                               *rates, _limit(limits.get("context")), _limit(limits.get("output"))))
        if not result:
            raise ValueError("empty model catalog")
        return result
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, InvalidOperation):
        raise PricingError("schema_invalid") from None


class PriceStore:
    def __init__(self, database):
        self.database = database

    def active(self) -> dict | None:
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT v.* FROM ai_price_state s JOIN ai_price_versions v "
                "ON v.price_version_id=s.price_version_id WHERE s.name='active' AND v.status='active'",
            ).fetchone()
            return dict(row) if row else None

    def stage(self, body: bytes, *, etag: str | None = None) -> str:
        version = uuid4().hex
        with closing(self.database.connect()) as db, db:
            db.execute(
                "INSERT INTO ai_price_versions(price_version_id,source,source_revision,fetched_at,"
                "payload_sha256,status) VALUES(?,?,?,?,?,'staged')",
                (version, SOURCE, etag, int(time.time()), hashlib.sha256(body).hexdigest()),
            )
        try:
            prices = normalize_models_dev(body)
        except PricingError as exc:
            with closing(self.database.connect()) as db, db:
                db.execute("UPDATE ai_price_versions SET status='failed',error_code=? "
                           "WHERE price_version_id=?", (exc.code, version))
            raise
        with closing(self.database.connect()) as db, db:
            db.executemany(
                "INSERT INTO ai_model_prices VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [(version, *price) for price in prices],
            )
        return version

    def activate(self, version: str) -> None:
        error = None
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            staged = db.execute("SELECT * FROM ai_price_versions WHERE price_version_id=?",
                                (version,)).fetchone()
            if not staged or staged["status"] != "staged":
                raise PricingError("version_not_staged")
            now = int(time.time())
            if staged["fetched_at"] > now:
                raise PricingError("invalid_effective_time")
            old = db.execute("SELECT price_version_id FROM ai_price_state WHERE name='active'")
            old = old.fetchone()
            priced = "SELECT source_model_id FROM ai_model_prices WHERE price_version_id=? " \
                     "AND input_usd_per_million IS NOT NULL AND output_usd_per_million IS NOT NULL"
            previous = {r[0] for r in db.execute(priced, (old[0],))} if old else set()
            current = {r[0] for r in db.execute(priced, (version,))}
            if not current or len(previous & current) < len(previous) * MIN_PRICE_COVERAGE:
                error = "price_coverage_lost"
                db.execute("UPDATE ai_price_versions SET status='failed',error_code=? "
                           "WHERE price_version_id=?", (error, version))
            else:
                if old:
                    db.execute("UPDATE ai_price_versions SET status='superseded' "
                               "WHERE price_version_id=?", (old[0],))
                db.execute("UPDATE ai_price_versions SET status='active',effective_at=? "
                           "WHERE price_version_id=?", (now, version))
                db.execute("INSERT INTO ai_price_state VALUES('active',?) "
                           "ON CONFLICT(name) DO UPDATE SET price_version_id=excluded.price_version_id",
                           (version,))
        if error:
            raise PricingError(error)

    def refresh_revision(self, version: str, etag: str | None) -> None:
        # Same accepted bytes with a new HTTP validator do not create a version.
        with closing(self.database.connect()) as db, db:
            db.execute("UPDATE ai_price_versions SET source_revision=? "
                       "WHERE price_version_id=? AND status='active'", (etag, version))

    def snapshot(self, config) -> PriceSnapshot:
        provider = config.provider
        model = next((m for m in provider.models if m.id == config.model), None)
        source_id = model.source_model_id if model else None
        if not source_id and provider.source == "builtin" and not provider.api_base:
            # Only exact catalog IDs. Providers with different upstream IDs
            # also need an explicit alias; no fuzzy provider/model matching.
            source_id = f"{provider.builtin_id}/{config.model}"
        with closing(self.database.connect()) as db:
            row = db.execute(
                "SELECT v.price_version_id,v.source,p.* FROM ai_price_state s "
                "JOIN ai_price_versions v ON v.price_version_id=s.price_version_id "
                "LEFT JOIN ai_model_prices p ON p.price_version_id=v.price_version_id "
                "AND p.provider_id=? AND p.model_id=? "
                "WHERE s.name='active' AND v.status='active'",
                tuple((source_id or "/").split("/", 1)),
            ).fetchone()
        if not row:
            return PriceSnapshot()
        return PriceSnapshot(
            price_version_id=row["price_version_id"],
            price_source=f"{row['source']}:{source_id}" if source_id else row["source"],
            price_currency=row["currency"],
            **{column: row[column] for column in RATE_COLUMNS},
        )


class ModelsDevAdapter:
    def __init__(self, http: httpx.AsyncClient, *, max_bytes: int = 16 << 20):
        self.http = http
        self.max_bytes = max_bytes

    async def fetch(self, etag: str | None) -> tuple[bytes | None, str | None]:
        try:
            async with asyncio.timeout(30):
                async with self.http.stream(
                    "GET", MODELS_DEV_URL, headers={"If-None-Match": etag} if etag else {},
                    timeout=httpx.Timeout(20, connect=5), follow_redirects=False,
                ) as response:
                    if response.status_code == 304:
                        return None, etag
                    response.raise_for_status()
                    if int(response.headers.get("content-length", "0")) > self.max_bytes:
                        raise PricingError("payload_too_large")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > self.max_bytes:
                            raise PricingError("payload_too_large")
                        body.extend(chunk)
                    return bytes(body), response.headers.get("etag")
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            if isinstance(exc, PricingError):
                raise
            raise PricingError("download_failed") from None


class PriceSync:
    def __init__(self, store: PriceStore, adapter: ModelsDevAdapter):
        self.store = store
        self.adapter = adapter
        self.lock = asyncio.Lock()

    async def sync(self) -> dict:
        async with self.lock:
            active = await asyncio.to_thread(self.store.active)
            body, etag = await self.adapter.fetch(active["source_revision"] if active else None)
            if body is None:
                if not active:
                    raise PricingError("unexpected_not_modified")
                return {"status": "unchanged", "price_version_id": active["price_version_id"]}
            if active and hashlib.sha256(body).hexdigest() == active["payload_sha256"]:
                await asyncio.to_thread(self.store.refresh_revision, active["price_version_id"], etag)
                return {"status": "unchanged", "price_version_id": active["price_version_id"]}
            version = await asyncio.to_thread(self.store.stage, body, etag=etag)
            await asyncio.to_thread(self.store.activate, version)
            return {"status": "activated", "price_version_id": version}

    def start(self) -> asyncio.Task:
        return asyncio.create_task(self.run(), name="ai-price-sync")

    async def run(self) -> None:
        first = True
        while True:
            try:
                # A fresh local snapshot survives restart without another fetch.
                if first:
                    active = await asyncio.to_thread(self.store.active)
                    first = False
                    if active:
                        await asyncio.sleep(max(
                            0, active["fetched_at"] + SYNC_INTERVAL - time.time(),
                        ))
                await self.sync()
            except (PricingError, sqlite3.Error, OSError) as exc:
                logger.warning("AI price sync failed (%s)",
                               exc.code if isinstance(exc, PricingError) else "database_unavailable")
            await asyncio.sleep(SYNC_INTERVAL)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("action", choices=("sync", "usage"))
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    if args.action == "usage":
        if not 1 <= args.limit <= 1000:
            parser.error("--limit must be between 1 and 1000")
        # Inspect history without running migrations or rewriting any row.
        uri = args.database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            records = [dict(r) for r in db.execute(
                "SELECT * FROM ai_usage ORDER BY created_at DESC,rowid DESC LIMIT ?", (args.limit,),
            )]
        print(json.dumps([{**r, "price_status": price_status(r)} for r in records]))
        return

    from ..store import Database

    async def sync():
        database = await asyncio.to_thread(Database, args.database)
        async with httpx.AsyncClient() as http:
            return await PriceSync(PriceStore(database), ModelsDevAdapter(http)).sync()
    try:
        print(json.dumps(asyncio.run(sync())))
    except (PricingError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"status": "failed", "error_code": exc.code
                          if isinstance(exc, PricingError) else "database_unavailable"}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
