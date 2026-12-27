"""Picture caption geometry and input regressions in real Chromium.

Run against reader_views_fixture.py with --base-url localhost and --artifacts
outside git. --baseline-assets serves the two exact baseline assets from scratch.
All feeds, photographs and read state are synthetic; no production URL is used.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_continuity_media import choose, guid
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CAPTION = "摄影图注：拍摄地点、时间和现场细节。" * 25


def install(context, base):
    key = "picture-precision"
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": [{"id": key, "workflow_id": key, "title": "合成摄影",
                           "view": "picture", "status": "ready",
                           "url": f"{base}/feeds/{key}.xml"}]}))
    views = {v: {"total": 0, "unread": 0, "entries": []}
             for v in ("article", "social", "picture", "video", "notification", "podcast")}
    views["picture"] = {"total": 2, "unread": 2, "entries": [
        {"feed_id": key, "guid": guid(key + str(i)), "read": False} for i in range(2)]}
    context.route("**/reader/api/view-counts", lambda r: r.fulfill(
        json={"subject": None, "views": views}))
    items = []
    for i, caption in enumerate((CAPTION, "短图注")):
        body = (f'<figure><img src="{base}/picture-precision/portrait.svg" '
                'width="600" height="1600" alt="合成竖图">'
                f'<figcaption>{caption}</figcaption></figure>')
        if i == 0:
            body += (f'<figure><img src="{base}/picture-precision/landscape.svg" '
                     'width="1200" height="800" alt="">'
                     '<figcaption>短图注</figcaption></figure>')
        items.append(f'<item><guid>{guid(key + str(i))}</guid><title>合成图文 {i}</title>'
                     '<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>'
                     f'<description>{escape(body)}</description></item>')
    context.route(f"**/feeds/{key}.xml*", lambda r: r.fulfill(
        content_type="application/rss+xml",
        body='<rss version="2.0"><channel><title>合成摄影</title>'
             + ''.join(items) + '</channel></rss>'))

    def photo(route):
        w, h = (600, 1600) if "portrait" in route.request.url else (1200, 800)
        route.fulfill(content_type="image/svg+xml", body=(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
            '<rect width="100%" height="100%" fill="#7c959a"/>'
            f'<rect y="{h * .88}" width="100%" height="{h * .12}" fill="#d89c69"/>'
            f'<path d="M0 0L{w} {h}M{w} 0L0 {h}" stroke="#334e57" stroke-width="4"/>'
            '</svg>'))

    context.route("**/picture-precision/*.svg", photo)


def check_list(page, width):
    cards = page.locator(".picture-entry")
    first = cards.first
    preview = first.locator(".picture-preview")
    title = first.locator(".picture-title")
    expect(first).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(first).to_have_css("border-width", "0px")
    expect(preview.locator("img")).to_have_css("object-fit", "cover")
    assert title.locator("button").bounding_box()["height"] >= 44
    if width not in (390, 1440):
        return
    # Both portrait and landscape previews use the approved gallery crop.
    mobile = width == 390
    card = first.bounding_box()
    second = cards.nth(1).locator(".picture-title").bounding_box()
    grid = page.locator(".picture-list").evaluate("""e => {
        const s = getComputedStyle(e);
        return e.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    }""")
    column = 354 if mobile else 1052
    assert abs(grid / column - 1) <= .02, grid
    assert abs(card["width"] / (354 if mobile else 338.66) - 1) <= .02, card
    assert abs(card["x"] - (18 if mobile else 320)) <= 8, card
    assert abs(card["y"] - (168 if mobile else 247.53)) <= 8, card
    assert abs(card["height"] - (305.5 if mobile else 325.5)) <= 8, card
    assert abs(preview.bounding_box()["height"] - (222 if mobile else 234)) <= 8
    assert abs(title.bounding_box()["height"] - 44) <= 8
    assert abs(title.bounding_box()["y"] - (396 if mobile else 494.53)) <= 8
    assert abs(second["x"] - (18 if mobile else 676.66)) <= 8, second
    assert abs(second["y"] - (727.5 if mobile else 494.53)) <= 8, second


def geometry(page):
    return page.evaluate("""() => {
      const selectors=['#lightbox-image','.lightbox-toolbar','.lightbox-footer',
        '#lightbox-caption','#lightbox-navigation','.lightbox-stage'];
      return Object.fromEntries(selectors.map(selector=>{
        const e=document.querySelector(selector),s=getComputedStyle(e);
        return [selector,{rect:e.getBoundingClientRect().toJSON(),
          client:[e.clientWidth,e.clientHeight],scroll:[e.scrollWidth,e.scrollHeight],
          opacity:s.opacity,transform:s.transform,padding:s.padding,inert:e.inert}];
      }));
    }""")


def swipe(page, session, x, y, dx=0, dy=-42):
    session.send("Input.dispatchTouchEvent", {
        "type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for step in range(1, 8):
        session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{
            "x": x + dx * step / 7, "y": y + dy * step / 7}]})
        page.wait_for_timeout(25)
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    page.wait_for_timeout(250)


def matrix(browser, base, output, width, theme, baseline):
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width < 768 else 900},
        color_scheme=theme, has_touch=True, device_scale_factor=2, service_workers="block")
    install(context, base)
    if baseline:
        for name in ("continuity.css", "reader-continuity.js"):
            context.route(f"**/reader/assets/{name}*", lambda r, request, name=name: r.fulfill(
                path=str(baseline / name),
                content_type="text/css" if name.endswith("css") else "text/javascript"))
    errors, console = [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console.append(message.text)
            if message.type == "error" else None)
    page.goto(base + "/reader")
    choose(page, "picture")
    expect(page.locator(".picture-entry")).to_have_count(2)
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    check_list(page, width)
    page.locator("#toggle-workflows").click()
    expect(page.locator(".source-index-detail")).to_have_text(["2 篇图文", "2 篇图文"])
    page.locator("#continuity-source-back").click()
    preview = page.locator(".picture-preview").first
    preview.click()
    image = page.locator("#lightbox-image")
    expect(image).to_be_visible()
    image.evaluate("e=>e.decode()")
    page.wait_for_timeout(100)
    prefix = f"{width}-{theme}"
    page.screenshot(path=str(output / (prefix + "-long-caption.png")), scale="css")
    page.locator(".lightbox-footer").screenshot(
        path=str(output / (prefix + "-footer-2x.png")), scale="device")
    before = geometry(page)
    failures = []
    bottom = before["#lightbox-image"]["rect"]["bottom"]
    footer_top = before[".lightbox-footer"]["rect"]["top"]
    if bottom > footer_top - 12 + .05:
        failures.append(f"photo/footer clearance {footer_top - bottom}px < 12px")
    caption = page.locator("#lightbox-caption")
    assert caption.evaluate("e=>e.scrollHeight > e.clientHeight"), before
    visible_lines = caption.evaluate("e=>e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight)")
    if abs(visible_lines - 3) > .01:
        failures.append(f"caption shows {visible_lines} lines, clipping the third line")
    # Wheel scrolling a caption must not affect the chrome or photo.
    box = caption.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 40)
    page.wait_for_timeout(150)
    expect(page.locator(".lightbox-footer")).to_have_css("opacity", "1")
    session = context.new_cdp_session(page)
    swipe(page, session, box["x"] + box["width"] / 2, box["y"] + box["height"] - 6)
    after_touch = geometry(page)
    if after_touch[".lightbox-footer"]["opacity"] != "1":
        failures.append("touch scroll hides the caption/footer")
    page.screenshot(path=str(output / (prefix + "-caption-touch.png")), scale="css")
    assert before["#lightbox-image"]["rect"] == after_touch["#lightbox-image"]["rect"]
    # Tapping the photo reveals chrome; scrolling the photo still hides it.
    page.mouse.click(width / 2, 400)
    page.mouse.move(width / 2, 400)
    for _ in range(4):
        page.mouse.wheel(0, 48)
        page.wait_for_timeout(30)
    expect(page.locator(".lightbox-footer")).to_have_css("opacity", "0")
    hidden = geometry(page)
    assert before["#lightbox-image"]["rect"] == hidden["#lightbox-image"]["rect"]
    page.screenshot(path=str(output / (prefix + "-hidden.png")), scale="css")
    page.keyboard.press("Tab")
    expect(page.locator(".lightbox-footer")).to_have_css("opacity", "1")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#lightbox-caption")).to_have_text("短图注")
    expect(image).to_have_attribute("alt", "短图注")
    image.evaluate("e=>e.decode()")
    page.wait_for_timeout(100)
    short = geometry(page)
    page.screenshot(path=str(output / (prefix + "-short-caption.png")), scale="css")
    page.keyboard.press("ArrowLeft")
    expect(caption).to_have_text(CAPTION)
    image.evaluate("e=>e.decode()")
    page.wait_for_timeout(100)
    assert geometry(page)["#lightbox-image"]["rect"] == before["#lightbox-image"]["rect"]
    # The single-picture footer has a different height; it must be measured again.
    page.keyboard.press("Escape")
    expect(preview).to_be_focused()
    page.locator(".picture-preview").nth(1).click()
    expect(page.locator("#lightbox-position")).to_be_hidden()
    expect(page.locator("#lightbox-navigation")).to_be_hidden()
    image.evaluate("e=>e.decode()")
    page.wait_for_timeout(100)
    single = geometry(page)
    assert single["#lightbox-image"]["rect"]["bottom"] <= single[".lightbox-footer"]["rect"]["top"]
    page.keyboard.press("Escape")
    assert not errors, errors
    assert not console, console
    context.close()
    return {"before": before, "after_touch": after_touch, "hidden": hidden,
            "short": short, "single": single, "failures": failures,
            "page_errors": errors, "console_errors": console}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--baseline-assets", type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (390, 1440, 320, 768):
            for theme in ("light", "dark"):
                key = f"{width}-{theme}"
                results[key] = matrix(browser, args.base_url, output, width, theme,
                                      args.baseline_assets)
                (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
                print(key, results[key]["failures"] or "passed", flush=True)
        browser.close()
    failures = {key: r["failures"] for key, r in results.items() if r["failures"]}
    assert not failures, failures


if __name__ == "__main__":
    main()
