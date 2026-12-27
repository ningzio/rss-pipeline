"""Intrinsic source/preview images must not resize reader columns (T-212).

Run against tests/reader_views_fixture.py with --base-url on localhost and
--artifacts outside git. Subscriptions, RSS and PNGs are synthetic; the reported
public title/source exercise the articles-zh aggregation alongside other sources.
"""

import argparse
import hashlib
import json
import struct
import zlib
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from browser_reader_today_filter import select_view
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ("article", "notification", "social", "picture", "video")
TITLE = "豆包工作这个功能有点东西，读财报、研究公司就靠她了"
CASES = ("wide", "portrait", "square", "no-image", "body-only", "long-source", "broken", "delayed")
SIZES = {"wide": (900, 383), "portrait": (383, 900), "square": (256, 256),
         "delayed": (1800, 766)}


def entry_guid(view, name):
    return "urn:rss-pipeline:" + hashlib.sha256(f"t212-{view}-{name}".encode()).hexdigest()


def png(width, height):
    """Small solid PNG with real intrinsic dimensions, generated without Pillow."""
    def chunk(kind, data):
        return (struct.pack("!I", len(data)) + kind + data
                + struct.pack("!I", zlib.crc32(kind + data)))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + b"\xc4\x20\x20" * width) * height))
            + chunk(b"IEND", b""))


def install(context, base):
    pending = {}
    subscriptions = []
    for view in VIEWS:
        key = "articles-zh" if view == "article" else "row-images-" + view
        def image_url(name, view=view):
            return f"{base}/t212/{view}/{name}.png"
        subscriptions.append({
            "id": key, "workflow_id": key, "title": "合成混合来源", "view": view,
            "kind": "aggregation", "status": "ready", "url": base + "/feeds/" + key + ".xml",
            "source_images": {name: image_url("square" if name == "long-source" else name)
                              for name in CASES if name not in {"no-image", "body-only"}},
        })
        items = []
        for index, name in enumerate(CASES):
            source = {"portrait": "V2EX", "square": "小众软件", "no-image": "小众软件",
                      "long-source": "非常长的来源名称LongSource" * 15}.get(name, "逛逛GitHub")
            body = "<p>合成内容：用于检查图片尺寸与列表行布局。</p>"
            if name in {"wide", "portrait", "square", "body-only"} or (
                    view == "article" and name in {"broken", "delayed"}):
                body += f'<img src="{image_url("wide" if name == "body-only" else name)}">'
            media = ""
            if view == "video":
                media = ('<media:player url="https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=0&amp;playsinline=1"/>'
                         + (f'<media:thumbnail url="{image_url(name)}"/>'
                            if name in {"wide", "portrait", "square"} else ""))
            published = format_datetime(datetime.now(UTC) - timedelta(minutes=index + 10))
            items.append(
                f'<item><guid>{entry_guid(view, name)}</guid><title>{TITLE}</title>'
                f'<link>https://fixtures.example.org/{view}/{name}</link>'
                f'<source id="{name}">{escape(source)}</source><author>合成作者</author>'
                f'<pubDate>{published}</pubDate><description>{escape(body)}</description>'
                f'{media}</item>')
        xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
               '<channel><title>合成混合来源</title>' + "".join(items) + '</channel></rss>')
        context.route("**/feeds/" + key + ".xml*", lambda r, _request, xml=xml: r.fulfill(
            content_type="application/rss+xml", body=xml))
    context.route("**/reader/api/subscriptions", lambda r: r.fulfill(
        json={"subscriptions": subscriptions}))

    def image(route):
        path = urlparse(route.request.url).path
        name = Path(path).stem
        if name == "delayed":
            pending[path] = route
        else:
            # A 200 with invalid image bytes exercises fallback without a network error.
            route.fulfill(content_type="image/png", body=png(*SIZES[name])
                          if name in SIZES else b"invalid-image")

    context.route("**/t212/**/*.png", image)
    return pending


def row(page, view, name):
    return page.locator(f'#article-list > [data-entry*="{entry_guid(view, name)}"]')


def measure(page, view):
    return page.evaluate("""cases => {
      const box = e => e.getBoundingClientRect().toJSON();
      const overlaps = (a,b) => a.left < b.right-.1 && a.right > b.left+.1 &&
        a.top < b.bottom-.1 && a.bottom > b.top+.1;
      return [...document.querySelectorAll('#article-list > [data-entry]')].map(wrapper => {
        const entry = wrapper.matches('.entry') ? wrapper : wrapper.querySelector('.entry');
        const mark = entry.querySelector('.source-monogram,.social-avatar');
        const label = entry.querySelector('.entry-source-label,.social-origin');
        const title = entry.querySelector('.entry-title,.social-title,.video-list-title');
        const source = entry.querySelector('.entry-source,.social-byline');
        const textRects = [];
        if (label) {
          const range = document.createRange(); range.selectNodeContents(label);
          textRects.push(...[...range.getClientRects()].map(box => box.toJSON()));
        }
        const thumb = entry.querySelector('.entry-thumbnail');
        const meta = entry.querySelector('.entry-meta');
        const result = {key:wrapper.dataset.entry,
          case:cases[JSON.parse(wrapper.dataset.entry)[1]], row:box(wrapper), entry:box(entry),
          thumb:thumb ? box(thumb) : null, meta:meta ? box(meta) : null,
          source:source ? box(source) : null, mark:mark ? box(mark) : null,
          label:label ? {box:box(label), text:label.textContent, title:label.title,
            clientWidth:label.clientWidth, scrollWidth:label.scrollWidth, rects:textRects,
            whiteSpace:getComputedStyle(label).whiteSpace} : null,
          title:title ? box(title) : null,
          images:[...entry.querySelectorAll('img')].filter(e => e.getClientRects().length).map(e => {
            const frame = e === thumb ? entry : e.closest('.source-monogram,.social-avatar,.social-image,.picture-preview,.video-preview');
            const b=box(e), f=box(frame);
            return {box:b, frame:f, natural:[e.naturalWidth,e.naturalHeight],
              avatar:e.parentElement === mark, fit:getComputedStyle(e).objectFit,
              within:b.left >= f.left-.1 && b.right <= f.right+.1 &&
                b.top >= f.top-.1 && b.bottom <= f.bottom+.1,
              overlapsTitle:title ? overlaps(b,box(title)) : false};
          }), thumbnailCount:entry.querySelectorAll('.entry-thumbnail').length};
        return result;
      });
    }""", {entry_guid(view, name): name for name in CASES})


def verify(values, width, view):
    for value in values:
        assert value["row"]["left"] >= 0 and value["row"]["right"] <= width + .1, value
        if view in {"article", "notification", "social"}:
            size = 32 if view == "social" else (18 if width < 768 else 20)
            if view == "notification" and value["case"] in {"no-image", "body-only"}:
                assert value["mark"] is None, value
            else:
                assert abs(value["mark"]["width"] - size) < .1, value
                assert abs(value["mark"]["height"] - size) < .1, value
            label = value["label"]
            assert len({round(r["top"], 1) for r in label["rects"]}) == 1, value
            if value["mark"]:
                assert label["box"]["left"] >= value["mark"]["right"] - .1, value
            assert label["box"]["right"] <= value["source"]["right"] + .1, value
            if value["case"] != "long-source":
                assert label["scrollWidth"] <= label["clientWidth"] + 1, value
            elif view != "social":
                assert label["title"] == label["text"], value
        for image in value["images"]:
            assert image["within"] and not image["overlapsTitle"], value
            assert image["natural"][0] > 0, value
            if image["avatar"] or view == "video":
                assert image["fit"] == "cover", value
                for dimension in ("width", "height"):
                    assert abs(image["box"][dimension] - image["frame"][dimension]) < .1, value
    if view in {"article", "notification"}:
        # Compare buttons of equal available text width, excluding wrapper borders.
        heights = {}
        for value in values:
            title, meta, thumb = value["title"], value["meta"], value["thumb"]
            assert meta["bottom"] <= title["top"] and meta["left"] == title["left"], value
            expected = view == "article" and value["case"] in {
                "wide", "portrait", "square", "body-only", "delayed"}
            assert value["thumbnailCount"] == int(expected), value
            if thumb:
                assert (thumb["width"], thumb["height"]) == (
                    (68, 68) if width < 768 else (106, 80)), value
                assert thumb["left"] > title["right"], value
                assert any(image["box"] == thumb and image["fit"] == "cover"
                           for image in value["images"]), value
            heights.setdefault(title["width"], []).append(value["entry"]["height"])
        for group in heights.values():
            assert max(group) - min(group) < .1, (width, view, group)
        if width in {390, 1440}:
            first = values[0]
            assert abs(first["entry"]["width"] / (390 if width == 390 else 1050) - 1) <= .02
            article_x, notice_x = (18, 62) if width == 390 else (344, 407)
            assert abs(first["title"]["x"] - (article_x if view == "article" else notice_x)) <= 8
            if view == "article":
                assert abs(first["title"]["y"] - (198.34 if width == 390 else 297.03)) <= 8


def walk(browser, base, output, width, theme):
    context = browser.new_context(viewport={"width": width, "height": 844 if width < 768 else 900},
                                  color_scheme=theme, service_workers="block")
    pending = install(context, base)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.goto(base + "/reader")
    expect(page.locator("#refresh")).to_be_enabled()
    page.evaluate("document.fonts.ready")
    results = []
    for view in VIEWS:
        select_view(page, view)
        page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
        expect(page.locator("#article-list > [data-entry]")).to_have_count(len(CASES))
        if view in {"article", "notification", "social"}:
            delayed = row(page, view, "delayed")
            delayed.scroll_into_view_if_needed()
            image = delayed.locator(".source-monogram img,.social-avatar img")
            expect(image).to_have_js_property("complete", False)
            before = delayed.bounding_box()
            if view == "article":
                preview = delayed.locator(".entry-thumbnail")
                expect(preview).to_have_js_property("complete", False)
                thumb_before = preview.bounding_box()
            mark_before = delayed.locator(".source-monogram,.social-avatar").bounding_box()
            route = pending.pop(f"/t212/{view}/delayed.png")
            route.fulfill(content_type="image/png", body=png(*SIZES["delayed"]))
            image.evaluate("e=>e.decode()")
            if view == "article":
                preview.evaluate("e=>e.decode()")
                assert preview.bounding_box() == thumb_before
            assert delayed.bounding_box() == before, (view, "row resized after image load")
            assert delayed.locator(".source-monogram,.social-avatar").bounding_box() == mark_before, (
                view, "source image resized its frame")
            broken = row(page, view, "broken").locator(".source-monogram,.social-avatar")
            expect(broken.locator("img")).to_have_count(0)
            expect(broken).not_to_have_text("")
        # Scroll each row into view to exercise lazy content images as well.
        for name in CASES:
            current = row(page, view, name)
            current.scroll_into_view_if_needed()
            current.locator("img:visible").evaluate_all(
                "imgs=>Promise.all(imgs.map(e=>e.decode().catch(()=>{})))")
        page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
        values = measure(page, view)
        verify(values, width, view)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#timeline-scroll").evaluate("e=>e.scrollWidth <= e.clientWidth")
        page.locator("#timeline-scroll").evaluate("e=>e.scrollTop=0")
        page.mouse.move(0, 0)
        if width in {1440, 390}:
            page.screenshot(path=str(output / f"{width}-{theme}-{view}.png"))
            if view in {"article", "notification"}:
                row(page, view, "long-source").screenshot(
                    path=str(output / f"{width}-{theme}-{view}-long-source.png"))
        results.append({"view": view, "rows": values})
    select_view(page, "article")
    row(page, "article", "wide").locator(".entry-thumbnail").click()
    expect(page.locator("#reader-loading")).to_be_hidden()
    origin = page.locator("#article-origin")
    expect(origin).to_contain_text("逛逛GitHub")
    image = origin.locator(".source-monogram img")
    image.evaluate("e=>e.decode()")
    reader_image = image.bounding_box()
    reader_mark = origin.locator(".source-monogram").bounding_box()
    size = 24 if width < 768 else 28
    for dimension in ("width", "height"):
        assert abs(reader_image[dimension] - size) < .1, reader_image
        assert abs(reader_mark[dimension] - size) < .1, reader_mark
    page.locator("#back-to-list").click()
    expect(page.locator("#reader-layer")).not_to_be_visible()
    assert not errors, errors
    context.close()
    return {"width": width, "theme": theme, "views": results,
            "readerSourceImage": reader_image, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    assert urlparse(args.base_url).hostname in {"127.0.0.1", "localhost"}
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT), "Evidence must stay outside git"
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        result = {"chromium": browser.version, "cases": []}
        for width in (1440, 390, 402, 768, 320):
            for theme in ("light", "dark"):
                result["cases"].append(walk(browser, args.base_url, output, width, theme))
                print(f"PASS {width} {theme}: five views, eight image/fallback cases", flush=True)
        browser.close()
    (output / "measurements.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
