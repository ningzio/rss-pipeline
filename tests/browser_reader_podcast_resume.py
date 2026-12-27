"""Exercise continue listening in Chromium against a fresh local audio_fixture.py."""

import argparse
from urllib.parse import urlparse

from browser_reader_audio import row, wait_media
from browser_reader_today_filter import select_view
from playwright.sync_api import expect, sync_playwright


def check_resume(page, base, mobile):
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    select_view(page, "podcast")
    title = "从奉贤到市区：城市是如何连接起来的"
    episode = row(page, title)
    card = page.locator("#continue-listening")
    expect(episode).to_be_visible()
    expect(card).to_have_count(0)
    episode.locator("[data-audio-row-toggle]").click()
    wait_media(page, "a=>!a.paused && a.currentTime > .2")
    page.locator("#audio-bar [data-audio-toggle]").click()
    page.locator("#audio-bar .audio-bar-title").click()
    seek = page.locator("#audio-panel [data-audio-seek]")
    seek.press("Home")
    for _ in range(6):
        seek.press("ArrowRight")
    wait_media(page, "a=>a.paused && Math.abs(a.currentTime - 6) < .1")
    page.keyboard.press("Escape")
    expect(card.locator("progress")).to_have_js_property("value", 6)

    page.reload()
    expect(card.locator("h2")).to_have_text(title)
    expect(card.locator("progress")).to_have_js_property("value", 6)
    assert not page.locator("audio").get_attribute("src")
    first = page.locator("#article-list > .continue-listening + .podcast-entry")
    expect(first).to_be_visible()
    y = first.bounding_box()["y"]
    resume = card.locator("button")
    expect(resume).to_have_accessible_name("继续收听")
    if mobile:
        resume.tap()
    else:
        resume.press("Space")
    wait_media(page, "a=>!a.paused && a.currentTime >= 6")
    assert page.locator("audio").evaluate("a=>a.currentTime") < 8
    expect(resume).to_have_accessible_name("暂停收听")
    expect(episode.locator("[data-audio-row-toggle]")).to_have_accessible_name("暂停")
    assert abs(first.bounding_box()["y"] - y) < 1
    if not mobile:
        expect(resume).to_be_focused()
    resume.click()
    expect(page.locator("audio")).to_have_js_property("paused", True)
    expect(resume).to_have_accessible_name("继续收听")

    options = page.locator("#podcast-options")
    options.locator("summary").click()
    options.get_by_role("button", name="AI 朗读", exact=True).click()
    expect(episode).to_have_count(0)
    expect(card).to_have_count(0)
    options.get_by_role("button", name="全部音频", exact=True).click()
    page.keyboard.press("Escape")
    expect(card.locator("h2")).to_have_text(title)
    page.locator("#audio-bar [data-audio-dismiss]").click()
    expect(page.locator("#audio-bar")).to_be_hidden()
    expect(card.locator("h2")).to_have_text(title)
    episode.locator("summary").click()
    episode.get_by_role("button", name="标为已听完", exact=True).click()
    expect(card).to_have_count(0)
    expect(episode).to_contain_text("已听完")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    base = parser.parse_args().base_url
    assert urlparse(base).hostname in {"127.0.0.1", "localhost"}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        print("Chromium", browser.version)
        for width, height in ((390, 844), (1440, 900)):
            for theme in ("light", "dark"):
                context = browser.new_context(viewport={"width": width, "height": height},
                                              has_touch=width == 390, is_mobile=width == 390,
                                              color_scheme=theme, service_workers="block")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                check_resume(page, base, width == 390)
                assert not errors, errors
                print(width, height, theme, "passed")
                context.close()
        browser.close()


if __name__ == "__main__":
    main()
