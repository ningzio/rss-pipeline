"""Admin redesign walkthrough on an ephemeral local fixture, with real Chromium.

Run: ~/agent/browser-venv/bin/python tests/browser_ui_redesign.py
No production configuration, data, source, model service, or credential is used.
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

from browser_action_canvas import ROOT


def serve(state, port):
    from browser_action_canvas import serve as serve_canvas

    import rss_pipeline.admin as admin

    async def fixture_models(http, provider, key):
        return [
            {"id": "fixture-summary", "name": "摘要模型"},
            {"id": "fixture-classifier", "name": "筛选模型"},
        ]

    # Stub the model-service boundary; requests still exercise the real admin API.
    admin.fetch_models = fixture_models
    os.environ["GEMINI_API_KEY"] = "fixture-google-key"
    os.environ["CHAT_API_KEY"] = "fixture-chat-key"
    serve_canvas(state, port)


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        baseline = None
        for width, height in ((1440, 1100), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height},
                color_scheme="dark",  # The UI must remain the complete light theme.
                reduced_motion="reduce",
            )
            page = context.new_page()
            page.set_default_timeout(8000)
            errors, external, checks = [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("request", lambda req: external.append(req.url)
                    if not req.url.startswith(base) else None)

            def shot(name):
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifacts / f"{name}-{width}.png"), full_page=True)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
                clipped = page.locator(
                    ".form-input:visible, .section:visible, .overview:visible, "
                    ".workspace-list:visible, .provider-dialog:visible"
                ).evaluate_all("""els => els.filter(el => {
                  const r = el.getBoundingClientRect();
                  return r.left < -1 || r.right > innerWidth + 1;
                }).map(el => el.className)""")
                assert not clipped, (name, clipped)
                checks.append(name)

            page.goto(base + "/admin")
            expect(page.locator("#sign-in")).to_be_visible()
            shot("sign-in")
            page.locator("#remember-token").check()
            page.locator("#admin-token").fill("fixture-admin-token")
            page.locator("#login").click()
            expect(page.locator("#workspace")).to_be_visible()
            page.reload()
            expect(page.locator("#workspace")).to_be_visible()
            expect(page.locator("#sign-in")).to_be_hidden()
            assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == "light"
            expect(page.locator(".tabs")).to_have_attribute(
                "aria-orientation", "horizontal" if width == 390 else "vertical"
            )
            # Keyboard navigation follows the desktop rail and mobile tab order.
            page.locator("#tab-workflows").focus()
            page.keyboard.press("ArrowDown")
            expect(page.locator("#tab-ai")).to_be_focused()
            expect(page.locator("#workspace-title")).to_have_text("AI 配置")
            page.keyboard.press("Home")
            expect(page.locator("#tab-workflows")).to_be_focused()
            assert page.locator("#tab-workflows").evaluate(
                "el => getComputedStyle(el).outlineStyle"
            ) != "none"
            auth = {"Authorization": "Bearer fixture-admin-token"}
            if baseline is None:
                baseline = page.request.get(base + "/admin/api/config", headers=auth).json()
                baseline = {key: baseline[key] for key in ("ai", "workflows")}
            canvas = page.locator(".action-canvas")
            expect(canvas.locator(".canvas-node")).to_have_count(5)
            expect(page.locator(".run-records")).to_have_attribute("aria-busy", "false")
            shot("workflows")
            canvas.locator('[data-node-key="sources"]').click()
            expect(canvas.locator(".canvas-details .run-item")).to_have_count(4)
            shot("workflow-structure")
            page.locator('[data-run-id="canvas-mixed"] summary').click()
            expect(canvas.locator(".canvas-badges")).to_have_count(5)
            canvas.locator('[data-node-key="action:1:ai_summary"]').click()
            expect(canvas.locator(".canvas-details")).to_contain_text("失败")
            shot("workflow-run")
            canvas.get_by_role("button", name="退出", exact=True).click()
            expect(canvas).to_contain_text("结构模式")

            # Source/action editing and hot application use the original contracts.
            page.get_by_role("button", name="添加来源", exact=True).click()
            expect(page.locator(".source-card")).to_have_count(5)
            page.get_by_role("button", name="移除来源 5", exact=True).click()
            page.get_by_role("combobox", name="添加动作", exact=True).select_option("full_text")
            expect(page.locator(".action-card")).to_have_count(4)
            page.get_by_role("button", name="上移 抓取全文", exact=True).click()
            expect(page.locator(".action-card").nth(2)).to_contain_text("抓取全文")
            page.get_by_role("button", name="下移 抓取全文", exact=True).click()
            page.get_by_role("button", name="移除 抓取全文", exact=True).click()
            expect(page.locator(".action-card")).to_have_count(3)
            title = page.locator('[data-config-path="workflows.0.title"] input')
            title.fill("工作流走查")
            page.locator("#tab-ai").click()
            page.locator("#tab-workflows").click()
            expect(title).to_have_value("工作流走查")
            page.locator("#validate").click()
            expect(page.locator("#notice")).to_contain_text("配置校验通过")
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            expect(page.locator("#save")).to_be_disabled()
            expect(page.get_by_role("textbox", name="完整订阅地址")).not_to_have_value("")
            page.get_by_role("button", name="复制", exact=True).click()
            expect(page.locator("[data-feed-url-status]")).to_have_text("已选中地址，请复制")
            assert page.get_by_role("textbox", name="完整订阅地址").evaluate(
                "el => el.selectionEnd - el.selectionStart === el.value.length"
            )
            page.get_by_role("button", name="新建工作流", exact=True).click()
            expect(page.get_by_role("textbox", name="工作流 ID", exact=True)).to_have_value(
                "workflow-5"
            )
            expect(page.locator(".run-records")).to_contain_text("保存工作流后可查看运行记录。")
            expect(page.get_by_role("textbox", name="完整订阅地址")).to_have_value("")
            page.get_by_role("textbox", name="来源 1 URL", exact=True).fill(
                "https://example.net/ui-fixture.xml"
            )
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            expect(page.get_by_role("textbox", name="完整订阅地址")).not_to_have_value("")
            expect(page.locator(".run-records")).to_have_attribute("aria-busy", "false")
            page.get_by_role("button", name="删除工作流", exact=True).click()
            page.get_by_role("dialog").get_by_role("button", name="确认删除", exact=True).click()
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            page.locator("#entity-list .button-list").filter(has_text="工作流走查").click()

            page.locator("#tab-ai").click()
            expect(page.locator("#workspace-title")).to_have_text("AI 配置")
            expect(page.get_by_role("textbox", name="API 密钥", exact=True)).to_have_value("")
            shot("ai")
            page.get_by_role("button", name="添加提供商", exact=True).click()
            expect(page.locator("dialog")).to_be_visible()
            shot("provider-dialog")
            page.get_by_role("tab", name="自定义模型 API", exact=True).click()
            page.get_by_role("textbox", name="Provider ID", exact=True).last.fill("fixture-ui")
            page.get_by_role("textbox", name="显示名称", exact=True).last.fill("夹具模型服务")
            page.get_by_role("textbox", name="API 地址", exact=True).last.fill(
                "https://example.net/v1"
            )
            page.get_by_role("textbox", name="API 密钥", exact=True).last.fill("fixture-ui-key")
            page.locator("dialog").get_by_role("button", name="添加提供商", exact=True).click()
            page.get_by_role("button", name="获取可用模型", exact=True).click()
            expect(page.locator("dialog")).to_be_visible()
            expect(page.locator(".model-option")).to_have_count(2)
            shot("model-dialog")
            page.get_by_role("textbox", name="搜索模型").fill("summary")
            expect(page.locator(".model-option")).to_have_count(1)
            page.get_by_role("button", name="全选", exact=True).click()
            page.get_by_role("textbox", name="搜索模型").fill("")
            page.get_by_role("button", name="确认选择", exact=True).click()
            expect(page.get_by_role("textbox", name="模型 ID", exact=True)).to_have_value(
                "fixture-summary"
            )
            page.get_by_role("button", name="添加模型", exact=True).click()
            page.get_by_role("textbox", name="模型 ID", exact=True).last.fill("manual-fixture")
            page.locator(".model-row > .button-icon").last.click()
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            key = page.get_by_role("textbox", name="API 密钥", exact=True)
            expect(key).to_have_value("")
            expect(key).to_have_attribute("placeholder", "已配置，留空不修改")
            for path in ("/admin/api/config", "/admin/api/config/yaml", "/admin/api/secrets"):
                assert "fixture-ui-key" not in page.request.get(base + path, headers=auth).text()
            page.get_by_role("button", name="删除提供商", exact=True).click()
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")

            page.locator("#tab-yaml").click()
            expect(page.locator("#workspace-title")).to_have_text("高级")
            expect(page.locator("#config-editor")).to_be_visible()
            shot("advanced")
            yaml_editor = page.locator("#config-editor")
            yaml_editor.fill(yaml_editor.input_value().replace("工作流走查", "YAML 走查"))
            page.locator("#save").click()
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            page.locator("#tab-workflows").click()
            expect(page.locator(".overview h2")).to_have_text("YAML 走查")
            page.locator("#reload").click()
            expect(page.locator("#notice")).to_contain_text("已重新读取配置")

            # Empty state and workflow CRUD, without changing the archived seed view.
            for _ in range(4):
                page.get_by_role("button", name="删除工作流", exact=True).click()
                page.get_by_role("dialog").get_by_role("button", name="确认删除", exact=True).click()
            expect(page.locator(".empty-panel")).to_contain_text("还没有工作流")
            shot("empty-workflows")
            latest = page.request.get(base + "/admin/api/config", headers=auth)
            response = page.request.put(base + "/admin/api/config", data=baseline,
                                        headers={**auth, "If-Match": latest.headers["etag"]})
            assert response.ok
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#reload").click()
            expect(page.locator(".overview h2")).to_have_text("画布混合测试")
            if width == 1440:
                for intermediate in (760, 820, 1024, 1280):
                    page.set_viewport_size({"width": intermediate, "height": height})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    expect(page.locator(".tabs")).to_have_attribute(
                        "aria-orientation", "horizontal" if intermediate <= 760 else "vertical"
                    )
                page.set_viewport_size({"width": width, "height": height})
            page.locator("#lock").click()
            expect(page.locator("#sign-in")).to_be_visible()
            assert page.evaluate("localStorage.getItem('rss-pipeline-admin-token')") is None
            page.reload()
            expect(page.locator("#sign-in")).to_be_visible()
            assert not errors, errors
            assert not external, external
            results.append({
                "viewport": [width, height], "screenshots": checks,
                "workflow_crud_sources_action_order": "passed",
                "structured_and_yaml_hot_apply": "passed",
                "provider_models_and_write_only_keys": "passed",
                "canvas_structure_run_node_details": "passed",
                "token_restore_lock_clear": "passed",
                "keyboard_navigation_focus": "passed",
                "light_theme_under_dark_preference": "passed",
                "page_and_control_overflow": False,
                "console_errors": errors, "external_requests": external,
            })
            context.close()
        results.append({"chromium": browser.version})
        browser.close()
    (artifacts / "ui-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/redesign-shots")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-redesign-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "ui-server.log").open("w") as log:
            process = subprocess.Popen([
                str(ROOT / ".venv/bin/python"), __file__, "--serve", "--state-dir", temporary,
                "--port", str(port),
            ], cwd=ROOT, stdout=log, stderr=log)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError((args.artifacts / "ui-server.log").read_text())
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
