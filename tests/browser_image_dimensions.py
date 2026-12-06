"""Hold real image requests and check reader layout before/after they finish.

Run: ~/agent/browser-venv/bin/python tests/browser_image_dimensions.py
The .venv fixture server runs real feed parsing, full_text and translation with
local fetch/AI fixtures. Config and SQLite live only in a temporary directory.
"""

import argparse
import asyncio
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
MODES = ("original", "replace", "bilingual")


def serve(state, host, port):
    import uvicorn
    from fastapi.responses import FileResponse
    from test_image_dimensions import Images, article_html, source_feed
    from test_pipeline import TECH, config

    from rss_pipeline.app import create_app
    from rss_pipeline.items import parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.poller import Poller
    from rss_pipeline.store import Database, Store

    base = f"http://{host}:{port}"
    photo = f'<img src="{base}/fixtures/photo.jpg" alt="Mountain" width="1200" height="800">'
    avatar = f'<img src="{base}/fixtures/avatar.png" alt="Avatar" width="64" height="64">'
    images = f"<figure>{photo}</figure><p>After the photo.</p>{avatar}"

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            if url.startswith(base + "/articles/"):
                return FetchResponse(200, {"content-type": "text/html"}, article_html(images), url)
            return FetchResponse(304, {}, b"", url)

    class FixtureAI:
        async def translate(self, model, source, language):
            return source.replace("Read the guide", "阅读指南")

    os.environ["RSS_PIPELINE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "image-dimensions-fixture-only"
    settings = config(TECH)
    workflows = []
    database = Database(state / "_pipeline.sqlite3")
    fetcher, ai = FixtureFetcher(), FixtureAI()
    for mode in MODES:
        steps = [] if mode == "original" else [
            {"type": "full_text"},
            {"type": "ai_translate", "ai_config": {"provider": "chat", "model": "gpt-6.1-sol"},
             "params": {"mode": mode}},
        ]
        workflow = config(TECH, actions=steps).workflows[0]
        workflow.id = mode
        workflow.title = mode
        workflow.token_env = None
        workflow.interval = "1d"
        workflow.sources[0].full_text = True
        store = Store(database, workflow.id)
        source = workflow.sources[0]
        source.label = "Image fixture"
        if steps:
            store.ingest(source.key, [], {}, workflow.actions)
        entries = parse_feed(source_feed(
            "<p>Read the guide.</p>" + images + "<p>After the avatar.</p>",
            base + "/articles/" + mode,
        ), source, TECH)
        store.ingest(source.key, entries, {}, workflow.actions, full_text=True)
        asyncio.run(Poller(
            workflow, store, fetcher, ai, {p.id: p for p in settings.ai.providers},
        ).run_once())
        (published,) = store.latest(10)
        assert Images(published.content).images[0]["width"] == "1200"
        if steps:
            assert "Mountain photography" in published.content
        workflows.append(workflow)
    settings.workflows = workflows
    app = create_app(settings, state, fetcher=fetcher, ai=ai)

    @app.get("/fixtures/photo.jpg")
    async def mountain():
        return FileResponse(ROOT / "tests/fixtures/reader-mountain.jpg")

    @app.get("/fixtures/avatar.png")
    async def small_image():
        return FileResponse(ROOT / "rss_pipeline/reader_assets/icon-180.png")

    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=True)


def measure(page):
    return page.locator("#article-content").evaluate("""content => {
        const root = content.getBoundingClientRect();
        const geometry = e => {
            const r = e.getBoundingClientRect();
            return { x: r.x - root.x, y: r.y - root.y, width: r.width, height: r.height };
        };
        return {
            images: Array.from(content.querySelectorAll('img'), img => ({
                ...geometry(img), src: new URL(img.src).pathname,
                declaredWidth: img.getAttribute('width'), declaredHeight: img.getAttribute('height'),
                naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight,
                complete: img.complete, loading: img.loading,
            })),
            paragraphs: Array.from(content.querySelectorAll('p'), geometry),
            x: root.x, y: root.y, height: root.height,
        };
    }""")


def check_browser(base, artifacts):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            for theme in ("light", "dark"):
                for mode in MODES:
                    context = browser.new_context(
                        viewport={"width": width, "height": height}, color_scheme=theme,
                        service_workers="block", reduced_motion="reduce",
                    )
                    page = context.new_page()
                    errors, pending = [], []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on("console", lambda msg: errors.append(msg.text)
                            if msg.type == "error" else None)
                    def hold_image(route):
                        assert route.request.url.startswith(base + "/fixtures/")
                        pending.append(route)

                    page.route("**/fixtures/*", hold_image)
                    page.goto(base + "/reader")
                    expect(page.locator(".entry")).to_have_count(3)
                    page.locator(f'[data-feed="{mode}"]').click()
                    expect(page.locator(".entry")).to_have_count(1)
                    page.locator(".entry").click()
                    images = page.locator("#article-content img")
                    expect(images).to_have_count(4 if mode == "bilingual" else 2)
                    images.first.scroll_into_view_if_needed()
                    page.evaluate("document.fonts.ready")
                    # Keep the HTTP requests pending long enough to capture a
                    # real undecoded placeholder, independent of image cache.
                    page.wait_for_timeout(1000)
                    scroll = page.evaluate("""() => ({
                        x: scrollX, y: scrollY,
                        article: document.querySelector('#article-view').scrollTop,
                    })""")
                    before = measure(page)
                    assert pending
                    for image in before["images"]:
                        assert not image["complete"] and image["naturalWidth"] == 0, image
                        assert image["loading"] == "lazy"
                        expected_ratio = 1.5 if image["src"].endswith(".jpg") else 1
                        assert image["height"] > 0, image
                        assert abs(image["width"] / image["height"] - expected_ratio) < 0.001
                    label = f"T-16-{mode}-{width}-{theme}"
                    capture = theme == ("dark" if mode == "replace" else "light")
                    if capture:
                        page.screenshot(path=str(artifacts / f"{label}-pending.png"))
                    for route in list(pending):
                        route.continue_()
                    page.unroute("**/fixtures/*")
                    for image in images.all():
                        image.scroll_into_view_if_needed()
                    page.wait_for_function("""() => Array.from(
                        document.querySelectorAll('#article-content img')
                    ).every(img => img.complete && img.naturalWidth > 0)""")
                    page.evaluate("""position => {
                        window.scrollTo(position.x, position.y);
                        document.querySelector('#article-view').scrollTop = position.article;
                    }""", scroll)
                    after = measure(page)
                    for previous, loaded in zip(before["images"], after["images"], strict=True):
                        assert loaded["declaredWidth"] == previous["declaredWidth"]
                        assert loaded["declaredHeight"] == previous["declaredHeight"]
                        if loaded["src"].endswith(".jpg"):
                            assert (loaded["naturalWidth"], loaded["naturalHeight"]) == (1200, 800)
                        else:
                            assert loaded["width"] == loaded["height"] == 64
                            assert (loaded["naturalWidth"], loaded["naturalHeight"]) == (180, 180)
                        ratio = loaded["naturalWidth"] / loaded["naturalHeight"]
                        assert abs(loaded["width"] / loaded["height"] - ratio) < 0.001
                        for key in ("x", "y", "width", "height"):
                            assert abs(previous[key] - loaded[key]) < 0.1, (previous, loaded)
                    assert abs(before["height"] - after["height"]) < 0.1
                    assert abs(before["x"] - after["x"]) < 0.1
                    assert abs(before["y"] - after["y"]) < 0.1
                    for previous, loaded in zip(before["paragraphs"], after["paragraphs"], strict=True):
                        assert abs(previous["y"] - loaded["y"]) < 0.1, (previous, loaded)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    if capture:
                        page.screenshot(path=str(artifacts / f"{label}-loaded.png"))
                    assert not errors, errors
                    results.append({
                        "viewport": [width, height], "theme": theme, "pipeline": mode,
                        "pending_requests": len(pending), "delay_ms": 1000,
                        "before": before, "after": after, "console_errors": errors,
                    })
                    context.close()
        output = {"chromium": browser.version, "cases": results}
        browser.close()
    (artifacts / "T-16-image-dimensions.json").write_text(json.dumps(output, indent=2))
    print(f"Passed {len(results)} Chromium cases; image and paragraph geometry stayed unchanged.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--artifacts", type=Path, default=Path("/tmp/T-16-image-dimensions"))
    args = parser.parse_args()
    if args.serve:
        with tempfile.TemporaryDirectory(prefix="T-16-images-") as temporary:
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
                raise TimeoutError("Image fixture did not start")
            check_browser(base, args.artifacts)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
