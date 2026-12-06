"""Check title normalization and body labels in Chromium with isolated fixtures.

Run with ~/agent/browser-venv/bin/python; use --phase before for baseline evidence.
--serve can also run the fixture in the staging container, without its config/data.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
POST = (
    "阅读信息流时，标题应该帮助我们找到值得停留的内容。"
    "今天试着把一条长推文完整地放进阅读器，观察手机上的标题、摘要、翻译和原文如何衔接。"
    "正文应保留每一个字，链接、段落和图片也应该保持完整。"
)
BODY = f'<p>{POST}</p><p>完整正文的最后一句。</p><a href="https://example.org/guide">阅读指南</a>'
LONG_ARTICLE_TITLE = "普通文章的独立长标题：" + "关于信息组织与长期阅读的研究" * 8


def serve(state, host, port):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Artifact, parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({"workflows": [{
        "id": "reading-content", "title": "阅读体验", "interval": "1d", "keep_latest": 20,
        "sources": [{"url": "https://fixtures.example.org/twitter/user/reader"}],
    }]})
    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "reading-content-fixture-only"
    workflow = settings.workflows[0]
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    for guid, title, body in (
        ("post", POST, BODY),
        ("article", LONG_ARTICLE_TITLE, "<p>正文从独立的导语开始，与标题不同。</p>"),
        ("plain", "没有 artifacts 的文章", "<p>这篇文章保持原来的呈现方式。</p>"),
        ("empty", "只有 AI 摘要，没有正文", ""),
        ("trail", "只有末尾摘要", "<p>直接开始的正文。</p>"),
        ("fallback", "正文使用来源摘要", "<p>摘要兜底的完整原文。</p>"),
    ):
        entry = ET.SubElement(channel, "item")
        for name, value in (
            ("guid", guid), ("title", title), ("description", body),
            ("link", f"https://example.org/{guid}"),
        ):
            ET.SubElement(entry, name).text = value
    items = parse_feed(ET.tostring(rss), workflow.sources[0], str(workflow.sources[0].url))
    for index, item in enumerate(items):
        item.guid = ("post", "article", "plain", "empty", "trail", "fallback")[index]
        item.published = datetime(2026, 12, 6, 12 - index, tzinfo=UTC)
        if item.guid in {"post", "empty", "fallback"}:
            item.artifacts = [Artifact(
                kind="summary", position="lead", format="text",
                body="标题应便于扫读；正文完整保留，摘要、译文和原文各有标识。",
                action="ai_summary", action_index=0,
            )]
        if item.guid == "post":
            item.artifacts.append(Artifact(
                kind="translation", position="lead", format="html",
                body="<p>A readable title, a complete body, and clear section labels.</p>",
                action="ai_translate", action_index=1,
            ))
        if item.guid == "trail":
            item.artifacts = [Artifact(
                kind="summary", position="trail", format="text", body="末尾摘要。",
                action="ai_summary", action_index=0,
            )]
        if item.guid == "fallback":
            item.content = ""
    Store(Database(state / "_pipeline.sqlite3"), workflow.id).ingest(
        workflow.sources[0].key, items, {}, [], feed_title="X 阅读实验室",
    )
    uvicorn.run(create_app(settings, state, fetcher=FixtureFetcher()),
                host=host, port=port, proxy_headers=True, log_level="warning")


def check_browser(base, output, phase):
    from playwright.sync_api import expect, sync_playwright

    with urlopen(base + "/feeds/reading-content.xml") as response:
        feed = response.read()
    (output / "feed.xml").write_bytes(feed)
    entries = {
        entry.findtext("guid"): entry
        for entry in ET.fromstring(feed).findall("channel/item")
    }
    post = entries["post"]
    title = post.findtext("title")
    html = post.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
    assert post.findtext("description") == html
    assert f"<p>{POST}</p><p>完整正文的最后一句。</p>" in html
    assert entries["article"].findtext("title") == LONG_ARTICLE_TITLE
    assert ("<p><strong>原文</strong></p>" in html) == (phase == "after")
    assert (title == POST) == (phase == "before")
    if phase == "after":
        assert title == "阅读信息流时，标题应该帮助我们找到值得停留的内容。…"
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (390, 1440):
            context = browser.new_context(
                viewport={"width": width, "height": 1000}, color_scheme="light",
                reduced_motion="reduce", timezone_id="Asia/Shanghai",
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            page.goto(base + "/reader")
            expect(page.locator(".entry")).to_have_count(6)
            rows = page.locator(".entry")
            expect(rows.first.locator(".entry-title")).to_have_text(title)
            page.screenshot(path=str(output / f"reader-{width}-list.png"))
            rows.first.click()
            expect(page.locator("#article-title")).to_have_text(title)
            content = page.locator("#article-content")
            expected_labels = ["AI 摘要", "AI 翻译"]
            if phase == "after":
                expected_labels.append("原文")
            expect(content.locator("strong")).to_have_text(expected_labels)
            expect(content).to_contain_text(POST)
            expect(content).to_contain_text("完整正文的最后一句。")
            expect(content.get_by_role("link", name="阅读指南")).to_have_attribute(
                "href", "https://example.org/guide",
            )
            if phase == "after":
                styles = content.locator("strong").evaluate_all("""els => els.map(el => {
                    const s = getComputedStyle(el);
                    return [s.fontSize, s.fontWeight, s.color, el.parentElement.tagName];
                })""")
                assert all(style == styles[0] for style in styles)
            page.screenshot(path=str(output / f"reader-{width}-article.png"))
            for index, labels in ((1, []), (2, []), (3, ["AI 摘要"]),
                                  (4, ["AI 摘要"]),
                                  (5, ["AI 摘要", "原文"] if phase == "after" else ["AI 摘要"])):
                if width < 1024:
                    page.locator("#back-to-list").click()
                rows.nth(index).click()
                expect(content.locator("strong")).to_have_text(labels)
                if index == 1:
                    expect(page.locator("#article-title")).to_have_text(LONG_ARTICLE_TITLE)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            results.append({"width": width, "console_errors": errors, "title": title,
                            "body_preserved": True, "labels": expected_labels})
            context.close()
        results.append({"chromium": browser.version, "phase": phase})
        browser.close()
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--phase", choices=("before", "after"), default="after")
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/T-19/local-after")
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reading-content-fixture-") as temporary:
            serve(Path(temporary), args.host, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts, args.phase)
        return
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with (args.artifacts / "server.log").open("w") as log:
        process = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), __file__, "--serve", "--port", str(port)],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError((args.artifacts / "server.log").read_text())
                try:
                    with urlopen(base + "/healthz", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("Reading fixture did not start")
            check_browser(base, args.artifacts, args.phase)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
