"""Check the reader's rendered back arrow and navigation in real Chromium.

Run: ~/agent/browser-venv/bin/python tests/browser_reader_back_arrow.py
Use --base-url to check an isolated fixture server running in staging.
Only temporary fixture configuration/data are used; no upstream requests occur.
"""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def serve(state, host, port):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    settings = Config.model_validate({"workflows": [{
        "id": "reader-fixture", "title": "方向核查", "interval": "1d",
        "sources": [{"url": "https://fixtures.example.org/reader.xml"}],
    }]})
    # Explicit paths isolate the fixture from any staging environment configuration.
    os.environ["RSS_PIPELINE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    workflow = settings.workflows[0]
    Store(Database(state / "_pipeline.sqlite3"), workflow.id).ingest(
        workflow.sources[0].key,
        [Item(
            guid="back-arrow", title="返回列表方向核查",
            link="https://fixtures.example.org/article", published=None,
            content="<p>返回按钮应指向左侧，点击后回到文章列表。</p>",
            summary="", source="Fixture",
        )], {}, [], feed_title="Fixture",
    )
    uvicorn.run(
        create_app(settings, state, fetcher=FixtureFetcher()),
        host=host, port=port, log_level="warning", proxy_headers=True,
    )


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        # The back button belongs to single-pane layouts (desktop uses two panes).
        for width, height in ((1023, 1000), (390, 844)):
            for color_scheme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=color_scheme, has_touch=width == 390,
                    reduced_motion="reduce",
                )
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda msg: errors.append(msg.text)
                        if msg.type == "error" else None)
                page.goto(base + "/reader")
                expect(page.locator(".entry")).to_have_count(1)
                page.locator(".entry").click()
                expect(page.locator("#article-view")).to_be_visible()
                back = page.get_by_role("button", name="返回列表", exact=True)
                expect(back).to_be_visible()
                article_url = page.url
                geometry = back.locator("svg path").evaluate("""path => {
                    const matrix = path.getScreenCTM();
                    const point = length => path.getPointAtLength(length).matrixTransform(matrix);
                    const start = point(0);
                    const tip = point(Math.hypot(5.5, 5.5));
                    const end = point(path.getTotalLength());
                    const svg = path.ownerSVGElement;
                    const rect = svg.getBoundingClientRect();
                    const button = svg.closest('button');
                    return {
                        start: {x: start.x, y: start.y},
                        tip: {x: tip.x, y: tip.y},
                        end: {x: end.x, y: end.y},
                        width: rect.width, height: rect.height,
                        gap: getComputedStyle(button).gap,
                        padding: getComputedStyle(button).padding,
                        transform: getComputedStyle(svg).transform,
                    };
                }""")
                # Compare rendered coordinates, including all ancestor transforms.
                assert geometry["tip"]["x"] < geometry["start"]["x"], geometry
                assert geometry["tip"]["x"] < geometry["end"]["x"], geometry
                assert abs(geometry["tip"]["y"] - geometry["end"]["y"]) < 0.1, geometry
                assert geometry["width"] == geometry["height"] == 16, geometry
                assert geometry["gap"] == "7px", geometry
                assert geometry["padding"] == "0px 10px", geometry
                original = page.get_by_role("link", name="看原文", exact=True)
                expect(original).to_have_attribute("href", "https://fixtures.example.org/article")
                expect(original).to_have_attribute("target", "_blank")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                shot = f"reader-back-{width}-{color_scheme}.png"
                page.screenshot(path=str(artifacts / shot), full_page=True)
                back.click()
                expect(page.locator("#timeline-view")).to_be_visible()
                expect(page.locator("#article-view")).to_be_hidden()
                expect(page.locator(".entry.read")).to_have_count(1)
                # A direct article URL has no in-app history entry: test that fallback too.
                page.goto(article_url)
                expect(page.locator("#article-view")).to_be_visible()
                back.click()
                expect(page.locator("#timeline-view")).to_be_visible()
                assert "#entry=" not in page.url
                assert not errors, errors
                results.append({
                    "viewport": [width, height], "color_scheme": color_scheme,
                    "rendered_arrow_points_left": True, "geometry": geometry,
                    "history_and_direct_link_back_navigation": "passed",
                    "no_horizontal_overflow": True, "console_errors": errors,
                    "screenshot": shot,
                })
                context.close()
        results.append({"chromium": browser.version})
        browser.close()
    output = json.dumps(results, ensure_ascii=False, indent=2)
    (artifacts / "results.json").write_text(output)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path,
                        default=Path.home() / "agent/ux/reader-back-arrow")
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="reader-back-fixture-") as temporary:
            serve(Path(temporary), args.host, args.port)
        return
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.base_url:
        check_browser(args.base_url.rstrip("/"), args.artifacts)
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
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
                raise TimeoutError("Reader fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
