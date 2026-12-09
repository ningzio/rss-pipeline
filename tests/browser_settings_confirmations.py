"""Standalone settings dialogs fit desktop and phone viewport boundaries.

Use the isolated tests/settings_fixture.py HTTPS server. No config is saved;
the warning uses an in-memory long title and is always cancelled.
"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def fits(page, dialog):
    expect(dialog).to_be_visible()
    result = dialog.evaluate("""e => {
      const r=e.getBoundingClientRect();
      return {x:r.x,right:r.right,width:r.width,view:innerWidth,
        overflow:e.scrollWidth-e.clientWidth,
        controls:[...e.querySelectorAll('button,input')].filter(n=>n.getBoundingClientRect().width)
          .map(n=>{const b=n.getBoundingClientRect();return {
            label:n.textContent||n.getAttribute('aria-label'),
            x:b.x,right:b.right,w:b.width,h:b.height}})};
    }""")
    assert result["x"] >= -1 and result["right"] <= result["view"] + 1, result
    assert result["overflow"] <= 1, result
    assert all(c["x"] >= -1 and c["right"] <= result["view"] + 1
               and c["w"] >= 44 and c["h"] >= 44 for c in result["controls"]), result
    return result


def run(base, output):
    output.mkdir(parents=True, exist_ok=True)
    result = {"checks": [], "errors": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for width, height in ((1440, 1000), (390, 844), (320, 568)):
            for theme in ("light", "dark"):
                context = browser.new_context(ignore_https_errors=True, service_workers="block",
                    viewport={"width": width, "height": height}, color_scheme=theme)
                page = context.new_page()
                page.on("pageerror", lambda error: result["errors"].append(str(error)))
                page.goto(base + "/reader/settings/aggregations/articles-en?emergency=1")
                page.locator("#settings-token").fill("settings-fixture-only")
                page.get_by_role("button", name="解锁设置", exact=True).click()
                title = page.locator("#detail").get_by_label("显示名称", exact=True)
                expect(title).to_have_value("英文文章")
                long_title = "移动端删除确认长标题" * 4
                title.fill(long_title)
                page.get_by_role("button", name="删除聚合", exact=True).click()
                dialog = page.locator("dialog[open]")
                expect(dialog).to_contain_text(long_title)
                expect(dialog).to_contain_text("英文文章")
                geometry = fits(page, dialog)
                page.screenshot(path=str(output / f"{width}-{theme}-delete-warning.png"))
                dialog.get_by_role("button", name="取消", exact=True).click()
                expect(title).to_have_value(long_title)
                assert next(w for w in context.request.get(base + "/admin/api/config").json()["workflows"]
                            if w["id"] == "articles-en")["title"] == "英文文章"
                title.fill("英文文章")
                # These generic modal helpers share the same padded outer box.
                page.goto(base + "/reader/settings/keys/fixture-openai")
                page.get_by_role("button", name="替换密钥", exact=True).click()
                key_dialog = page.locator("dialog[open]")
                expect(key_dialog.locator('input[type="password"]')).to_have_value("")
                fits(page, key_dialog)
                page.screenshot(path=str(output / f"{width}-{theme}-replace-key.png"))
                key_dialog.get_by_role("button", name="取消", exact=True).click()
                result["checks"].append({"width": width, "height": height,
                    "theme": theme, "delete_geometry": geometry,
                    "cancel_preserves_draft_without_save": True,
                    "write_only_key_dialog_fits": True})
                context.close()
        browser.close()
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    assert not result["errors"], result["errors"]
    print(json.dumps({"checks": len(result["checks"]), "errors": result["errors"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip("/"), args.artifacts)
