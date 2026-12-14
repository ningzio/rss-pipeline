"""Chromium acceptance via the actual controlled login form and Reader SSE.

Only the LiteLLM boundary is synthetic. No fixture login endpoints, injected
cookies or production credentials. Evidence must be saved outside the repo.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("desktop-light", "mobile-light", "desktop-dark", "mobile-dark")


def serve(state, port, *, ssl_certfile=None, ssl_keyfile=None):
    import uvicorn

    import rss_pipeline.ai as ai_module
    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item

    os.environ["RSS_PIPELINE_CONFIG_BACKEND"] = "db"
    os.environ["ACCEPTANCE_FIXTURE_API_KEY"] = "synthetic-staging-key"
    PriceSync.start = lambda self: None
    config = Config(ai={
        "providers": [{"id": "acceptance-fixture", "source": "custom", "name": "Fixture",
                       "api_base": "https://fixture.invalid/v1", "protocol": "openai-chat",
                       "models": [{"id": "fixture-model"}]}],
        "reader_defaults": {kind: {"provider": "acceptance-fixture", "model": "fixture-model"}
                            for kind in ("summary", "translation")},
    }, workflows=[{"id": "acceptance-feed", "enabled": False, "interval": "1d",
                   "sources": [{"id": "source", "url": "https://fixture.invalid/rss.xml"}]}])

    class SDK:
        async def acompletion(self, **kw):
            assert kw["max_tokens"] == 2048  # Real provider-bound test budget.
            if kw.get("stream"):
                async def chunks():
                    await asyncio.sleep(.8)
                    for text in ("这篇合成文章介绍如何", "用小工具逐步解决问题。"):
                        yield {"choices": [{"delta": {"content": text}, "finish_reason": None}]}
                        await asyncio.sleep(.08)
                    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                    yield {"usage": {"prompt_tokens": 40, "completion_tokens": 18}}
                return chunks()
            await asyncio.sleep(.8)
            # Exercise a model reply omitting the inert class="" attributes
            # retained by the feed sanitizer through the HTTP/UI path.
            return {"choices": [{"message": {"content": kw["messages"][-1]["content"].replace(
                "Read the guide. Small tools solve everyday problems.",
                "阅读指南。小工具解决日常问题。",
            ).replace(' class=""', '')}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 30}}

    ai_module.import_module = lambda _: SDK()
    app = create_app(config, state)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application):
            app.state.pollers["acceptance-feed"].store.ingest("source", [Item(
                guid="urn:rss-pipeline:" + hashlib.sha256(name.encode()).hexdigest(),
                title="Small tools · " + name, source="Staging fixture",
                link="https://fixture.invalid/" + name, published=None, summary="",
                content='<p class="">Read the guide. Small tools solve everyday problems.</p>' * 18,
            ) for name in (*NAMES, *("guest-" + name for name in NAMES))], {}, [])
            yield

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info", proxy_headers=True,
                ssl_certfile=ssl_certfile, ssl_keyfile=ssl_keyfile)


def activate(locator):
    if locator.page.viewport_size["width"] < 768:
        locator.tap()
    else:
        locator.click()


def hit_target(locator):
    result = locator.evaluate("""element => {
      const r = element.getBoundingClientRect();
      const target = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      return {id: element.id, x: r.x, y: r.y, width: r.width, height: r.height,
              target: target?.id || target?.tagName, unobstructed: element.contains(target)};
    }""")
    assert result["unobstructed"], result
    return result


def verify(base, output, credential):
    from playwright.sync_api import expect, sync_playwright

    from rss_pipeline.auth import COOKIE_NAME
    from rss_pipeline.test_access import TEST_USER_ID

    matrix = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        version = browser.version
        for name in NAMES:
            width, height = (1440, 900) if name.startswith("desktop") else (390, 844)
            touch = width < 768
            context = browser.new_context(viewport={"width": width, "height": height},
                                          has_touch=touch, is_mobile=touch,
                                          color_scheme=name.rsplit("-", 1)[1],
                                          service_workers="block")
            page = context.new_page()
            page.add_init_script("""window.__readerAIInputEvents = [];
              for (const type of ['pointerdown', 'pointerup', 'touchstart', 'touchend', 'click']) {
                document.addEventListener(type, event => {
                  if (!event.target.closest('#reader-ai, #reader-ai-menu')) return;
                  window.__readerAIInputEvents.push({type, target: event.target.id || event.target.tagName,
                    pointerType: event.pointerType || null, trusted: event.isTrusted});
                }, true);
              }""")
            errors, ai_responses = [], []
            streams = {}
            cdp = context.new_cdp_session(page)
            cdp.send("Network.enable")

            def capture_response(event):
                if "/reader/api/ai/generate" in event["response"]["url"]:
                    key = event["requestId"]
                    streams[key] = bytearray()
                    buffered = cdp.send("Network.streamResourceContent", {"requestId": key})
                    streams[key].extend(base64.b64decode(buffered["bufferedData"]))

            def capture_data(event):
                if event["requestId"] in streams and event.get("data"):
                    streams[event["requestId"]].extend(base64.b64decode(event["data"]))

            cdp.on("Network.responseReceived", capture_response)
            cdp.on("Network.dataReceived", capture_data)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("response", lambda response: ai_responses.append({
                "status": response.status, "type": response.headers.get("content-type"),
                "cache_control": response.headers.get("cache-control"),
            }) if "/reader/api/ai/" in response.url else None)
            page.goto(base + "/reader/test-login")
            expect(page.get_by_role("heading", name="测试登录")).to_be_visible()
            assert page.locator("#test-token").get_attribute("type") == "password"
            assert page.evaluate("document.activeElement === document.body")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(output / (name + "-login.png")))
            page.get_by_label("测试凭证", exact=True).fill(credential)
            activate(page.get_by_role("button", name="登录并返回阅读"))
            expect(page).to_have_url(base + "/reader")
            expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
            session = context.request.get(base + "/reader/api/auth/session").json()
            assert session["authenticated"] and session["user"]["id"] == TEST_USER_ID
            assert session["user"]["role"] == "reader" and not session["admin_authenticated"]
            cookie = next(c for c in context.cookies() if c["name"] == COOKIE_NAME)
            cookie_flags = {key: cookie[key] for key in ("secure", "httpOnly", "sameSite", "expires")}
            assert cookie_flags["secure"] and cookie_flags["httpOnly"]
            assert cookie_flags["sameSite"] == "Lax"
            assert cookie_flags["expires"] <= time.time() + 3600
            activate(page.locator(".entry", has_text="Small tools · " + name))
            expect(page.locator("#reader-ai")).to_be_visible()
            assert not ai_responses  # No AI on initial page/article load.
            hit_tests = [hit_target(page.locator("#reader-ai"))]
            activate(page.locator("#reader-ai"))
            hit_tests.append(hit_target(page.locator("#reader-ai-summary")))
            page.screenshot(path=str(output / (name + "-menu.png")))
            with page.expect_request("**/reader/api/ai/generate") as summary_request:
                activate(page.locator("#reader-ai-summary"))
            expect(page.locator("#reader-ai-summary-status")).to_contain_text("正在")
            expect(page.locator("#reader-ai-summary-waiting")).to_be_visible()
            page.screenshot(path=str(output / (name + "-summary-loading.png")))
            expect(page.locator("#reader-ai-summary-status")).to_contain_text("已完成")
            expect(page.locator("#reader-ai-summary-copy")).to_contain_text("小工具逐步解决问题")
            page.screenshot(path=str(output / (name + "-summary.png")))
            activate(page.locator("#reader-ai-panel-close"))
            activate(page.locator("#reader-ai"))
            hit_tests.append(hit_target(page.locator("#reader-ai-translation-action")))
            with page.expect_request("**/reader/api/ai/generate") as translation_request:
                activate(page.locator("#reader-ai-translation-action"))
            expect(page.locator("#reader-ai-translation-state")).to_contain_text("正在")
            page.screenshot(path=str(output / (name + "-translation-loading.png")))
            expect(page.locator("#reader-ai-translation-state")).to_contain_text("翻译完成")
            assert page.locator("#reader-ai-source-content").inner_text().count("Read the guide.") == 18
            assert page.locator("#reader-ai-result-content").inner_text().count("阅读指南。") == 18
            assert page.locator("#reader-ai-translation-heading").inner_text() == "Small tools · " + name
            if width < 768:
                # The source is intentionally long; show the completed translation
                # through the real mobile ordering control in the evidence.
                activate(page.get_by_role("button", name="译文优先", exact=True))
                expect(page.locator("#reader-ai-result-content")).to_be_in_viewport()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(output / (name + "-translation.png")))
            assert len(ai_responses) == 2
            assert all(r["status"] == 200 and r["type"].startswith("text/event-stream")
                       and r["cache_control"] == "no-store" for r in ai_responses)
            ai_requests = [request.value.post_data_json
                           for request in (summary_request, translation_request)]
            assert [request["kind"] for request in ai_requests] == ["summary", "translation"]
            assert all(request["feed_id"] == "acceptance-feed" for request in ai_requests)
            input_events = page.evaluate("window.__readerAIInputEvents")
            assert all(event["trusted"] for event in input_events)
            if touch:
                assert any(event["type"] == "touchend" for event in input_events)
                assert any(event["pointerType"] == "touch" for event in input_events)
            # Capture received SSE bytes without waiting on Response.finished():
            # the Reader cancels its fetch once it sees the terminal event.
            assert len(streams) == 2
            sse_events = []
            for kind, body in zip(("summary", "translation"), streams.values(), strict=True):
                text = body.decode()
                names = [line.removeprefix("event: ") for line in text.splitlines()
                         if line.startswith("event: ")]
                assert names[0] == "meta" and names[-1] == "done"
                assert names.count("done") == 1 and "error" not in names
                sse_events.append(names)
                (output / f"{name}-{kind}.sse").write_text(text)
            # Management HTTP proof uses the same authenticated browser cookie.
            admin = {path: context.request.get(base + path).status for path in (
                "/admin/api/config", "/reader/api/settings/users", "/reader/api/settings/access",
            )}
            assert set(admin.values()) == {403}

            guest = browser.new_context(viewport={"width": width, "height": height},
                                        has_touch=touch, is_mobile=touch,
                                        color_scheme=name.rsplit("-", 1)[1], service_workers="block")
            gp = guest.new_page()
            guest_ai, guest_responses = [], []
            gp.on("pageerror", lambda error: errors.append(str(error)))
            gp.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            gp.on("request", lambda req: guest_ai.append({
                "url": req.url, "body": req.post_data_json,
                "reader_subject": req.headers.get("x-reader-subject"),
            }) if "/reader/api/ai/" in req.url else None)
            gp.on("response", lambda response: guest_responses.append({
                "status": response.status, "content_type": response.headers.get("content-type"),
            }) if "/reader/api/ai/" in response.url else None)
            gp.goto(base + "/reader")
            guest_name = "guest-" + name
            activate(gp.locator(".entry", has_text="Small tools · " + guest_name))
            activate(gp.locator("#reader-ai"))
            activate(gp.locator("#reader-ai-summary"))
            expect(gp.locator("#reader-ai-summary-status")).to_contain_text("已完成")
            expect(gp.locator("#reader-ai-summary-copy")).to_contain_text("小工具逐步解决问题")
            gp.screenshot(path=str(output / (name + "-guest-summary.png")))
            assert guest_ai[0]["reader_subject"] is None
            assert guest_ai[0]["body"]["kind"] == "summary"
            expect(gp.locator("#reader-ai-login-guide")).to_have_count(0)
            activate(gp.locator("#reader-ai-panel-close"))
            activate(gp.locator("#reader-ai"))
            activate(gp.locator("#reader-ai-translation-action"))
            expect(gp.locator("#reader-ai-translation-state")).to_contain_text("翻译完成")
            assert gp.locator("#reader-ai-source-content").inner_text().count("Read the guide.") == 18
            assert gp.locator("#reader-ai-result-content").inner_text().count("阅读指南。") == 18
            gp.screenshot(path=str(output / (name + "-guest-translation.png")))
            assert [request["body"]["kind"] for request in guest_ai] == [
                "summary", "translation",
            ]
            assert all(request["reader_subject"] is None for request in guest_ai)
            assert [response["status"] for response in guest_responses] == [200, 200]
            anonymous = guest.request.post(
                base + "/reader/api/ai/generate", data="{}",
                headers={"Origin": base, "Content-Type": "application/json"},
            ).status
            assert anonymous == 422
            assert not errors, errors
            matrix.append({"scenario": name, "viewport": [width, height],
                           "input_method": "touch tap" if touch else "mouse click",
                           "input_events": input_events, "hit_tests": hit_tests,
                           "summary_and_translation_loading_visible": True,
                           "actual_form_login": True, "secure_cookie_flags": cookie_flags,
                           "identity": session, "ai_requests": ai_requests, "ai_responses": ai_responses,
                           "sse_events": sse_events,
                           "original_and_translation_paragraphs": 18,
                           "anonymous_ai_requests": guest_ai, "anonymous_ai_responses": guest_responses,
                           "anonymous_summary_translation": True, "anonymous_api_invalid_status": anonymous,
                           "admin_api_status": admin, "javascript_errors": errors})
            activate(page.locator("#reader-ai-translation-close"))
            # The UI account menu's logout follows the same persisted session path.
            context.request.post(base + "/reader/api/auth/logout", headers={"Origin": base})
            assert not context.request.get(base + "/reader/api/auth/session").json()["authenticated"]
            context.close()
            guest.close()
        browser.close()
    return {"browser": version, "source_root": str(ROOT),
            "environment": "isolated loopback staging, synthetic articles and LiteLLM responses",
            "credentials_in_output": False, "matrix": matrix}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(args.state, args.port)
        return
    if args.artifacts is None:
        parser.error("--artifacts must be outside the repository")
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    credential = secrets.token_hex(32)
    env = {**os.environ, "PYTHONPATH": str(ROOT), "RSS_PIPELINE_TEST_LOGIN_ENABLED": "1",
           "RSS_PIPELINE_TEST_LOGIN_TOKEN": credential,
           "RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT": str(int(time.time()) + 1800),
           "RSS_PIPELINE_TEST_LOGIN_MAX_CALLS": "12"}
    with tempfile.TemporaryDirectory(prefix="reader-test-access-") as state:
        with (output / "server.log").open("w") as log:
            process = subprocess.Popen([sys.executable, __file__, "--serve", "--state", state,
                                        "--port", str(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3).close()
                        break
                    except OSError:
                        if process.poll() is not None:
                            raise RuntimeError("staging server exited")
                        time.sleep(.1)
                else:
                    raise RuntimeError("staging server startup timeout")
                result = verify(base, output, credential)
                import sqlite3
                with closing(sqlite3.connect(Path(state) / "_pipeline.sqlite3")) as db:
                    db.row_factory = sqlite3.Row
                    result["ledger"] = [dict(r) for r in db.execute(
                        "SELECT user_id,kind,status,input_tokens,output_tokens FROM ai_usage")]
                    result["audit"] = [dict(r) for r in db.execute(
                        "SELECT created_at,event,user_id FROM reader_test_audit ORDER BY id")]
                    result["quota_calls"] = db.execute("SELECT count(*) FROM reader_test_calls").fetchone()[0]
                    result["artifact_count"] = db.execute("SELECT count(*) FROM entry_ai_artifacts").fetchone()[0]
                assert len(result["ledger"]) == result["quota_calls"] == result["artifact_count"] == 8
                assert all(row["user_id"] == "usr_reader_ai_acceptance" for row in result["ledger"])
                assert credential not in json.dumps(result)
                (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                print(f"Chromium {result['browser']}: {len(result['matrix'])} scenarios passed; "
                      f"{len(result['ledger'])} metered calls; no JavaScript errors")
            finally:
                process.terminate()
                process.wait(timeout=10)
    assert credential not in (output / "server.log").read_text()


if __name__ == "__main__":
    main()
