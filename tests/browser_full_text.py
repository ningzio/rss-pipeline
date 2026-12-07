"""Full-text modes and decision evidence on an isolated local fixture app.

Run with a Playwright-enabled Python; the server uses this repo's .venv.
All evidence is written to the required --artifacts directory, outside git.
"""

import argparse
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
TOKEN = "fixture-full-text-admin"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BODY = "".join(
    f"<p>第{index}段：全文模式需要比较订阅正文和原文正文，保留文章里的事实和解释。"
    "这段夹具正文讲述采样、判断和人工覆盖，确保界面展示的是实际运行产生的判定依据。"
    "读者可以查看采样比例和判定时间，并通过三档控件选择适合该来源的处理方式。</p>"
    for index in range(1, 11)
)


def serve(state, port):
    import uvicorn
    import yaml

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.network import FetchResponse

    class FixtureFetcher:
        def __init__(self):
            self.seen = set()
            self.requests = []

        async def get(self, url, *, headers=None, max_bytes):
            self.requests.append(url)
            (state / "fetches.json").write_text(json.dumps(self.requests))
            if not url.endswith(".xml"):
                body = f"<html><body><article><h1>模式验证文章</h1>{BODY}</article></body></html>"
                return FetchResponse(200, {"content-type": "text/html"}, body.encode(), url)
            if url in self.seen:
                return FetchResponse(304, {}, b"", url)
            self.seen.add(url)
            content = "<p>这是订阅摘要，打开原文后可以阅读全文。</p>" if "summary" in url else BODY
            entries = "".join(
                f"<item><guid>{index}</guid><title>模式验证文章 {index}</title>"
                f"<link>{url.removesuffix('.xml')}/{index}</link>"
                f"<description><![CDATA[{content}]]></description></item>"
                for index in range(1, 4)
            )
            body = f'<rss version="2.0"><channel><title>验证来源</title>{entries}</channel></rss>'
            return FetchResponse(200, {"etag": "fixture-v1"}, body.encode(), url)

    state.mkdir(parents=True, exist_ok=True)
    settings = Config.model_validate({"workflows": [{
        "id": f"full-text-{width}", "title": f"全文模式验证 {width}", "interval": "1d",
        "sources": [{
            "id": f"{name}-{width}", "url": f"https://fixtures.example.org/{name}-{width}.xml",
            "full_text": mode,
        } for name, mode in (("complete", "auto"), ("summary", "auto"),
                             ("manual-on", "on"), ("manual-off", "off"))],
        "actions": [{"type": "full_text"}],
    } for width in (1440, 390)]})
    path = state / "config.yaml"
    path.write_text(yaml.safe_dump(settings.model_dump(mode="json"), allow_unicode=True))
    os.environ.update({
        "RSS_PIPELINE_CONFIG": str(path), "RSS_PIPELINE_EDITABLE_CONFIG": str(path),
        "RSS_PIPELINE_STATE_DIR": str(state), "RSS_PIPELINE_ADMIN_TOKEN": TOKEN,
    })
    uvicorn.run(create_app(state_dir=state, fetcher=FixtureFetcher()), host="127.0.0.1",
                port=port, log_level="warning", proxy_headers=True)


def check_browser(base, artifacts, state):
    from playwright.sync_api import expect, sync_playwright

    results = []
    backups = set(state.glob("*.bak"))

    def save_draft(page):
        with page.expect_response(lambda response: response.url == base + "/admin/api/config"
                                  and response.request.method == "PUT") as saved:
            page.locator("#save").click()
        reply = saved.value
        assert reply.status == 200
        assert reply.json()["applied"] is True
        assert reply.json()["restart_required"] is False
        expect(page.locator("#save")).to_be_disabled()
        current = page.request.get(base + "/admin/api/config", headers=AUTH)
        assert current.headers["etag"] == reply.headers["etag"]
        assert set(state.glob("*.bak")) == backups
        return reply, current.json()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1100), (390, 844)):
            context = browser.new_context(viewport={"width": width, "height": height})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            workflow_id = f"full-text-{width}"
            sources_url = f"{base}/admin/api/workflows/{workflow_id}/sources"
            for _ in range(100):
                response = page.request.get(sources_url, headers=AUTH)
                if response.ok:
                    sources = response.json()["sources"]
                    if all(entry.get("full_text_status", {}).get("sample_count") == 3
                           for entry in sources[:2]):
                        break
                page.wait_for_timeout(100)
            else:
                raise AssertionError("Automatic fixture decisions did not complete")
            assert [entry["full_text_status"]["enabled"] for entry in sources] == [
                False, True, True, False,
            ]
            (artifacts / f"source-status-{width}.json").write_text(
                json.dumps(sources, ensure_ascii=False, indent=2),
            )
            page.goto(base + "/admin")
            page.locator("#admin-token").fill(TOKEN)
            page.locator("#login").click()
            page.locator("#entity-list .button-list").filter(has_text=f"全文模式验证 {width}").click()
            modes = [page.get_by_role("combobox", name=f"来源 {index} 全文模式", exact=True)
                     for index in range(1, 5)]
            for mode, value in zip(modes, ("auto", "auto", "on", "off"), strict=True):
                expect(mode).to_have_value(value)
            statuses = page.locator("[data-full-text-status]")
            expect(statuses.nth(0)).to_contain_text("自动关闭")
            expect(statuses.nth(1)).to_contain_text("自动开启")
            for index in (0, 1):
                expect(statuses.nth(index)).to_contain_text("有效采样 3 条")
                expect(statuses.nth(index)).to_contain_text("Feed / 原文")
                expect(statuses.nth(index)).to_contain_text("判定于")
            expect(statuses.nth(2)).to_contain_text("人工开启")
            expect(statuses.nth(3)).to_contain_text("人工关闭")
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(artifacts / f"full-text-{width}.png"), full_page=True)
            page.locator(".source-card").first.evaluate(
                "card => window.scrollTo(0, card.getBoundingClientRect().top + scrollY - 200)",
            )
            page.locator(".source-card").first.screenshot(path=str(artifacts / f"source-{width}.png"))

            url = page.get_by_role("textbox", name="来源 1 URL", exact=True)
            original_url = url.input_value()
            url.fill(original_url + "?changed=1")
            expect(statuses.nth(0)).to_contain_text("自动待判定")
            expect(statuses.nth(0)).not_to_contain_text("有效采样")
            url.fill(original_url)
            expect(statuses.nth(0)).to_contain_text("有效采样 3 条")
            source_id = page.get_by_role("textbox", name="来源 1 ID", exact=True)
            original_id = source_id.input_value()
            source_id.fill("")
            expect(statuses.nth(0)).to_contain_text("自动待判定")
            source_id.fill(original_id)
            expect(statuses.nth(0)).to_contain_text("有效采样 3 条")

            page.get_by_role("button", name="添加来源", exact=True).click()
            expect(page.get_by_role("combobox", name="来源 5 全文模式", exact=True)).to_have_value("auto")
            new_source_url = f"https://fixtures.example.org/new-source-{width}.xml"
            page.get_by_role("textbox", name="来源 5 URL", exact=True).fill(new_source_url)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

            # The run snapshot retains the auto evidence after settings are overridden.
            page.locator(".run-summary").first.click()
            expect(page.locator(".run-detail").first).to_contain_text("有效采样 3 条")
            page.locator('[data-node-key="sources"]').click()
            expect(page.locator(".canvas-details")).to_contain_text("Feed / 原文")
            modes[0].select_option("on")
            modes[1].select_option("off")
            expect(statuses.nth(0)).to_contain_text("人工开启")
            expect(statuses.nth(1)).to_contain_text("人工关闭")
            saved, config = save_draft(page)
            workflow = next(entry for entry in config["workflows"] if entry["id"] == workflow_id)
            assert [source["full_text"] for source in workflow["sources"]] == [
                "on", "off", "on", "off", "auto",
            ]
            sent = next(entry for entry in saved.request.post_data_json["workflows"]
                        if entry["id"] == workflow_id)
            assert sent["sources"][-1]["full_text"] == "auto"
            live = page.request.get(sources_url, headers=AUTH).json()["sources"][-1]
            assert live["url"] == new_source_url and live["full_text"] == "auto"

            # Edit again before reloading, so the second save uses the returned ETag.
            page.get_by_role("textbox", name="来源 5 显示名", exact=True).fill("新增自动来源")
            second, _ = save_draft(page)
            assert second.request.headers["if-match"] == saved.headers["etag"]
            (artifacts / f"new-source-save-{width}.json").write_text(json.dumps({
                "source": live, "mode_sent_by_ui": sent["sources"][-1]["full_text"],
                "save_status": saved.status, "followup_save_status": second.status,
                "first_etag": saved.headers["etag"],
                "followup_if_match": second.request.headers["if-match"],
                "second_etag": second.headers["etag"], "new_backups": 0,
            }, ensure_ascii=False, indent=2))
            page.locator("#reload").click()
            expect(page.locator("#notice")).to_contain_text("已重新读取配置")
            expect(page.get_by_role("combobox", name="来源 1 全文模式", exact=True)).to_have_value("on")
            expect(page.get_by_role("combobox", name="来源 2 全文模式", exact=True)).to_have_value("off")
            expect(page.get_by_role("combobox", name="来源 5 全文模式", exact=True)).to_have_value("auto")
            expect(page.get_by_role("textbox", name="来源 5 显示名", exact=True)).to_have_value("新增自动来源")
            page.locator(".source-card").last.screenshot(
                path=str(artifacts / f"new-source-{width}.png"),
            )

            # The first source of a newly created workflow has the same default.
            page.get_by_role("button", name="新建工作流", exact=True).click()
            new_workflow_id = f"new-workflow-{width}"
            page.get_by_role("textbox", name="工作流 ID", exact=True).fill(new_workflow_id)
            page.get_by_role("textbox", name="来源 1 URL", exact=True).fill(
                f"https://fixtures.example.org/{new_workflow_id}.xml",
            )
            expect(page.get_by_role("combobox", name="来源 1 全文模式", exact=True)).to_have_value("auto")
            created, config = save_draft(page)
            sent = next(entry for entry in created.request.post_data_json["workflows"]
                        if entry["id"] == new_workflow_id)
            assert sent["sources"][0]["full_text"] == "auto"
            workflow = next(entry for entry in config["workflows"] if entry["id"] == new_workflow_id)
            assert workflow["sources"][0]["full_text"] == "auto"
            live_url = f"{base}/admin/api/workflows/{new_workflow_id}/sources"
            assert page.request.get(live_url, headers=AUTH).json()["sources"][0]["full_text"] == "auto"
            page.locator("#reload").click()
            expect(page.locator("#notice")).to_contain_text("已重新读取配置")
            expect(page.get_by_role("combobox", name="来源 1 全文模式", exact=True)).to_have_value("auto")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator(".source-card").first.screenshot(
                path=str(artifacts / f"new-workflow-{width}.png"),
            )
            assert not errors, errors
            results.append({"viewport": [width, height], "auto_decisions_and_evidence": "passed",
                            "identity_edit_clears_evidence_and_revert_restores": "passed",
                            "new_source_default_auto_saved_and_reloaded": "passed",
                            "new_workflow_default_auto_saved_and_reloaded": "passed",
                            "followup_save_with_returned_etag": "passed",
                            "no_migration_backups_on_save": "passed", "manual_override_saved": "passed",
                            "run_snapshot_evidence": "passed", "horizontal_overflow": False,
                            "console_errors": errors})
            context.close()
        results.append({"chromium": browser.version})
        browser.close()
    (artifacts / "fetches.json").write_bytes((state / "fetches.json").read_bytes())
    (artifacts / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-full-text-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen([
                str(ROOT / ".venv/bin/python"), __file__, "--serve", "--state-dir", temporary,
                "--port", str(port), "--artifacts", str(args.artifacts),
            ], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log)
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
                    raise RuntimeError("Full-text fixture app did not start")
                check_browser(base, args.artifacts, Path(temporary))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
