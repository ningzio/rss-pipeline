"""Opening reader/settings/account surfaces never focuses editable fields.

Run against a fresh account_fixture.py HTTPS server, with --base and --artifacts
outside git. All identities, feeds, keys and AI responses are synthetic.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "settings-fixture-only"
FOCUS_PROBE = """() => {
  window.openingFocus = [];
  document.addEventListener('focusin', event => {
    const e = event.target;
    if (e.matches('input,textarea,select,[contenteditable="true"]')) {
      window.openingFocus.push({tag:e.tagName, id:e.id, type:e.type,
        label:e.getAttribute('aria-label'), readOnly:e.readOnly});
    }
  });
}"""


def arm(page):
    page.evaluate("window.openingFocus = []")


def check(page, result, name):
    state = page.evaluate("""async () => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const e = document.activeElement;
      return {active:{tag:e.tagName, id:e.id, label:e.getAttribute('aria-label')},
        field:e.matches('input,textarea,select,[contenteditable="true"]'),
        openingFocus:window.openingFocus, viewportHeight:visualViewport.height};
    }""")
    assert not state["field"] and not state["openingFocus"], (name, state)
    result[name] = state


def navigate(page, base, path, ready, result, name):
    page.goto(base + path)
    expect(page.locator(ready).first).to_be_visible()
    check(page, result, name)


def open_dialog(page, control, result, name):
    arm(page)
    control.click()
    dialog = page.locator("dialog[open]").last
    expect(dialog).to_be_visible()
    check(page, result, name)
    return dialog


def dismiss(dialog):
    dialog.get_by_role("button", name="关闭", exact=True).click()
    expect(dialog).not_to_be_visible()


def matrix(browser, base, output, width, theme):
    context = browser.new_context(ignore_https_errors=True, service_workers="block",
        viewport={"width": width, "height": 1000 if width == 1440 else 844},
        has_touch=width < 768, color_scheme=theme)
    context.add_init_script("(" + FOCUS_PROBE + ")()")
    page = context.new_page()
    errors, console_errors, expected_http = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console_errors.append(message.text)
            if message.type == "error" else None)
    page.on("dialog", lambda dialog: dialog.accept())
    result = {}

    navigate(page, base, "/reader", ".entry", result, "reader_initial")
    arm(page)
    page.locator("#toggle-workflows").click()
    expect(page.locator("#continuity-source-index")).to_be_visible()
    check(page, result, "source_picker")
    expect(page.locator("#continuity-source-back")).to_be_focused()
    page.screenshot(path=str(output / f"{width}-{theme}-source-no-focus.png"))

    navigate(page, base, "/reader/settings?tab=account", ".settings-account-panel", result,
             "account_tab")
    login = open_dialog(page, page.get_by_role("button", name="登录", exact=True).last,
                        result, "account_login")
    expect(login.locator("h1")).to_be_focused()
    dismiss(login)

    navigate(page, base, "/reader/settings?emergency=1", "#settings-token", result,
             "emergency_login")
    # Only explicit submission errors may focus a field. Use a synthetic wrong token.
    assert page.request.post(base + "/fixtures/reset-limits", headers={
        "Origin": base, "Authorization": "Bearer " + TOKEN,
    }).ok
    page.locator("#settings-token").fill("synthetic-wrong-token")
    with page.expect_response(lambda response: response.url == base + "/reader/api/auth/login") as invalid:
        page.get_by_role("button", name="解锁设置", exact=True).click()
    assert invalid.value.status == 401
    expect(page.locator("#settings-token")).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#settings-token")).to_be_focused()
    result["validation_focus_preserved"] = True
    expected_http.append("POST /reader/api/auth/login: 401 (explicit invalid-token test)")
    page.locator("#settings-token").fill(TOKEN)
    page.get_by_role("button", name="解锁设置", exact=True).click()
    expect(page.locator('.settings-root[data-auth="unlocked"]')).to_be_visible()

    navigate(page, base, "/reader/settings?tab=subscriptions", ".settings-subscriptions",
             result, "subscriptions_tab")
    dialog = open_dialog(page, page.get_by_role("button", name="添加订阅", exact=True),
                         result, "subscription_add")
    page.screenshot(path=str(output / f"{width}-{theme}-subscription-no-focus.png"))
    # Native required-field validation still focuses the submitted field.
    dialog.get_by_role("button", name="添加订阅", exact=True).click()
    expect(dialog.get_by_role("textbox", name="RSS 地址", exact=True)).to_be_focused()
    dismiss(dialog)
    dialog = open_dialog(page, page.get_by_role("button", name="编辑", exact=True).first,
                         result, "subscription_edit")
    dismiss(dialog)

    path = "/reader/settings/aggregations/articles-zh"
    navigate(page, base, path, '[aria-label="聚合 ID"]', result, "aggregation_detail")
    dialog = open_dialog(page, page.get_by_role("button", name="添加来源", exact=True),
                         result, "source_add")
    dismiss(dialog)
    source = page.locator(".settings-compact-row").first
    dialog = open_dialog(page, source.get_by_role("button", name="编辑", exact=True),
                         result, "source_edit")
    # Custom submit validation still focuses the source name with an actionable error.
    dialog.get_by_role("textbox", name="来源名字", exact=True).fill("")
    dialog.get_by_role("button", name="保存来源", exact=True).click()
    expect(dialog.get_by_role("textbox", name="来源名字", exact=True)).to_be_focused()
    dismiss(dialog)
    for kind in ("full_text", "ai_filter", "ai_summary", "ai_translate"):
        dialog = open_dialog(page, page.get_by_role("button", name="添加动作", exact=True),
                             result, "action_add_" + kind)
        arm(page)
        dialog.get_by_role("combobox", name="动作类型", exact=True).select_option(kind)
        # Selecting the type is explicit input; opening the next fields must not focus text.
        assert not page.evaluate("document.activeElement.matches('input,textarea')")
        dismiss(dialog)
    action = page.locator(".settings-action-row").filter(has_text="AI 筛选").first
    dialog = open_dialog(page, action.get_by_role("button", name="编辑", exact=True),
                         result, "action_edit")
    optimize = dialog.get_by_role("button", name="AI 优化", exact=True)
    arm(page)
    optimize.click()
    expect(page.locator(".settings-inline-optimizer")).to_be_visible()
    check(page, result, "optimizer_open")
    arm(page)
    page.get_by_role("button", name="取消优化", exact=True).click()
    expect(optimize).to_be_focused()
    check(page, result, "optimizer_cancel")
    optimize.click()
    page.get_by_role("button", name="开始优化", exact=True).click()
    expect(page.get_by_role("button", name="采用优化结果", exact=True)).to_be_enabled()
    arm(page)
    page.get_by_role("button", name="采用优化结果", exact=True).click()
    expect(optimize).to_be_focused()
    check(page, result, "optimizer_adopt")
    dismiss(dialog)

    navigate(page, base, "/reader/settings/keys/fixture-custom", '[aria-label="Provider ID"]',
             result, "provider_detail")
    dialog = open_dialog(page, page.get_by_role("button", name="替换密钥", exact=True),
                         result, "secret_replace")
    dismiss(dialog)
    dialog = open_dialog(page, page.get_by_role("button", name="获取可用模型", exact=True),
                         result, "model_picker")
    dismiss(dialog)
    arm(page)
    before = page.get_by_role("textbox", name="模型 ID", exact=True).count()
    page.get_by_role("button", name="添加模型", exact=True).click()
    expect(page.get_by_role("textbox", name="模型 ID", exact=True)).to_have_count(before + 1)
    check(page, result, "model_add")

    navigate(page, base, "/reader/settings?tab=ai", "#add-entity", result, "keys_tab")
    dialog = open_dialog(page, page.get_by_role("button", name="添加提供商", exact=True),
                         result, "provider_add")
    arm(page)
    dialog.get_by_role("tab", name="自定义模型 API", exact=True).click()
    check(page, result, "provider_custom_tab")
    dismiss(dialog)

    for tab, ready in (("access", "#access-identity"), ("account", ".settings-account-panel")):
        navigate(page, base, "/reader/settings?tab=" + tab, ready, result, tab + "_tab")
    # The only expected console errors are the explicit 401 validation request.
    unexpected_console = [line for line in console_errors if "401" not in line]
    assert not errors and not unexpected_console, (errors, console_errors)
    result.update({"page_errors": errors, "console_errors": unexpected_console,
                   "expected_http": expected_http, "raw_console_errors": console_errors})
    context.close()
    return result


def run(base, output):
    output = output.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    result = {}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        result["chromium"] = browser.version
        for width in (390, 1440):
            for theme in ("light", "dark"):
                label = f"{width}-{theme}"
                result[label] = matrix(browser, base, output, width, theme)
                print(label + " passed", flush=True)
        browser.close()
    (output / "no-autofocus-results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2))
    print("No autofocus browser checks passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts)
