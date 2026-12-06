"""Workflow-delete regression check on an isolated local app with real Chromium.

Run: ~/agent/browser-venv/bin/python tests/browser_workflow_delete.py
Artifacts: ~/agent/ux/delete-shots (override with --artifacts).
Only temporary fixture config/data and a fixture admin token are used.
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
AUTH = {"Authorization": "Bearer fixture-delete-admin"}
TITLES = {"news": "资讯速览", "tech": "技术动态", "untitled": None}


def serve(state, port):
    import uvicorn
    import yaml

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.network import FetchResponse

    class FixtureFetcher:
        async def get(self, url, *, headers=None, max_bytes):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({
        "workflows": [{
            "id": workflow_id,
            **({"title": title} if title else {}),
            "interval": "1d",
            "sources": [{"url": f"https://fixtures.example.org/{workflow_id}.xml"}],
        } for workflow_id, title in TITLES.items()],
    })
    path = state / "config.yaml"
    path.write_text(yaml.safe_dump(settings.model_dump(mode="json"), allow_unicode=True))
    os.environ["RSS_PIPELINE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "fixture-delete-admin"
    uvicorn.run(
        create_app(state_dir=state, fetcher=FixtureFetcher()),
        host="127.0.0.1", port=port, log_level="warning", proxy_headers=True,
    )


def check_browser(base, artifacts, state):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1100), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height},
                has_touch=width == 390, reduced_motion="reduce",
            )
            page = context.new_page()
            page.set_default_timeout(10000)
            errors, external, native_dialogs, writes, screenshots = [], [], [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("request", lambda req: external.append(req.url) if not req.url.startswith(base) else None)
            page.on("request", lambda req: writes.append(req.method) if req.method == "PUT" else None)

            def reject_native_dialog(dialog):
                native_dialogs.append(dialog.type)
                dialog.dismiss()

            page.on("dialog", reject_native_dialog)
            page.goto(base + "/admin")
            page.locator("#admin-token").fill("fixture-delete-admin")
            page.locator("#login").click()
            rows = page.locator(".workflow-list-item")
            expect(rows).to_have_count(3)
            expect(page.locator("#save")).to_be_disabled()
            expect(page.locator("#unsaved-banner")).to_be_hidden()
            baseline_response = page.request.get(base + "/admin/api/config", headers=AUTH)
            baseline = {key: baseline_response.json()[key] for key in ("ai", "workflows")}
            original_config = (state / "config.yaml").read_bytes()
            original_etag = baseline_response.headers["etag"]
            selected_id = page.get_by_role("textbox", name="工作流 ID", exact=True)
            detail_delete = page.locator(".overview").get_by_role(
                "button", name="删除工作流", exact=True,
            )
            dialog = page.get_by_role("dialog", name="删除工作流", exact=True)

            def shot(name):
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.evaluate("window.scrollTo(0, 0)")
                filename = f"{name}-{width}.png"
                page.screenshot(
                    path=str(artifacts / filename), full_page=not dialog.count(),
                )
                screenshots.append(filename)

            def expect_confirmation(title):
                expect(dialog).to_be_visible()
                expect(dialog.locator("p")).to_have_text(
                    f"确认删除工作流「{title}」？保存配置后生效，其订阅地址将失效。"
                )
                expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()

            def expect_unpersisted():
                assert writes == []
                assert (state / "config.yaml").read_bytes() == original_config
                saved = page.request.get(base + "/admin/api/config", headers=AUTH)
                assert saved.headers["etag"] == original_etag
                assert saved.json()["workflows"] == baseline["workflows"]
                for workflow_id in TITLES:
                    assert page.request.get(f"{base}/feeds/{workflow_id}.xml").status == 200

            # Both visible entry points use the danger palette before any hover.
            expect(rows.locator(".workflow-delete")).to_have_count(3)
            for control in [detail_delete, *rows.locator(".workflow-delete").all()]:
                expect(control).to_be_visible()
                expect(control.locator("svg")).to_have_count(1)
                assert control.evaluate("""el => {
                    const style = getComputedStyle(el);
                    const danger = getComputedStyle(document.documentElement)
                        .getPropertyValue('--danger').trim();
                    return style.opacity === '1' && style.borderStyle === 'solid'
                        && style.borderWidth === '1px' && style.color === style.borderColor
                        && style.color === 'rgb(181, 62, 78)'
                        && danger === '#b53e4e';
                }""")
            for control in rows.locator(".workflow-delete").all():
                bounds = control.bounding_box()
                assert bounds["width"] >= 40 and bounds["height"] >= 44
                assert control.evaluate("""el => {
                    const rect = el.getBoundingClientRect();
                    return el.contains(document.elementFromPoint(
                        rect.x + rect.width / 2, rect.y + rect.height / 2));
                }""")
            shot("entry-points")

            detail_delete.click()
            expect_confirmation("资讯速览")
            shot("detail-dialog")
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(dialog).to_have_count(0)
            expect(detail_delete).to_be_focused()
            expect(rows).to_have_count(3)
            expect(selected_id).to_have_value("news")

            # A sibling button cannot select the non-current row, even on touch.
            list_delete = page.get_by_role("button", name="删除工作流 技术动态", exact=True)
            list_delete.click()
            expect_confirmation("技术动态")
            expect(selected_id).to_have_value("news")
            shot("list-dialog")
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(list_delete).to_be_focused()
            expect(rows).to_have_count(3)
            expect(selected_id).to_have_value("news")
            expect(page.locator("#unsaved-banner")).to_be_hidden()
            expect(page.locator("#save")).to_be_disabled()

            # Escape, the close control and Enter on the safe initial focus cancel.
            for key in ("Escape", "close", "Enter"):
                page.get_by_role("button", name="删除工作流 untitled", exact=True).click()
                expect_confirmation("untitled")
                if key == "close":
                    dialog.get_by_role("button", name="关闭", exact=True).click()
                else:
                    page.keyboard.press(key)
                expect(dialog).to_have_count(0)
                expect(rows).to_have_count(3)
                expect(selected_id).to_have_value("news")
            expect_unpersisted()

            # Removing a row before the selection keeps the same workflow open.
            rows.filter(has=page.locator(".entity-title", has_text="untitled")).locator(
                ".button-list",
            ).click()
            expect(selected_id).to_have_value("untitled")
            page.get_by_role("button", name="删除工作流 资讯速览", exact=True).click()
            expect_confirmation("资讯速览")
            expect(selected_id).to_have_value("untitled")
            dialog.get_by_role("button", name="确认删除", exact=True).click()
            expect(dialog).to_have_count(0)
            expect(rows).to_have_count(2)
            expect(page.get_by_role("button", name="删除工作流 资讯速览", exact=True)).to_have_count(0)
            expect(selected_id).to_have_value("untitled")
            expect(page.locator("#unsaved-banner")).to_be_visible()
            expect(page.locator("#save")).to_be_enabled()
            expect(page.locator("#config-status")).to_have_attribute("data-state", "dirty")
            expect_unpersisted()
            shot("list-deleted-unsaved")

            # A normal validation and tab switches cannot dismiss the reminder.
            page.locator("#validate").click()
            expect(page.locator("#notice")).to_contain_text("配置校验通过")
            page.locator("#tab-ai").click()
            expect(page.locator("#workspace-title")).to_have_text("AI 配置")
            expect(page.locator("#unsaved-banner")).to_be_visible()
            page.locator("#tab-workflows").click()
            expect(selected_id).to_have_value("untitled")
            page.locator("#detail").locator("section").last.scroll_into_view_if_needed()
            assert page.locator("#unsaved-banner").evaluate("""el => {
                const rect = el.getBoundingClientRect();
                return rect.top >= 0 && rect.bottom <= innerHeight;
            }""")
            if width == 1440:
                assert page.locator(".workspace-list").bounding_box()["y"] >= (
                    page.locator(".workspace-toolbar").bounding_box()["y"]
                    + page.locator(".workspace-toolbar").bounding_box()["height"]
                )

            # The detail control uses the same confirmation and draft-only removal.
            detail_delete.click()
            expect_confirmation("untitled")
            dialog.get_by_role("button", name="确认删除", exact=True).click()
            expect(rows).to_have_count(1)
            expect(selected_id).to_have_value("tech")
            expect(page.locator("#unsaved-banner")).to_be_visible()
            expect_unpersisted()
            shot("detail-deleted-unsaved")

            # Only the existing Save action persists deletions and revokes feeds.
            with page.expect_response(lambda response: (
                response.url == base + "/admin/api/config"
                and response.request.method == "PUT"
            )) as saved_response:
                page.locator("#save").click()
            assert saved_response.value.status == 200
            assert saved_response.value.json()["applied"] is True
            expect(page.locator("#notice")).to_contain_text("配置已保存并已生效")
            expect(page.locator("#save")).to_be_disabled()
            expect(page.locator("#unsaved-banner")).to_be_hidden()
            assert writes == ["PUT"]
            saved = page.request.get(base + "/admin/api/config", headers=AUTH)
            assert [workflow["id"] for workflow in saved.json()["workflows"]] == ["tech"]
            assert (state / "config.yaml").read_bytes() != original_config
            for workflow_id, expected_status in (("news", 404), ("untitled", 404), ("tech", 200)):
                assert page.request.get(f"{base}/feeds/{workflow_id}.xml").status == expected_status
            shot("saved")

            # Titles remain literal text; deleting the final draft is safe, too.
            literal_title = '技术 <动态> & "工具"'
            page.get_by_role("textbox", name="显示名称", exact=True).fill(literal_title)
            detail_delete.click()
            expect_confirmation(literal_title)
            assert dialog.locator("p > *").count() == 0
            dialog.get_by_role("button", name="确认删除", exact=True).click()
            expect(rows).to_have_count(0)
            expect(page.locator(".empty-panel")).to_contain_text("还没有工作流")
            expect(page.locator(".empty-panel button")).to_be_focused()
            expect(page.locator("#unsaved-banner")).to_be_visible()
            shot("empty-draft")
            assert page.request.get(base + "/feeds/tech.xml").status == 200
            assert writes == ["PUT"]

            # New, unsaved workflows take the same guarded draft-removal path.
            page.locator(".empty-panel button").click()
            expect(selected_id).to_have_value("workflow-1")
            detail_delete.click()
            expect_confirmation("workflow-1")
            dialog.get_by_role("button", name="确认删除", exact=True).click()
            expect(rows).to_have_count(0)
            assert writes == ["PUT"]
            assert not errors, errors
            assert not external, external
            assert not native_dialogs, native_dialogs
            results.append({
                "viewport": [width, height], "touch": width == 390,
                "both_entry_points_danger_outlined_visible_without_hover": "passed",
                "list_touch_targets_at_least_40_by_44": "passed",
                "cancel_escape_close_enter_preserve_workflows_and_focus": "passed",
                "list_delete_never_selects_target": "passed",
                "delete_before_selection_preserves_current_workflow": "passed",
                "both_confirmations_remove_only_from_draft": "passed",
                "unsaved_banner_survives_validation_navigation_and_scroll": "passed",
                "no_config_write_or_feed_revocation_until_save": "passed",
                "save_persists_hot_applies_and_clears_banner": "passed",
                "literal_title_id_fallback_last_and_unsaved_workflow": "passed",
                "console_errors": errors, "external_browser_requests": external,
                "native_dialogs": native_dialogs, "no_horizontal_overflow": True,
                "screenshots": screenshots,
            })
            restored = page.request.put(
                base + "/admin/api/config", data=baseline,
                headers={**AUTH, "If-Match": saved.headers["etag"]},
            )
            assert restored.status == 200
            context.close()
        results.append({"chromium": browser.version})
        browser.close()
    (artifacts / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, default=Path.home() / "agent/ux/delete-shots")
    args = parser.parse_args()
    if args.serve:
        serve(args.state_dir, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rss-delete-") as temporary:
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
                    raise RuntimeError("Workflow-delete fixture app did not start")
                check_browser(base, args.artifacts, Path(temporary))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
