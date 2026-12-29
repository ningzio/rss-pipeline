"""Real /generate streams with isolated SQLite, sessions and fake LiteLLM I/O."""

import asyncio
import json
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_ai_usage import rows
from test_ai_usage import sdk as sdk
from test_reader_ai import URL, assert_error, login, payload, reference, save_defaults
from test_reader_ai import client as client
from test_reader_ai_service import artifact, database, snapshot

from rss_pipeline import auth
from rss_pipeline.ai_runtime.models import ReaderAIModels
from rss_pipeline.users import Identity


class Connection:
    """ASGI HTTP client which can observe frames before EOF and really disconnect."""

    def __init__(self, client, headers, parameters=None, *, include_cookie=True,
                 remote_addr="127.0.0.1"):
        self.client = client
        self.parameters = parameters or payload()
        self.headers = headers
        self.cookie = client.cookies.get(auth.COOKIE_NAME) if include_cookie else None
        self.remote_addr = remote_addr
        self.messages = []
        self.changed = asyncio.Event()
        self.incoming = asyncio.Queue()
        self.sent_body = False

    @property
    def events(self):
        body = b"".join(m.get("body", b"") for m in self.messages
                        if m["type"] == "http.response.body").decode()
        return [(lines[0][7:], json.loads(lines[1][6:]))
                for frame in body.split("\n\n") if frame.startswith("event: ")
                and len(lines := frame.splitlines()) == 2]

    async def receive(self):
        if not self.sent_body:
            self.sent_body = True
            return {"type": "http.request", "body": json.dumps(self.parameters).encode()}
        return await self.incoming.get()

    async def send(self, message):
        self.messages.append(message)
        self.changed.set()
        self.changed = asyncio.Event()

    def start(self):
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.0"},
            "http_version": "1.1", "method": "POST", "scheme": "https",
            "path": URL, "raw_path": URL.encode(), "query_string": b"", "root_path": "",
            "server": ("testserver", 443), "client": (self.remote_addr, 1234),
            "headers": [(b"host", b"testserver"), (b"origin", b"https://testserver")],
        }
        if self.cookie:
            scope["headers"].append((b"cookie", f"{auth.COOKIE_NAME}={self.cookie}".encode()))
        if subject := self.headers.get("X-Reader-Subject"):
            scope["headers"].append((b"x-reader-subject", subject.encode()))
        self.task = asyncio.create_task(self.client.app(scope, self.receive, self.send))
        return self

    async def wait_event(self, name):
        await self.wait_until(lambda: any(event == name for event, _ in self.events))

    async def wait_until(self, condition):
        async with asyncio.timeout(5):
            while not condition():
                if self.task.done():
                    await self.task
                    raise AssertionError(f"stream ended before condition: {self.messages}")
                await self.changed.wait()

    async def finish(self, timeout=5):
        await asyncio.wait_for(self.task, timeout)
        assert self.messages[0]["status"] == 200
        return self.events

    async def disconnect(self):
        await self.incoming.put({"type": "http.disconnect"})
        await asyncio.wait_for(self.task, 5)


def chat_delta(text):
    return {"choices": [{"delta": {"content": text}, "finish_reason": None}]}


async def chat_stream(gate=None, *, usage=True):
    yield chat_delta("中文 😀")
    if gate is not None:
        await gate.wait()
    yield chat_delta("第二段\n\nevent: error")
    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
    if usage:
        yield {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 9}}


def configure(client):
    headers = login(client)
    assert save_defaults(client, {"summary": reference(),
                                  "translation": reference("translation-v1")}).json()["applied"]
    return headers


@pytest.mark.parametrize("kind", ["summary", "translation"])
def test_anonymous_generation_never_calls_provider_or_reserves_quota(client, sdk, kind):
    headers = configure(client)
    client.cookies.clear()
    before = snapshot(client)
    for request_headers in ({"Origin": "https://testserver"}, headers):
        assert_error(client.post(URL, json=payload(kind), headers=request_headers),
                     401, "authentication_required")
    sdk.acompletion.assert_not_called()
    sdk.aresponses.assert_not_called()
    assert not client.app.state.ai_flights.flights
    assert snapshot(client) == before
    with closing(database(client).connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM reader_ai_generations").fetchone()[0] == 0


def test_signed_in_cache_miss_is_counted_once_then_shared_from_cache(client, sdk):
    headers = configure(client)
    sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert [name for name, _ in result] == ["meta", "delta", "delta", "done"]
    record, = rows(database(client))
    assert (record["actor_kind"], record["user_id"], record["status"]) == (
        "user", headers["X-Reader-Subject"], "completed",
    )
    with closing(database(client).connect()) as db:
        generation, = db.execute("SELECT status,ip_hash FROM reader_ai_generations").fetchall()
        assert generation["status"] == "finished" and "127.0.0.1" not in generation["ip_hash"]
        saved = db.execute("SELECT body FROM entry_ai_artifacts").fetchone()["body"]
        assert saved == "".join(data["text"] for event, data in result if event == "delta")

    cached = client.post(URL, json=payload(), headers=headers)
    assert cached.status_code == 200 and '"cache": "runtime"' in cached.text
    assert sdk.acompletion.await_count == 1 and len(rows(database(client))) == 1
    with closing(database(client).connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM reader_ai_generations").fetchone()[0] == 1


def test_signed_in_summary_completes_after_old_sixty_second_provider_timeout(client, sdk):
    headers = configure(client)

    async def slow_completion(**kwargs):
        assert kwargs["timeout"] == 120

        async def stream():
            async with asyncio.timeout(kwargs["timeout"]):
                await asyncio.sleep(60.1)
                yield chat_delta("A complete summary after a slow first token.")
                yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                yield {"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 10}}

        return stream()

    sdk.acompletion.side_effect = slow_completion
    result = client.portal.call(lambda: Connection(client, headers).start().finish(timeout=70))

    assert [name for name, _ in result] == ["meta", "delta", "done"]
    assert sdk.acompletion.call_args.kwargs["timeout"] == 120
    assert result[1][1]["text"] == "A complete summary after a slow first token."
    record, = rows(database(client))
    assert (record["actor_kind"], record["status"], record["error_code"]) == (
        "user", "completed", None,
    )
    assert (record["input_tokens"], record["output_tokens"]) == (30, 10)
    with closing(database(client).connect()) as db:
        saved, = db.execute("SELECT body FROM entry_ai_artifacts").fetchall()
    assert saved[0] == result[1][1]["text"]


@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize("variation", [None, "class", "malformed", "plain"])
def test_reader_accepts_changed_markup_and_caches_only_clean_translation(
    client, sdk, protocol, variation,
):
    headers = configure(client)
    assert save_defaults(client, {"translation": reference("translation-v1")}, lambda draft:
                         draft["ai"]["providers"][0].update(protocol=protocol)).json()["applied"]
    fixture = json.loads((Path(__file__).parent / "fixtures/translation-empty-classes.json").read_text())
    store = client.app.state.pollers["fixture-feed"].store
    item = store.published_item("fixture-guid").model_copy(update={"content": fixture["source"]})
    with closing(database(client).connect()) as db, db:
        db.execute("UPDATE entries SET item=?", (item.model_dump_json(),))
    output = fixture["response"]
    if variation == "class":
        output = output.replace("<p>", '<p class="private-untrusted-class">', 1)
    elif variation == "malformed":
        output = output.removesuffix("</p>")
    elif variation == "plain":
        output = "住房基金支持建设新住房。\n老年人将受益。"
    usage = {"input_tokens": 1959, "output_tokens": 543}
    async def chat_stream():
        yield chat_delta(output)
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {"prompt_tokens": 1959, "completion_tokens": 543}}

    async def responses_stream():
        yield {"type": "response.output_text.delta", "delta": output}
        yield {"type": "response.completed", "response": {"status": "completed",
                                                              "usage": usage}}

    sdk.acompletion.return_value = chat_stream()
    sdk.aresponses.return_value = responses_stream()
    before = snapshot(client)["entries"]
    result = client.portal.call(lambda: Connection(client, headers, payload("translation")).start()
                               .finish())
    record, = rows(database(client))
    # Model completion records real billable usage, independently of HTML sanitization.
    assert record["status"] == "completed" and record["usage_quality"] == "provider"
    assert record["user_id"] == headers["X-Reader-Subject"]
    assert record["request_id"] == result[0][1]["request_id"]
    assert (record["input_tokens"], record["output_tokens"]) == (1959, 543)
    assert snapshot(client)["entries"] == before
    assert not client.app.state.ai_flights.flights
    method = sdk.acompletion if protocol == "openai-chat" else sdk.aresponses
    assert method.await_count == 1
    request = method.call_args.kwargs
    prompt = request["messages"][0]["content"] if protocol == "openai-chat" else request["instructions"]
    assert "exact HTML tag structure" not in prompt
    assert [name for name, _ in result] == ["meta", "delta", "verified", "done"]
    assert result[1][1] == {"provisional": True, "text": output}
    expected = output if variation == "plain" else fixture["response"]
    html = result[2][1]["html"]
    assert html.replace(' class=""', "") == expected
    assert "private-untrusted-class" not in html
    with closing(database(client).connect()) as db:
        saved, = db.execute("SELECT * FROM entry_ai_artifacts").fetchall()
        assert saved["body"] == html
        assert saved["artifact_id"] == result[-1][1]["artifact_id"]
        assert saved["prompt_version"] == "translation-v2"
    cached = client.portal.call(lambda: Connection(
        client, headers, payload("translation"),
    ).start().finish())
    assert cached[0][1]["cache"] == "runtime" and cached[1] == ("delta", {"text": html})
    assert method.await_count == 1 and len(rows(database(client))) == 1


def test_translation_first_provider_delta_reaches_sse_before_completion(client, sdk):
    headers = configure(client)
    release = asyncio.Event()

    async def stream():
        yield chat_delta("<p>首个上游delta")
        await release.wait()
        yield chat_delta("完成翻译</p>")
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}

    sdk.acompletion.return_value = stream()

    async def run():
        connection = Connection(client, headers, payload("translation")).start()
        await connection.wait_event("delta")
        before_completion = connection.events
        assert [name for name, _ in before_completion] == ["meta", "delta"]
        assert before_completion[1][1] == {
            "text": "<p>首个上游delta", "provisional": True,
        }
        assert rows(database(client)) == []
        assert not snapshot(client)["entry_ai_artifacts"]
        release.set()
        return await connection.finish()

    result = client.portal.call(run)
    assert [name for name, _ in result] == ["meta", "delta", "delta", "verified", "done"]
    assert result[-2][1]["html"] == "<p>首个上游delta完成翻译</p>"
    record, = rows(database(client))
    assert record["status"] == "completed" and record["usage_quality"] == "provider"
    assert (record["input_tokens"], record["output_tokens"]) == (11, 7)
    with closing(database(client).connect()) as db:
        saved = db.execute("SELECT body FROM entry_ai_artifacts").fetchone()[0]
    assert saved == result[-2][1]["html"]


def test_translation_sanitizes_malformed_markup_before_publishing_and_caching(client, sdk):
    headers = configure(client)

    async def stream():
        yield chat_delta('<p onclick="alert(1)">临时译文')
        yield chat_delta('</div><script>alert(2)</script><a href="javascript:alert(3)">链接</a>')
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    sdk.acompletion.return_value = stream()
    result = client.portal.call(lambda: Connection(
        client, headers, payload("translation"),
    ).start().finish())

    assert [name for name, _ in result] == ["meta", "delta", "delta", "verified", "done"]
    assert all(data["provisional"] is True for name, data in result if name == "delta")
    html = result[-2][1]["html"]
    assert "临时译文" in html and "链接" in html
    assert not any(key in html for key in ("script", "onclick", "alert", "href"))
    with closing(database(client).connect()) as db:
        assert db.execute("SELECT body FROM entry_ai_artifacts").fetchone()[0] == html
    record, = rows(database(client))
    assert record["status"] == "completed" and record["usage_quality"] == "provider"
    assert (record["input_tokens"], record["output_tokens"]) == (10, 5)


@pytest.mark.parametrize("output", [
    "", "   ", "\u200b", "<p>&#8203;</p>", "<p> </p><script>removed</script>", "超长",
])
def test_empty_or_oversized_translation_never_commits(client, sdk, monkeypatch, output):
    headers = configure(client)
    if output == "超长":
        monkeypatch.setattr("rss_pipeline.ai_runtime.generation.MAX_TRANSLATION_CHARS", 2)

    async def stream():
        if output == "超长":
            yield chat_delta("首")
        yield chat_delta(output)
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    sdk.acompletion.return_value = stream()
    result = client.portal.call(lambda: Connection(
        client, headers, payload("translation"),
    ).start().finish())
    assert result[-1] == ("error", {"code": "ai_provider_unavailable", "retryable": True})
    assert not any(name in {"verified", "done"} for name, _ in result)
    assert not snapshot(client)["entry_ai_artifacts"]
    if output == "超长":
        assert [data["text"] for name, data in result if name == "delta"] == ["首"]


@pytest.mark.parametrize("initiator_leaves", [False, True])
def test_same_key_broadcast_replays_prefix_and_bills_only_initiator(
    client, sdk, monkeypatch, initiator_leaves,
):
    alice = configure(client)
    original = snapshot(client)["entries"]

    async def run():
        gate = asyncio.Event()
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream(gate)
        first = Connection(client, alice).start()
        await first.wait_event("delta")
        guest = Connection(client, {}, include_cookie=False).start()
        await asyncio.wait_for(guest.task, 5)
        assert guest.messages[0]["status"] == 401 and not guest.events
        token, user = client.app.state.user_store.login(
            Identity("google", "stream-bob", "Bob"), ["google:stream-bob"], [], "fixture",
        )
        client.cookies.set(auth.COOKIE_NAME, token)
        bob = {"X-Reader-Subject": user["user_id"]}
        second = Connection(client, bob, payload(language="ZH_CN")).start()
        await second.wait_event("delta")  # Late subscriber receives the prefix too.
        assert sdk.acompletion.await_count == 1
        assert rows(database(client)) == []  # Success has not been committed yet.
        if initiator_leaves:
            await first.disconnect()
            assert rows(database(client)) == []
        gate.set()
        result = await second.finish()
        if not initiator_leaves:
            assert await first.finish() == result
        assert [name for name, _ in result] == ["meta", "delta", "delta", "done"]
        assert result[0][1]["cache"] == "miss"
        return result, bob

    result, bob = client.portal.call(run)
    record, = rows(database(client))
    assert record["user_id"] == alice["X-Reader-Subject"]
    assert record["status"] == "completed" and record["usage_quality"] == "provider"
    assert record["request_id"] == result[0][1]["request_id"]
    assert (record["input_tokens"], record["output_tokens"]) == (20, 9)
    with closing(database(client).connect()) as db:
        saved, = db.execute("SELECT * FROM entry_ai_artifacts").fetchall()
        assert saved["body"] == "".join(d["text"] for n, d in result if n == "delta")
        assert saved["artifact_id"] == result[-1][1]["artifact_id"]
    assert snapshot(client)["entries"] == original
    before = snapshot(client)
    monkeypatch.setattr(ReaderAIModels, "resolve", Mock(side_effect=AssertionError("cache")))
    cached = client.post(URL, json=payload(), headers={"Origin": "https://testserver", **bob})
    assert cached.status_code == 200 and '"cache": "runtime"' in cached.text
    login(client)
    cached = client.post(URL, json=payload(), headers={"Origin": "https://testserver", **alice})
    assert cached.status_code == 200
    assert '"cache": "runtime"' in cached.text
    assert snapshot(client) == before and sdk.acompletion.await_count == 1
    with closing(database(client).connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM reader_ai_generations").fetchone()[0] == 1


def test_concurrent_kind_and_language_keys_are_isolated(client, sdk):
    headers = configure(client)

    async def run():
        all_started, release = asyncio.Event(), asyncio.Event()
        count = 0

        async def complete(**kwargs):
            nonlocal count
            count += 1
            if count == 4:
                all_started.set()
            await release.wait()
            if kwargs.get("stream"):
                source = kwargs["messages"][-1]["content"]
                if source.startswith("<p>"):
                    async def translated_stream():
                        yield chat_delta(source.replace("fixture body", "译文"))
                        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                    return translated_stream()
                return chat_stream()
            return {"choices": [{"message": {"content": "<p>译文</p>"}, "finish_reason": "stop"}]}

        sdk.acompletion.side_effect = complete
        combinations = [(kind, language) for kind in ("summary", "translation")
                        for language in ("zh", "en")]
        connections = [Connection(
            client, headers, payload(kind, language=language),
            remote_addr=f"127.0.0.{index + 1}",
        ).start() for index, (kind, language) in enumerate(combinations)]
        try:
            await asyncio.wait_for(all_started.wait(), 5)
        finally:
            release.set()
            results = await asyncio.gather(*(c.finish() for c in connections))
        assert all(result[-1][0] == "done" for result in results)
        assert len({result[-1][1]["artifact_id"] for result in results}) == 4
    client.portal.call(run)
    assert sdk.acompletion.await_count == 4 and len(rows(database(client))) == 4
    with closing(database(client).connect()) as db:
        assert {(r["kind"], r["language"]) for r in db.execute("SELECT * FROM entry_ai_artifacts")} \
            == {(k, lang) for k in ("summary", "translation") for lang in ("zh", "en")}


def test_last_disconnect_closes_provider_and_persists_aborted_before_retry(client, sdk):
    headers = configure(client)
    closed = []

    async def run():
        async def hanging():
            try:
                yield chat_delta("未完成")
                await asyncio.Event().wait()
            finally:
                closed.append(True)
        sdk.acompletion.side_effect = lambda **kwargs: hanging()
        connection = Connection(client, headers).start()
        await connection.wait_event("delta")
        await connection.disconnect()
        assert closed == [True]
        record, = rows(database(client))
        assert record["status"] == "aborted" and record["usage_quality"] == "partial_estimated"
        assert record["user_id"] == headers["X-Reader-Subject"]
        assert not snapshot(client)["entry_ai_artifacts"]
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
        result = await Connection(client, headers).start().finish()
        assert result[-1][0] == "done"
    client.portal.call(run)
    assert sdk.acompletion.await_count == 2
    assert {r["status"] for r in rows(database(client))} == {"aborted", "completed"}


def test_cache_recheck_after_preparation_avoids_a_racing_provider_call(client, sdk, monkeypatch):
    headers = configure(client)
    from rss_pipeline.ai_runtime import routes
    prepare = routes.prepare_generation

    async def raced(*args):
        result = await prepare(*args)
        artifact(client, "race-winner", origin="realtime", action_index=None, body="已有结果")
        return result

    monkeypatch.setattr(routes, "prepare_generation", raced)
    response = client.post(URL, json=payload(), headers=headers)
    assert response.status_code == 200 and "race-winner" in response.text
    assert '"cache": "runtime"' in response.text
    sdk.acompletion.assert_not_awaited()
    assert not rows(database(client))


@pytest.mark.parametrize("protocol", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize("has_usage", [True, False])
def test_stream_protocols_capture_sdk_usage_or_estimate_missing_final_usage(
    client, sdk, protocol, has_usage,
):
    headers = configure(client)
    assert save_defaults(client, {"summary": reference()}, lambda draft: draft["ai"][
        "providers"][0].update(protocol=protocol)).json()["applied"]

    async def stream():
        if protocol == "openai-chat":
            # Actual adapters return SDK objects as well as dictionaries.
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content="流式总结"), finish_reason=None,
            )])
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
            if has_usage:
                yield {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}
        else:
            yield SimpleNamespace(type="response.output_text.delta", delta="流式总结")
            yield {"type": "response.output_text.done", "text": "流式总结"}
            yield SimpleNamespace(type="response.completed", response=SimpleNamespace(
                status="completed", usage={"input_tokens": 11, "output_tokens": 7}
                if has_usage else None,
            ))

    method = sdk.acompletion if protocol == "openai-chat" else sdk.aresponses
    method.side_effect = lambda **kwargs: stream()
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert [name for name, _ in result] == ["meta", "delta", "done"]
    assert result[1][1]["text"] == "流式总结"
    assert result[-1][1]["usage"]["estimated"] == (not has_usage)
    record, = rows(database(client))
    assert record["usage_quality"] == ("provider" if has_usage else "estimated")
    assert record["status"] == "completed"
    assert record["output_tokens"] == (7 if has_usage else 4)
    assert method.call_args.kwargs["stream"] is True
    assert method.call_args.kwargs["num_retries"] == 0
    if protocol == "openai-chat":
        assert method.call_args.kwargs["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("failure", ["eof", "length", "responses-incomplete", "exception", "timeout"])
def test_incomplete_or_failed_streams_never_commit_artifacts_or_leak_errors(client, sdk, failure):
    headers = configure(client)
    if failure == "responses-incomplete":
        assert save_defaults(client, {"summary": reference()}, lambda draft: draft["ai"][
            "providers"][0].update(protocol="openai-responses")).json()["applied"]

    async def stream():
        if failure == "responses-incomplete":
            yield {"type": "response.output_text.delta", "delta": "部分内容"}
            yield {"type": "response.incomplete", "response": {
                "status": "incomplete", "usage": {"input_tokens": 13, "output_tokens": 5},
                "error": "private-provider-error",
            }}
        else:
            yield chat_delta("部分内容")
            if failure == "length":
                yield {"choices": [{"delta": {}, "finish_reason": "length"}]}
            elif failure in {"exception", "timeout"}:
                raise (TimeoutError if failure == "timeout" else RuntimeError)("private-provider-error")

    sdk.acompletion.side_effect = sdk.aresponses.side_effect = lambda **kwargs: stream()
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert [name for name, _ in result] == ["meta", "delta", "error"]
    assert result[-1][1] == {"code": "ai_timeout" if failure == "timeout"
                             else "ai_provider_unavailable", "retryable": True}
    assert not snapshot(client)["entry_ai_artifacts"]
    record, = rows(database(client))
    assert record["status"] == "failed"
    assert "private-provider-error" not in json.dumps(record)
    assert "private-provider-error" not in json.dumps(result)
    if failure == "responses-incomplete":
        assert (record["input_tokens"], record["output_tokens"]) == (13, 5)


@pytest.mark.parametrize("mode", ["complete", "upstream_error", "abort"])
def test_translation_streams_provisional_chunks_and_keeps_partial_results_out_of_cache(
    client, sdk, mode,
):
    headers = configure(client)
    store = client.app.state.pollers["fixture-feed"].store
    item = store.published_item("fixture-guid").model_copy(update={
        "content": "<section>" + "<p>Read the guide.</p>" * 500
        + '<pre><code>x &lt; y</code></pre><img src="https://fixture.example/image.png"></section>',
    })
    with closing(database(client).connect()) as db, db:
        db.execute("UPDATE entries SET item=?", (item.model_dump_json(),))

    async def run():
        second_started, release = asyncio.Event(), asyncio.Event()
        count = 0

        async def complete(**kwargs):
            nonlocal count
            count += 1
            assert kwargs.get("stream")
            source = kwargs["messages"][-1]["content"]

            async def stream():
                if count == 2:
                    second_started.set()
                    await release.wait()
                    if mode == "upstream_error":
                        raise RuntimeError("private-provider-error")
                yield chat_delta(source.replace("Read the guide.", "读指南。"))
                yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                yield {"choices": [], "usage": {"prompt_tokens": 17, "completion_tokens": 21}}

            return stream()

        sdk.acompletion.side_effect = complete
        first = Connection(client, headers, payload("translation")).start()
        await asyncio.wait_for(second_started.wait(), 5)
        await first.wait_until(lambda: any("读指南" in data.get("text", "")
                                         for _, data in first.events))
        assert not snapshot(client)["entry_ai_artifacts"] and not rows(database(client))
        if mode == "abort":
            await first.disconnect()
            return first.events
        second = Connection(client, headers, payload("translation")).start()
        await second.wait_event("delta")
        release.set()
        result = await first.finish()
        assert await second.finish() == result
        return result

    result = client.portal.call(run)
    records = rows(database(client))
    assert len(records) == sdk.acompletion.await_count >= 2
    assert len({r["request_id"] for r in records}) == 1
    assert [r["call_index"] for r in records] == list(range(len(records)))
    assert all(r["user_id"] == headers["X-Reader-Subject"] for r in records)
    streamed = "".join(data["text"] for name, data in result if name == "delta")
    assert all(data["provisional"] is True for name, data in result if name == "delta")
    if mode == "complete":
        assert result[-1][0] == "done"
        assert len(snapshot(client)["entry_ai_artifacts"]) == 1
        with closing(database(client).connect()) as db:
            saved = db.execute("SELECT body FROM entry_ai_artifacts").fetchone()[0]
        verified = next(data["html"] for name, data in result if name == "verified")
        assert saved == verified == item.content.replace("Read the guide.", "读指南。")
        assert "读指南。" in streamed
        assert all(r["status"] == "completed" for r in records)
    else:
        assert not snapshot(client)["entry_ai_artifacts"]
        assert not any(name in {"verified", "done"} for name, _ in result)
        assert records[-1]["status"] == ("aborted" if mode == "abort" else "failed")
        if mode == "upstream_error":
            assert result[-1] == ("error", {
                "code": "ai_provider_unavailable", "retryable": True,
            })
            assert "private-provider-error" not in str(result)
    assert store.published_item("fixture-guid") == item


@pytest.mark.parametrize("target", ["entry_ai_artifacts", "ai_usage"])
def test_commit_failure_rolls_back_artifact_and_returns_one_safe_error_then_allows_retry(
    client, sdk, target,
):
    headers = configure(client)
    sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
    with closing(database(client).connect()) as db, db:
        db.execute(f"CREATE TRIGGER reject_result BEFORE INSERT ON {target} "
                   "BEGIN SELECT RAISE(FAIL,'private-storage-error'); END")
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert [name for name, _ in result] == ["meta", "delta", "delta", "error"]
    assert "private-storage-error" not in json.dumps(result)
    assert not snapshot(client)["entry_ai_artifacts"]
    assert len(rows(database(client))) == (1 if target == "entry_ai_artifacts" else 0)
    with closing(database(client).connect()) as db, db:
        db.execute("DROP TRIGGER reject_result")
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert result[-1][0] == "done" and len(snapshot(client)["entry_ai_artifacts"]) == 1
    assert sdk.acompletion.await_count == 2


def test_success_artifact_and_usage_are_written_in_one_transaction_before_done(client, sdk):
    headers = configure(client)
    sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
    with closing(database(client).connect()) as db, db:
        db.execute("CREATE TRIGGER require_artifact BEFORE INSERT ON ai_usage BEGIN "
                   "SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM entry_ai_artifacts "
                   "WHERE feed_id=NEW.feed_id AND guid=NEW.guid) "
                   "THEN RAISE(FAIL,'artifact must be present in transaction') END; END")

    async def run():
        connection = Connection(client, headers).start()
        await connection.wait_event("done")
        assert len(rows(database(client))) == len(snapshot(client)["entry_ai_artifacts"]) == 1
        return await connection.finish()
    assert client.portal.call(run)[-1][0] == "done"


def test_generation_deadline_records_failure_and_shutdown_records_abort(client, sdk, monkeypatch):
    headers = configure(client)
    from rss_pipeline.ai_runtime import generation

    async def hanging():
        yield chat_delta("部分内容")
        await asyncio.Event().wait()

    sdk.acompletion.side_effect = lambda **kwargs: hanging()
    monkeypatch.setattr(generation, "GENERATION_TIMEOUT_SECONDS", 0.05)
    result = client.portal.call(lambda: Connection(client, headers).start().finish())
    assert result[-1] == ("error", {"code": "ai_timeout", "retryable": True})
    record, = rows(database(client))
    assert (record["status"], record["error_code"]) == ("failed", "provider_timeout")
    monkeypatch.setattr(generation, "GENERATION_TIMEOUT_SECONDS", 175)

    async def shutdown():
        connection = Connection(client, headers).start()
        await connection.wait_event("delta")
        await client.app.state.ai_flights.close()
        assert not client.app.state.ai_flights.flights
        result = await connection.finish()
        assert not any(name in {"done", "error"} for name, _ in result)
    client.portal.call(shutdown)
    assert {r["status"] for r in rows(database(client))} == {"failed", "aborted"}
    assert not snapshot(client)["entry_ai_artifacts"]


def test_waiting_connections_receive_heartbeat_without_extra_provider_calls(client, sdk, monkeypatch):
    headers = configure(client)
    from rss_pipeline.ai_runtime import singleflight
    monkeypatch.setattr(singleflight, "HEARTBEAT_SECONDS", 0.01)

    async def run():
        release = asyncio.Event()
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream(release)
        connection = Connection(client, headers).start()
        await connection.wait_event("delta")
        await connection.wait_until(lambda: any(b": heartbeat\n\n" in m.get("body", b"")
                                                for m in connection.messages))
        release.set()
        result = await connection.finish()
        assert result[-1][0] == "done" and sdk.acompletion.await_count == 1
    client.portal.call(run)


def test_registry_cleans_a_producer_cancelled_before_its_first_instruction():
    from rss_pipeline.ai_runtime.singleflight import FlightRegistry

    async def run():
        registry = FlightRegistry()
        called = False

        async def produce(flight):
            nonlocal called
            called = True
            flight.emit("done", {})

        key = ("feed", "guid", "summary", "zh")
        # No await between task creation and cancellation: _run never executes
        # its own finally block. This used to leave the key permanently stuck.
        flight = await registry._join(key, produce)
        flight.cancelling = True
        flight.task.cancel()
        await asyncio.gather(flight.task, return_exceptions=True)
        assert not registry.flights and not called
        events = [event async for event in registry.stream(key, produce)]
        assert called and len(events) == 1 and not registry.flights
        await registry.close()
    asyncio.run(run())


def test_realtime_batch_keeps_starting_price_snapshot_when_price_changes_mid_stream(client, sdk):
    from test_ai_pricing import activate
    from test_ai_pricing import payload as price_payload

    from rss_pipeline.ai_runtime.pricing import PriceStore

    headers = configure(client)
    prices = PriceStore(database(client))
    first_version = activate(prices)
    assert save_defaults(client, {"summary": reference()}, lambda draft: draft["ai"][
        "providers"][0]["models"][0].update(source_model_id="openai/model")).json()["applied"]

    async def run():
        release = asyncio.Event()
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream(release)
        first = Connection(client, headers).start()
        await first.wait_event("delta")
        second_version = activate(prices, price_payload(0.2), etag='"v2"')
        release.set()
        await first.finish()
        sdk.acompletion.side_effect = lambda **kwargs: chat_stream()
        await Connection(client, headers, payload(language="en")).start().finish()
        return second_version

    second_version = client.portal.call(run)
    records = {record["price_version_id"]: record for record in rows(database(client))}
    assert records[first_version]["cost_usd"] == "0.0000047"
    assert records[second_version]["cost_usd"] == "0.0000067"
    assert len(records) == sdk.acompletion.await_count == 2


def test_rapid_retry_waits_for_the_cancelled_flights_durable_finalizer(client, sdk, monkeypatch):
    from rss_pipeline.ai_runtime.generation import GenerationUsage

    headers = configure(client)
    entered, release = threading.Event(), threading.Event()
    original_write = GenerationUsage._write

    def delayed(store, save):
        if any(record["status"] == "aborted" for record in store.records):
            entered.set()
            assert release.wait(5)
        return original_write(store, save)

    monkeypatch.setattr(GenerationUsage, "_write", delayed)

    async def run():
        async def hang():
            yield chat_delta("部分结果")
            await asyncio.Event().wait()

        async def complete(**kwargs):
            if sdk.acompletion.await_count == 1:
                return hang()
            # A replacement producer cannot start before the old audit commit.
            record, = rows(database(client))
            assert record["status"] == "aborted"
            return chat_stream()

        sdk.acompletion.side_effect = complete
        first = Connection(client, headers).start()
        await first.wait_event("delta")
        leaving = asyncio.create_task(first.disconnect())
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            second = Connection(client, headers).start()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(second.wait_event("meta"), 0.05)
            assert sdk.acompletion.await_count == 1
        finally:
            release.set()
        await leaving
        assert (await second.finish())[-1][0] == "done"
    client.portal.call(run)
    assert sdk.acompletion.await_count == len(rows(database(client))) == 2


def test_busy_result_commit_retries_without_repeating_provider_or_usage(client, sdk):
    headers = configure(client)
    sdk.acompletion.side_effect = lambda **kwargs: chat_stream()

    async def run():
        with closing(database(client).connect()) as writer:
            connection = Connection(client, headers).start()
            await connection.wait_event("meta")  # Limit reservation committed before provider I/O.
            writer.execute("BEGIN IMMEDIATE")
            await connection.wait_event("delta")
            await asyncio.sleep(0.25)  # Outlast the first bounded SQLite busy wait.
            assert not rows(database(client)) and not snapshot(client)["entry_ai_artifacts"]
            writer.rollback()
            assert (await connection.finish())[-1][0] == "done"
    client.portal.call(run)
    assert sdk.acompletion.await_count == len(rows(database(client))) == 1
