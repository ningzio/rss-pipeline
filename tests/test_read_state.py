"""Personal read sets: isolation, monotone convergence, cursors and real route guards."""

import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from rss_pipeline import auth
from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.read_state import Envelope, ReadStateStore
from rss_pipeline.store import Database
from rss_pipeline.users import Identity, UserStore


def envelope(*guids, feed="feed", device=None):
    return Envelope.model_validate(
        {
            "device_id": device or str(uuid4()),
            "operations": [
                {"op_id": str(uuid4()), "feed_id": feed, "guid": guid, "reason": "open"}
                for guid in guids
            ],
        }
    )


@pytest.fixture
def state(tmp_path):
    database = Database(tmp_path / "state.sqlite3")
    UserStore(database)
    with closing(database.connect()) as db, db:
        for user in ("u1", "u2"):
            db.execute(
                "INSERT INTO users(id,display_name,created_at,updated_at) VALUES(?,?,0,0)",
                (user, user),
            )
    return ReadStateStore(database)


def test_union_retries_full_guid_and_feed_identity(state):
    op = envelope("urn:rss-pipeline:" + "a" * 64)
    first = state.apply("u1", op, {"feed": True})
    assert state.apply("u1", op, {"feed": True}) == first  # lost response
    assert (
        state.apply("u1", envelope(op.operations[0].guid), {"feed": True})["results"][0]["status"]
        == "already_read"
    )
    state.apply("u1", envelope(op.operations[0].guid, feed="other"), {"other": True})
    state.apply("u2", envelope("another-user"), {"feed": True})
    reads = state.pull("u1")
    assert {(r["feed_id"], r["guid"]) for r in reads["reads"]} == {
        ("feed", op.operations[0].guid),
        ("other", op.operations[0].guid),
    }
    assert state.pull("u1", reads["next_cursor"])["reads"] == []
    assert state.pull("u2")["reads"] == [{"feed_id": "feed", "guid": "another-user"}]


def test_read_keys_returns_only_the_requested_user(state):
    state.apply("u1", envelope("a", "b"), {"feed": True})
    state.apply("u2", envelope("c"), {"feed": True})
    assert state.read_keys("u1") == {("feed", "a"), ("feed", "b")}
    assert state.read_keys("u2") == {("feed", "c")}


def test_snapshot_pages_do_not_skip_concurrent_writes_or_use_post_watermark(state):
    state.apply("u1", envelope("a", "b", "c"), {"feed": True})
    page = state.pull("u1", limit=2)
    assert [r["guid"] for r in page["reads"]] == ["a", "b"] and page["has_more"]
    state.apply("u1", envelope("d"), {"feed": True})
    last = state.pull("u1", page["next_cursor"], limit=2)
    assert [r["guid"] for r in last["reads"]] == ["c"] and not last["has_more"]
    assert [r["guid"] for r in state.pull("u1", last["next_cursor"])["reads"]] == ["d"]
    for cursor in (page["next_cursor"], "bad", "!" * 3000):
        with pytest.raises(HTTPException) as error:
            state.pull("u2", cursor)
        assert error.value.code == "cursor_reset_required"


def test_mismatched_op_rolls_back_batch_and_preserves_original_receipt(state):
    op = envelope("a")
    original = state.apply("u1", op, {"feed": True})
    collision = envelope("b")
    collision.operations[0].op_id = op.operations[0].op_id
    collision.device_id = op.device_id
    with pytest.raises(HTTPException) as error:
        state.apply("u1", collision, {"feed": True})
    assert error.value.code == "op_id_payload_mismatch"
    assert state.apply("u1", op, {"feed": True}) == original
    assert len(state.pull("u1")["reads"]) == 1


def test_concurrent_devices_receive_unique_monotone_sequences(state):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda i: state.apply("u1", envelope(str(i)), {"feed": True}), range(24))
        )
    assert sorted(r["server_watermark"] for r in results) == list(range(1, 25))
    assert len(state.pull("u1")["reads"]) == 24


def test_migration_backup_idempotent_and_cascade(state):
    path = state.database.path
    backup = path.with_name(path.name + ".pre-read-state.bak")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    before = backup.read_bytes()
    with sqlite3.connect(backup) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='reader_read_state'"
        ).fetchone()
    state.apply("u1", envelope("a"), {"feed": True})
    ReadStateStore(state.database)
    assert backup.read_bytes() == before
    with closing(state.database.connect()) as db, db:
        db.execute("DELETE FROM users WHERE id='u1'")
        assert db.execute("SELECT count(*) FROM reader_read_state").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM reader_read_ops").fetchone()[0] == 0


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "fixture-admin")
    monkeypatch.delenv("AUTH_BOOTSTRAP_ADMINS", raising=False)
    app = create_app(
        Config(
            workflows=[
                {
                    "id": "feed",
                    "title": "Fixture",
                    "sources": [{"url": "https://fixtures.example/feed"}],
                    "interval": "1h",
                    "enabled": False,
                }
            ]
        ),
        tmp_path,
    )
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def login(client, name="alice"):
    token, session = client.app.state.user_store.login(
        Identity("google", name, name),
        ["google:" + name],
        [],
        "read-fixture",
    )
    client.cookies.set(auth.COOKIE_NAME, token)
    return {"X-Reader-Subject": session["user_id"], "Origin": "https://testserver"}


def test_actual_guards_isolate_user_from_admin_and_validate_expected_subject(client):
    url = "/reader/api/read-state"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"Authorization": "Bearer fixture-admin"}).status_code == 401
    alice = login(client)
    assert client.get(url, headers=alice).status_code == 200
    assert client.get(url).status_code == 409
    response = client.post(
        url + "/operations", headers=alice, json=envelope("a").model_dump(mode="json")
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == "Cookie, Authorization"
    bob = login(client, "bob")
    assert client.get(url, headers=alice).status_code == 409
    assert client.get(url, headers=bob).json()["reads"] == []
    assert (
        client.post(
            url + "/operations",
            headers={"X-Reader-Subject": bob["X-Reader-Subject"], "Origin": "https://evil.test"},
            json={},
        ).status_code
        == 403
    )


def test_route_batches_validation_partial_ack_and_payload_conflict(client):
    headers = login(client)
    url = "/reader/api/read-state/operations"
    op = envelope("historical-guid-outside-current-window")
    payload = op.model_dump(mode="json")
    payload["operations"].append(
        envelope("x", feed="unknown").model_dump(mode="json")["operations"][0]
    )
    response = client.post(url, headers=headers, json=payload)
    assert [r["status"] for r in response.json()["results"]] == ["inserted", "rejected"]
    payload["operations"][0]["guid"] = "modified"
    conflict = client.post(url, headers=headers, json=payload)
    assert conflict.status_code == 409 and conflict.json()["code"] == "op_id_payload_mismatch"
    assert conflict.json()["op_id"] == str(op.operations[0].op_id)
    assert (
        client.post(url, headers=headers, json={**payload, "user_id": "other"}).status_code == 400
    )
    oversized = {
        "device_id": str(uuid4()),
        "operations": [
            {"op_id": str(uuid4()), "feed_id": "feed", "guid": str(i), "reason": "open"}
            for i in range(101)
        ],
    }
    assert client.post(url, headers=headers, json=oversized).status_code == 400
    assert client.post(url, headers=headers, content=b"x" * 262145).status_code == 413
    assert client.get("/reader/api/read-state?limit=501", headers=headers).status_code == 422
