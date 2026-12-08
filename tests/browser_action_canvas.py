"""Real Chromium regression check against a temporary, stubbed local app.

Run from the repo root:
  ~/agent/browser-venv/bin/python tests/browser_action_canvas.py

The app subprocess uses the repository .venv. No browser/runtime dependencies
are added to the project. Artifacts default to ignored .venv/action-canvas-check.
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def serve(state, port):
    import uvicorn
    import yaml
    from test_actions import actions
    from test_pipeline import BLOG, TECH, UnusedAI, config, rss

    from rss_pipeline.app import create_app
    from rss_pipeline.items import parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.poller import Poller
    from rss_pipeline.store import Database, Store

    settings = config(TECH, BLOG, actions=[actions()[0], actions()[2], actions()[0]])
    workflow = settings.workflows[0]
    workflow.title = "画布混合测试"
    workflow.token_env = None
    workflow.sources[0].id = "fixture-news"
    workflow.sources[1].id = "fixture-offline"
    source_type = type(workflow.sources[0])
    unchanged = "https://example.net/unchanged.xml"
    baseline = "https://example.net/baseline.xml"
    workflow.sources.extend([source_type(url=unchanged), source_type(url=baseline)])
    database = Database(state / "_pipeline.sqlite3")
    store = Store(database, workflow.id)
    source = workflow.sources[0]
    store.ingest(
        source.key,
        parse_feed(rss(("known", "Previously published")), source, TECH),
        {},
        workflow.actions,
    )
    for index in range(22):
        run_id = f"canvas-old-{index}"
        store.start_run(run_id, time.time() - 600)
        store.finish_run(run_id, [])

    class Fetcher:
        def __init__(self, replies=None):
            self.replies = replies or {}

        async def get(self, url, **kwargs):
            status, body = self.replies.get(url, (304, b""))
            return FetchResponse(status, {}, body, url)

    class AI:
        async def decide(self, model, article, criteria):
            self.title = article["title"]
            return 0.96 if self.title == "Filtered promotion" else 0.1

        async def summarize(self, model, article, lang):
            if self.title == "Summary failure":
                raise TimeoutError("fixture-private-value")
            return "Fixture summary"

    providers = {provider.id: provider for provider in settings.ai.providers}
    historical = workflow.model_copy(update={"actions": [full_text_step()]})
    asyncio.run(
        Poller(
            historical,
            store,
            Fetcher({TECH: (200, rss(("history", "Historical item")))}),
            UnusedAI(),
        ).run_once(run_id="canvas-historical")
    )
    fetch = Fetcher(
        {
            TECH: (
                200,
                rss(
                    ("known", "Previously published"),
                    ("1", "Filtered promotion"),
                    ("2", "Summary failure"),
                    ("3", "Good article"),
                ),
            ),
            BLOG: (503, b""),
            baseline: (200, rss(("base", "Baseline article"))),
        }
    )
    asyncio.run(Poller(workflow, store, fetch, AI(), providers).run_once(run_id="canvas-mixed"))

    empty = workflow.model_copy(
        deep=True, update={"id": "empty", "title": "零动作测试", "actions": [], "sources": [source]}
    )
    empty_store = Store(database, empty.id)
    asyncio.run(
        Poller(
            empty,
            empty_store,
            Fetcher({TECH: (200, rss(("a", "Zero A"), ("b", "Zero B")))}),
            UnusedAI(),
        ).run_once(run_id="canvas-zero")
    )
    large = empty.model_copy(
        deep=True, update={"id": "large", "title": "大量明细测试", "actions": [full_text_step()]}
    )
    large_store = Store(database, large.id)
    large_store.ingest(source.key, [], {}, large.actions)
    many_items = rss(*[(f"bulk-{index}", f"Article {index:02}") for index in range(55)])
    asyncio.run(
        Poller(large, large_store, Fetcher({TECH: (200, many_items)}), UnusedAI()).run_once(
            run_id="canvas-large"
        )
    )
    # Deliberately untrusted persisted text/link: the browser must render text safely.
    from contextlib import closing

    with closing(database.connect()) as db, db:
        db.execute(
            "UPDATE run_entries SET title=?,link=? WHERE run_id=? AND entry_id="
            "(SELECT MIN(entry_id) FROM run_entries WHERE run_id=?)",
            ("<img src=x onerror=alert(1)>", "javascript:alert(1)", "canvas-large", "canvas-large"),
        )
    many = empty.model_copy(
        deep=True,
        update={
            "id": "many",
            "title": "长链多来源测试",
            "sources": [
                source_type(id=f"source-{index:02}", url=f"https://example.net/feeds/{index}.xml")
                for index in range(60)
            ],
            "actions": [full_text_step() for _ in range(12)],
        },
    )
    many_store = Store(database, many.id)
    asyncio.run(Poller(many, many_store, Fetcher(), UnusedAI()).run_once(run_id="canvas-many"))
    settings.workflows.extend([empty, large, many])
    config_path = state / "config.yaml"
    config_path.write_text(yaml.safe_dump(settings.model_dump(mode="json")))
    os.environ["RSS_PIPELINE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "fixture-admin-token"
    uvicorn.run(
        create_app(state_dir=state, fetcher=Fetcher(), ai=UnusedAI()),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        proxy_headers=True,
    )


def full_text_step():
    from rss_pipeline.config import ActionStep

    return ActionStep(type="full_text")


def open_runs(page):
    from playwright.sync_api import expect

    page.get_by_role("button", name="运行记录", exact=True).click()
    expect(page.locator(".settings-runs-page")).to_be_visible()
    assert page.locator("#detail:visible input").count() == 0


def switch_workflow(page, title):
    # The run canvas now has its own route. Return through the aggregation list
    # so switching also works on mobile, where the editor sidebar is hidden.
    page.get_by_role("button", name="返回配置", exact=True).click()
    page.locator(".settings-crumb a").click()
    page.get_by_role("button", name=f"编辑聚合 {title}", exact=True).click()
    open_runs(page)


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1100), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            errors, detail_requests = [], []
            logged_in = False
            page.on("pageerror", lambda error: errors.append(str(error)))

            def console_error(message):
                # The logged-out session probe deliberately returns HTTP 401.
                # Keep all other console errors and every JS exception visible.
                if message.type != "error":
                    return
                if (
                    not logged_in
                    and message.location.get("url") == base + "/reader/api/auth/session"
                    and "401 (Unauthorized)" in message.text
                ):
                    return
                errors.append(message.text)

            page.on("console", console_error)
            page.on(
                "request",
                lambda request: (
                    detail_requests.append(request.url) if "/runs/" in request.url else None
                ),
            )
            legacy = page.request.get(base + "/admin", max_redirects=0)
            assert legacy.status == 302
            assert legacy.headers["location"] == "/reader/settings/aggregations"
            page.goto(base + "/admin?workflow=tech")
            expect(page).to_have_url(base + "/reader/settings/aggregations/tech")
            expect(page.locator(".settings-auth-wall")).to_be_visible()
            assert page.request.get(base + "/admin/api/config").status == 401
            page.locator("#settings-token").fill("fixture-admin-token")
            with page.expect_response(base + "/reader/api/auth/login") as login:
                page.get_by_role("button", name="解锁设置", exact=True).click()
            assert login.value.status == 200
            expect(page.locator(".settings-frame")).to_be_visible()
            logged_in = True
            assert page.request.get(base + "/reader/api/auth/session").status == 200
            assert page.evaluate("localStorage.getItem('rss-pipeline-admin-token')") is None
            open_runs(page)
            expect(page).to_have_url(base + "/reader/settings/aggregations/tech/runs")
            canvas = page.get_by_role("region", name="流程", exact=True)
            history = page.get_by_role("region", name="运行记录", exact=True)
            expect(canvas.locator(".canvas-node")).to_have_count(5)
            expect(canvas).to_contain_text("结构模式")
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("丢弃阈值 0.85")
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text(
                "Google / gemini-decision-1"
            )
            expect(canvas.locator(".canvas-node").nth(2)).to_contain_text("Chat / gpt-6.1-sol")
            assert not canvas.locator(".canvas-badges").count()
            assert canvas.locator("svg.canvas-connector").count() == 4
            assert canvas.evaluate("el => el.parentElement.matches('.settings-runs-page')")
            first = canvas.locator(".canvas-node").nth(0)
            first.click()
            expect(canvas.locator(".canvas-details .run-item")).to_have_count(4)
            expect(canvas.locator(".canvas-details")).to_contain_text("fixture-news")
            expect(canvas.locator(".canvas-details")).to_contain_text(
                "https://example.net/baseline.xml"
            )
            canvas.locator(".canvas-node").nth(2).click()
            expect(page).to_have_url(base + "/reader/settings/aggregations/tech")
            dialog = page.locator(".settings-action-dialog[open]")
            expect(dialog.get_by_role("combobox", name="动作类型")).to_have_value("ai_summary")
            expect(dialog.get_by_role("combobox", name="动作模型")).to_have_value("gpt-6.1-sol")
            dialog.get_by_role("button", name="取消", exact=True).click()
            page.locator(".settings-action-row").first.get_by_role(
                "button", name="编辑", exact=True
            ).click()
            threshold = dialog.get_by_role("spinbutton", name="丢弃阈值")
            threshold.fill("0.9")
            dialog.get_by_role("button", name="保存动作", exact=True).click()
            expect(dialog).to_have_count(0)
            open_runs(page)
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("丢弃阈值 0.9")
            canvas.locator(".canvas-node").nth(1).click()
            threshold.fill("")
            dialog.get_by_role("button", name="保存动作", exact=True).click()
            expect(dialog).to_have_count(0)
            # Current action ordering uses explicit controls in place of dragging.
            page.get_by_role("button", name="上移 AI 摘要", exact=True).click()
            expect(page.locator(".settings-action-row").first).to_contain_text("1. AI 摘要")
            page.get_by_role("button", name="保存聚合", exact=True).click()
            expect(page.locator(".settings-notice")).to_contain_text("已保存")
            expect(page.get_by_role("button", name="保存聚合", exact=True)).to_be_disabled()
            persisted = page.request.get(base + "/admin/api/config").json()
            actions = next(w for w in persisted["workflows"] if w["id"] == "tech")["actions"]
            assert [action["type"] for action in actions] == [
                "ai_summary", "ai_filter", "ai_filter"
            ]
            assert "threshold" not in actions[1]["params"]
            page.reload()
            expect(page.get_by_role("textbox", name="聚合 ID")).to_have_value("tech")
            expect(page.locator("#settings-token")).to_have_count(0)
            expect(page.locator(".settings-action-row").first).to_contain_text("1. AI 摘要")
            # Restore the fixture's action order for the recorded-run assertions
            # and the next viewport, after proving the reordered save survived reload.
            page.get_by_role("button", name="下移 AI 摘要", exact=True).click()
            expect(page.locator(".settings-action-row").nth(1)).to_contain_text("2. AI 摘要")
            page.get_by_role("button", name="保存聚合", exact=True).click()
            expect(page.locator(".settings-notice")).to_contain_text("已保存")
            expect(page.get_by_role("button", name="保存聚合", exact=True)).to_be_disabled()
            open_runs(page)
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("丢弃阈值 0.85")
            assert canvas.locator("svg.canvas-connector").count() == 4

            mixed = history.locator('[data-run-id="canvas-mixed"]')
            mixed.locator("summary").click()
            expect(canvas).to_contain_text("运行模式")
            expect(canvas.locator(".canvas-badges")).to_have_count(5)
            badges = [item.inner_text() for item in canvas.locator(".canvas-badges").all()]
            assert badges == [
                "抓取 5\n新增 4",
                "执行 3\n过滤 1",
                "执行 2\n失败 1",
                "执行 2",
                "发布 3",
            ], badges
            assert canvas.locator(".canvas-node-failed").count() == 1
            expect(mixed.locator(".run-item")).to_have_count(4)
            assert mixed.locator(".run-actions li").count() == 7
            assert len(detail_requests) == 1
            canvas.locator(".canvas-node").nth(1).click()
            details = canvas.locator(".canvas-details")
            expect(details.locator(".run-item")).to_have_count(3)
            expect(details).to_contain_text("筛选分数 0.960 · 阈值 0.850")
            expect(details).to_contain_text("过滤")
            assert details.locator("a").count() == 3
            assert details.locator('a[target="_blank"][rel="noopener noreferrer"]').count() == 3
            canvas.locator(".canvas-node").nth(2).click()
            expect(details.locator(".run-item")).to_have_count(2)
            expect(details).to_contain_text("Summary failure")
            expect(details).to_contain_text("Action or provider timed out")
            canvas.locator(".canvas-node").nth(3).click()
            expect(details.locator(".run-item")).to_have_count(2)
            expect(details).not_to_contain_text("Filtered promotion")
            canvas.locator(".canvas-node").nth(0).click()
            expect(details.locator(".run-item")).to_have_count(4)
            expect(details).to_contain_text("fixture-offline")
            expect(details).to_contain_text("HTTP 503 · 抓取 0 条 · 错误：HTTP 503")
            expect(details).to_contain_text("https://example.net/unchanged.xml")
            canvas.locator(".canvas-node").nth(4).click()
            expect(details.locator(".run-item")).to_have_count(3)
            expect(details).to_contain_text("Baseline article")
            expect(details).not_to_contain_text("Previously published")
            output_bounds = canvas.locator(".canvas-node").nth(4).bounding_box()
            viewport_bounds = canvas.locator(".canvas-viewport").bounding_box()
            assert output_bounds["x"] >= viewport_bounds["x"]
            assert (
                output_bounds["x"] + output_bounds["width"]
                <= viewport_bounds["x"] + viewport_bounds["width"] + 1
            )
            assert len(detail_requests) == 1, "node clicks fetched detail again"
            # Capture the actual viewport: a tall element screenshot is clipped
            # by the settings page's independent scroller on narrow screens.
            canvas.locator(".section-head").scroll_into_view_if_needed()
            page.screenshot(path=str(artifacts / f"canvas-run-{width}.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert canvas.locator(".canvas-chain").evaluate(
                "el => getComputedStyle(el).flexDirection"
            ) == ("column" if width == 390 else "row")

            canvas.get_by_role("button", name="退出", exact=True).click()
            expect(canvas).to_contain_text("结构模式")
            assert not canvas.locator(".canvas-badges").count()
            assert not canvas.locator(".canvas-node-failed").count()
            # Reopening an already loaded disclosure reselects it without another request.
            mixed.locator("summary").focus()
            page.keyboard.press("Enter")
            expect(mixed).not_to_have_attribute("open", "")
            page.keyboard.press("Enter")
            expect(canvas).to_contain_text("运行模式")
            expect(canvas.locator(".canvas-badges")).to_have_count(5)
            assert len(detail_requests) == 1
            historical = history.locator('[data-run-id="canvas-historical"]')
            historical.locator("summary").click()
            expect(canvas.locator(".canvas-node")).to_have_count(6)
            expect(canvas).to_contain_text("历史记录（当前配置已变化）")
            canvas.locator('[data-node-key="action:0:full_text"]').click()
            expect(details).to_contain_text("Historical item")
            expect(details.locator(".run-item")).to_have_count(1)
            total_runs = page.request.get(base + "/admin/api/workflows/tech/runs").json()["total"]
            assert 20 < total_runs < 40
            history.get_by_role("button", name="下一页", exact=True).click()
            expect(history.locator(".run-row")).to_have_count(total_runs - 20)
            history.get_by_role("button", name="上一页", exact=True).click()
            expect(history.locator(".run-row")).to_have_count(20)
            history.get_by_role("button", name="刷新记录", exact=True).click()
            expect(history).to_have_attribute("aria-busy", "false")

            # Hold just one detail response in the browser to test out-of-order
            # selections and exiting while a request is in flight.
            page.evaluate("""() => {
              const original = window.fetch.bind(window);
              window.canvasHeld = [];
              window.fetch = (url, options) => String(url).endsWith('/runs/canvas-mixed')
                ? new Promise(resolve => window.canvasHeld.push(() => resolve(original(url, options))))
                : original(url, options);
            }""")
            mixed = history.locator('[data-run-id="canvas-mixed"]')
            mixed.locator("summary").click()
            expect(canvas).to_contain_text("读取中")
            history.locator('[data-run-id="canvas-historical"] summary').click()
            expect(canvas.locator(".canvas-node")).to_have_count(6)
            page.evaluate("window.canvasHeld.shift()()")
            expect(mixed.locator(".run-item")).to_have_count(4)
            expect(canvas.locator(".canvas-node")).to_have_count(6)
            history.get_by_role("button", name="刷新记录", exact=True).click()
            expect(history).to_have_attribute("aria-busy", "false")
            history.locator('[data-run-id="canvas-mixed"] summary').click()
            expect(canvas).to_contain_text("读取中")
            canvas.get_by_role("button", name="退出", exact=True).click()
            page.evaluate("window.canvasHeld.shift()()")
            expect(history.locator('[data-run-id="canvas-mixed"] .run-item')).to_have_count(4)
            expect(canvas).to_contain_text("结构模式")
            assert not canvas.locator(".canvas-badges").count()

            # A workflow switch also invalidates a pending response from the old canvas.
            history.get_by_role("button", name="刷新记录", exact=True).click()
            expect(history).to_have_attribute("aria-busy", "false")
            history.locator('[data-run-id="canvas-mixed"] summary').click()
            expect(canvas).to_contain_text("读取中")
            switch_workflow(page, "零动作测试")
            page.evaluate("window.canvasHeld.shift()()")
            expect(canvas.locator(".canvas-node")).to_have_count(2)
            expect(canvas).to_contain_text("结构模式")

            history.locator('[data-run-id="canvas-zero"] summary').click()
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("发布 2")
            canvas.locator(".canvas-node").nth(1).click()
            expect(details.locator(".run-item")).to_have_count(2)
            # The startup 304 round is genuinely empty, not an inferred output count.
            history.locator(".run-row").first.locator("summary").click()
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("发布 0")
            expect(details).to_contain_text("本轮此节点没有记录")

            switch_workflow(page, "大量明细测试")
            history.locator('[data-run-id="canvas-large"] summary').click()
            expect(canvas.locator(".canvas-node").nth(1)).to_contain_text("执行 55")
            canvas.locator(".canvas-node").nth(1).click()
            expect(details.locator(".run-item")).to_have_count(50)
            expect(details).to_contain_text("<img src=x onerror=alert(1)>")
            assert not details.locator("img").count()
            assert not details.locator('a[href^="javascript:"]').count()
            details.get_by_role("button", name="显示更多", exact=True).click()
            expect(details.locator(".run-item")).to_have_count(55)
            assert not details.get_by_role("button", name="显示更多", exact=True).count()
            canvas.locator(".canvas-node").nth(2).click()
            expect(details.locator(".run-item")).to_have_count(50)
            details.get_by_role("button", name="显示更多", exact=True).click()
            expect(details.locator(".run-item")).to_have_count(55)

            switch_workflow(page, "长链多来源测试")
            expect(canvas.locator(".canvas-node")).to_have_count(14)
            expect(canvas.locator(".canvas-node").first).to_contain_text("60 个来源")
            canvas.locator(".canvas-node").first.click()
            expect(details.locator(".run-item")).to_have_count(50)
            details.get_by_role("button", name="显示更多", exact=True).click()
            expect(details.locator(".run-item")).to_have_count(60)
            history.locator('[data-run-id="canvas-many"] summary').click()
            expect(canvas.locator(".canvas-badges")).to_have_count(14)
            expect(details.locator(".run-item")).to_have_count(50)
            details.get_by_role("button", name="显示更多", exact=True).click()
            expect(details.locator(".run-item")).to_have_count(60)
            viewport = canvas.locator(".canvas-viewport")
            assert viewport.evaluate("el => el.scrollWidth > el.clientWidth") == (width == 1440)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            canvas.locator(".section-head").scroll_into_view_if_needed()
            page.screenshot(path=str(artifacts / f"canvas-long-{width}.png"))
            # Simulate a rejected request without a network/console error, then
            # exercise the existing history retry control and its shared promise.
            page.evaluate("""() => {
              const original = window.fetch.bind(window);
              let rejectOnce = true;
              window.fetch = (url, options) => {
                if (rejectOnce && String(url).endsWith('/runs/canvas-many')) {
                  rejectOnce = false;
                  return Promise.reject(new Error('Fixture request failure'));
                }
                return original(url, options);
              };
            }""")
            history.get_by_role("button", name="刷新记录", exact=True).click()
            expect(history).to_have_attribute("aria-busy", "false")
            history.locator('[data-run-id="canvas-many"] summary').click()
            expect(canvas).to_contain_text("无法读取本轮明细")
            history.get_by_role("button", name="重试", exact=True).click()
            expect(canvas.locator(".canvas-badges")).to_have_count(14)
            assert not errors, errors
            results.append(
                {
                    "viewport": [width, height],
                    "settings_session_login_and_reuse": "passed",
                    "legacy_admin_redirect": "passed",
                    "action_edit_reorder_save": "passed",
                    "canvas_connectors": "passed",
                    "badges": badges,
                    "node_details": "passed",
                    "cached_reselection": "passed",
                    "out_of_order_and_exit": "passed",
                    "history_regression": "passed",
                    "zero_actions": "passed",
                    "pagination_50": "passed",
                    "long_chain": "passed",
                    "safe_links_and_text": "passed",
                    "request_failure_retry": "passed",
                    "inflight_workflow_switch": "passed",
                    "javascript_errors": errors,
                    "horizontal_overflow": False,
                }
            )
            page.close()
        results.append({"chromium": browser.version})
        browser.close()
    (artifacts / "browser-results.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, default=ROOT / ".venv/action-canvas-check")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-canvas-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen(
                [
                    str(ROOT / ".venv/bin/python"),
                    __file__,
                    "--serve",
                    "--state-dir",
                    temporary,
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                stdout=log,
                stderr=log,
            )
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError((args.artifacts / "server.log").read_text())
                    try:
                        with urlopen(base + "/admin", timeout=1):
                            break
                    except URLError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Fixture app did not start")
                check_browser(base, args.artifacts)
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
