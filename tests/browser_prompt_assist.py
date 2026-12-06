"""Prompt-assist contract checks in real Chromium on an isolated fixture app.

Run: ~/agent/browser-venv/bin/python tests/browser_prompt_assist.py
Artifacts: ~/agent/ux/prompt-assist-shots (override with --artifacts).
Only temporary config/data, fixture credentials and stubbed AI transport are used.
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
AUTH = {"Authorization": "Bearer fixture-prompt-admin"}
SOURCE = "保留有数据的技术分析。\n广告不要；拿不准就保留。"
RESULT = "保留\n有数据的技术分析。\n\n丢弃\n广告。\n\n判定要点\n拿不准时保留。"
GENERIC_DEFAULT = "保留原文中的明确要求。"


def serve(state, port):
    import asyncio
    from types import SimpleNamespace

    import uvicorn
    from pydantic import Field

    import rss_pipeline.ai as ai_module
    from rss_pipeline.actions import Action, ActionResult, registry
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config, StrictModel
    from rss_pipeline.config_file import dump_yaml
    from rss_pipeline.network import FetchResponse

    calls = []

    async def generate(protocol, kwargs):
        source = kwargs.get("input") or kwargs["messages"][-1]["content"]
        calls.append({"protocol": protocol, "model": kwargs["model"], "text": source})
        (state / "ai-calls.json").write_text(json.dumps(calls, ensure_ascii=False))
        await asyncio.sleep(0.35)
        if source == "失败夹具":
            raise RuntimeError("fixture-upstream-secret")
        result = "长" * 10001 if source == "超长夹具" else RESULT
        if protocol == "responses":
            return {"status": "completed", "output": [
                {"type": "message", "content": [{"type": "output_text", "text": result}]},
            ]}
        return {"choices": [{"message": {"content": result}, "finish_reason": "stop"}]}

    async def complete(**kwargs):
        return await generate("chat", kwargs)

    async def responses(**kwargs):
        return await generate("responses", kwargs)

    ai_module.import_module = lambda _: SimpleNamespace(acompletion=complete, aresponses=responses)

    class Fetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    class GenericRules(StrictModel):
        notes: str = Field(
            default=GENERIC_DEFAULT, title="通用规则", max_length=10000,
            json_schema_extra={"format": "multiline", "x-prompt-assist": True},
        )

    async def generic_run(item, params, context):
        return ActionResult(item)

    registry()["fixture_rules"] = Action("fixture_rules", GenericRules, generic_run)
    settings = Config.model_validate({
        "ai": {"providers": [
            {"id": "decision-only", "name": "专用决策提供商", "source": "builtin",
             "builtin_id": "google", "models": [{"id": "gemini-decision-1"}]},
            {"id": "mixed", "name": "混合模型提供商", "source": "builtin",
             "builtin_id": "google", "models": [
                 {"id": "gemini-decision-1"}, {"id": "fixture-chat", "name": "对话模型"},
                 {"id": "text-embedding-3"},
             ]},
            {"id": "responses", "name": "Responses 提供商", "source": "custom",
             "protocol": "openai-responses", "api_base": "https://fixtures.example.net/v1",
             "models": [{"id": "fixture-response"}, {"id": "fixture-alternative"}]},
            {"id": "empty", "name": "无模型提供商", "source": "builtin",
             "builtin_id": "openai", "models": []},
        ]},
        "workflows": [{
            "id": f"prompt-{width}", "title": f"提示词验证 {width}", "interval": "1d",
            "sources": [{"url": f"https://fixtures.example.net/{width}.xml"}], "actions": [],
        } for width in (1440, 390)],
    })
    path = state / "config.yaml"
    path.write_text(dump_yaml(settings.model_dump(mode="json", exclude_none=True)))
    os.environ.update({
        "RSS_PIPELINE_CONFIG": str(path), "RSS_PIPELINE_EDITABLE_CONFIG": str(path),
        "RSS_PIPELINE_STATE_DIR": str(state), "RSS_PIPELINE_ADMIN_TOKEN": "fixture-prompt-admin",
        "MIXED_API_KEY": "fixture-mixed-key", "RESPONSES_API_KEY": "fixture-responses-key",
    })
    uvicorn.run(
        create_app(state_dir=state, fetcher=Fetcher()), host="127.0.0.1", port=port,
        log_level="warning", proxy_headers=True,
    )


def check_browser(base, artifacts, state):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1100), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height}, has_touch=width == 390,
                reduced_motion="reduce",
            )
            page = context.new_page()
            page.set_default_timeout(10000)
            errors, expected_network_errors, external, writes, screenshots = [], [], [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # Intentional 502 fixtures produce Chromium's generic network error.
            page.on("console", lambda msg: (
                expected_network_errors if "502 (Bad Gateway)" in msg.text else errors
            ).append(msg.text) if msg.type == "error" else None)
            page.on("request", lambda req: external.append(req.url) if not req.url.startswith(base) else None)
            page.on("request", lambda req: writes.append(req.url) if req.method == "PUT" else None)
            page.goto(base + "/admin")
            page.locator("#admin-token").fill("fixture-prompt-admin")
            page.locator("#login").click()
            page.locator("#entity-list .button-list").filter(has_text=f"提示词验证 {width}").click()
            schema = page.request.get(base + "/admin/api/schema", headers=AUTH).json()
            default = schema["actions"]["ai_filter"]["schema"]["properties"]["criteria"]["default"]
            baseline = (state / "config.yaml").read_bytes()
            picker = page.get_by_role("combobox", name="添加动作", exact=True)
            picker.select_option("ai_filter")
            card = page.locator(".action-card").first
            criteria = card.get_by_role("textbox", name="筛选规则", exact=True)
            reset = card.get_by_role("button", name="恢复默认", exact=True)
            assist = card.get_by_role("button", name="AI 优化", exact=True)
            expect(criteria).to_have_value(default)
            expect(reset).to_be_disabled()
            expect(assist).to_be_enabled()
            card.get_by_role("combobox", name="动作提供商", exact=True).select_option("decision-only")
            # A render and tab switch retain the real, prefilled draft value.
            page.locator("#tab-ai").click()
            page.locator("#tab-workflows").click()
            expect(criteria).to_have_value(default)
            with page.expect_request(lambda request: (
                request.url == base + "/admin/api/config/validate"
            )) as validation:
                page.locator("#validate").click()
            candidate = validation.value.post_data_json
            draft_workflow = next(w for w in candidate["workflows"] if w["id"] == f"prompt-{width}")
            assert draft_workflow["actions"][0]["params"]["criteria"] == default
            expect(page.locator("#notice")).to_contain_text("配置校验通过")

            def shot(name, *, dialog=False):
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                filename = f"{name}-{width}.png"
                if not dialog:
                    page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifacts / filename), full_page=not dialog)
                screenshots.append(filename)

            def expect_unpersisted():
                assert writes == []
                assert (state / "config.yaml").read_bytes() == baseline

            def save_draft():
                with page.expect_response(lambda response: (
                    response.url == base + "/admin/api/config"
                    and response.request.method == "PUT"
                )) as reply:
                    page.locator("#save").click()
                assert reply.value.status == 200
                assert reply.value.json()["applied"] is True
                expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")

            shot("default")
            criteria.fill("")
            expect(assist).to_be_disabled()
            expect(reset).to_be_enabled()
            criteria.fill(" \n ")
            expect(assist).to_be_disabled()
            reset.click()
            expect(criteria).to_have_value(default)
            expect(reset).to_be_disabled()
            criteria.fill(SOURCE)
            expect(reset).to_be_enabled()
            assist.click()
            dialog = page.get_by_role("dialog", name="AI 优化", exact=True)
            expect(dialog).to_be_visible()
            provider = dialog.get_by_role("combobox", name="优化提供商", exact=True)
            model = dialog.get_by_role("combobox", name="优化模型", exact=True)
            expect(provider.locator("option")).to_have_count(2)
            expect(provider.locator('option[value="decision-only"]')).to_have_count(0)
            expect(provider.locator('option[value="empty"]')).to_have_count(0)
            expect(provider).to_have_value("mixed")
            expect(model.locator("option")).to_have_count(1)
            expect(model).to_have_value("fixture-chat")
            provider.select_option("responses")
            expect(model).to_have_value("fixture-response")
            expect(model.locator("option")).to_have_count(2)
            if width == 390:
                provider.select_option("mixed")
                expect(model).to_have_value("fixture-chat")
            generate = dialog.get_by_role("button", name="优化", exact=True)
            adopt = dialog.get_by_role("button", name="采用", exact=True)
            preview = dialog.get_by_role("textbox", name="优化结果", exact=True)
            expect(adopt).to_be_disabled()
            generate.click()
            expect(dialog.get_by_role("button", name="优化中…", exact=True)).to_be_disabled()
            expect(provider).to_be_disabled()
            expect(adopt).to_be_disabled()
            shot("loading", dialog=True)
            expect(preview).to_have_value(RESULT)
            expect(adopt).to_be_enabled()
            expect(criteria).to_have_value(SOURCE)
            expect_unpersisted()
            shot("preview", dialog=True)
            # Changing a selection invalidates the previous result.
            model.select_option("fixture-chat" if width == 390 else "fixture-alternative")
            expect(preview).to_have_value("")
            expect(adopt).to_be_disabled()
            generate.click()
            expect(preview).to_have_value(RESULT)
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(criteria).to_have_value(SOURCE)
            expect_unpersisted()

            # Close, Escape, and cancellation while a request is pending discard results.
            for action in ("close", "escape", "pending"):
                assist.click()
                if action == "pending":
                    dialog.get_by_role("button", name="优化", exact=True).click()
                    dialog.get_by_role("button", name="取消", exact=True).click()
                    page.wait_for_timeout(450)
                elif action == "close":
                    dialog.get_by_role("button", name="关闭", exact=True).click()
                else:
                    page.keyboard.press("Escape")
                expect(dialog).to_have_count(0)
                expect(criteria).to_have_value(SOURCE)

            # Backend failures stay visible and never replace the user's rules.
            criteria.fill("失败夹具")
            assist.click()
            dialog.get_by_role("button", name="优化", exact=True).click()
            expect(dialog.locator('[role="status"]')).to_contain_text("AI 优化失败")
            expect(dialog.get_by_role("button", name="采用", exact=True)).to_be_disabled()
            expect(criteria).to_have_value("失败夹具")
            assert "fixture-upstream-secret" not in dialog.inner_text()
            shot("error", dialog=True)
            dialog.get_by_role("button", name="取消", exact=True).click()

            criteria.fill("超长夹具")
            assist.click()
            dialog.get_by_role("button", name="优化", exact=True).click()
            expect(dialog.locator('[role="status"]')).to_contain_text("超过此参数的 10000 字限制")
            expect(dialog.get_by_role("button", name="采用", exact=True)).to_be_disabled()
            expect(criteria).to_have_value("超长夹具")
            dialog.get_by_role("button", name="取消", exact=True).click()

            criteria.fill(SOURCE)
            assist.click()
            dialog.get_by_role("button", name="优化", exact=True).click()
            expect(dialog.get_by_role("textbox", name="优化结果", exact=True)).to_have_value(RESULT)
            dialog.get_by_role("button", name="采用", exact=True).click()
            expect(criteria).to_have_value(RESULT)
            expect(reset).to_be_enabled()
            expect(page.locator("#unsaved-banner")).to_be_visible()
            expect_unpersisted()
            shot("adopted")
            save_draft()
            saved = page.request.get(base + "/admin/api/config", headers=AUTH).json()
            workflow = next(w for w in saved["workflows"] if w["id"] == f"prompt-{width}")
            assert workflow["actions"][0]["params"]["criteria"] == RESULT
            expect(page.locator("#save")).to_be_disabled()
            reset.click()
            expect(criteria).to_have_value(default)
            expect(reset).to_be_disabled()
            expect(page.locator("#save")).to_be_enabled()
            shot("restored-default")
            save_draft()
            saved = page.request.get(base + "/admin/api/config", headers=AUTH).json()
            workflow = next(w for w in saved["workflows"] if w["id"] == f"prompt-{width}")
            assert workflow["actions"][0]["params"]["criteria"] == default

            # Schema metadata attaches the exact same UI to a different action/parameter.
            picker.select_option("fixture_rules")
            generic = page.locator(".action-card").last
            notes = generic.get_by_role("textbox", name="通用规则", exact=True)
            expect(notes).to_have_value(GENERIC_DEFAULT)
            generic.get_by_role("button", name="AI 优化", exact=True).click()
            dialog.get_by_role("button", name="优化", exact=True).click()
            expect(dialog.get_by_role("textbox", name="优化结果", exact=True)).to_have_value(RESULT)
            dialog.get_by_role("button", name="采用", exact=True).click()
            expect(notes).to_have_value(RESULT)
            generic.get_by_role("button", name="恢复默认", exact=True).click()
            expect(notes).to_have_value(GENERIC_DEFAULT)
            generic.locator('.action-controls button[aria-label^="移除"]').click()

            # A registry containing no chat models explains how to enable optimization.
            page.route("**/admin/api/config", lambda route: route.fulfill(json={
                "ai": {"providers": [saved["ai"]["providers"][0]]},
                "workflows": saved["workflows"],
            }, headers={"ETag": '"fixture-no-chat"'})
                if route.request.method == "GET" else route.continue_())
            page.on("dialog", lambda native: native.accept())
            page.locator("#reload").click()
            expect(page.locator("#notice")).to_contain_text("已重新读取配置")
            assist.click()
            expect(dialog.get_by_role("combobox", name="优化提供商", exact=True)).to_be_disabled()
            expect(dialog.get_by_role("button", name="优化", exact=True)).to_be_disabled()
            expect(dialog.locator('[role="status"]')).to_contain_text("请先在 AI 配置中保存")
            dialog.get_by_role("button", name="取消", exact=True).click()
            picker.select_option("fixture_rules")
            page.locator(".action-card").last.get_by_role("button", name="AI 优化", exact=True).click()
            expect(dialog.get_by_role("button", name="优化", exact=True)).to_be_disabled()
            dialog.get_by_role("button", name="取消", exact=True).click()
            assert not errors, errors
            assert not external, external
            results.append({
                "viewport": [width, height], "default_prefill_and_reset": "passed",
                "linked_chat_only_selectors_and_loading": "passed",
                "preview_cancel_escape_close_and_inflight_cancel": "passed",
                "adoption_draft_and_explicit_save_contract": "passed",
                "upstream_error_and_empty_provider_state": "passed",
                "oversized_result_cannot_be_adopted": "passed",
                "generic_schema_hook_on_other_action": "passed",
                "javascript_errors": errors, "external_requests": external,
                "expected_network_errors_from_502_fixture": expected_network_errors,
                "screenshots": screenshots,
            })
            context.close()
        results.append({"chromium": browser.version,
                        "ai_calls": json.loads((state / "ai-calls.json").read_text())})
        browser.close()
    (artifacts / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/prompt-assist-shots")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-prompt-assist-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen([
                str(ROOT / ".venv/bin/python"), __file__, "--serve", "--state-dir", temporary,
                "--port", str(port),
            ], cwd=ROOT, stdout=log, stderr=log)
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
                    raise RuntimeError("Prompt-assist fixture app did not start")
                check_browser(base, args.artifacts, Path(temporary))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
