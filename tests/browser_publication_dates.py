"""Publication corrections, offline backfill and reader dates in real Chromium.

Run with ~/agent/browser-venv/bin/python tests/browser_publication_dates.py
--artifacts /path/outside/the/repository. All feeds and state are synthetic.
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
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
INFOQ = "https://fixture.example/infoq.xml"
FUTURE = "https://fixture.example/future.xml?key=fixture-only"
CONTROL = "https://fixture.example/control.xml"


def feed(entries):
    channel = ET.Element("channel")
    ET.SubElement(channel, "title").text = "合成误标时间源"
    for guid, title, published in entries:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "guid", isPermaLink="false").text = guid
        ET.SubElement(item, "title").text = title
        ET.SubElement(item, "link").text = "https://fixture.example/article/" + guid
        ET.SubElement(item, "pubDate").text = format_datetime(published, usegmt=True)
        ET.SubElement(item, "description").text = "用于验证发布时间、排序和相对时间的合成文章。"
    root = ET.Element("rss", version="2.0")
    root.append(channel)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def serve(state, port, artifacts):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import parse_feed
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database

    now = datetime.now(UTC).replace(microsecond=0)
    settings = Config.model_validate(
        {
            "workflows": [
                {
                    "id": "articles-zh",
                    "title": "中文文章 · 合成数据验证",
                    "interval": "1d",
                    "sources": [
                        {
                            "id": "infoq-fixture",
                            "url": INFOQ,
                            "label": "InfoQ（合成误标）",
                            "pubdate_offset_hours": -8,
                        },
                        {"id": "future-fixture", "url": FUTURE, "label": "未来时间兜底（合成）"},
                        {"id": "control", "url": CONTROL, "label": "正常时间（合成）"},
                    ],
                }
            ]
        }
    )
    config = state / "config.json"
    config.write_text(settings.model_dump_json(indent=2))  # JSON is valid YAML.
    os.environ.update(
        {
            "RSS_PIPELINE_CONFIG": str(config),
            "RSS_PIPELINE_EDITABLE_CONFIG": str(config),
            "RSS_PIPELINE_STATE_DIR": str(state),
            "RSS_PIPELINE_ADMIN_TOKEN": "dates-fixture-only",
        }
    )
    path = state / "_pipeline.sqlite3"
    database = Database(path)
    source = settings.workflows[0].sources[0]
    legacy_source = source.model_copy(update={"pubdate_offset_hours": 0})
    old_samples = []
    with closing(database.connect()) as db, db:
        for index in (1, 2, 3):
            raw = now + timedelta(hours=8) - timedelta(days=index)
            (item,) = parse_feed(
                feed(
                    [
                        (
                            f"legacy-{index}",
                            f"旧条目 {index}：误标时间按同一偏移回填",
                            raw,
                        )
                    ]
                ),
                legacy_source,
                INFOQ,
            )
            db.execute(
                "INSERT INTO entries(workflow_id,guid,source_key,item,sort_date,state,plan,full_text) "
                "VALUES('articles-zh',?,?,?,?, 'published','[]',0)",
                (item.guid, source.key, item.model_dump_json(), raw.timestamp()),
            )
            old_samples.append(
                {
                    "guid": item.guid,
                    "before": raw.isoformat(),
                    "expected": (raw - timedelta(hours=8)).isoformat(),
                }
            )

    command = [
        str(ROOT / ".venv/bin/python"),
        "-m",
        "rss_pipeline.backfill_dates",
        "--database",
        str(path),
        "--config",
        str(config),
        "--workflow",
        "articles-zh",
        "--source",
        source.key,
    ]
    for name, options in (("preview", []), ("apply", ["--apply"]), ("repeat", ["--apply"])):
        result = subprocess.run(command + options, check=True, capture_output=True, text=True)
        report = json.loads(result.stdout)
        # Temporary fixture paths are immaterial to the delivered evidence.
        if report["backup"]:
            backup = Path(report["backup"])
            assert backup.stat().st_mode & 0o777 == 0o600
            report["backup"] = backup.name
        assert report["updates"] == (0 if name == "repeat" else 3)
        (artifacts / f"backfill-{name}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2)
        )
    with closing(database.connect()) as db:
        for sample in old_samples:
            payload = json.loads(
                db.execute("SELECT item FROM entries WHERE guid=?", (sample["guid"],)).fetchone()[0]
            )
            sample["after"] = payload["published"]
            assert datetime.fromisoformat(sample["after"]) == datetime.fromisoformat(
                sample["expected"]
            )
    (artifacts / "old-dates.json").write_text(json.dumps(old_samples, ensure_ascii=False, indent=2))

    feeds = {
        INFOQ: feed(
            [
                (
                    "recent-15m",
                    "北京时间误标 GMT：修正后 15 分钟前",
                    now + timedelta(hours=8, minutes=-15),
                ),
                ("recent-50m", "源级偏移：修正后 50 分钟前", now + timedelta(hours=8, minutes=-50)),
                ("recent-2h", "来源日期恢复：修正后 2 小时前", now + timedelta(hours=6)),
            ]
        ),
        FUTURE: feed([("future", "未配置偏移：未来时间钳到抓取时刻", now + timedelta(hours=8))]),
        CONTROL: feed([("normal", "正常来源：原发布时间保持准确", now - timedelta(minutes=90))]),
    }
    (artifacts / "mislabeled-upstream.xml").write_bytes(feeds[INFOQ])

    class FixtureFetcher:
        def __init__(self):
            self.seen = set()

        async def get(self, url, **kwargs):
            if url in self.seen:
                return FetchResponse(304, {}, b"", url)
            self.seen.add(url)
            return FetchResponse(200, {}, feeds[url], url)

    uvicorn.run(
        create_app(settings, state, fetcher=FixtureFetcher()),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        proxy_headers=True,
    )


def check_browser(base, artifacts, state):
    from playwright.sync_api import expect, sync_playwright

    with urlopen(base + "/feeds/articles-zh.xml", timeout=10) as response:
        body = response.read()
    items = ET.fromstring(body).findall("channel/item")
    assert len(items) == 8
    assert b"key=" not in body and b"fixture-only" not in body
    assert all(
        parsedate_to_datetime(item.findtext("pubDate")) <= datetime.now(UTC) for item in items
    )
    (artifacts / "articles-zh.xml").write_bytes(body)
    with closing(sqlite3.connect(state / "_pipeline.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("SELECT item, sort_date, fetched_at FROM entries"):
            published = datetime.fromisoformat(json.loads(row["item"])["published"])
            assert published.timestamp() <= row["fetched_at"] + 300
            assert published.timestamp() == row["sort_date"]
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            context = browser.new_context(
                viewport={"width": width, "height": height}, service_workers="block"
            )
            page = context.new_page()
            errors, external = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on(
                "request",
                lambda req: external.append(req.url) if not req.url.startswith(base) else None,
            )
            page.goto(base + "/reader")
            expect(page.locator(".entry")).to_have_count(8)
            page.locator('.filter-tab[data-feed="articles-zh"]').click()
            rows = page.locator(".entry").evaluate_all("""elements => elements.map(e => ({
              title: e.querySelector('.entry-title').textContent,
              relative: e.querySelector('time').textContent,
              published: e.querySelector('time').dateTime,
            }))""")
            assert rows[0]["relative"] == "刚刚", rows
            assert any(row["relative"].endswith("分钟前") for row in rows)
            assert any(row["relative"].endswith("小时前") for row in rows)
            assert not any("后" in row["relative"] for row in rows)
            assert not errors, errors
            assert not external, external
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            screenshot = f"articles-zh-{width}.png"
            page.screenshot(path=str(artifacts / screenshot), full_page=True)
            results.append(
                {
                    "viewport": [width, height],
                    "rows": rows,
                    "errors": errors,
                    "external_requests": external,
                    "screenshot": screenshot,
                }
            )
            context.close()
        report = {
            "chromium": browser.version,
            "all_dates_at_or_before_fetch_plus_5m": True,
            "sort_dates_match_publication": True,
            "no_ai_calls": True,
            "viewports": results,
        }
        browser.close()
    (artifacts / "browser-results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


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
    with tempfile.TemporaryDirectory(prefix="publication-dates-") as temporary:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (args.artifacts / "server.log").open("w") as log:
            process = subprocess.Popen(
                [
                    str(ROOT / ".venv/bin/python"),
                    __file__,
                    "--serve",
                    "--state-dir",
                    temporary,
                    "--port",
                    str(port),
                    "--artifacts",
                    str(args.artifacts),
                ],
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdout=log,
                stderr=log,
            )
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError((args.artifacts / "server.log").read_text())
                    try:
                        with urlopen(base + "/feeds/articles-zh.xml", timeout=1) as response:
                            if len(ET.fromstring(response.read()).findall("channel/item")) == 8:
                                break
                    except URLError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Fixture app did not become ready")
                check_browser(base, args.artifacts, Path(temporary))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
