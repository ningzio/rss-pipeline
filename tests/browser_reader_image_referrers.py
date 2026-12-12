"""Image referrer regressions in real Chromium against reader_views_fixture.py.

Run with --base-url on localhost and --artifacts outside the repository.
Feeds and CDN responses are synthetic; no request reaches an external service.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright
from reader_views_fixture import fixture_guid

ROOT = Path(__file__).resolve().parents[1]
SSPAI = "https://cdnfile.sspai.com"
MMBIZ = "https://mmbiz.qpic.cn"
OTHER = "https://cdnfile.sspai.com.example.org"
ORIGIN_POLICY = "strict-origin-when-cross-origin"


def body(prefix):
    images = []
    for number in range(1, 7):
        host = "https://CDNFILE.SSPAI.COM" if number == 3 else SSPAI
        source = f'{host}/{prefix}-{number}.jpg'
        attribute = "data-src" if number == 2 else "src"
        extra = f' data-original="{MMBIZ}/expired-{prefix}.jpg"' if number == 6 else ""
        image = (f'<img {attribute}="{source}" alt="少数派 {number}" width="600" '
                 f'height="400" referrerpolicy="no-referrer"{extra}>')
        if number == 1:
            image = '<a href="https://example.org/story">' + image + '</a>'
        images.append('<p>' + image + '</p>')
    images.extend([
        f'<p><img src="{MMBIZ}/{prefix}-wechat.jpg" alt="公众号" '
        'width="600" height="400" referrerpolicy="unsafe-url"></p>',
        f'<p><img src="{MMBIZ}/{prefix}-fallback.jpg" alt="公众号回退" width="600" '
        f'height="400" data-original="{SSPAI}/expired-{prefix}.jpg"></p>',
        f'<p><img src="{OTHER}/{prefix}.jpg" alt="相似域名" width="600" height="400"></p>',
    ])
    return '<p>按图片目标域名选择请求策略，保留正文链接和延迟图片。</p>' + ''.join(images)


def install(context, base, requests, violations):
    subscriptions = []
    for view in ("article", "picture"):
        key = "referrers-" + view
        subscriptions.append({"id": key, "workflow_id": key, "title": "图片策略回归",
                              "view": view, "status": "ready", "url": f"/feeds/{key}.xml"})
        xml = ('<rss version="2.0"><channel><title>Image fixtures</title><item>'
               f'<guid>{fixture_guid(key)}</guid><title>六张少数派图片与公众号回归</title>'
               '<link>https://example.org/story</link>'
               f'<description>{escape(body(view))}</description></item></channel></rss>')
        context.route(f"**/feeds/{key}.xml", lambda route, request, xml=xml: route.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda route: route.fulfill(
        json={"subscriptions": subscriptions}))

    def cdn(route):
        request = route.request
        url = urlparse(request.url)
        referer = request.all_headers().get("referer")
        expected = base + "/" if url.hostname == "cdnfile.sspai.com" else None
        valid = referer == expected
        expired = url.path.startswith("/expired-")
        status = 403 if not valid else 404 if expired else 200
        record = {"url": request.url, "referer": referer, "status": status}
        requests.append(record)
        if not valid:
            violations.append(record)
        if status == 200:
            route.fulfill(path=str(ROOT / "tests/fixtures/reader-mountain.jpg"),
                          content_type="image/jpeg")
        else:
            route.fulfill(status=status, body="fixture CDN rejection")

    for origin in (SSPAI, MMBIZ, OTHER):
        context.route(origin + "/**", cdn)


def loaded(image, policy):
    expect(image).to_have_attribute("referrerpolicy", policy)
    image.scroll_into_view_if_needed()
    image.evaluate("image => image.decode()")
    assert image.evaluate("image => image.complete && image.naturalWidth > 0")


def walk(browser, base, output, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  color_scheme=theme, service_workers="block")
    errors, requests, violations = [], [], []
    install(context, base, requests, violations)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def console(message):
        if message.type == "error" and "/expired-" not in message.location.get("url", ""):
            errors.append(message.text)

    page.on("console", console)
    response = page.goto(base + "/reader")
    assert response.header_value("referrer-policy") == "no-referrer"
    expect(page.locator(".entry")).to_have_count(1)
    page.locator(".entry").click()
    expect(page.locator("#article-content img")).to_have_count(9)
    for number in range(1, 7):
        loaded(page.locator(f'#article-content img[alt="少数派 {number}"]'), ORIGIN_POLICY)
    for alt in ("公众号", "公众号回退", "相似域名"):
        loaded(page.locator(f'#article-content img[alt="{alt}"]'), "no-referrer")
    # Even a webpage-linked image gets the policy, while retaining its normal link.
    linked = page.locator('#article-content img[alt="少数派 1"]')
    assert "image-preview" not in (linked.get_attribute("class") or "")
    expect(linked.locator("..")).to_have_attribute("rel", "noopener noreferrer")
    linked.scroll_into_view_if_needed()
    page.evaluate("document.fonts.ready")
    prefix = f"{width}-{theme}"
    page.screenshot(path=str(output / f"{prefix}-article.png"))

    # The same lightbox element must reset policy in both directions, including
    # a failed full-size source whose preview lives on the other CDN.
    viewer = page.locator("#lightbox-image")
    dialog = page.locator("#image-lightbox")
    for alt, policy, final_url in (
        ("少数派 2", ORIGIN_POLICY, SSPAI + "/article-2.jpg"),
        ("公众号", "no-referrer", MMBIZ + "/article-wechat.jpg"),
        ("少数派 6", ORIGIN_POLICY, SSPAI + "/article-6.jpg"),
        ("公众号回退", "no-referrer", MMBIZ + "/article-fallback.jpg"),
        ("少数派 3", ORIGIN_POLICY, SSPAI + "/article-3.jpg"),
    ):
        page.locator(f'#article-content img[alt="{alt}"]').click()
        expect(dialog).to_be_visible()
        expect(viewer).to_have_attribute("src", final_url)
        expect(viewer).to_be_visible()
        loaded(viewer, policy)
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()

    page.go_back()
    expect(page.locator("#reader-layer")).to_be_hidden()
    if width < 768:
        page.locator("#continuity-views").click()
    nav = "#view-rail" if width >= 768 else "#view-bottom"
    page.locator(nav + ' [data-view="picture"]').click()
    expect(page.locator("#refresh")).to_be_enabled()
    preview = page.locator(".picture-preview img")
    loaded(preview, ORIGIN_POLICY)
    page.locator(".picture-preview").click()
    expect(dialog).to_be_visible()
    loaded(viewer, ORIGIN_POLICY)
    expect(viewer).to_have_attribute("src", SSPAI + "/picture-1.jpg")
    # Navigate directly from the sspai image to a mmbiz image in the same viewer.
    for _ in range(6):
        page.locator("#lightbox-next").click()
    expect(viewer).to_have_attribute("src", MMBIZ + "/picture-wechat.jpg")
    expect(viewer).to_be_visible()
    loaded(viewer, "no-referrer")
    page.screenshot(path=str(output / f"{prefix}-mmbiz-viewer.png"))

    assert not violations, violations
    assert not errors, errors
    successful = {request["url"] for request in requests if request["status"] == 200}
    assert all(f"{SSPAI}/article-{number}.jpg" in successful for number in range(1, 7))
    assert any(request["status"] == 404 for request in requests)
    result = {"sspai_article_images_loaded": 6, "page_policy": "no-referrer",
              "sspai_policy": ORIGIN_POLICY, "mmbiz_policy": "no-referrer",
              "exact_host_match": True, "lazy_source": True,
              "viewer_host_switch_and_cross_host_fallback": True,
              "picture_preview_and_viewer": True, "javascript_errors": errors,
              "policy_violations": violations, "image_requests": requests}
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    assert urlparse(base).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results = {"chromium": browser.version}
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                print(f"Testing {width}-{theme}", flush=True)
                results[f"{width}-{theme}"] = walk(
                    browser, base, output, width, height, theme)
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
