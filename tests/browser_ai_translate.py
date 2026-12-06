"""Translation editor/canvas/feed check on an ephemeral, stubbed local instance.

Run: ~/agent/browser-venv/bin/python tests/browser_ai_translate.py
Artifacts: .venv/ai-translate-check (override with --artifacts).
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
BODY = (
    "<section>"
    + "<p>Read the guide.</p>" * 350
    + '<p><a href="https://example.net/guide">Guide</a>'
    '<img src="https://example.net/chart.png" alt="chart"></p>'
    '<pre><code>print("keep code")</code></pre></section>'
)
TRANSLATED = BODY.replace("Read the guide.", "阅读指南。").replace(">Guide</a>", ">指南</a>")
CHINESE_BODY = "<p>这是一篇中文文章，介绍 API 和 Python 的实际用法。</p>"


def serve(state, port, detect_language=False, host="127.0.0.1"):
    import uvicorn
    import yaml

    import rss_pipeline.ai as ai_module
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.network import FetchResponse

    state.mkdir(parents=True, exist_ok=True)
    calls = []

    async def complete(**kwargs):
        source = kwargs["messages"][-1]["content"]
        detection = "language detection" in kwargs["messages"][0]["content"].lower()
        # Detection prompts use a bounded JSON body; translation sends HTML.
        detection = detection or "dominant natural language" in kwargs["messages"][0]["content"]
        calls.append({"model": kwargs["model"], "input_chars": len(source), "detection": detection})
        (state / "ai-calls.json").write_text(json.dumps(calls))
        if detection:
            body = json.loads(source)["body"]
            if "FAIL_DETECTION" in body:
                raise TimeoutError("fixture-detection-timeout")
            language = "zh-Hans" if "这是一篇中文文章" in body else "en"
            translation = json.dumps({
                "language": None if "UNCERTAIN" in body else language,
                "matches_target": None if "UNCERTAIN" in body else language == "zh-Hans",
            })
            return {"choices": [{"message": {"content": translation}, "finish_reason": "stop"}]}
        translation = (
            source.replace("Fixture title", "夹具译文标题")
            .replace("Read the guide.", "阅读指南。")
            .replace(">Guide</a>", ">指南</a>")
        )
        return {"choices": [{"message": {"content": translation}, "finish_reason": "stop"}]}

    # The real AIClients builds requests and handles responses. Only the SDK
    # transport is stubbed; no feed/model network or real keys are used.
    ai_module.import_module = lambda _: SimpleNamespace(acompletion=complete)

    class Fetcher:
        def __init__(self):
            self.counts = {}

        async def get(self, url, **kwargs):
            self.counts[url] = self.counts.get(url, 0) + 1
            item = (
                f"<item><guid>fixture-article</guid><title>Fixture title</title>"
                f"<link>https://example.net/article</link><description>Source summary</description>"
                f"<content:encoded><![CDATA[{BODY}]]></content:encoded></item>"
            )
            if detect_language:
                for guid, content in (
                    ("chinese", CHINESE_BODY),
                    ("timeout", "<p>FAIL_DETECTION Read the guide.</p>"),
                    ("uncertain", "<p>UNCERTAIN Read the guide.</p>"),
                ):
                    item += (
                        f"<item><guid>{guid}</guid><title>{guid}</title>"
                        f"<link>https://example.net/{guid}</link><description>{guid}</description>"
                        f"<content:encoded><![CDATA[{content}]]></content:encoded></item>"
                    )
            body = (
                '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
                "<channel><title>Fixture source</title>"
                + (item if self.counts[url] > 1 else "")
                + "</channel></rss>"
            )
            return FetchResponse(200, {}, body.encode(), url)

    settings = Config.model_validate(
        {
            "ai": {
                "providers": [
                    {
                        "id": "fixture",
                        "name": "夹具提供商",
                        "source": "custom",
                        "protocol": "openai-chat",
                        "api_base": "https://fixture.example.net/v1",
                        "models": [{"id": "fixture-translate"}, {"id": "fixture-alternative"}],
                    },
                    {
                        "id": "other",
                        "name": "另一提供商",
                        "source": "custom",
                        "protocol": "openai-chat",
                        "api_base": "https://other.example.net/v1",
                        "models": [{"id": "other-model"}],
                    },
                ]
            },
            "workflows": [
                {
                    "id": f"translate-{width}",
                    "title": f"翻译验证 {width}",
                    "interval": "1d",
                    "sources": [
                        {
                            "id": f"fixture-{width}",
                            "url": f"https://example.net/fixture-{width}.xml",
                        }
                    ],
                    "actions": [],
                }
                for width in (1440, 390)
            ],
        }
    )
    path = state / "config.yaml"
    path.write_text(yaml.safe_dump(settings.model_dump(mode="json"), allow_unicode=True))
    os.environ["RSS_PIPELINE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "fixture-admin-token"
    os.environ["FIXTURE_API_KEY"] = "fixture-translation-key"
    os.environ["OTHER_API_KEY"] = "fixture-other-key"
    app = create_app(state_dir=state, fetcher=Fetcher())

    @app.get("/fixture/calls")
    async def fixture_calls():
        return calls

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="warning",
        proxy_headers=True,
    )


def check_browser(base, artifacts, state=None, detect_language=False):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height, mode in ((1440, 1100, "replace"), (390, 844, "bilingual")):
            context = browser.new_context(
                viewport={"width": width, "height": height}, reduced_motion="reduce"
            )
            page = context.new_page()
            page.set_default_timeout(10000)
            errors, external = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on(
                "request",
                lambda req: external.append(req.url) if not req.url.startswith(base) else None,
            )
            page.goto(base + "/admin")
            page.locator("#admin-token").fill("fixture-admin-token")
            page.locator("#login").click()
            page.locator("#entity-list .button-list").filter(has_text=f"翻译验证 {width}").click()
            expect(page.locator(".overview h2")).to_have_text(f"翻译验证 {width}")
            picker = page.get_by_role("combobox", name="添加动作", exact=True)
            expect(picker.locator('option[value="ai_translate"]')).to_have_text("AI 翻译")
            picker.select_option("ai_translate")
            card = page.locator(".action-card")
            expect(card).to_contain_text("AI 翻译")
            language = card.get_by_role("textbox", name="目标语言", exact=True)
            expect(language).to_have_attribute("placeholder", "简体中文")
            language.fill("中文")
            provider = card.get_by_role("combobox", name="动作提供商", exact=True)
            model = card.get_by_role("combobox", name="动作模型", exact=True)
            provider.select_option("other")
            expect(model).to_have_value("other-model")
            expect(model.locator('option[value="fixture-translate"]')).to_have_count(0)
            provider.select_option("fixture")
            model.select_option("fixture-translate")
            mode_picker = card.locator('[data-config-path$="params.mode"] select')
            mode_picker.select_option("1" if mode == "bilingual" else "0")
            if detect_language:
                expect(card.get_by_role("combobox", name="检测提供商", exact=True)).to_have_count(0)
                card.get_by_role("combobox", name="同语言跳过翻译", exact=True).select_option("true")
                detect_provider = card.get_by_role("combobox", name="检测提供商", exact=True)
                detect_model = card.get_by_role("combobox", name="检测模型", exact=True)
                expect(detect_provider).to_have_value("")
                expect(detect_model).to_be_disabled()
                detect_provider.select_option("fixture")
                detect_model.select_option("fixture-alternative")
                detect_provider.select_option("other")
                expect(detect_model).to_have_value("other-model")
                expect(detect_model.locator('option[value="fixture-alternative"]')).to_have_count(0)
                # Turn off/on without losing the explicitly selected model.
                card.get_by_role("combobox", name="同语言跳过翻译", exact=True).select_option("false")
                expect(detect_provider).to_have_count(0)
                card.get_by_role("combobox", name="同语言跳过翻译", exact=True).select_option("true")
                expect(detect_provider).to_have_value("other")
            canvas = page.get_by_role("region", name="流程", exact=True)
            translate_node = canvas.locator('[data-node-key="action:0:ai_translate"]')
            expect(translate_node).to_contain_text("AI 翻译")
            expect(translate_node).to_contain_text("目标语言 中文")
            expect(translate_node).to_contain_text(f"翻译模式 {mode}")
            translate_node.click()
            expect(card).to_be_focused()
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(artifacts / f"editor-{width}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            auth = {"Authorization": "Bearer fixture-admin-token"}
            saved = page.request.get(base + "/admin/api/config", headers=auth).json()
            workflow = next(w for w in saved["workflows"] if w["id"] == f"translate-{width}")
            assert workflow["actions"] == [
                {
                    "type": "ai_translate",
                    "ai_config": {"provider": "fixture", "model": "fixture-translate"},
                    "params": {"target_language": "中文", "mode": mode, **({
                        "skip_if_same_language": True,
                        "detection_ai_config": {"provider": "other", "model": "other-model"},
                    } if detect_language else {})},
                }
            ]
            (artifacts / f"config-{width}.json").write_text(
                json.dumps(workflow, ensure_ascii=False, indent=2)
            )
            feed_url = f"{base}/feeds/translate-{width}.xml"
            for _ in range(60):
                response = page.request.get(feed_url)
                root = ET.fromstring(response.body())
                item = next((row for row in root.findall("channel/item")
                             if row.findtext("title") == "夹具译文标题"), None)
                if item is not None:
                    break
                page.wait_for_timeout(100)
            else:
                raise AssertionError("Translated feed did not appear")
            content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            # Feed ingestion adds rel=noopener noreferrer to anchors.
            assert content.count("阅读指南。") == 350
            assert 'print("keep code")' in content and "https://example.net/chart.png" in content
            assert "夹具译文标题" == item.findtext("title")
            assert "阅读指南。" in item.findtext("description")
            if mode == "bilingual":
                translation, original = content.split("<hr>")
                assert original.count("Read the guide.") == 350
                assert translation.count("阅读指南。") == 350
            else:
                assert "Read the guide." not in content
            (artifacts / f"feed-{width}.xml").write_bytes(response.body())
            page.get_by_role("button", name="刷新记录", exact=True).click()
            history = page.get_by_role("region", name="运行记录", exact=True)
            expect(history).to_have_attribute("aria-busy", "false")
            history.locator(".run-row").first.locator("summary").click()
            expect(canvas).to_contain_text("运行模式")
            translate_node.click()
            expect(canvas.locator(".canvas-details")).to_contain_text("通过")
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(artifacts / f"canvas-run-{width}.png"), full_page=True)
            runs = page.request.get(
                base + f"/admin/api/workflows/translate-{width}/runs", headers=auth
            ).json()["runs"]
            run_id = runs[0]["run_id"]
            detail = page.request.get(
                base + f"/admin/api/workflows/translate-{width}/runs/{run_id}", headers=auth
            ).json()
            record = next(row for row in detail["items"] if row["title"] == "夹具译文标题")
            action = record["actions"][0]
            assert action["outcome"] == "completed"
            expected = {
                "provider": "fixture",
                "model": "fixture-translate",
                "target_language": "中文",
                "mode": mode,
            }
            assert {key: action["metadata"][key] for key in expected} == expected
            if detect_language:
                assert action["metadata"]["translation_status"] == "translated"
                expect(history).to_contain_text("已跳过翻译 · 检出语言 zh-Hans")
                expect(history).to_contain_text("语言检测超时，继续翻译")
                expect(history).to_contain_text("语言不确定，继续翻译")
                expect(canvas.locator(".canvas-details")).to_contain_text("已跳过翻译 · 检出语言 zh-Hans")
                chinese = next(row for row in detail["items"] if row["title"] == "chinese")
                assert chinese["actions"][0]["outcome"] == "skipped"
                assert chinese["actions"][0]["artifacts"] == []
                chinese_feed = next(row for row in root.findall("channel/item")
                                    if row.findtext("title") == "chinese")
                assert chinese_feed.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") == CHINESE_BODY
                for marker in ("timeout", "uncertain"):
                    row = next(row for row in detail["items"] if row["title"] == marker)
                    assert row["actions"][0]["metadata"]["translation_status"] == "translated"
                calls = page.request.get(base + "/fixture/calls").json()
                assert len([call for call in calls if call["detection"]]) == 4 * (1 if width == 1440 else 2)
                assert all(call["model"] == "openai/other-model" for call in calls if call["detection"])
                page.screenshot(path=str(artifacts / f"detection-records-{width}.png"), full_page=True)
            (artifacts / f"run-{width}.json").write_text(
                json.dumps(detail, ensure_ascii=False, indent=2)
            )
            before = len(page.request.get(base + "/fixture/calls").json())
            # Saving a workflow edit triggers another real poll of the same GUID.
            title = page.locator('[data-config-path$=".title"] input').first
            title.fill(f"翻译验证 {width} 已复查")
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            page.wait_for_timeout(300)
            assert len(page.request.get(base + "/fixture/calls").json()) == before
            repeated = next(row for row in ET.fromstring(page.request.get(feed_url).body()).findall("channel/item")
                            if row.findtext("title") == "夹具译文标题")
            assert repeated.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") == content
            assert not errors, errors
            assert not external, external
            results.append(
                {
                    "viewport": [width, height],
                    "mode": mode,
                    "schema_editor_linked_models_canvas": "passed",
                    "hot_apply_translated_feed_and_run_metadata": "passed",
                    "long_article_complete_html_and_code": "passed",
                    "repoll_no_duplicate_billing_or_bilingual_append": "passed",
                    "language_detection": "passed" if detect_language else "disabled",
                    "console_errors": errors,
                    "external_requests": external,
                }
            )
            all_calls = page.request.get(base + "/fixture/calls").json()
            context.close()
        results.append(
            {
                "chromium": browser.version,
                "ai_requests": all_calls,
            }
        )
        browser.close()
    (artifacts / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--base", help="Use an already running isolated fixture server")
    parser.add_argument("--detect-language", action="store_true")
    parser.add_argument("--artifacts", type=Path, default=ROOT / ".venv/ai-translate-check")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port, args.detect_language, args.host)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base:
        check_browser(args.base, args.artifacts, detect_language=args.detect_language)
        return
    with tempfile.TemporaryDirectory(prefix="rss-translate-") as temporary:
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
                    *(["--detect-language"] if args.detect_language else []),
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
                    raise RuntimeError("Translation fixture app did not start")
                check_browser(base, args.artifacts, Path(temporary), args.detect_language)
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
