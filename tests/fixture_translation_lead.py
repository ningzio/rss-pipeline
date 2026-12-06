"""Verify new and migrated translations over HTTP in isolated staging state.

Run: python tests/fixture_translation_lead.py --output /tmp/translation-lead-evidence
Only fixture fetchers and AI responses are used; no upstream requests are made.
"""

import argparse
import hashlib
import json
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
import uvicorn
from fixture_artifacts import BODY, SUMMARY, TRANSLATION, check, fixture_config

from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.items import Artifact, Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, Store


class UnchangedFetcher:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


class UnusedAI:
    def __getattr__(self, name):
        raise AssertionError(f"Migration must not call AI: {name}")


@contextmanager
def serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=True))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise TimeoutError("fixture server did not start")
                time.sleep(0.02)
            with httpx.Client(
                base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", trust_env=False,
            ) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise TimeoutError("fixture server did not stop")


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            "item": json.loads(db.execute("SELECT item FROM entries").fetchone()[0]),
            "audit": json.loads(db.execute("SELECT artifacts FROM action_runs").fetchone()[0]),
        }


def check_migration(output, state):
    settings = fixture_config()
    workflow = settings.workflows[0]
    path = state / "_pipeline.sqlite3"
    store = Store(Database(path), workflow.id)
    item = Item(
        guid="legacy-fixture", title="旧条目", link="https://fixtures.example.net/legacy",
        published=None, content=BODY, summary="Source excerpt.", source="Fixture source",
        artifacts=[
            Artifact(kind="summary", position="lead", format="text", body=SUMMARY,
                     action="ai_summary", action_index=0),
            Artifact(kind="translation", position="trail", format="html", body=TRANSLATION,
                     action="ai_translate", action_index=1),
        ],
    )
    store.ingest(workflow.sources[0].key, [item], {}, [], feed_title="Fixture source")
    with closing(store.database.connect()) as db, db:
        db.execute(
            "INSERT INTO action_runs(entry_id,action_index,action,outcome,metadata,artifacts,"
            "created_at) VALUES(1,1,'ai_translate','completed','{}',?,1)",
            (json.dumps([item.artifacts[1].model_dump()]),),
        )
    before = snapshot(path)
    backup = path.with_name(path.name + ".pre-translation-lead.bak")
    assert not backup.exists()
    expected = (
        "<p><strong>AI 摘要</strong></p><p>要点：保留 &lt;原文&gt; &amp; 事实。</p><hr>"
        "<p><strong>AI 翻译</strong></p>" + TRANSLATION
        + "<hr><p><strong>原文</strong></p>" + BODY
    )
    boots = []
    for boot in range(2):
        # Only app startup opens Database here: fixtures are never manually migrated.
        app = create_app(settings, state, fetcher=UnchangedFetcher(), ai=UnusedAI())
        with serve(app) as client:
            response = client.get("/feeds/fixture-artifacts.xml")
            response.raise_for_status()
            (entry,) = ET.fromstring(response.content).findall("channel/item")
            assert entry.findtext("description") == expected
            assert entry.findtext(f"{{{CONTENT_NS}}}encoded") == expected
        current = snapshot(path)
        assert current["item"]["content"] == before["item"]["content"]
        assert current["item"]["summary"] == before["item"]["summary"]
        assert [a["position"] for a in current["item"]["artifacts"]] == ["lead", "lead"]
        assert current["audit"][0]["position"] == "lead"
        assert backup.stat().st_mode & 0o777 == 0o600
        assert snapshot(backup) == before
        fingerprint = hashlib.sha256(backup.read_bytes()).hexdigest()
        boots.append({
            "startup": boot + 1, "feed_status": response.status_code,
            "positions": [a["position"] for a in current["item"]["artifacts"]],
            "backup_mode": oct(backup.stat().st_mode & 0o777),
            "backup_sha256": fingerprint, "backup_mtime_ns": backup.stat().st_mtime_ns,
        })
        if boot == 0:
            first = current
        else:
            assert current == first
            assert boots[0]["backup_sha256"] == fingerprint
            assert boots[0]["backup_mtime_ns"] == boots[1]["backup_mtime_ns"]
        output.mkdir(parents=True, exist_ok=True)
        (output / f"startup-{boot + 1}-feed.xml").write_bytes(response.content)
    (output / "description.html").write_text(expected)
    (output / "evidence.json").write_text(json.dumps({
        "result": "passed", "before": before, "after": current,
        "startups": boots, "ai_calls": 0,
    }, ensure_ascii=False, indent=2))
    print(json.dumps({
        "migration": "passed", "startups": boots, "ai_calls": 0,
        "description": expected, "output": str(output),
    }, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/translation-lead-evidence"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="translation-lead-fixture-") as directory:
        state = Path(directory)
        check(args.output / "new-items", state / "new-items")
        check_migration(args.output / "migration", state / "migration")


if __name__ == "__main__":
    main()
