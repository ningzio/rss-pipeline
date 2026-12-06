import asyncio
import json
import sqlite3
from contextlib import closing
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_actions import actions
from test_pipeline import TECH, SourceResponses, UnusedAI, config, rss

from rss_pipeline.app import create_app
from rss_pipeline.items import parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import RUN_RETENTION, Database, Store

AUTH = {"Authorization": "Bearer fixture-admin-token"}


def mixed_run(tmp_path):
    settings = config(TECH, actions=[actions()[0], actions()[2]])
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)
    fetch = SourceResponses(
        **{
            TECH: [
                (
                    200,
                    {},
                    rss(
                        ("1", "Filtered promotion"),
                        ("2", "Summary failure"),
                        ("3", "Good article"),
                    ),
                )
            ]
        }
    )

    class AI:
        async def decide(self, model, article, criteria):
            self.title = article["title"]
            return 0.96 if self.title == "Filtered promotion" else 0.1

        async def summarize(self, model, content, lang):
            if self.title == "Summary failure":
                raise TimeoutError("private-key-and-url-must-not-be-stored")
            return "Fixture summary"

    poller = Poller(workflow, store, fetch, AI(), {p.id: p for p in settings.ai.providers})
    asyncio.run(poller.run_once(scheduled_at=1234))
    return settings, store


def test_three_new_one_filtered_one_failed_and_all_actions_belong_to_run(tmp_path):
    _, store = mixed_run(tmp_path)
    (run,) = store.runs()["runs"]
    assert str(UUID(run["run_id"])) == run["run_id"]
    assert run["scheduled_at"] == 1234
    assert run["started_at"] <= run["finished_at"]
    assert (run["new_count"], run["filtered_count"], run["action_failed_count"]) == (3, 1, 1)
    assert run["status"] == "partial"
    assert run["sources"] == [
        {
            "source_key": config(TECH).workflows[0].sources[0].key,
            "http_status": 200,
            "item_count": 3,
        }
    ]
    detail = store.run_detail(run["run_id"])
    items = {item["title"]: item for item in detail["items"]}
    assert len(items) == 3
    assert all(item["link"].startswith("https://") for item in items.values())
    filtered = items["Filtered promotion"]
    assert filtered["state"] == "dropped"
    assert len(filtered["actions"]) == 1
    assert filtered["actions"][0]["outcome"] == "dropped"
    assert filtered["actions"][0]["metadata"]["probability"] == 0.96
    assert filtered["actions"][0]["metadata"]["threshold"] == 0.85
    failed = items["Summary failure"]["actions"][1]
    assert failed["action_index"] == 1
    assert failed["outcome"] == "failed"
    assert failed["metadata"]["error"] == "TimeoutError"
    assert "private-key" not in json.dumps(detail)
    assert {item.title for item in store.latest(10)} == {"Good article", "Summary failure"}
    with closing(store.database.connect()) as db:
        rows = db.execute("SELECT run_id,created_at FROM action_runs").fetchall()
    assert len(rows) == 5
    assert all(row["run_id"] == run["run_id"] and row["created_at"] > 0 for row in rows)


def test_run_is_durable_before_fetch_and_first_fetch_still_bypasses_actions(tmp_path):
    workflow = config(TECH, actions=[actions()[0]]).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)

    class Fetcher:
        async def get(self, url, **kwargs):
            (run,) = store.runs()["runs"]
            assert run["status"] == "running"
            assert run["finished_at"] is None
            from rss_pipeline.network import FetchResponse

            return FetchResponse(200, {}, rss(("old", "Existing article")), url)

    asyncio.run(Poller(workflow, store, Fetcher(), UnusedAI()).run_once())
    (run,) = store.runs()["runs"]
    assert run["new_count"] == 1
    assert run["status"] == "ok"
    assert store.run_detail(run["run_id"])["items"][0]["actions"] == []
    assert store.latest(1)[0].title == "Existing article"


@pytest.mark.parametrize(
    "replies,status",
    [
        ([(503, {}, b"")], "error"),
        ([OSError("private-url")], "error"),
        ([(200, {}, b"invalid")], "error"),
        ([(304, {}, b"")], "ok"),
    ],
)
def test_source_results_and_status_are_recorded(tmp_path, replies, status):
    workflow = config(TECH).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{TECH: replies})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    run = store.runs()["runs"][0]
    assert run["status"] == status
    assert "private-url" not in json.dumps(run)
    assert len(run["sources"]) == 1


def test_partial_sources_and_fatal_cycle_error_do_not_drop_history(tmp_path, monkeypatch):
    other = "https://example.net/other.xml"
    workflow = config(TECH, other).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")], other: [(502, {}, b"")]})
    poller = Poller(workflow, store, fetcher, UnusedAI())
    asyncio.run(poller.run_once())
    assert store.runs()["runs"][0]["status"] == "partial"

    def fail():
        raise RuntimeError("sensitive-url")

    monkeypatch.setattr(store, "pending", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(poller.run_once())
    run = store.runs()["runs"][0]
    assert run["status"] == "error"
    assert run["error"] == "RuntimeError"
    assert run["finished_at"]


def test_admin_run_api_auth_pagination_isolation_and_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-admin-token")
    settings, seeded_store = mixed_run(tmp_path)
    second = settings.workflows[0].model_copy(update={"id": "other"})
    settings.workflows.append(second)
    # The app uses its own fixed database path; put the fixture there via backup.
    with closing(seeded_store.database.connect()) as source:
        with closing(sqlite3.connect(tmp_path / "_pipeline.sqlite3")) as target:
            source.backup(target)
    fetcher = SourceResponses(**{TECH: [(304, {}, b""), (304, {}, b"")]})
    path = "/admin/api/workflows/tech/runs"
    with TestClient(create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())) as client:
        # Drain startup before checking pagination.
        client.portal.call(client.app.state.scheduler.drain, list(client.app.state.tasks.values()))
        assert client.get(path).status_code == 401
        reply = client.get(path + "?limit=1&offset=1", headers=AUTH)
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        assert reply.json()["total"] == 2
        run = reply.json()["runs"][0]
        assert run["new_count"] == 3
        detail = client.get(path + "/" + run["run_id"], headers=AUTH).json()
        assert len(detail["items"]) == 3
        assert sum(len(item["actions"]) for item in detail["items"]) == 5
        assert client.get(path + "?offset=100", headers=AUTH).json()["runs"] == []
        for query in ("?limit=0", "?limit=101", "?offset=-1"):
            assert client.get(path + query, headers=AUTH).status_code == 422
        for url in (
            path + "/missing",
            "/admin/api/workflows/missing/runs",
            "/admin/api/workflows/other/runs/" + run["run_id"],
        ):
            assert client.get(url, headers=AUTH).status_code == 404


def test_legacy_migration_is_idempotent_preserves_data_and_secures_backup(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    store = Store(Database(path), "tech")
    source = config(TECH).workflows[0].sources[0]
    store.ingest(source.key, parse_feed(rss(("old", "Old article")), source, TECH), {}, [])
    queued = parse_feed(rss(("queued", "Queued article")), source, TECH)
    plan = config(TECH, actions=[{"type": "full_text"}]).workflows[0].actions
    store.ingest(source.key, queued, {"etag": "legacy-v2"}, plan)
    with closing(store.database.connect()) as db, db:
        db.executescript("""
            DROP TABLE action_runs;
            CREATE TABLE action_runs (
                entry_id INTEGER NOT NULL REFERENCES entries(id),
                action_index INTEGER NOT NULL, action TEXT NOT NULL,
                outcome TEXT NOT NULL, metadata TEXT NOT NULL,
                PRIMARY KEY(entry_id,action_index)
            );
            INSERT INTO action_runs VALUES(1,0,'ai_filter','completed','{"probability":0.1}');
        """)
    Database(path)
    backup = path.with_name(path.name + ".pre-runs.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    original_backup = backup.read_bytes()
    Database(path)
    assert backup.read_bytes() == original_backup
    with closing(store.database.connect()) as db:
        row = db.execute("SELECT * FROM action_runs").fetchone()
        assert row["entry_id"] == 1
        assert row["run_id"] is None
        assert row["created_at"] > 0
        assert json.loads(row["metadata"]) == {"probability": 0.1}
        assert json.loads(row["artifacts"]) == []
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert store.latest(1)[0].title == "Old article"
    assert store.validators(source.key) == {"If-None-Match": "legacy-v2"}
    assert store.pending()[0].plan == plan
    assert store.pending()[0].next_action == 0
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    asyncio.run(Poller(config(TECH).workflows[0], store, fetcher, UnusedAI()).run_once())
    assert not store.pending()
    assert store.runs()["total"] == 1
    detail = store.run_detail(store.runs()["runs"][0]["run_id"])
    assert detail["items"][0]["title"] == "Queued article"
    assert detail["items"][0]["actions"][0]["outcome"] == "completed"


def test_retention_cascades_actions_and_details_but_preserves_deduplication(tmp_path):
    store = Store(Database(tmp_path / "fixture.sqlite3"), "tech")
    source = config(TECH).workflows[0].sources[0]
    item = parse_feed(rss(("old", "Old article")), source, TECH)[0]
    store.ingest(source.key, [item], {}, [])
    with closing(store.database.connect()) as db, db:
        for index in range(RUN_RETENTION + 3):
            for workflow in ("tech", "other"):
                run_id = f"{workflow}-{index}"
                db.execute(
                    "INSERT INTO runs(run_id,workflow_id,scheduled_at,started_at) VALUES(?,?,?,?)",
                    (run_id, workflow, index, index),
                )
                db.execute(
                    "INSERT INTO run_entries VALUES(?,1,?,?,?)",
                    (run_id, item.title, item.link, "published"),
                )
                db.execute(
                    "INSERT INTO action_runs "
                    "(entry_id,action_index,action,outcome,metadata,run_id,created_at) "
                    "VALUES(1,0,'full_text','completed','{}',?,?)",
                    (run_id, index),
                )
            db.execute(
                "INSERT INTO action_runs "
                "(entry_id,action_index,action,outcome,metadata,created_at) "
                "VALUES(1,0,'full_text','completed','{}',?)",
                (index,),
            )
    store.finish_run("tech-202", [])
    assert store.runs()["total"] == RUN_RETENTION
    assert store.run_detail("tech-0") is None
    assert Store(store.database, "other").runs()["total"] == RUN_RETENTION + 3
    with closing(store.database.connect()) as db:
        assert (
            db.execute("SELECT COUNT(*) FROM action_runs WHERE run_id IS NULL").fetchone()[0] == 200
        )
        assert not db.execute("SELECT 1 FROM action_runs WHERE run_id='tech-0'").fetchall()
        assert not db.execute("SELECT 1 FROM run_entries WHERE run_id='tech-0'").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert store.ingest(source.key, [item], {}, []) == 0
    assert store.latest(1)[0].guid == item.guid


def test_crashed_running_row_never_prevents_future_runs(tmp_path):
    workflow = config(TECH).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    store.start_run("crashed", 0)
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    assert [run["status"] for run in store.runs()["runs"]] == ["ok", "running"]


def test_failed_filter_passes_item_and_records_later_steps_in_same_run(tmp_path):
    settings = config(TECH, actions=actions()[:2])
    workflow = settings.workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    store.ingest(workflow.sources[0].key, [], {}, workflow.actions)

    class AI:
        async def decide(self, *args):
            raise TimeoutError("private provider credential")

    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("new", "Keep on error")))]})
    asyncio.run(
        Poller(workflow, store, fetcher, AI(), {p.id: p for p in settings.ai.providers}).run_once()
    )
    run = store.runs()["runs"][0]
    assert (run["new_count"], run["filtered_count"], run["action_failed_count"]) == (1, 0, 1)
    assert run["status"] == "partial"
    item = store.run_detail(run["run_id"])["items"][0]
    assert [step["outcome"] for step in item["actions"]] == ["failed", "completed"]
    assert item["actions"][0]["metadata"]["error"] == "TimeoutError"
    assert store.latest(1)[0].title == "Keep on error"


def test_start_also_prunes_abandoned_running_rows(tmp_path):
    store = Store(Database(tmp_path / "fixture.sqlite3"), "tech")
    for index in range(RUN_RETENTION + 1):
        store.start_run(f"crashed-{index}", index)
    assert store.runs()["total"] == RUN_RETENTION
    assert store.run_detail("crashed-0") is None
    assert all(run["status"] == "running" for run in store.runs()["runs"])


def test_repeated_execution_is_not_overwritten_and_migration_allows_new_audits(tmp_path):
    workflow = config(TECH).workflows[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    item = parse_feed(rss(("same", "Same article")), workflow.sources[0], TECH)[0]
    store.ingest(workflow.sources[0].key, [item], {}, [])
    for run_id in ("one", "two"):
        store.start_run(run_id, 0)
        store.finish_action(
            1, 0, "full_text", item, "failed", {"error": "FixtureError"}, run_id=run_id
        )
        store.finish_run(run_id, [])
        detail = store.run_detail(run_id)
        assert detail["action_failed_count"] == 1
        assert len(detail["items"][0]["actions"]) == 1
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 2
