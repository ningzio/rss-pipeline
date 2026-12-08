"""Undated RSSHub-shaped entries in Chromium, using isolated staging fixtures.

Run with ~/agent/browser-venv/bin/python tests/browser_undated_entries.py
--artifacts /path/outside/the/repository. All 50 videos and the dated control
are synthetic, pre-existing SQLite entries; upstream polls return only 304.
"""

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
FIRST_FETCH = datetime(2026, 12, 5, 10, 15, 30, tzinfo=UTC)
REAL_DATE = datetime(2026, 12, 4, 8, 30, 12, tzinfo=UTC)
DC_NS = "http://purl.org/dc/elements/1.1/"


def weekly_feed():
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "哔哩哔哩 每周必看（合成夹具）"
    for index in range(1, 51):
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"合成视频 {index:02d} · 2026第402期 11.27 - 12.03"
        ET.SubElement(item, "description").text = "与每周必看相同字段结构的无日期视频。"
        link = f"https://fixtures.example.org/video/weekly-{index:02d}"
        ET.SubElement(item, "link").text = link
        ET.SubElement(item, "guid").text = link
        ET.SubElement(item, f"{{{DC_NS}}}creator").text = "夹具作者"
        ET.SubElement(
            item, "enclosure", url=link + ".mp4", type="video/mp4", length="0"
        )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def entry_rows(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM entries ORDER BY id")]


def serve(state, port, artifacts):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Item, parse_source_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    settings = Config.model_validate({
        "workflows": [
            {"id": "weekly", "title": "B站每周必看（合成夹具）", "view": "video",
             "interval": "1d", "keep_latest": 50,
             "sources": [{"id": "weekly", "label": "B站每周必看（合成夹具）",
                          "url": "https://fixtures.example.org/bilibili/weekly", "view": "video"}]},
            {"id": "dated-control", "title": "正常日期对照源", "interval": "1h",
             "sources": [{"id": "control", "url": "https://fixtures.example.org/dated.xml",
                          "label": "正常日期"}]},
        ],
        "subscriptions": [
            {"id": "weekly", "workflow_id": "weekly", "title": "B站每周必看（合成夹具）",
             "view": "video", "kind": "aggregation"},
            {"id": "dated-control", "workflow_id": "dated-control", "title": "正常日期对照源",
             "view": "article", "kind": "aggregation"},
        ],
    })
    config_path = state / "fixture.json"
    config_path.write_text(settings.model_dump_json(indent=2))
    os.environ.update({
        "RSS_PIPELINE_CONFIG": str(config_path),
        "RSS_PIPELINE_EDITABLE_CONFIG": str(config_path),
        "RSS_PIPELINE_CONFIG_BACKEND": "db",
        "RSS_PIPELINE_STATE_DIR": str(state),
        "RSS_PIPELINE_ADMIN_TOKEN": "undated-fixture-only",
    })
    database = Database(state / "_pipeline.sqlite3")
    workflow = settings.workflows[0]
    source = workflow.sources[0]
    upstream = weekly_feed()
    parsed = parse_source_feed(upstream, source, str(source.url))
    assert len(parsed.items) == 50 and all(item.published is None for item in parsed.items)
    Store(database, workflow.id).ingest(
        source.key, parsed.items, {}, [], fetched_at=FIRST_FETCH, feed_title=parsed.title
    )
    control = settings.workflows[1]
    Store(database, control.id).ingest(
        control.sources[0].key,
        [Item(guid="dated-fixture", title="保留真实日期",
              link="https://fixtures.example.org/article", published=REAL_DATE,
              content="<p>有真实 pubDate 的正文。</p>", summary="真实日期对照", source="正常日期")],
        {}, [], fetched_at=FIRST_FETCH, feed_title="正常日期",
    )
    (artifacts / "weekly-upstream.xml").write_bytes(upstream)
    (artifacts / "entries-before.json").write_text(json.dumps(
        entry_rows(database.path), ensure_ascii=False, indent=2
    ))

    class NotModified:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    uvicorn.run(create_app(settings, state, fetcher=NotModified()),
                host="127.0.0.1", port=port, log_level="warning", proxy_headers=True)


def check_browser(base, state, artifacts):
    from playwright.sync_api import expect, sync_playwright

    with urlopen(base + "/feeds/weekly.xml", timeout=10) as response:
        body, etag = response.read(), response.headers["ETag"]
    items = ET.fromstring(body).findall("channel/item")
    assert len(items) == 50
    assert all(item.findtext("pubDate") == format_datetime(FIRST_FETCH, usegmt=True) for item in items)
    (artifacts / "weekly-output.xml").write_bytes(body)
    with urlopen(base + "/feeds/dated-control.xml", timeout=10) as response:
        control_body = response.read()
    assert ET.fromstring(control_body).findtext("channel/item/pubDate") == format_datetime(
        REAL_DATE, usegmt=True
    )
    (artifacts / "dated-control-http.xml").write_bytes(control_body)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height}, service_workers="block", timezone_id="UTC"
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto(base + "/reader")
            expect(page.locator(".entry")).to_have_count(1)
            nav = "#view-rail" if width >= 768 else "#view-bottom"
            page.locator(nav + ' [data-view="video"]').click()
            expect(page.locator(".entry")).to_have_count(50)
            rows = page.locator(".entry").evaluate_all("""elements => elements.map(e => ({
                title: e.querySelector('.entry-title').textContent,
                relative: e.querySelector('time').textContent,
                exact: e.querySelector('time').title,
                published: e.querySelector('time').dateTime,
            }))""")
            assert all(row["relative"] != "时间未知" for row in rows), rows
            assert all(row["exact"] == "2026年12月5日 10:15:30" for row in rows), rows
            assert all(row["published"] == FIRST_FETCH.isoformat().replace("+00:00", ".000Z")
                       for row in rows), rows
            assert [row["title"] for row in rows] == [item.findtext("title") for item in items]
            assert page.get_by_text("时间未知", exact=True).count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            screenshot = f"weekly-video-{width}.png"
            page.screenshot(path=str(artifacts / screenshot), full_page=True)
            page.locator(".entry").first.click()
            expect(page.locator("#article-date")).to_have_attribute(
                "datetime", "2026-12-05T10:15:30.000Z"
            )
            expect(page.locator("#article-date")).to_have_text("2026年12月5日 10:15:30")
            page.reload()
            expect(page.locator("#article-date")).to_have_attribute(
                "datetime", "2026-12-05T10:15:30.000Z"
            )
            expect(page.locator("#article-date")).to_have_text("2026年12月5日 10:15:30")
            assert not errors, errors
            results.append({"viewport": [width, height], "rows": rows, "errors": errors,
                            "screenshot": screenshot})
            context.close()
        version = browser.version
        browser.close()
    with urlopen(base + "/feeds/weekly.xml", timeout=10) as response:
        assert (response.read(), response.headers["ETag"]) == (body, etag)
    before = json.loads((artifacts / "entries-before.json").read_text())
    after = entry_rows(state / "_pipeline.sqlite3")
    assert after == before
    undated = [row for row in after if row["workflow_id"] == "weekly"]
    assert len(undated) == 50
    assert all(json.loads(row["item"])["published"] is None for row in undated)
    assert all(row["sort_date"] == row["fetched_at"] == FIRST_FETCH.timestamp() for row in undated)
    report = {"chromium": version, "fixture": "50 synthetic RSSHub bilibili/weekly-shaped entries",
              "all_50_pubdates_match_first_fetch": True, "sort_dates_match_pubdates": True,
              "storage_unchanged": True, "upstream_responses": "304 only",
              "repeat_feed_and_etag_unchanged": True, "viewports": results}
    (artifacts / "browser-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({key: value for key, value in report.items() if key != "viewports"},
                     ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    if args.serve:
        serve(args.state_dir, args.port, args.artifacts)
        return
    with tempfile.TemporaryDirectory(prefix="undated-entries-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen(
                [str(ROOT / ".venv/bin/python"), __file__, "--serve", "--state-dir", temporary,
                 "--port", str(port), "--artifacts", str(args.artifacts)],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=log,
            )
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError((args.artifacts / "server.log").read_text())
                    try:
                        with urlopen(base + "/feeds/weekly.xml", timeout=1) as response:
                            if len(ET.fromstring(response.read()).findall("channel/item")) == 50:
                                break
                    except URLError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Fixture app did not become ready")
                check_browser(base, Path(temporary), args.artifacts)
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
