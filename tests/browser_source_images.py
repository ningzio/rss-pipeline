"""Source avatar regressions in Chromium using reader_views_fixture.py.

Run with --base-url on localhost and --artifacts outside the repository.
Directory/feed responses are synthetic; image requests use the local fixture.
"""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from browser_reader_controls import BrowserErrors, refresh
from browser_reader_social import close_reader, feed_xml, item, row
from browser_reader_views import no_overflow
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def loaded(avatar, url):
    expect(avatar).to_have_class(re.compile("has-image"))
    image = avatar.locator("img")
    expect(image).to_be_visible()
    expect(image).to_have_attribute("src", url)
    expect(image).to_have_attribute("referrerpolicy", "no-referrer")
    expect(image).to_have_attribute("alt", "")
    assert image.evaluate("e => e.complete && e.naturalWidth > 0")
    radius = avatar.evaluate("e => getComputedStyle(e).borderRadius")
    assert radius == ("6px" if "source-fallback" in avatar.get_attribute("class")
                         else "50%"), radius
    # Fallback text remains underneath the absolutely positioned opaque image.
    assert image.evaluate("e => getComputedStyle(e).position") == "absolute"


def fallback(avatar, initials="测"):
    expect(avatar).not_to_have_class(re.compile("has-image"))
    expect(avatar).to_have_text(initials)
    expect(avatar.locator("img")).to_have_count(0)


def walk(browser, base, out, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  color_scheme=theme, service_workers="block")
    errors = BrowserErrors(context, http=(("/fixtures/missing-avatar.jpg", 404),
        *((f"/feeds/{name}.xml", 503) for name in
          ("x-subscriptions", "community", "direct-workflow"))),
        network=("/fixtures/mountain.jpg", "/fixtures/missing-avatar.jpg", "/reader/assets/icon.svg", "/reader/api/view-counts"))
    image_headers, pending = [], []
    state = {"fail_feed": False}
    photo = base + "/fixtures/mountain.jpg?avatar=account"
    logo = base + "/reader/assets/icon.svg?avatar=community"
    slow = base + "/fixtures/mountain.jpg?avatar=slow"
    direct = base + "/fixtures/mountain.jpg?avatar=direct"
    images = {"account": photo, "broken": base + "/fixtures/missing-avatar.jpg",
              "slow": slow, "unsafe": "javascript:alert(1)"}
    subscriptions = [
        {"id": "accounts-sub", "workflow_id": "x-subscriptions", "title": "X 订阅",
         "view": "social", "status": "ready", "url": "/feeds/x-subscriptions.xml",
         "source_images": images},
        {"id": "community-sub", "workflow_id": "community", "title": "社区",
         "view": "social", "status": "ready", "url": "/feeds/community.xml",
         "source_images": {"site": logo}},
        {"id": "direct-sub", "workflow_id": "direct-workflow", "title": "直订账号",
         "view": "social", "status": "ready", "url": "/feeds/direct-workflow.xml",
         "kind": "direct", "source_images": {"account": direct}},
    ]
    entries = {
        "x-subscriptions": [item(name, "[测试作者] 同一作者名", "<p>来源头像验证。</p>", sid=sid)
                            for name, sid in (("loaded", "account"), ("missing", "missing"),
                                              ("broken", "broken"), ("slow", "slow"),
                                              ("unsafe", "unsafe"), ("legacy", ""))],
        "community": [item("community", "社区标题", "<p>社区正文。</p>", sid="site",
                           source="LINUX DO", link="https://linux.do/t/fixture")],
        "direct-workflow": [item("direct", "[测试作者] 直订帖子", "<p>直订正文。</p>",
                                 sid="account")],
    }
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(json={
        "subscriptions": subscriptions,
    }))
    for name, values in entries.items():
        context.route(f"**/feeds/{name}.xml", lambda r, _request, body=feed_xml(values):
                      r.fulfill(status=503 if state["fail_feed"] else 200,
                                content_type="application/rss+xml", body=body))
    context.route(slow, lambda r: pending.append(r))
    page = context.new_page()

    def request_image(request):
        if "avatar=" in request.url:
            image_headers.append({"url": request.url, "headers": request.all_headers()})

    page.on("request", request_image)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    nav = "#view-rail" if width >= 768 else "#view-bottom"
    if width < 768:
        page.locator("#continuity-views").click()
    page.locator(nav + ' [data-view="social"]').click()
    expect(page.locator(".social-entry")).to_have_count(8)
    page.evaluate("document.fonts.ready")
    avatar = row(page, "loaded").locator(".social-avatar")
    loaded(avatar, photo)
    for identity in ("missing", "broken", "unsafe", "legacy"):
        row(page, identity).scroll_into_view_if_needed()
        fallback(row(page, identity).locator(".social-avatar"))
    slow_avatar = row(page, "slow").locator(".social-avatar")
    row(page, "slow").scroll_into_view_if_needed()
    expect(slow_avatar).to_have_text("测")
    expect(slow_avatar.locator("img")).to_be_hidden()
    before = slow_avatar.bounding_box()
    assert pending
    for route in pending:
        route.continue_()
    context.unroute(slow)
    loaded(slow_avatar, slow)
    assert slow_avatar.bounding_box() == before
    community = row(page, "community", "community")
    community.scroll_into_view_if_needed()
    loaded(community.locator(".social-avatar"), logo)
    expect(community.locator(".social-identity")).to_have_text("作者未提供")
    direct_row = row(page, "direct", "direct-workflow")
    direct_row.scroll_into_view_if_needed()
    loaded(direct_row.locator(".social-avatar"), direct)
    no_overflow(page)
    page.locator("#timeline-scroll").evaluate("e => e.scrollTop = 0")
    page.screenshot(path=str(out / f"avatars-list-{width}-{theme}.png"))

    for identity, workflow, url, initials in (
        ("loaded", "x-subscriptions", photo, "测"),
        ("broken", "x-subscriptions", None, "测"),
        ("missing", "x-subscriptions", None, "测"),
        ("community", "community", logo, "L"),
        ("direct", "direct-workflow", direct, "测"),
    ):
        target = row(page, identity, workflow)
        target.focus()
        page.keyboard.press("Enter")
        reader_avatar = page.locator("#social-reading-meta .social-avatar")
        if url:
            loaded(reader_avatar, url)
        else:
            fallback(reader_avatar, initials)
        no_overflow(page)
        page.screenshot(path=str(out / f"avatar-reader-{identity}-{width}-{theme}.png"))
        close_reader(page)

    # A directory refresh updates cached posts even if their feed is unavailable.
    changed = photo + "&revision=2"
    images["account"] = changed
    state["fail_feed"] = True
    refresh(page)
    row(page, "loaded").scroll_into_view_if_needed()
    loaded(avatar, changed)
    expect(page.locator("#feed-status")).to_contain_text("已保留")
    row(page, "loaded").focus()
    page.keyboard.press("Enter")
    loaded(page.locator("#social-reading-meta .social-avatar"), changed)
    # The reader is modal: return, refresh visibly, then reopen the cached post.
    images.pop("account")
    close_reader(page)
    refresh(page)
    row(page, "loaded").click()
    fallback(page.locator("#social-reading-meta .social-avatar"))
    close_reader(page)
    fallback(avatar)

    # Keep injected fixture API responses available while Chromium is offline;
    # the uncached image must fail through the browser's real network stack.
    state["fail_feed"] = False
    offline = photo + "&offline=uncached"
    images["account"] = offline
    context.set_offline(True)
    refresh(page)
    row(page, "loaded").scroll_into_view_if_needed()
    fallback(avatar)
    row(page, "loaded").focus()
    page.keyboard.press("Enter")
    fallback(page.locator("#social-reading-meta .social-avatar"))
    no_overflow(page)
    page.screenshot(path=str(out / f"avatar-offline-{width}-{theme}.png"))
    close_reader(page)
    context.set_offline(False)
    refresh(page)
    loaded(avatar, offline)
    browser_errors = errors.result()
    assert image_headers and all("referer" not in value["headers"] for value in image_headers)
    result = {"source_id_mapping": True, "direct_subscription": True, "community_logo": True,
              "missing_invalid_broken_legacy_fallback": True, "loading_preserves_size": True,
              "refresh_cached_post_then_reopen_reader": True, "removed_image_fallback": True,
              "offline_fallback_and_retry": True, "no_referrer": True, **browser_errors}
    context.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    out = args.artifacts.resolve()
    assert not out.is_relative_to(ROOT), "Evidence must stay outside git"
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        result = {"chromium": browser.version}
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                print(f"Testing {width}-{theme}", flush=True)
                result[f"{width}-{theme}"] = walk(browser, args.base_url, out, width, height, theme)
        browser.close()
    (out / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
