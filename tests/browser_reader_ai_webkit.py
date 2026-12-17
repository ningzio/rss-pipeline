"""Reader AI feedback in HTTPS WebKit/Chromium, with touch and real sessions.

Only provider I/O and explicitly named failure cases are synthetic. A separate
guest context represents Safari/PWA cookie isolation. Linux WebKit with an
iPhone profile exercises the engine; it is not a physical iOS device.
"""

import argparse
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

from browser_reader_test_access import NAMES, ROOT, activate, hit_target, serve
from playwright.sync_api import expect, sync_playwright


def verify(base, output, credential, engine, ai_source, service_workers):
    rows, failures = [], []
    with sync_playwright() as p:
        browser = getattr(p, engine).launch()
        for name in NAMES:
            mobile = name.startswith("mobile")
            profile = dict(p.devices["iPhone 13"]) if mobile else {}
            profile.update(viewport={"width": 390 if mobile else 1440,
                                     "height": 844 if mobile else 900},
                           color_scheme=name.rsplit("-", 1)[1], ignore_https_errors=True,
                           service_workers=service_workers)
            context = browser.new_context(**profile)
            if ai_source:
                context.route("**/reader/assets/reader-ai.js*", lambda route: route.fulfill(
                    path=ai_source, content_type="text/javascript"))
            page = context.new_page()
            errors, console_errors, requests, request_subjects, checks, http_errors, hit_tests = (
                [], [], [], [], [], [], [],
            )
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("request", lambda r: requests.append(r.post_data_json)
                    if r.url.endswith("/reader/api/ai/generate") else None)
            page.on("request", lambda r: request_subjects.append(r.headers.get("x-reader-subject"))
                    if r.url.endswith("/reader/api/ai/generate") else None)
            page.on("response", lambda r: http_errors.append({
                "path": r.url.removeprefix(base), "status": r.status,
            }) if r.status >= 400 else None)
            page.goto(base + "/reader/test-login")
            page.get_by_label("测试凭证", exact=True).fill(credential)
            activate(page.get_by_role("button", name="登录并返回阅读"))
            expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
            if service_workers == "allow":
                page.evaluate("navigator.serviceWorker.ready")
                page.wait_for_function("navigator.serviceWorker.controller !== null")
                page.reload()
                expect(page.locator("#reader-account")).to_have_attribute("aria-label", "账户菜单")
            activate(page.locator(".entry", has_text="Small tools · " + name))
            expect(page.locator("#reader-ai")).to_be_visible()
            assert not requests

            def close_ai():
                for selector in ("#reader-ai-panel-close", "#reader-ai-translation-close"):
                    if page.locator(selector).is_visible():
                        activate(page.locator(selector))
                if page.locator("#reader-ai-menu").is_visible():
                    activate(page.locator("#reader-ai"))

            def open_ai(kind):
                nonlocal outside_pointer_probe
                close_ai()
                activate(page.locator("#reader-ai"))
                if outside_pointer_probe:
                    page.evaluate("""() => {
                      document.body.dispatchEvent(new PointerEvent('pointerdown', {
                        bubbles:true, composed:true, pointerType:'touch', pointerId:1, isPrimary:true,
                      }));
                      document.body.dispatchEvent(new FocusEvent('focusin', {bubbles:true, composed:true}));
                    }""")
                    expect(page.locator("#reader-ai-menu")).to_be_visible()
                    checks.append({"case": "touch-retarget-does-not-dismiss-menu", "passed": True})
                    outside_pointer_probe = False
                selector = "#reader-ai-summary" if kind == "summary" else "#reader-ai-translation-action"
                hit = hit_target(page.locator(selector))
                hit_tests.append(hit)
                activate(page.locator(selector))
                return hit

            def completed(kind):
                selector = "#reader-ai-summary-status" if kind == "summary" else "#reader-ai-translation-state"
                expect(page.locator(selector)).to_contain_text("已完成" if kind == "summary" else "翻译完成")

            def check(label, action):
                try:
                    action()
                    checks.append({"case": label, "passed": True})
                except AssertionError:
                    # Avoid serializing Playwright diagnostics containing input.
                    checks.append({"case": label, "passed": False})
                    failures.append(name + "/" + label)
                page.screenshot(path=str(output / (name + "-" + label + ".png")))

            outside_pointer_probe = mobile
            for kind in ("summary", "translation"):
                hit = open_ai(kind)
                state = "#reader-ai-summary-status" if kind == "summary" else "#reader-ai-translation-state"
                expect(page.locator(state)).to_contain_text("正在")
                page.screenshot(path=str(output / (name + "-" + kind + "-loading.png")))
                completed(kind)
                if mobile and kind == "translation":
                    activate(page.get_by_role("button", name="译文优先", exact=True))
                    expect(page.locator("#reader-ai-result-content")).to_be_in_viewport()
                page.screenshot(path=str(output / (name + "-" + kind + "-complete.png")))
                assert hit["unobstructed"]
                # These calls use actual HTTP SSE, persistence and usage.
                assert kind in [request["kind"] for request in requests]

                # A browser/transport AbortError is different from closing the
                # result. The user must see a recoverable error in both cases.
                page.evaluate("""() => {
                  const original = window.fetch;
                  window.fetch = (url, options) => {
                    if (url !== '/reader/api/ai/generate') return original(url, options);
                    window.fetch = original;
                    return Promise.reject(new DOMException('Transport interrupted', 'AbortError'));
                  };
                }""")
                open_ai(kind)

                def aborted(kind=kind):
                    box = page.locator(f"#reader-ai-{kind}-error")
                    expect(box).to_be_visible(timeout=1500)
                    expect(box).to_contain_text("网络连接中断")

                check(kind + "-transport-abort", aborted)
                # Use the visible recovery control, then the real cached SSE.
                if page.locator(f"#reader-ai-{kind}-retry").is_visible():
                    activate(page.locator(f"#reader-ai-{kind}-retry"))
                    completed(kind)

                page.evaluate("""() => {
                  const original = window.fetch;
                  window.fetch = (url, options) => {
                    if (url !== '/reader/api/ai/generate') return original(url, options);
                    window.fetch = original;
                    return Promise.reject(new DOMException('Timed out', 'TimeoutError'));
                  };
                }""")
                open_ai(kind)

                def timeout_error(kind=kind):
                    expect(page.locator(f"#reader-ai-{kind}-error")).to_be_visible(timeout=1500)
                    expect(page.locator(f"#reader-ai-{kind}-error")).to_contain_text("生成超时")

                check(kind + "-timeout-error", timeout_error)

                # Exercise the actual cancellation timer without a three-minute
                # wait. This changes the clock only for the AI deadline.
                page.evaluate("""() => {
                  const originalFetch = window.fetch, originalTimer = window.setTimeout;
                  window.setTimeout = (fn, delay, ...args) => originalTimer(fn,
                    delay === 180000 ? 30 : delay, ...args);
                  window.fetch = (url, options) => {
                    if (url !== '/reader/api/ai/generate') return originalFetch(url, options);
                    window.fetch = originalFetch;
                    return new Promise((resolve, reject) => options.signal.addEventListener('abort',
                      () => reject(new DOMException('Aborted', 'AbortError')), {once:true}));
                  };
                  window.__restoreAITimer = originalTimer;
                }""")
                open_ai(kind)
                check(kind + "-deadline", timeout_error)
                page.evaluate("window.setTimeout = window.__restoreAITimer; delete window.__restoreAITimer")

                # Remove optional helpers only after the article has loaded:
                # this isolates the AI request from unrelated directory code.
                page.evaluate("""() => {
                  window.__restoreAISignals = [AbortSignal.any, AbortSignal.timeout];
                  AbortSignal.any = undefined; AbortSignal.timeout = undefined;
                }""")
                open_ai(kind)
                check(kind + "-without-signal-helpers", lambda kind=kind: completed(kind))
                page.evaluate("""() => {
                  [AbortSignal.any, AbortSignal.timeout] = window.__restoreAISignals;
                  delete window.__restoreAISignals;
                }""")

            # A separate storage context has no authenticated cookie. Both
            # actions remain available and run on a distinct uncached article.
            guest = browser.new_context(**profile)
            gp = guest.new_page()
            guest_requests = []
            gp.on("pageerror", lambda e: errors.append(str(e)))
            gp.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            gp.on("request", lambda r: guest_requests.append({
                "url": r.url, "body": r.post_data_json,
                "reader_subject": r.headers.get("x-reader-subject"),
            })
                  if r.url.endswith("/reader/api/ai/generate") else None)
            gp.goto(base + "/reader")
            guest_name = "guest-" + name
            activate(gp.locator(".entry", has_text="Small tools · " + guest_name))
            for kind, selector in (("summary", "#reader-ai-summary"),
                                   ("translation", "#reader-ai-translation-action")):
                activate(gp.locator("#reader-ai"))
                activate(gp.locator(selector))
                state = "#reader-ai-summary-status" if kind == "summary" else "#reader-ai-translation-state"
                expect(gp.locator(state)).to_contain_text(
                    "已完成" if kind == "summary" else "翻译完成",
                )
                expect(gp.locator("#reader-ai-login-guide")).to_have_count(0)
                gp.screenshot(path=str(output / (name + "-guest-" + kind + ".png")))
                if kind == "summary":
                    activate(gp.locator("#reader-ai-panel-close"))
            assert [r["body"]["kind"] for r in guest_requests] == ["summary", "translation"]
            assert all(r["reader_subject"] is None for r in guest_requests)
            guest.close()

            # Return to a published article whose directory carries an obsolete
            # workflow id. The server data is the only changed input; normal UI
            # taps must display a reload message before issuing a request.
            close_ai()

            # Patch only the fixture response. Browser routing cannot intercept
            # requests owned by a Service Worker, even for its pass-through API
            # paths. Keep this fault identical with and without SW control.
            page.add_init_script("""(() => {
              const original = window.fetch;
              window.fetch = async (url, options) => {
                const response = await original(url, options);
                if (url !== '/reader/api/subscriptions'
                    || !sessionStorage.getItem('fixture-stale-directory')) return response;
                const data = await response.json();
                for (const feed of data.subscriptions) feed.workflow_id = 'invalid.feed';
                return new Response(JSON.stringify(data), {
                  status: response.status, headers: response.headers,
                });
              };
            })();""")
            page.evaluate("sessionStorage.setItem('fixture-stale-directory', '1')")
            page.goto(base + "/reader")
            activate(page.locator(".entry", has_text="Small tools · " + name))
            for kind in ("summary", "translation"):
                before = len(requests)
                open_ai(kind)

                def stale(kind=kind):
                    expect(page.locator(f"#reader-ai-{kind}-error")).to_be_visible(timeout=1500)
                    expect(page.locator(f"#reader-ai-{kind}-error")).to_contain_text("重新打开文章")
                    assert len(requests) == before

                check(kind + "-stale-context", stale)

            # Losing the reader session leaves AI available as an anonymous visitor.
            page.evaluate("sessionStorage.removeItem('fixture-stale-directory')")
            page.goto(base + "/reader")
            activate(page.locator(".entry", has_text="Small tools · " + name))
            open_ai("summary")
            completed("summary")
            context.request.post(base + "/reader/api/auth/logout", headers={"Origin": base})
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            check("session-expired-anonymous", lambda: expect(
                page.locator("#reader-account")).to_have_attribute("aria-label", "登录"))
            before_guest_retry = len(requests)
            open_ai("summary")
            completed("summary")
            assert len(requests) == before_guest_retry + 1
            assert request_subjects[-1] is None

            # Record existing WebKit layout/CSP diagnostics rather than dropping
            # them. They also occur on the unchanged baseline, before AI input.
            expected_errors = [e for e in errors if e == "ResizeObserver loop completed with undelivered notifications."]
            expected_console = [e for e in console_errors if e.startswith("Refused to apply a stylesheet because its hash")]
            expected_http_console = [e for e in console_errors if e in {
                "Failed to load resource: the server responded with a status of 400 (Bad Request)",
                "Failed to load resource: the server responded with a status of 401 (Unauthorized)",
                "Failed to load resource: the server responded with a status of 401 ()",
                "Failed to load resource: the server responded with a status of 400 ()",
            }]
            unexpected = [e for e in errors if e not in expected_errors]
            unexpected += [e for e in console_errors if e not in expected_console + expected_http_console]
            assert all(row["path"].startswith("/reader/api/read-state") and row["status"] in (400, 401)
                       for row in http_errors), http_errors
            if unexpected:
                failures.append(name + "/unexpected-javascript-error")
            rows.append({"scenario": name, "input": "touch tap" if mobile else "mouse click",
                         "viewport": page.viewport_size, "user_agent": page.evaluate("navigator.userAgent"),
                         "checks": checks, "requests": requests,
                         "request_subjects": request_subjects, "guest_ai_requests": guest_requests,
                         "hit_tests": hit_tests,
                         "page_errors": errors, "console_errors": console_errors,
                         "expected_http_failures": http_errors,
                         "service_worker_controlled": page.evaluate("navigator.serviceWorker.controller !== null"),
                         "unexpected_errors": unexpected})
            context.close()
        browser.close()
    return {"engine": engine, "version": browser.version, "matrix": rows, "failures": failures,
            "environment": "isolated HTTPS; iPhone profile in Linux engine, not physical iOS",
            "ai_source_override": str(ai_source) if ai_source else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--engine", choices=("webkit", "chromium"), default="webkit")
    parser.add_argument("--ai-source", type=Path)
    parser.add_argument("--service-workers", choices=("block", "allow"), default="block")
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(args.state, args.port, ssl_certfile=args.cert, ssl_keyfile=args.key)
        return
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    credential = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix="reader-webkit-") as temporary:
        state = Path(temporary)
        cert, key = state / "localhost.crt", state / "localhost.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = {**os.environ, "PYTHONPATH": str(ROOT), "RSS_PIPELINE_TEST_LOGIN_ENABLED": "1",
               "RSS_PIPELINE_TEST_LOGIN_TOKEN": credential,
               "RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT": str(int(time.time()) + 1800),
               "RSS_PIPELINE_TEST_LOGIN_MAX_CALLS": "20"}
        with (output / "server.log").open("w") as log:
            server = subprocess.Popen([sys.executable, __file__, "--serve", "--state", str(state),
                                       "--port", str(port), "--cert", str(cert), "--key", str(key)],
                                      env=env, cwd=ROOT, stdout=log, stderr=log)
            try:
                base = f"https://localhost:{port}"
                for _ in range(100):
                    try:
                        urlopen(base + "/healthz", timeout=.3,
                                context=ssl._create_unverified_context()).close()
                        break
                    except OSError:
                        if server.poll() is not None:
                            raise RuntimeError("staging server exited")
                        time.sleep(.1)
                else:
                    raise RuntimeError("staging startup timeout")
                result = verify(base, output, credential, args.engine, args.ai_source, args.service_workers)
                import sqlite3
                with closing(sqlite3.connect(state / "_pipeline.sqlite3")) as db:
                    db.row_factory = sqlite3.Row
                    result["usage"] = [dict(row) for row in db.execute(
                        "SELECT user_id,kind,status FROM ai_usage")]
                    result["artifact_count"] = db.execute("SELECT count(*) FROM entry_ai_artifacts").fetchone()[0]
                assert len(result["usage"]) == result["artifact_count"] == 8
                assert credential not in json.dumps(result)
                (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                assert not result["failures"], result["failures"]
                print(f"{args.engine} {result['version']}: 4 scenarios; 8 real metered calls; feedback passed")
            finally:
                server.terminate()
                server.wait(timeout=10)
    assert credential not in (output / "server.log").read_text()


if __name__ == "__main__":
    main()
