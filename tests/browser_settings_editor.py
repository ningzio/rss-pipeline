"""T-68 real settings editor regressions on an isolated HTTPS fixture.

Start tests/settings_fixture.py with a NEW scratch state directory, then run this
with Playwright's Python environment, --base, and --artifacts outside the repo.
All credentials, provider connections, model results and feed data are synthetic.
"""

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

TOKEN = "settings-fixture-only"


def saved(page, label):
    page.get_by_role("button", name=label, exact=True).click()
    notice = page.locator(".settings-notice")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("已保存")
    expect(page.get_by_role("button", name=label, exact=True)).to_be_disabled()


def source(page, label):
    # A completed inspection without comparable samples must stay unknown.
    def unknown(route):
        route.fulfill(json={"title": "待判断来源夹具", "full_text": {
            "decision": None, "status": "unknown", "samples": 0,
            "rss_chars": 0, "extracted_chars": 0,
        }})

    page.route("**/reader/api/settings/inspect", unknown)
    page.get_by_role("button", name="添加来源", exact=True).click()
    page.get_by_role("textbox", name="来源链接").fill("https://fixtures.example/editor-new.xml")
    page.get_by_role("button", name="读取标题与检测").click()
    expect(page.get_by_role("textbox", name="来源名字")).not_to_have_value("")
    page.get_by_role("textbox", name="来源名字").fill(label)
    expect(page.locator(".settings-source-dialog")).to_contain_text("暂时无法判断")
    page.get_by_role("button", name="添加到列表").click()
    row = page.locator(".settings-compact-row").filter(has_text=label)
    expect(row).to_contain_text("自动·待判断")
    page.unroute("**/reader/api/settings/inspect", unknown)
    row.get_by_role("button", name="编辑", exact=True).click()
    page.get_by_role("button", name="读取标题与检测").click()
    expect(page.locator(".settings-source-dialog")).to_contain_text("已自动开启")
    page.get_by_role("combobox", name="全文抓取").select_option("on")
    page.get_by_role("button", name="保存来源").click()


def action(page, kind):
    page.get_by_role("button", name="添加动作", exact=True).click()
    page.get_by_role("combobox", name="动作类型").select_option(kind)
    if kind != "full_text":
        page.get_by_role("combobox", name="动作提供商").select_option("fixture-custom")
        page.get_by_role("combobox", name="动作模型").select_option(
            "decision-fixture" if kind == "ai_filter" else "chat-fixture"
        )
    if kind == "ai_filter":
        page.get_by_role("button", name="AI 优化", exact=True).click()
        page.get_by_role("button", name="开始优化", exact=True).click()
        expect(page.get_by_role("button", name="采用优化结果")).to_be_enabled()
        page.get_by_role("button", name="采用优化结果").click()
    page.get_by_role("button", name="添加到动作链").click()
    expect(page.locator(".settings-action-dialog")).to_have_count(0)


def reorder_actions_without_losing_place(page):
    root = page.locator("#settings-root")
    page.evaluate("""() => {
        const root = document.querySelector("#settings-root");
        const section = [...root.querySelectorAll(".settings-fold")]
            .find((entry) => entry.dataset.section === "处理动作");
        root.scrollTop += section.getBoundingClientRect().top
            - root.getBoundingClientRect().top - root.clientHeight * 0.38;
    }""")
    section_top = page.locator('.settings-fold[data-section="处理动作"]').evaluate(
        "entry => entry.getBoundingClientRect().top"
    )
    assert 180 < section_top < 390, section_top

    def order():
        return page.locator(".settings-action-name strong").all_text_contents()

    before = root.evaluate("entry => entry.scrollTop")
    page.get_by_role("button", name="下移 抓取全文", exact=True).click()
    expect(page.locator(".settings-action-row").nth(1).get_by_role("button", name="编辑", exact=True)).to_be_focused()
    assert order() == ["1. AI 筛选", "2. 抓取全文", "3. AI 摘要", "4. AI 翻译"]
    after = root.evaluate("entry => entry.scrollTop")
    assert abs(after - before) <= 4, {"before": before, "after": after}

    before = after
    page.get_by_role("button", name="上移 抓取全文", exact=True).click()
    expect(page.locator(".settings-action-row").first.get_by_role("button", name="编辑", exact=True)).to_be_focused()
    assert order() == ["1. 抓取全文", "2. AI 筛选", "3. AI 摘要", "4. AI 翻译"]
    after = root.evaluate("entry => entry.scrollTop")
    assert abs(after - before) <= 4, {"before": before, "after": after}


def run(base, out, executable=None):
    out.mkdir(parents=True, exist_ok=True)
    checks = []
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            **({"executable_path": executable} if executable else {}),
            headless=True, args=["--no-sandbox"],
        )
        context = browser.new_context(
            ignore_https_errors=True, viewport={"width": 390, "height": 844},
        )
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/reader/settings/aggregations/antigravity-blog?emergency=1")
        page.locator("#settings-token").fill(TOKEN)
        page.get_by_role("button", name="解锁设置").click()
        expect(page.get_by_role("textbox", name="聚合 ID")).to_have_value("antigravity-blog")
        initial = context.request.get(base + "/admin/api/config").json()
        original_id = next(w for w in initial["workflows"] if w["id"] == "antigravity-blog")["sources"][0].get("id")
        source(page, "来源编辑回归")
        for kind in ("full_text", "ai_filter", "ai_summary", "ai_translate"):
            action(page, kind)
        reorder_actions_without_losing_place(page)
        checks.append("Action down/up preserves scroll and focus while swapping row order")
        saved(page, "保存聚合")
        checks.append("Source inspect/manual override and all four action dialogs saved")
        page.get_by_role("button", name="运行记录", exact=True).click()
        expect(page.locator(".run-records")).to_be_visible()
        page.get_by_role("button", name="返回配置", exact=True).click()
        expect(page.locator(".settings-compact-row")).to_have_count(2)
        expect(page.locator(".settings-action-row")).to_have_count(4)
        page.locator(".settings-compact-row").first.get_by_role("button", name="编辑", exact=True).click()
        page.get_by_role("textbox", name="来源名字").fill("只改名字保留来源身份")
        page.get_by_role("button", name="保存来源").click()
        saved(page, "保存聚合")
        persisted = context.request.get(base + "/admin/api/config").json()
        workflow = next(w for w in persisted["workflows"] if w["id"] == "antigravity-blog")
        assert workflow["sources"][0].get("id") == original_id
        assert workflow["sources"][1]["full_text_mode"] == "on"
        assert workflow["sources"][1]["full_text"] == "on"
        assert [entry["type"] for entry in workflow["actions"]] == [
            "full_text", "ai_filter", "ai_summary", "ai_translate",
        ]
        checks.append("Independent runs return and legacy source identity preserved")
        page.goto(base + "/reader/settings/aggregations")
        page.get_by_role("button", name="新建聚合", exact=True).click()
        page.get_by_role("textbox", name="聚合 ID").fill("editor-new-identity")
        source(page, "新聚合来源")
        page.get_by_role("radio", name="图片", exact=True).check()
        saved(page, "保存聚合")
        expect(page).to_have_url(re.compile(r"/aggregations/editor-new-identity$"))
        expect(page.get_by_role("textbox", name="聚合 ID")).to_have_value("editor-new-identity")
        expect(page.get_by_role("textbox", name="聚合 ID")).to_have_attribute("readonly", "")
        checks.append("New aggregate custom stable ID and view save preserves detail route")
        page.goto(base + "/reader/settings/keys/fixture-custom")
        expect(page.get_by_role("button", name="替换密钥", exact=True)).to_be_visible()
        assert page.locator('input[type="password"]').count() == 0
        page.get_by_role("button", name="替换密钥", exact=True).click()
        page.get_by_role("textbox", name="新 API 密钥").fill("synthetic-replacement-ui-only")
        page.get_by_role("button", name="更新到草稿").click()
        saved(page, "保存密钥配置")
        assert "synthetic-replacement-ui-only" not in page.locator("body").inner_text()
        assert page.locator('input[type="password"]').count() == 0
        page.get_by_role("button", name="获取可用模型", exact=True).click()
        expect(page.locator(".model-option")).to_have_count(3)
        page.get_by_role("checkbox").last.check()
        page.get_by_role("button", name="确认选择", exact=True).click()
        saved(page, "保存密钥配置")
        expect(page.get_by_role("button", name="删除模型 decision-fixture", exact=True)).to_be_disabled()
        expect(page.get_by_role("button", name="删除提供商", exact=True)).to_be_disabled()
        checks.append("Write-only secret replacement; model fetch/selection and reference locks")
        page.goto(base + "/reader/settings/keys")
        page.get_by_role("button", name="添加提供商", exact=True).click()
        page.get_by_role("tab", name="自定义模型 API", exact=True).click()
        page.get_by_role("textbox", name="Provider ID", exact=True).fill("editor-provider")
        page.get_by_role("textbox", name="显示名称", exact=True).fill("编辑测试提供商")
        page.get_by_role("textbox", name="API 地址", exact=True).fill("https://fixtures.example/v1")
        page.get_by_role("combobox", name="API 协议", exact=True).select_option("openai-responses")
        page.get_by_role("textbox", name="API 密钥", exact=True).fill("synthetic-new-provider-only")
        page.get_by_role("dialog").get_by_role("button", name="添加提供商", exact=True).click()
        page.get_by_role("button", name="添加模型", exact=True).click()
        page.get_by_role("textbox", name="模型 ID", exact=True).fill("custom-model")
        saved(page, "保存密钥配置")
        result = context.request.get(base + "/admin/api/config").json()
        provider = next(entry for entry in result["ai"]["providers"] if entry["id"] == "editor-provider")
        assert provider["protocol"] == "openai-responses"
        assert provider["models"][0]["id"] == "custom-model"
        assert "synthetic-new-provider-only" not in json.dumps(result)
        checks.append("New provider protocol/manual model/secret staged before config")
        for width, height in ((1440, 1000), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            for theme in ("light", "dark"):
                page.emulate_media(color_scheme=theme)
                for route, name in (("aggregations/antigravity-blog", "aggregate"), ("keys/editor-provider", "provider")):
                    page.goto(base + "/reader/settings/" + route)
                    expect(page.locator("#detail")).not_to_be_empty()
                    assert page.locator("#settings-root").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    page.screenshot(path=str(out / f"{width}-{theme}-{name}.png"))
        checks.append("Desktop1440/mobile390 and both system themes; no horizontal overflow")
        browser.close()
    report = {"checks": checks, "js_errors": errors}
    (out / "editor-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    assert not errors, errors
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    print(json.dumps(run(args.base.rstrip("/"), args.artifacts, args.chromium), ensure_ascii=False))
