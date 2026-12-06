"""Source labels on an isolated local app with stubbed feed responses.

Run: ~/agent/browser-venv/bin/python tests/browser_source_labels.py
Artifacts: ~/agent/ux/labels-shots (override with --artifacts).
"""

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Bearer fixture-labels-admin"}


def serve(state, port):
    import uvicorn
    import yaml

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.network import FetchResponse

    class FixtureFetcher:
        def __init__(self):
            self.requests = []
            self.seen = set()

        async def get(self, url, *, headers=None, max_bytes):
            self.requests.append({"url": url, "headers": headers})
            (state / "fetches.json").write_text(json.dumps(self.requests))
            if url in self.seen:
                return FetchResponse(304, {}, b"", url)
            self.seen.add(url)
            project = "Editor" if "/editor-" in url else "Terminal"
            body = (
                '<rss version="2.0"><channel>'
                f"<title>{project} upstream</title>"
                f"<item><guid>release</guid><title>{project} 1.0</title>"
                f"<link>https://fixtures.example.org/{project}/release</link>"
                "<description>Fixture release notes</description></item>"
                "</channel></rss>"
            )
            return FetchResponse(200, {"etag": "fixture-v1"}, body.encode(), url)

    settings = Config.model_validate({
        "workflows": [{
            "id": f"labels-{width}",
            "title": f"来源标注验证 {width}",
            "interval": "1d",
            "sources": [{
                "id": f"{project}-{width}",
                "url": f"https://fixtures.example.org/{project}-{width}.xml",
            } for project in ("editor", "terminal")],
        } for width in (1440, 390)],
    })
    path = state / "config.yaml"
    path.write_text(yaml.safe_dump(settings.model_dump(mode="json"), allow_unicode=True))
    os.environ["RSS_PIPELINE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "fixture-labels-admin"
    uvicorn.run(
        create_app(state_dir=state, fetcher=FixtureFetcher()),
        host="127.0.0.1", port=port, log_level="warning", proxy_headers=True,
    )


def entry_snapshot(state, workflow_id):
    with closing(sqlite3.connect(state / "_pipeline.sqlite3")) as db:
        return db.execute(
            "SELECT * FROM entries WHERE workflow_id=? ORDER BY id", (workflow_id,),
        ).fetchall()


def check_browser(base, artifacts, state):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1100), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height}, reduced_motion="reduce",
            )
            page = context.new_page()
            page.set_default_timeout(10000)

            def save_changes():
                with page.expect_response(
                    lambda response: response.url == base + "/admin/api/config"
                    and response.request.method == "PUT"
                ) as saved_response:
                    page.locator("#save").click()
                saved_result = saved_response.value
                assert saved_result.status == 200
                assert saved_result.json()["applied"] is True
                expect(page.locator("#notice")).to_be_visible()
                expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
                expect(page.locator("#save")).to_be_disabled()

            errors, external = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("request", lambda req: external.append(req.url) if not req.url.startswith(base) else None)
            page.goto(base + "/admin")
            page.locator("#admin-token").fill("fixture-labels-admin")
            page.locator("#login").click()
            page.locator("#entity-list .button-list").filter(has_text=f"来源标注验证 {width}").click()
            expect(page.locator(".overview h2")).to_have_text(f"来源标注验证 {width}")
            workflow_id = f"labels-{width}"
            feed_url = f"{base}/feeds/{workflow_id}.xml"
            for _ in range(50):
                before = page.request.get(feed_url)
                if len(ET.fromstring(before.body()).findall("channel/item")) == 2:
                    break
                page.wait_for_timeout(100)
            else:
                raise AssertionError("Fixture items were not published")
            original = entry_snapshot(state, workflow_id)
            assert {item.findtext("title") for item in ET.fromstring(before.body()).findall("channel/item")} == {
                "Editor 1.0", "Terminal 1.0",
            }
            label = page.get_by_role("textbox", name="来源 1 显示名", exact=True)
            prefix = page.get_by_role("checkbox", name="标题标注来源", exact=True)
            expect(label).to_have_value("")
            expect(prefix).not_to_be_checked()
            label.fill("编辑器 & 工具")
            prefix.check()
            save_changes()
            saved = page.request.get(base + "/admin/api/config", headers=AUTH).json()
            workflow = next(w for w in saved["workflows"] if w["id"] == workflow_id)
            assert workflow["sources"][0]["label"] == "编辑器 & 工具"
            assert workflow["source_title_prefix"] is True
            assert saved["restart_required"] is False
            response = page.request.get(feed_url, headers={"If-None-Match": before.headers["etag"]})
            assert response.status == 200
            channel = ET.fromstring(response.body()).find("channel")
            assert channel.findtext("ttl") == "1440"
            items = channel.findall("item")
            assert len(items) == 2
            for item in items:
                source = item.find("source")
                assert source is not None
                editor = "/editor-" in source.attrib["url"]
                project, name = ("Editor", "编辑器 & 工具") if editor else ("Terminal", "Terminal upstream")
                assert source.text == name
                assert item.findtext("title") == f"[{name}] {project} 1.0"
                assert source.attrib["url"] == f"https://fixtures.example.org/{project.lower()}-{width}.xml"
                assert item.findtext("description") == "Fixture release notes"
            assert page.request.get(feed_url, headers={"If-None-Match": response.headers["etag"]}).status == 304
            (artifacts / f"feed-{width}.xml").write_bytes(response.body())
            (artifacts / f"config-{width}.json").write_text(json.dumps(workflow, ensure_ascii=False, indent=2))
            page.locator("#reload").click()
            expect(page.locator("#notice")).to_have_text("已重新读取配置。")
            expect(page.locator("#reload")).to_be_enabled()
            expect(page.get_by_role("textbox", name="来源 1 显示名", exact=True)).to_have_value("编辑器 & 工具")
            expect(page.get_by_role("checkbox", name="标题标注来源", exact=True)).to_be_checked()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(artifacts / f"labels-{width}.png"), full_page=True)

            # The same stored entries respond immediately to turning the switch off.
            page.get_by_role("checkbox", name="标题标注来源", exact=True).uncheck()
            save_changes()
            plain = page.request.get(feed_url)
            items = ET.fromstring(plain.body()).findall("channel/item")
            assert {item.findtext("title") for item in items} == {"Editor 1.0", "Terminal 1.0"}
            assert {item.findtext("source") for item in items} == {"编辑器 & 工具", "Terminal upstream"}
            (artifacts / f"feed-prefix-off-{width}.xml").write_bytes(plain.body())

            # Clearing the optional field restores the cached feed-title fallback.
            page.get_by_role("textbox", name="来源 1 显示名", exact=True).fill("")
            save_changes()
            fallback = page.request.get(feed_url)
            assert {item.findtext("source") for item in ET.fromstring(fallback.body()).findall("channel/item")} == {
                "Editor upstream", "Terminal upstream",
            }
            assert entry_snapshot(state, workflow_id) == original
            with closing(sqlite3.connect(state / "_pipeline.sqlite3")) as db:
                assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0
            assert not errors, errors
            assert not external, external
            results.append({
                "viewport": [width, height],
                "source_labels_and_prefix_saved_and_reloaded": "passed",
                "prefix_on_off_and_clear_label_hot_apply": "passed",
                "standard_source_xml_and_conditional_etag": "passed",
                "stored_entries_unchanged_no_actions": "passed",
                "no_horizontal_overflow": True,
                "console_errors": errors,
                "external_browser_requests": external,
                "screenshot": f"labels-{width}.png",
            })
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
    parser.add_argument("--artifacts", type=Path, default=Path.home() / "agent/ux/labels-shots")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-labels-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen(
                [str(ROOT / ".venv/bin/python"), __file__, "--serve", "--state-dir", temporary, "--port", str(port)],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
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
                    raise RuntimeError("Source-label fixture app did not start")
                check_browser(base, args.artifacts, Path(temporary))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
