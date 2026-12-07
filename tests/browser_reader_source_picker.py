"""T-72 source picker regressions in Chromium with synthetic staging data.

Run with Playwright's Python, --base-url pointing to reader_views_fixture.py,
and --artifacts outside this repository. Extra empty/video/long-name cases are
intercepted in the browser; the fixture's config and database stay unchanged.
"""

import argparse
import json
import re
from pathlib import Path

from browser_reader_compact_header import geometry, header_checks
from browser_reader_design import contrast
from browser_reader_views import COUNTS, check_targets, load, no_overflow, source, view, wait_reader
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {"article": ("小众软件", 18), "social": ("V2EX", 1),
           "picture": ("Bing 每日壁纸", 2), "notification": ("Release notes", 2)}
LONG_NAME = "很长的订阅源名称用于验证顶栏省略与完整无障碍名称" * 4


def row(page, title):
    return page.locator(".source-row").filter(has=page.locator(
        ".filter-name", has_text=re.compile("^" + re.escape(title) + "$")))


def assert_picker(page, name, count):
    expect(page.locator("#source-picker-name")).to_have_text(name)
    expect(page.locator("#source-picker-count")).to_have_text(str(count))
    expect(page.locator("#toggle-workflows")).to_have_attribute(
        "aria-label", re.compile(re.escape(name) + r".*" + str(count) + r" 篇未读"))


def assert_closed(page):
    expect(page.locator("#source-scrim")).to_be_hidden()
    expect(page.locator("#toggle-workflows")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#toggle-workflows")).to_be_focused()


def open_picker(page, count):
    page.locator("#toggle-workflows").click()
    expect(page.locator("#workflow-navigation")).to_have_attribute("aria-modal", "true")
    expect(page.locator("#toggle-workflows")).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".source-row").first.locator(".filter-name")).to_have_text("全部")
    expect(page.locator(".source-row").first.locator(".filter-count")).to_have_text(str(count))
    expect(page.locator('.source-row[aria-pressed="true"]')).to_be_focused()
    check_targets(page, [".source-row", "#collapse-sources"])


def no_floating_buttons(page):
    assert page.locator(".source-handle").count() == 0
    floating = page.evaluate("""() => {
      const header = document.querySelector('.list-header').getBoundingClientRect();
      const bottom = document.querySelector('.bottom-nav').getBoundingClientRect();
      return [...document.querySelectorAll('#shell-root button')].filter(e => {
        const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width && r.height && s.visibility !== 'hidden' &&
          s.position === 'fixed' && r.top >= header.bottom && r.bottom <= bottom.top;
      }).map(e => e.id || e.className);
    }""")
    assert not floating, floating
    picker = page.locator("#toggle-workflows").bounding_box()
    header = page.locator(".list-header").bounding_box()
    assert picker["y"] >= header["y"]
    assert picker["y"] + picker["height"] <= header["y"] + header["height"]


def capture(page, output, label):
    page.evaluate("document.fonts.ready")
    page.screenshot(path=str(output / f"{label}.png"))


def mobile_matrix(page, base, output, label):
    load(page, base)
    results = {}
    for name, total in COUNTS.items():
        view(page, name)
        assert_picker(page, "全部", total)
        header_checks(page, True)
        check_targets(page, ["#toggle-workflows"])
        no_floating_buttons(page)
        capture(page, output, label + "-" + name + "-list")
        open_picker(page, total)
        capture(page, output, label + "-" + name + "-sources")
        if name in SOURCES:
            title, count = SOURCES[name]
            expect(row(page, title).locator(".filter-count")).to_have_text(str(count))
            row(page, title).click()
            assert_closed(page)
            assert_picker(page, title, count)
            expect(page.locator(".entry")).to_have_count(count)
            capture(page, output, label + "-" + name + "-selected")
            open_picker(page, total)
        row(page, "全部").click()
        assert_closed(page)
        assert_picker(page, "全部", total)
        expect(page.locator(".entry")).to_have_count(total)
        results[name] = {"total_unread": total, "header": geometry(page),
                         "source_selection": name in SOURCES, "all_selection": True,
                         "no_floating_button": True}
    view(page, "article")
    open_picker(page, 25)
    page.locator("#collapse-sources").focus()
    page.keyboard.press("Shift+Tab")
    expect(page.locator(".source-row").last).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#collapse-sources")).to_be_focused()
    page.keyboard.press("Escape")
    assert_closed(page)
    open_picker(page, 25)
    page.locator("#source-scrim").click(position={"x": 10, "y": 10})
    assert_closed(page)
    open_picker(page, 25)
    page.go_back()
    assert_closed(page)
    source(page, "小众软件")
    assert_picker(page, "小众软件", 18)
    view(page, "social")
    assert_picker(page, "全部", 4)
    view(page, "article")
    assert_picker(page, "全部", 25)
    colors = contrast(page, ["#source-picker-name", "#source-picker-count"])
    assert min(color["ratio"] for color in colors) >= 4.5, colors
    results["modal_dismiss_and_keyboard"] = True
    results["view_change_resets_source"] = True
    return results


def read_counts(context, base, output):
    page = context.new_page()
    load(page, base)
    source(page, "小众软件")
    assert_picker(page, "小众软件", 18)
    page.locator("#mark-workflow-read").click()
    assert_picker(page, "小众软件", 0)
    open_picker(page, 7)
    expect(row(page, "小众软件").locator(".filter-count")).to_have_text("0")
    page.keyboard.press("Escape")
    page.locator("#undo-read").click()
    assert_picker(page, "小众软件", 18)
    other = context.new_page()
    load(other, base)
    other.locator(".entry").first.click()
    wait_reader(other)
    assert_picker(page, "小众软件", 17)
    source(page, "全部")
    assert_picker(page, "全部", 24)
    capture(page, output, "390-light-cross-tab-count")
    other.close()
    page.close()
    return {"bulk_mark_and_undo": True, "cross_tab_read": True}


def extra_routes(context):
    def directory(route):
        response = route.fetch()
        data = response.json()
        data.append({"id": "picker-extra", "title": "Source picker fixtures", "sources": [
            *[{"id": "empty-" + name, "title": "空源-" + name, "view": name} for name in COUNTS],
            {"id": "video", "title": LONG_NAME, "view": "video"},
        ]})
        route.fulfill(response=response, json=data)

    context.route("**/reader/api/feeds", directory)
    context.route("**/feeds/picker-extra.xml", lambda route: route.fulfill(
        content_type="application/rss+xml", body=f"""<rss version="2.0"><channel><title>Fixture</title>
        <item><guid>video-1</guid><title>视频选择夹具</title>
        <source id="video" view="video">{LONG_NAME}</source>
        <description>仅在浏览器中合成的内容</description></item></channel></rss>"""))


def extra_cases(context, base, output, label):
    extra_routes(context)
    page = context.new_page()
    load(page, base)
    for name, original in COUNTS.items():
        total = original + (1 if name == "video" else 0)
        page.locator(f'#view-bottom [data-view="{name}"]').click()
        expect(page.locator(".entry")).to_have_count(total)
        assert_picker(page, "全部", total)
        source(page, "空源-" + name)
        assert_picker(page, "空源-" + name, 0)
        expect(page.locator(".entry")).to_have_count(0)
        assert_closed(page)
        source(page, "全部")
        assert_picker(page, "全部", total)
    page.locator('#view-bottom [data-view="video"]').click()
    expect(page.locator(".entry")).to_have_count(1)
    source(page, LONG_NAME)
    assert_picker(page, LONG_NAME, 1)
    header_checks(page, True)
    no_overflow(page)
    name_box = page.locator("#source-picker-name")
    assert name_box.evaluate("e => e.scrollWidth > e.clientWidth")
    assert name_box.evaluate("e => getComputedStyle(e).textOverflow") == "ellipsis"
    capture(page, output, label + "-long-source")
    open_picker(page, 1)
    expect(row(page, LONG_NAME).locator(".filter-count")).to_have_text("1")
    capture(page, output, label + "-long-source-panel")
    row(page, "全部").click()
    assert_picker(page, "全部", 1)
    assert_closed(page)
    page.close()
    return {"empty_source_in_all_views": True, "video_source_selection": True,
            "long_source_ellipsis": True, "full_accessible_name": True}


def desktop_tablet(page, base, output, width, theme):
    load(page, base)
    expect(page.locator("#toggle-workflows")).to_be_hidden()
    expect(page.locator(".list-summary")).to_be_visible()
    if width < 1200:
        page.locator("#expand-sources").click()
    expect(page.locator("#workflow-navigation")).to_be_visible()
    row(page, "小众软件").click()
    expect(page.locator(".entry")).to_have_count(18)
    if width < 1200:
        expect(page.locator("#source-scrim")).to_be_hidden()
    expect(page.locator("#list-title")).to_have_text("小众软件")
    expect(page.locator("#unread-summary")).to_have_text("18 篇未读")
    no_overflow(page)
    capture(page, output, f"{width}-{theme}-desktop-sources")
    return {"mobile_picker_hidden": True, "existing_source_navigation": True,
            "header": geometry(page)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    results, errors = {}, []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        for width, height in ((390, 844), (320, 740), (900, 1000), (1440, 1000)):
            for theme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=theme,
                    has_touch=width < 768, service_workers="block", device_scale_factor=1,
                )
                context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                page = context.new_page()
                label = f"{width}-{theme}"
                if width < 768:
                    results[label] = mobile_matrix(page, args.base_url, output, label)
                    page.close()
                    if width == 390 and theme == "light":
                        results["read_counts"] = read_counts(context, args.base_url, output)
                    context.close()
                    context = browser.new_context(
                        viewport={"width": width, "height": height}, color_scheme=theme,
                        has_touch=True, service_workers="block", device_scale_factor=1,
                    )
                    context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                    results[label + "-edge"] = extra_cases(context, args.base_url, output, label)
                else:
                    results[label] = desktop_tablet(page, args.base_url, output, width, theme)
                context.close()
        browser.close()
    assert not errors, errors
    results["javascript_errors"] = errors
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
