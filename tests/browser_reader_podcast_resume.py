"""Exercise continue listening in Chromium against a fresh local audio_fixture.py."""

import argparse
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_audio import row, wait_media
from browser_reader_today_filter import select_view
from playwright.sync_api import expect, sync_playwright

TITLE = "从奉贤到市区：城市是如何连接起来的"


def install_long_episode(page, base, audio):
    """Supply a seekable 42:18 file in place of the fixture's 20-second tone."""
    def catalog(route):
        response = route.fetch()
        data = response.json()
        for asset in data["assets"]:
            if asset["title"] == TITLE:
                asset.update(duration=2538, media_url=base + "/long.mp3")
        route.fulfill(response=response, json=data)

    def media(route):
        start = int(route.request.headers.get("range", "bytes=0-").split("=")[1].split("-")[0])
        route.fulfill(status=206, content_type="audio/mpeg", body=audio[start:], headers={
            "Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{len(audio)-1}/{len(audio)}",
        })

    page.route(base + "/reader/api/audio", catalog)
    page.route(base + "/long.mp3", media)


def check_layout(page, first, mobile):
    def near(actual, target):
        assert abs(actual - target) <= 8, (actual, target)

    box = first.bounding_box()
    near(box["x"], 12 if mobile else 321)
    assert abs(box["width"] / (366 if mobile else 898) - 1) <= .02
    near(box["height"], 81 if mobile else 83)
    near(first.locator(".podcast-info").bounding_box()["height"], 43.05 if mobile else 44.55)
    second = page.locator("#article-list > .podcast-entry").nth(1).bounding_box()
    near(second["y"] - box["y"], 81 if mobile else 83)
    near(first.locator(".podcast-actions").bounding_box()["height"], 44)
    for selector in ("[data-audio-row-toggle]", "summary"):
        bounds = first.locator(selector).bounding_box()
        assert min(bounds["width"], bounds["height"]) >= 44
        assert first.locator(selector).evaluate("""e => {
            const r = e.getBoundingClientRect();
            return e.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
        }""")
    bar = page.locator("#audio-bar").bounding_box()
    near(bar["x"], 0 if mobile else 252)
    near(bar["y"], 696 if mobile else 812)
    assert abs(bar["width"] / (390 if mobile else 1188) - 1) <= .02
    near(bar["height"], 76 if mobile else 88)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def check_resume(page, base, mobile):
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    select_view(page, "podcast")
    episode = row(page, TITLE)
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
    expect(card.locator("h2")).to_have_text(TITLE)
    expect(card.locator("progress")).to_have_js_property("value", 6)
    assert not page.locator("audio").get_attribute("src")
    first = page.locator("#article-list > .continue-listening + .podcast-entry")
    expect(first).to_be_visible()
    page.evaluate("document.fonts.ready")
    check_layout(page, first, mobile)
    y = first.bounding_box()["y"]
    card_y = card.bounding_box()["y"]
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

    # Keep the short seek/reload case above, then restore the approved saved position.
    page.add_init_script("""
        const key = 'rss-reader:audio:v1:guest:';
        const saved = JSON.parse(localStorage.getItem(key + 'progress'));
        saved[JSON.parse(localStorage.getItem(key + 'current'))].position = 964;
        localStorage.setItem(key + 'progress', JSON.stringify(saved));
    """)
    page.reload()
    expect(card.locator("progress")).to_have_js_property("value", 964)
    expect(card.locator("progress")).to_have_js_property("max", 2538)
    assert not page.locator("audio").get_attribute("src")

    def stable():
        assert abs(first.bounding_box()["y"] - y) < 1
        assert abs(card.bounding_box()["y"] - card_y) < 1

    stable()
    resume.click()
    wait_media(page, "a=>!a.paused && a.readyState >= 2 && a.currentTime >= 964.05")
    assert page.locator("audio").evaluate("a=>a.currentTime < 966 && Math.abs(a.duration-2538)<1")
    expect(resume).to_have_accessible_name("暂停收听")
    stable()
    resume.click()
    expect(page.locator("audio")).to_have_js_property("paused", True)
    expect(resume).to_have_accessible_name("继续收听")
    stable()
    bar = page.locator("#audio-bar")
    slider = bar.locator("[data-audio-seek]").bounding_box()
    page.mouse.move(slider["x"] + slider["width"] * .38, slider["y"] + slider["height"] / 2)
    page.mouse.down()
    page.mouse.move(slider["x"] + slider["width"] * .65, slider["y"] + slider["height"] / 2, steps=6)
    page.mouse.up()
    wait_media(page, "a=>a.paused && a.currentTime > 1500 && a.currentTime < 1800")
    bar.locator("[data-audio-queue]").click()
    expect(page.locator(".audio-panel-queue")).to_be_visible()
    page.locator("#audio-panel").get_by_role("button", name="关闭", exact=True).click()

    # The fourth row is near the mini player. Its menu must remain usable.
    fourth = page.locator("#article-list > .podcast-entry").nth(3)
    fourth.locator("summary").click()
    menu = fourth.locator(".audio-more-menu")
    expect(menu).to_be_visible()
    expect(menu.get_by_role("button").last).to_be_in_viewport()
    assert menu.evaluate("""e => [...e.querySelectorAll('button')].every(button => {
        const r = button.getBoundingClientRect();
        return button.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
    })""")
    page.keyboard.press("Escape")

    options = page.locator("#podcast-options")
    options.locator("summary").click()
    options.get_by_role("button", name="AI 朗读", exact=True).click()
    expect(episode).to_have_count(0)
    expect(card).to_have_count(0)
    options.get_by_role("button", name="全部音频", exact=True).click()
    page.keyboard.press("Escape")
    expect(card.locator("h2")).to_have_text(TITLE)
    page.locator("#audio-bar [data-audio-dismiss]").click()
    expect(page.locator("#audio-bar")).to_be_hidden()
    expect(card.locator("h2")).to_have_text(TITLE)
    episode.locator("summary").click()
    episode.get_by_role("button", name="标为已听完", exact=True).click()
    expect(card).to_have_count(0)
    expect(episode).to_contain_text("已听完")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    base = parser.parse_args().base_url
    assert urlparse(base).hostname in {"127.0.0.1", "localhost"}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "long.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
                        "-t", "2538", "-b:a", "8k", str(path)], check=True)
        audio = path.read_bytes()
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
                install_long_episode(page, base, audio)
                check_resume(page, base, width == 390)
                assert not errors, errors
                print(width, height, theme, "passed")
                context.close()
        browser.close()


if __name__ == "__main__":
    main()
