import asyncio
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from copy import deepcopy
from decimal import Decimal, localcontext
from unittest.mock import AsyncMock

import httpx
import pytest
from test_ai_usage import model, rows
from test_ai_usage import sdk as sdk

from rss_pipeline.ai import AIClients, ResolvedAI
from rss_pipeline.ai_runtime.pricing import (
    MODELS_DEV_URL,
    ModelsDevAdapter,
    PriceStore,
    PriceSync,
    PricingError,
    price_status,
)
from rss_pipeline.ai_runtime.usage import UsageStore
from rss_pipeline.config import AIModel, AIProvider
from rss_pipeline.store import Database


def payload(input_rate=0.1, *, cache_write=False):
    cost = {"input": input_rate, "output": 0.3, "cache_read": 0.025}
    if cache_write:
        cost["cache_write"] = 0.125
    return json.dumps({"openai": {"id": "openai", "name": "OpenAI", "models": {
        "model": {"id": "model", "name": "A display name", "cost": cost,
                  "limit": {"context": 128000, "output": 16384}},
    }}}).encode()


def alias_model(source="openai/model"):
    raw = model().provider.model_dump(mode="json")
    raw["models"][0]["source_model_id"] = source
    return ResolvedAI(AIProvider.model_validate(raw), "model")


@pytest.fixture
def prices(tmp_path):
    database = Database(tmp_path / "prices.sqlite3")
    return database, PriceStore(database)


def activate(store, body=None, etag='"v1"'):
    version = store.stage(body or payload(), etag=etag)
    store.activate(version)
    return version


def versions(database):
    with closing(database.connect()) as db:
        return [dict(r) for r in db.execute("SELECT * FROM ai_price_versions ORDER BY rowid")]


def test_stage_is_invisible_and_activation_switches_atomically(prices):
    database, store = prices
    first = activate(store)
    second = store.stage(payload(0.2), etag='W/"v2"')
    assert store.active()["price_version_id"] == first
    assert store.snapshot(alias_model()).input_usd_per_million == "0.1"
    assert [v["status"] for v in versions(database)] == ["active", "staged"]
    store.activate(second)
    assert store.active()["price_version_id"] == second
    assert [v["status"] for v in versions(database)] == ["superseded", "active"]
    assert store.active()["effective_at"] is not None
    assert store.snapshot(alias_model()).input_usd_per_million == "0.2"
    with pytest.raises(PricingError):
        store.activate(first)  # A superseded snapshot cannot be reactivated accidentally.


def test_failed_activation_rolls_back_both_pointer_and_statuses(prices):
    database, store = prices
    first = activate(store)
    second = store.stage(payload(0.2))
    with closing(database.connect()) as db, db:
        db.execute("CREATE TRIGGER reject_price_switch BEFORE UPDATE ON ai_price_state "
                   "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.activate(second)
    assert store.active()["price_version_id"] == first
    assert [v["status"] for v in versions(database)] == ["active", "staged"]


@pytest.mark.parametrize("bad", [
    b"not json", b"[]", b"{}", b'{"openai":{},"openai":{}}',
    b'{"openai":{"id":"other","models":{}}}',
    payload().replace(b'"id": "model"', b'"id": "other"'),
    payload().replace(b'"input": 0.1', b'"input": -1'),
    payload().replace(b'"input": 0.1', b'"input": true'),
    payload().replace(b'"input": 0.1', b'"input": NaN'),
    payload().replace(b'"input": 0.1', b'"input": 1e9999'),
    payload().replace(b'"input": 0.1', b'"input": "0.1"'),
    payload().replace(b'"input": 0.1', b'"renamed_input": 0.1'),
    payload().replace(b'"output": 0.3', b'"output": null'),
    payload().replace(b'"context": 128000', b'"context": 1.5'),
])
def test_invalid_schema_keeps_active_version_and_audits_failure(prices, bad):
    database, store = prices
    first = activate(store)
    with pytest.raises(PricingError) as error:
        store.stage(bad, etag='"bad"')
    assert error.value.code == "schema_invalid"
    assert store.active()["price_version_id"] == first
    failed = versions(database)[-1]
    assert failed["status"] == "failed" and failed["error_code"] == "schema_invalid"
    assert failed["effective_at"] is None
    with closing(database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM ai_model_prices WHERE price_version_id=?",
                          (failed["price_version_id"],)).fetchone()[0] == 0


def test_missing_cache_write_remains_null_and_only_needed_rates_block_cost(prices):
    _, store = prices
    activate(store)
    snapshot = store.snapshot(alias_model())
    assert snapshot.cache_write_usd_per_million is None
    record = snapshot.apply({"input_tokens": 70, "output_tokens": 12,
                             "cache_read_tokens": 30, "cache_write_tokens": 0})
    assert record["cost_usd"] == "0.00001135"
    assert price_status(record) == "priced"
    missing = snapshot.apply({"input_tokens": 70, "output_tokens": 12,
                              "cache_read_tokens": 30, "cache_write_tokens": 1})
    assert missing["cost_usd"] is None and price_status(missing) == "missing_rate"


def test_cost_preserves_decimal_digits_even_with_small_ambient_precision(prices):
    _, store = prices
    body = payload().replace(b'"input": 0.1', b'"input": 0.123456789123456789123456789')
    activate(store, body)
    with localcontext() as ctx:
        ctx.prec = 6
        record = store.snapshot(alias_model()).apply({
            "input_tokens": 2**63 - 1, "output_tokens": 3,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
        })
    with localcontext() as ctx:
        ctx.prec = 100
        expected = (Decimal(2**63 - 1) * Decimal("0.123456789123456789123456789")
                    + Decimal(3) * Decimal("0.3")) / Decimal(1000000)
    assert Decimal(record["cost_usd"]) == expected
    assert "e" not in record["cost_usd"].lower()


def test_custom_provider_never_guesses_by_display_name_or_matching_model_id(prices):
    _, store = prices
    activate(store)
    raw = model().provider.model_dump(mode="json")
    raw["name"] = "OpenAI"
    raw["models"][0]["name"] = "A display name"
    unaliased = ResolvedAI(AIProvider.model_validate(raw), "model")
    assert store.snapshot(unaliased).input_usd_per_million is None
    assert store.snapshot(alias_model("openai/unknown")).input_usd_per_million is None
    assert store.snapshot(alias_model()).input_usd_per_million == "0.1"
    builtin = AIProvider(id="registered-openai", name="Local name", source="builtin",
                         builtin_id="openai", models=[{"id": "model"}])
    assert store.snapshot(ResolvedAI(builtin, "model")).input_usd_per_million == "0.1"
    # A builtin using a replacement endpoint is also a relay, requiring an alias.
    override = builtin.model_copy(update={"api_base": "https://relay.example/v1"})
    assert store.snapshot(ResolvedAI(override, "model")).input_usd_per_million is None


def test_calls_pin_rates_at_start_and_history_does_not_change(prices, sdk):
    database, store = prices
    first = activate(store)
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=UsageStore(database))
    response = deepcopy(sdk.acompletion.return_value)

    async def switch_in_flight(**kwargs):
        activate(store, payload(0.2), etag='"v2"')
        return response

    sdk.acompletion.side_effect = switch_in_flight
    asyncio.run(clients.summarize(alias_model(), "source", "zh"))
    old, = rows(database)
    assert old["price_version_id"] == first
    assert old["input_usd_per_million"] == "0.1" and old["cost_usd"] == "0.00001135"
    assert old["price_source"] == "models.dev:openai/model" and old["price_currency"] == "USD"
    sdk.acompletion.side_effect = None
    asyncio.run(clients.summarize(alias_model(), "source", "zh"))
    records = rows(database)
    assert records[0] == old
    assert records[1]["input_usd_per_million"] == "0.2"
    assert records[1]["cost_usd"] == "0.00001835"
    activate(store, payload(0.4))
    assert rows(Database(database.path)) == records  # Restart also leaves history intact.


def test_unpriced_calls_keep_tokens_and_cli_displays_missing_rate(prices, sdk):
    database, _ = prices
    clients = AIClients({"FIXTURE_API_KEY": "fixture"}, usage_store=UsageStore(database))
    asyncio.run(clients.summarize(model(), "source", "zh"))
    record, = rows(database)
    assert (record["input_tokens"], record["output_tokens"], record["cache_read_tokens"]) == (70, 12, 30)
    assert record["cost_usd"] is None
    result = subprocess.run([sys.executable, "-m", "rss_pipeline.ai_runtime.pricing",
                             "--database", str(database.path), "usage", "--limit", "1"],
                            capture_output=True, text=True, check=True)
    displayed, = json.loads(result.stdout)
    assert displayed["price_status"] == "missing_rate"
    assert displayed["input_tokens"] == 70 and displayed["cost_usd"] is None


def test_sync_uses_accepted_etag_and_hash_without_duplicate_versions(prices):
    database, store = prices
    received = []
    replies = [httpx.Response(200, content=payload(), headers={"ETag": 'W/"one"'}),
               httpx.Response(304),
               httpx.Response(200, content=payload(), headers={"ETag": '"new-etag"'}),
               httpx.Response(200, content=payload(0.2), headers={"ETag": '"two"'})]

    def respond(request):
        received.append(request)
        return replies.pop(0)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            sync = PriceSync(store, ModelsDevAdapter(http))
            assert (await sync.sync())["status"] == "activated"
            assert (await sync.sync())["status"] == "unchanged"
            assert (await sync.sync())["status"] == "unchanged"
            assert (await sync.sync())["status"] == "activated"
    asyncio.run(run())
    assert len(versions(database)) == 2
    assert all(str(r.url) == MODELS_DEV_URL and "authorization" not in r.headers for r in received)
    assert [r.headers.get("if-none-match") for r in received] == [
        None, 'W/"one"', 'W/"one"', '"new-etag"',
    ]
    assert store.active()["payload_sha256"] == hashlib.sha256(payload(0.2)).hexdigest()


@pytest.mark.parametrize("failure", ["schema", "http", "timeout", "oversize", "304"])
def test_sync_failures_do_not_change_active_or_poison_etag(prices, failure):
    _, store = prices
    first = activate(store)

    def respond(request):
        assert request.headers["if-none-match"] == '"v1"'
        if failure == "timeout":
            raise httpx.ReadTimeout("private network detail", request=request)
        return {"schema": httpx.Response(200, content=b"[]", headers={"ETag": '"invalid"'}),
                "http": httpx.Response(503), "304": httpx.Response(304),
                "oversize": httpx.Response(200, content=b"x" * 51)}[failure]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            sync = PriceSync(store, ModelsDevAdapter(http, max_bytes=50))
            if failure == "304":
                assert (await sync.sync())["status"] == "unchanged"
            else:
                with pytest.raises(PricingError):
                    await sync.sync()
    asyncio.run(run())
    assert store.active()["price_version_id"] == first
    assert store.active()["source_revision"] == '"v1"'


def test_mass_missing_prices_fail_activation(prices):
    database, store = prices
    data = json.loads(payload())
    data["openai"]["models"]["second"] = {"id": "second", "cost": {"input": 1, "output": 2}}
    first = activate(store, json.dumps(data).encode())
    del data["openai"]["models"]["second"]["cost"]
    second = store.stage(json.dumps(data).encode())
    with pytest.raises(PricingError) as error:
        store.activate(second)
    assert error.value.code == "price_coverage_lost"
    assert store.active()["price_version_id"] == first
    assert versions(database)[-1]["status"] == "failed"


@pytest.mark.parametrize("source", ["", "model", "openai/", "/model", "OpenAI/model",
                                   "openai/has space", "openai/model\n"])
def test_alias_requires_full_exact_source_identity(source):
    with pytest.raises(ValueError, match="source_model_id"):
        AIModel(id="local", source_model_id=source)


def test_alias_keeps_provider_and_namespaced_model_identity_distinct(prices):
    _, store = prices
    data = json.loads(payload())
    data["relay"] = {"id": "relay", "models": {
        "openai/model": {"id": "openai/model", "name": "A display name",
                         "cost": {"input": 9, "output": 10}},
    }}
    activate(store, json.dumps(data).encode())
    assert store.snapshot(alias_model("relay/openai/model")).input_usd_per_million == "9"
    assert store.snapshot(alias_model()).input_usd_per_million == "0.1"


def test_zero_rates_are_explicitly_free_but_missing_models_are_not(prices):
    _, store = prices
    body = payload(0).replace(b'"output": 0.3', b'"output": 0')
    activate(store, body)
    usage = {"input_tokens": 10, "output_tokens": 3}
    free = store.snapshot(alias_model()).apply(usage)
    assert free["cost_usd"] == "0" and price_status(free) == "priced"
    missing = store.snapshot(alias_model("openai/no-price")).apply(usage)
    assert missing["cost_usd"] is None and price_status(missing) == "missing_rate"
    assert missing["price_version_id"] == store.active()["price_version_id"]


@pytest.mark.parametrize("extra", [
    {"context_over_200k": {"input": 1, "output": 2}},
    {"tiers": [{"tier": {"size": 200000}, "input": 1, "output": 2}]},
    {"input_audio": 10, "output_audio": 20},
    {"reasoning": 2},
])
def test_unrepresentable_surcharges_remain_unpriced(prices, extra):
    _, store = prices
    data = json.loads(payload())
    data["openai"]["models"]["complex"] = {
        "id": "complex", "cost": {"input": 0.1, "output": 0.3, **extra},
    }
    activate(store, json.dumps(data).encode())
    snapshot = store.snapshot(alias_model("openai/complex"))
    assert snapshot.input_usd_per_million is None
    assert snapshot.apply({"input_tokens": 100})["cost_usd"] is None


@pytest.mark.parametrize("extra", [
    {"context_over_200k": "unknown"}, {"tiers": {}},
    {"tiers": [{"tier": {"size": -1}, "input": 1, "output": 2}]},
    {"tiers": [{"tier": {"type": "unknown", "size": 10}, "input": 1, "output": 2}]},
    {"tiers": [{"tier": {"size": 10}, "input": -1, "output": 2}]},
])
def test_malformed_complex_rate_schema_also_blocks_version(prices, extra):
    _, store = prices
    first = activate(store)
    data = json.loads(payload())
    data["openai"]["models"]["model"]["cost"].update(extra)
    with pytest.raises(PricingError, match="schema_invalid"):
        store.stage(json.dumps(data).encode())
    assert store.active()["price_version_id"] == first


def test_failed_download_without_active_snapshot_can_retry(prices):
    database, store = prices
    replies = [httpx.Response(304), httpx.Response(200, content=payload())]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: replies.pop(0))) as http:
            sync = PriceSync(store, ModelsDevAdapter(http))
            with pytest.raises(PricingError, match="unexpected_not_modified"):
                await sync.sync()
            assert (await sync.sync())["status"] == "activated"
    asyncio.run(run())
    assert len(versions(database)) == 1
    assert store.active()["source_revision"] is None  # Hash works without an ETag.


def test_same_etag_with_changed_bytes_is_validated_and_imported(prices):
    database, store = prices
    activate(store)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(
            200, content=payload(0.2), headers={"ETag": '"v1"'},
        ))) as http:
            assert (await PriceSync(store, ModelsDevAdapter(http)).sync())["status"] == "activated"
    asyncio.run(run())
    assert len(versions(database)) == 2
    assert store.snapshot(alias_model()).input_usd_per_million == "0.2"


def test_incremental_stream_bound_and_no_redirect_to_other_hosts(prices):
    _, store = prices
    first = activate(store)

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 30
            yield b"x" * 30

    replies = [httpx.Response(200, stream=Chunks()),
               httpx.Response(302, headers={"Location": "https://elsewhere.example/"})]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: replies.pop(0))) as http:
            sync = PriceSync(store, ModelsDevAdapter(http, max_bytes=50))
            for code in ("payload_too_large", "download_failed"):
                with pytest.raises(PricingError, match=code):
                    await sync.sync()
    asyncio.run(run())
    assert not replies and store.active()["price_version_id"] == first


def test_sync_serializes_concurrent_downloads(prices):
    database, store = prices
    requests = []

    async def respond(request):
        requests.append(request)
        await asyncio.sleep(0)
        return httpx.Response(304) if "if-none-match" in request.headers else httpx.Response(
            200, content=payload(), headers={"ETag": '"v1"'},
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            sync = PriceSync(store, ModelsDevAdapter(http))
            results = await asyncio.gather(sync.sync(), sync.sync())
            assert [r["status"] for r in results] == ["activated", "unchanged"]
    asyncio.run(run())
    assert len(requests) == 2 and len(versions(database)) == 1


def test_sync_retries_after_background_failure_and_can_be_cancelled(prices, monkeypatch, caplog):
    _, store = prices
    monkeypatch.setattr("rss_pipeline.ai_runtime.pricing.SYNC_INTERVAL", 0.01)

    async def run():
        fetched = asyncio.Event()
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadTimeout("PRIVATE NETWORK BODY", request=request)
            fetched.set()
            return httpx.Response(200, content=payload())

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            sync = PriceSync(store, ModelsDevAdapter(http))
            task = asyncio.create_task(sync.run())
            await asyncio.wait_for(fetched.wait(), 3)
            async with sync.lock:
                assert store.active() is not None
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert calls == 2
    asyncio.run(run())
    assert "download_failed" in caplog.text and "PRIVATE NETWORK BODY" not in caplog.text


def test_restart_with_fresh_active_prices_waits_before_polling(prices):
    _, store = prices
    activate(store)

    async def run():
        sync = PriceSync(store, AsyncMock())
        task = asyncio.create_task(sync.run())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        sync.adapter.fetch.assert_not_called()
    asyncio.run(run())
