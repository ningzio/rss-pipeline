import asyncio
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from xml.etree import ElementTree as ET

import pytest
from pydantic import ValidationError
from test_pipeline import SourceResponses, UnusedAI

from rss_pipeline.app import _read_feed, _render_feed
from rss_pipeline.backfill_dates import backfill_dates
from rss_pipeline.config import Config, SourceConfig, WorkflowConfig
from rss_pipeline.items import Item, parse_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, FeedEntry, Store

URL = "https://fixture.example/feed"
NOW = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
MISLABELED = datetime(2026, 12, 7, 12, 11, 32, tzinfo=UTC)


def settings(offset=0):
    return Config(
        workflows=[
            WorkflowConfig(
                id="articles-zh",
                interval="1d",
                sources=[SourceConfig(id="mistagged", url=URL, pubdate_offset_hours=offset)],
            )
        ]
    )


def rss_date(date=MISLABELED, guid="one", *, identity=True):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "合成误标源"
    if guid is not None:
        item = ET.SubElement(channel, "item")
        if identity:
            ET.SubElement(item, "guid", isPermaLink="false").text = guid
            ET.SubElement(item, "link").text = f"https://fixture.example/{guid}"
        ET.SubElement(item, "title").text = "合成 GMT 误标文章"
        ET.SubElement(item, "description").text = "Original body"
        if date is not None:
            ET.SubElement(item, "pubDate").text = format_datetime(date, usegmt=True)
    return ET.tostring(root, encoding="utf-8")


@pytest.mark.parametrize("offset", [0, -8, 5.5, -3.75])
def test_source_offset_is_explicit_and_parsing_has_no_wall_clock_clamp(offset):
    source = settings(offset).workflows[0].sources[0]
    (item,) = parse_feed(rss_date(), source, URL)
    assert item.published == MISLABELED + timedelta(hours=offset)
    assert item.content == "Original body"


@pytest.mark.parametrize("offset", [-25, 25, float("inf"), float("-inf"), float("nan")])
def test_source_offset_rejects_nonfinite_or_out_of_range_values(offset):
    with pytest.raises(ValidationError):
        SourceConfig(url=URL, pubdate_offset_hours=offset)


def test_atom_updated_fallback_is_normalized_to_utc_then_shifted():
    body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Fixture</title>
      <entry><id>one</id><title>One</title><updated>2026-12-07T12:00:00+02:00</updated></entry>
    </feed>"""
    source = settings(-8).workflows[0].sources[0]
    assert parse_feed(body, source, URL)[0].published == NOW - timedelta(hours=3)
    assert parse_feed(rss_date(None), source, URL)[0].published is None


def test_source_correction_does_not_change_fallback_guid():
    body = rss_date(identity=False)
    normal = parse_feed(body, settings().workflows[0].sources[0], URL)[0]
    corrected = parse_feed(body, settings(-8).workflows[0].sources[0], URL)[0]
    assert corrected.guid == normal.guid
    assert corrected.published == normal.published - timedelta(hours=8)


@pytest.mark.parametrize(
    "seconds,clamped", [(-3600, False), (299, False), (300, False), (301, True), (28800, True)]
)
@pytest.mark.parametrize("initialized", [False, True])
def test_ingestion_clamps_only_beyond_tolerance_before_sorting(
    tmp_path, seconds, clamped, initialized
):
    workflow = settings().workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    if initialized:
        store.ingest("mistagged", [], {}, [], fetched_at=NOW)
    original = NOW + timedelta(seconds=seconds)
    items = parse_feed(rss_date(original), workflow.sources[0], URL)
    store.ingest("mistagged", items, {}, [], fetched_at=NOW)
    with closing(store.database.connect()) as db:
        row = db.execute("SELECT * FROM entries").fetchone()
    published = Item.model_validate_json(row["item"]).published
    assert published == (NOW if clamped else original)
    assert row["sort_date"] == published.timestamp()
    assert row["original_published"] == original.isoformat()
    assert row["fetched_at"] == NOW.timestamp()
    assert row["state"] == ("pending" if initialized else "published")
    assert items[0].published == original  # No mutation of the parser's items.


def test_undated_entries_keep_missing_date_and_fetch_order(tmp_path):
    workflow = settings().workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    items = parse_feed(rss_date(None), workflow.sources[0], URL)
    store.ingest("mistagged", items, {}, [], fetched_at=NOW)
    assert store.latest(1)[0].published is None
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT sort_date, original_published FROM entries").fetchone()[:] == (
            NOW.timestamp(),
            None,
        )


@pytest.mark.parametrize("offset", [0, -8])
@pytest.mark.parametrize("initialized", [False, True])
@pytest.mark.parametrize("invalid_date", [False, True])
def test_undated_feed_renders_first_fetch_only_without_rewriting_items(
    tmp_path, offset, initialized, invalid_date
):
    workflow = settings(offset).workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    raw = rss_date(None)
    if invalid_date:
        root = ET.fromstring(raw)
        ET.SubElement(root.find("channel/item"), "pubDate").text = "not-a-date"
        raw = ET.tostring(root)
    items = parse_feed(raw, workflow.sources[0], URL)
    assert items[0].published is None
    if initialized:
        store.ingest("mistagged", [], {}, [], fetched_at=NOW - timedelta(days=1))
    store.ingest("mistagged", items, {}, [], fetched_at=NOW)
    for pending in store.pending():
        store.publish(pending.row_id)
    with closing(store.database.connect()) as db:
        before = snapshot(db)

    # Read existing rows before any refetch. Source offsets must not shift the
    # fetch-time fallback, and the source's missing date stays missing in storage.
    body, etag = _read_feed(workflow, store, URL)
    assert ET.fromstring(body).findtext("channel/item/pubDate") == format_datetime(NOW, usegmt=True)
    assert store.latest(1)[0].published is None
    assert _read_feed(workflow, Store(store.database, workflow.id), URL) == (body, etag)
    with closing(store.database.connect()) as db:
        assert snapshot(db) == before
        assert before[0]["fetched_at"] == before[0]["sort_date"] == NOW.timestamp()
        assert before[0]["original_published"] is None

    # A later successful poll must not make the same entry appear newly dated.
    assert store.ingest(
        "mistagged", items, {}, [], fetched_at=NOW + timedelta(days=1)
    ) == 0
    assert _read_feed(workflow, store, URL) == (body, etag)
    with closing(store.database.connect()) as db:
        assert snapshot(db) == before


@pytest.mark.parametrize("timestamp", [0, NOW.timestamp()])
def test_undated_legacy_feed_uses_existing_sort_date_when_fetch_time_is_missing(tmp_path, timestamp):
    workflow = settings().workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    with closing(store.database.connect()) as db, db:
        legacy_entry(db, 1, published=None)
        db.execute("UPDATE entries SET sort_date=?", (timestamp,))
    with closing(store.database.connect()) as db:
        before = snapshot(db)
    body, _ = _read_feed(workflow, store, URL)
    assert ET.fromstring(body).findtext("channel/item/pubDate") == format_datetime(
        datetime.fromtimestamp(timestamp, UTC), usegmt=True
    )
    with closing(store.database.connect()) as db:
        assert snapshot(db) == before
        assert before[0]["fetched_at"] is None


@pytest.mark.parametrize("date_field", ["pubDate", "dc:date", "atom:updated"])
def test_dated_feed_output_is_byte_identical_with_fetch_time_metadata(tmp_path, date_field):
    workflow = settings().workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    published = NOW - timedelta(days=2)
    raw = rss_date(published)
    if date_field == "dc:date":
        root = ET.fromstring(raw)
        date = root.find("channel/item/pubDate")
        date.tag = "{http://purl.org/dc/elements/1.1/}date"
        date.text = published.isoformat()
        raw = ET.tostring(root)
    elif date_field == "atom:updated":
        raw = f"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Fixture</title>
          <entry><id>one</id><title>One</title><updated>{published.isoformat()}</updated></entry>
        </feed>""".encode()
    (item,) = parse_feed(raw, workflow.sources[0], URL)
    assert item.published == published
    store.ingest("mistagged", [item], {}, [], fetched_at=NOW)
    # FeedEntry without fetch metadata exercises the existing rendering path.
    expected = _render_feed(workflow, URL, [FeedEntry(item, "mistagged", None)])
    body, etag = _read_feed(workflow, store, URL)
    assert body == expected
    assert ET.fromstring(body).findtext("channel/item/pubDate") == format_datetime(
        published, usegmt=True
    )
    with closing(store.database.connect()) as db, db:
        db.execute("UPDATE entries SET fetched_at=?", ((NOW + timedelta(days=10)).timestamp(),))
    assert _read_feed(workflow, store, URL) == (expected, etag)


@pytest.mark.parametrize("offset,expected", [(0, NOW), (-8, MISLABELED - timedelta(hours=8))])
def test_poller_corrects_then_clamps_initial_and_new_items(tmp_path, monkeypatch, offset, expected):
    class Clock:
        @staticmethod
        def now(tz):
            return NOW

    monkeypatch.setattr("rss_pipeline.poller.datetime", Clock)
    workflow = settings(offset).workflows[0]
    store = Store(Database(tmp_path / "dates.sqlite3"), workflow.id)
    fetcher = SourceResponses(
        **{
            URL: [
                (200, {}, rss_date(guid="initial")),
                (200, {}, rss_date(guid="new")),
            ]
        }
    )
    poller = Poller(workflow, store, fetcher, UnusedAI())
    for _ in range(2):
        asyncio.run(poller.run_once())
    assert [item.published for item in store.latest(10)] == [expected, expected]
    assert store.pending() == []
    body, _ = _read_feed(workflow, store, "https://fixture.example/feeds/articles-zh.xml")
    assert [item.findtext("pubDate") for item in ET.fromstring(body).findall("channel/item")] == [
        format_datetime(expected, usegmt=True),
        format_datetime(expected, usegmt=True),
    ]
    with closing(store.database.connect()) as db:
        assert [
            row[:]
            for row in db.execute(
                "SELECT original_published, pubdate_offset_hours, fetched_at FROM entries"
            )
        ] == [(MISLABELED.isoformat(), offset, NOW.timestamp())] * 2
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0


def legacy_entry(
    db,
    row_id,
    *,
    workflow="articles-zh",
    source="mistagged",
    published=MISLABELED,
    state="published",
):
    payload = Item(
        guid=f"legacy-{row_id}",
        title=f"Legacy {row_id}",
        link=f"https://fixture.example/{row_id}",
        published=published,
        content="<p>Original 正文</p>",
        summary="Original excerpt",
        source="Fixture",
    ).model_dump(mode="json")
    payload["future_field"] = {"preserve": True}
    db.execute(
        "INSERT INTO entries(id,workflow_id,guid,source_key,item,sort_date,state,plan,full_text,"
        "next_action,inflight) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            row_id,
            workflow,
            payload["guid"],
            source,
            json.dumps(payload, ensure_ascii=False),
            published.timestamp() if published else NOW.timestamp() - row_id,
            state,
            '[{"type":"full_text"}]',
            1,
            2,
            1,
        ),
    )


def snapshot(db):
    return [dict(row) for row in db.execute("SELECT * FROM entries ORDER BY id")]


def test_backfill_preserves_wal_backup_and_state_and_is_idempotent(tmp_path):
    path = tmp_path / "dates.sqlite3"
    database = Database(path)
    # An open connection keeps the committed rows in WAL for the backup check.
    with closing(database.connect()) as db:
        for i, state in enumerate(("published", "pending", "dropped"), 1):
            legacy_entry(db, i, state=state, published=MISLABELED - timedelta(days=i))
        legacy_entry(db, 4, workflow="other")
        legacy_entry(db, 5, source="unconfigured")
        db.commit()
        before = snapshot(db)
        dry = backfill_dates(
            path, settings(-8), source_key="mistagged", workflow_id="articles-zh", now=NOW
        )
        assert dry["updates"] == dry["publication_changes"] == 3
        assert dry["backup"] is None
        assert snapshot(db) == before
        assert not list(tmp_path.glob("*.bak"))

        result = backfill_dates(
            path,
            settings(-8),
            source_key="mistagged",
            workflow_id="articles-zh",
            apply=True,
            now=NOW,
        )
        backup = path.with_name(result["backup"].split("/")[-1])
        assert backup.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(backup)) as saved:
            saved.row_factory = sqlite3.Row
            assert snapshot(saved) == before
        after = snapshot(db)
        assert after[3:] == before[3:]
        for old, new in zip(before[:3], after[:3], strict=True):
            expected = deepcopy(old)
            payload = json.loads(expected["item"])
            original = datetime.fromisoformat(payload["published"])
            payload["published"] = (original - timedelta(hours=8)).isoformat()
            expected.update(
                item=json.dumps(payload, ensure_ascii=False),
                sort_date=original.timestamp() - 28800,
                fetched_at=NOW.timestamp(),
                original_published=original.isoformat(),
                pubdate_offset_hours=-8,
            )
            assert new == expected
        backup_bytes = backup.read_bytes()
        version = db.execute("PRAGMA data_version").fetchone()[0]
        repeat = backfill_dates(
            path,
            settings(-8),
            source_key="mistagged",
            workflow_id="articles-zh",
            apply=True,
            now=NOW + timedelta(days=1),
        )
        assert repeat["updates"] == repeat["publication_changes"] == 0
        assert repeat["backup"] is None
        assert snapshot(db) == after
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
        assert backup.read_bytes() == backup_bytes
        assert len(list(tmp_path.glob("*.bak"))) == 1


def test_backfill_recomputes_from_raw_date_after_clamp_and_offset_changes(tmp_path):
    path = tmp_path / "dates.sqlite3"
    workflow = settings().workflows[0]
    store = Store(Database(path), workflow.id)
    store.ingest(
        "mistagged", parse_feed(rss_date(), workflow.sources[0], URL), {}, [], fetched_at=NOW
    )
    assert store.latest(1)[0].published == NOW
    assert backfill_dates(path, settings(), apply=True, now=NOW)["updates"] == 0
    backfill_dates(path, settings(-8), apply=True, now=NOW)
    assert store.latest(1)[0].published == MISLABELED - timedelta(hours=8)
    backfill_dates(path, settings(-9), apply=True, now=NOW)
    assert store.latest(1)[0].published == MISLABELED - timedelta(hours=9)
    backfill_dates(path, settings(), apply=True, now=NOW)
    assert store.latest(1)[0].published == NOW
    assert backfill_dates(path, settings(), apply=True, now=NOW + timedelta(days=1))["updates"] == 0


def test_backfill_generic_clamp_handles_unknown_sources_and_missing_dates(tmp_path):
    path = tmp_path / "dates.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db, db:
        legacy_entry(db, 1, source=None)
        legacy_entry(db, 2, published=NOW + timedelta(minutes=5))
        legacy_entry(db, 3, published=None)
    result = backfill_dates(path, settings(), apply=True, now=NOW)
    assert result["clamped"] == result["unconfigured_source"] == 1
    assert result["legacy_fetch_fallback"] == 3
    with closing(database.connect()) as db:
        rows = snapshot(db)
    assert datetime.fromisoformat(json.loads(rows[0]["item"])["published"]) == NOW
    assert datetime.fromisoformat(json.loads(rows[1]["item"])["published"]) == NOW + timedelta(
        minutes=5
    )
    assert json.loads(rows[2]["item"])["published"] is None
    assert rows[2]["sort_date"] == NOW.timestamp() - 3


def test_backfill_adds_legacy_columns_only_after_backup_and_apply(tmp_path):
    path = tmp_path / "dates.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db, db:
        legacy_entry(db, 1)
        for name in ("fetched_at", "original_published", "pubdate_offset_hours"):
            db.execute(f"ALTER TABLE entries DROP COLUMN {name}")
    before = path.read_bytes()
    assert backfill_dates(path, settings(-8), now=NOW)["updates"] == 1
    assert path.read_bytes() == before
    result = backfill_dates(path, settings(-8), apply=True, now=NOW)
    with closing(sqlite3.connect(result["backup"])) as saved:
        assert "fetched_at" not in {r[1] for r in saved.execute("PRAGMA table_info(entries)")}
    assert Store(Database(path), "articles-zh").latest(1)[0].published == MISLABELED - timedelta(
        hours=8
    )


def test_backfill_failure_rolls_back_all_entries(tmp_path):
    path = tmp_path / "dates.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db:
        legacy_entry(db, 1)
        legacy_entry(db, 2)
        db.execute(
            "CREATE TRIGGER reject_second BEFORE UPDATE ON entries WHEN OLD.id=2 "
            "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"
        )
        db.commit()
        before = snapshot(db)
        with pytest.raises(sqlite3.IntegrityError):
            backfill_dates(path, settings(-8), apply=True, now=NOW)
        assert snapshot(db) == before
        assert len(list(tmp_path.glob("*.bak"))) == 1


def test_database_publication_schema_migration_is_backed_up_and_idempotent(tmp_path):
    path = tmp_path / "dates.sqlite3"
    database = Database(path)
    with closing(database.connect()) as db:
        legacy_entry(db, 1)
        for name in ("fetched_at", "original_published", "pubdate_offset_hours"):
            db.execute(f"ALTER TABLE entries DROP COLUMN {name}")
        db.commit()
        before = snapshot(db)
        Database(path)
        backup = path.with_name(path.name + ".pre-publication-times.bak")
        assert backup.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(backup)) as saved:
            saved.row_factory = sqlite3.Row
            assert snapshot(saved) == before
        assert snapshot(db)[0]["item"] == before[0]["item"]
        version = db.execute("PRAGMA data_version").fetchone()[0]
        Database(path)
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
