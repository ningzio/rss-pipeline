import asyncio
import sqlite3
from contextlib import closing
from html import escape
from xml.etree import ElementTree as ET

import pytest
from test_pipeline import TECH, SourceResponses, UnusedAI, config, rss

from rss_pipeline.app import _read_feed
from rss_pipeline.config import SourceConfig, WorkflowConfig, public_source_id
from rss_pipeline.items import parse_feed, parse_source_feed
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store


def source_feed(title, *entries):
    return rss(*entries).replace(
        b"<title>Example</title>",
        f"<title>{escape(title)}</title>".encode() if title is not None else b"",
    )


def output(workflow, store):
    body, etag = _read_feed(workflow, store, "https://pipeline.example/feeds/releases.xml")
    return ET.fromstring(body).findall("channel/item"), etag


@pytest.mark.parametrize("source_count", [1, 2])
@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.parametrize("display", ["label", "feed_title", "id"])
def test_output_source_and_prefix_priority(tmp_path, source_count, prefix, display):
    sources = [
        {
            "id": f"project-{index}",
            "url": f"https://example.org/project-{index}.xml",
            "label": f"  Label {index}  " if display == "label" else None,
        }
        for index in range(source_count)
    ]
    workflow = WorkflowConfig(
        id="releases", sources=sources, interval="1d", source_title_prefix=prefix,
    )
    expected = {}
    responses = {}
    for index, source in enumerate(workflow.sources):
        title = f"Feed {index}" if display != "id" else None
        name = source.label or title or source.id
        expected[str(source.url)] = (name, f"Original {index}")
        # Same upstream GUID, distinct source-scoped entry identities.
        responses[str(source.url)] = [(200, {}, source_feed(title, ("release", f"Original {index}")))]
    fetcher = SourceResponses(**responses)
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    items, _ = output(workflow, store)
    assert len(items) == source_count
    for item in items:
        source = item.find("source")
        assert source is not None  # RSS 2.0 element, no custom namespace.
        name, title = expected[source.attrib["url"]]
        assert source.text == name
        assert item.findtext("title") == (f"[{name}] {title}" if prefix else title)
        assert item.findtext("description") == "Feed body"
        assert item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") == "Feed body"
    assert {item.title for item in store.latest(10)} == {value[1] for value in expected.values()}
    assert len(fetcher.requests) == source_count


@pytest.mark.parametrize("label", [None, "", "   "])
def test_optional_label_and_prefix_default_are_backward_compatible(label):
    workflow = WorkflowConfig(
        id="releases", sources=[{"url": TECH, "label": label}], interval="10m",
    )
    assert workflow.source_title_prefix is False
    assert workflow.sources[0].label is None


def test_missing_feed_title_and_optional_id_use_stable_source_key(tmp_path):
    workflow = WorkflowConfig(id="releases", sources=[{"url": TECH}], interval="10m")
    source = workflow.sources[0]
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{TECH: [(200, {}, source_feed(None, ("1", "Original")))]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    items, _ = output(workflow, store)
    assert items[0].findtext("source") == source.key
    assert items[0].find("source").attrib == {
        "url": TECH, "view": "article", "id": public_source_id(workflow.id, source.key),
    }


def test_changes_render_cached_entries_without_rewriting_or_processing(tmp_path):
    workflow = WorkflowConfig(
        id="releases", sources=[{"id": "project", "url": TECH}], interval="10m",
    )
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{TECH: [(200, {}, source_feed("Upstream", ("1", "Original")))]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    with closing(store.database.connect()) as db:
        original = [tuple(row) for row in db.execute("SELECT * FROM entries")]
    items, original_etag = output(workflow, store)
    assert items[0].findtext("title") == "Original"
    assert items[0].findtext("source") == "Upstream"

    workflow.source_title_prefix = True
    items, prefix_etag = output(workflow, store)
    assert items[0].findtext("title") == "[Upstream] Original"
    workflow.sources[0].label = "Editor & <Tools>\x01"
    items, label_etag = output(workflow, store)
    assert items[0].findtext("title") == "[Editor & <Tools>] Original"
    assert items[0].findtext("source") == "Editor & <Tools>"
    workflow.source_title_prefix = False
    items, _ = output(workflow, store)
    assert items[0].findtext("title") == "Original"
    assert items[0].findtext("source") == "Editor & <Tools>"
    workflow.sources[0].label = None
    assert output(workflow, store)[1] == original_etag
    assert len({original_etag, prefix_etag, label_etag}) == 3
    with closing(store.database.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM entries")] == original
        assert not db.execute("SELECT * FROM action_runs").fetchall()
    assert len(fetcher.requests) == 1


def test_ai_sees_original_title_even_when_prefix_is_enabled(tmp_path):
    settings = config(TECH, actions=[{
        "type": "ai_filter",
        "ai_config": {"provider": "decision", "model": "gemini-decision-1"},
        "params": {"criteria": "Skip irrelevant"},
    }])
    workflow = settings.workflows[0]
    workflow.sources[0].label = "Project"
    workflow.source_title_prefix = True
    fetcher = SourceResponses(**{TECH: [
        (200, {}, source_feed("Upstream")),
        (200, {}, source_feed("Upstream", ("1", "Original"))),
    ]})

    class Decisions:
        calls = []

        async def decide(self, model, article, criteria):
            self.calls.append(article)
            assert article["title"] == "Original"
            return 0.01

    ai = Decisions()
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetcher, ai, {p.id: p for p in settings.ai.providers})
    for _ in range(2):
        asyncio.run(poller.run_once())
    assert len(ai.calls) == 1
    assert store.latest(1)[0].title == "Original"
    assert output(workflow, store)[0][0].findtext("title") == "[Project] Original"


def test_feed_title_is_source_metadata_even_for_empty_feeds_and_survives_restart(tmp_path):
    workflow = WorkflowConfig(
        id="releases", sources=[{"id": "project", "url": TECH}], interval="10m",
    )
    path = tmp_path / "fixture.sqlite3"
    store = Store(Database(path), workflow.id)
    fetcher = SourceResponses(**{TECH: [
        (200, {"etag": "v1"}, source_feed("Original feed", ("1", "Original"))),
        (200, {"etag": "v2"}, source_feed("Renamed feed")),
        (200, {"etag": "v3"}, source_feed(None)),
        (304, {}, b""),
        (200, {"etag": "invalid"}, b"<html>bad response</html>"),
    ]})
    for _ in range(5):
        # Reopen the database rather than relying on a process-local cache.
        store = Store(Database(path), workflow.id)
        asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    assert output(workflow, store)[0][0].findtext("source") == "Renamed feed"
    assert store.validators(workflow.sources[0].key) == {"If-None-Match": "v3"}
    assert len(fetcher.requests) == 5


def test_atom_feed_title_is_plain_text_source_metadata():
    source = SourceConfig(url=TECH)
    atom = b'''<feed xmlns="http://www.w3.org/2005/Atom">
      <title type="html">Tools &amp;amp; &lt;b&gt;Editors&lt;/b&gt;</title>
      <entry><id>1</id><title>Original entry</title></entry>
    </feed>'''
    parsed = parse_source_feed(atom, source, TECH)
    assert parsed.title == "Tools & Editors"
    assert parsed.items[0].title == "Original entry"


def test_source_metadata_is_isolated_by_workflow(tmp_path):
    database = Database(tmp_path / "fixture.sqlite3")
    for workflow_id in ("one", "two"):
        workflow = WorkflowConfig(
            id=workflow_id, sources=[{"id": "shared", "url": TECH}], interval="10m",
        )
        store = Store(database, workflow_id)
        fetcher = SourceResponses(**{TECH: [
            (200, {}, source_feed(f"Feed {workflow_id}", ("1", "Original"))),
        ]})
        asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    for workflow_id in ("one", "two"):
        workflow.id = workflow_id
        assert output(workflow, Store(database, workflow_id))[0][0].findtext("source") == (
            f"Feed {workflow_id}"
        )


def test_legacy_migration_backs_up_wal_and_backfills_only_attribution(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    store = Store(Database(path), "releases")
    workflow = WorkflowConfig(
        id="releases", sources=[{"id": "project", "url": TECH}], interval="10m",
        source_title_prefix=True,
    )
    source = workflow.sources[0]
    items = parse_feed(source_feed("Upstream", ("1", "Cached original")), source, TECH)
    store.ingest(source.key, items, {"etag": "v1"}, [])
    queued = parse_feed(source_feed("Upstream", ("2", "Queued original")), source, TECH)
    store.ingest(source.key, queued, {"etag": "v2"}, [])
    # Leave a connection open: committed schema/data still reside in the WAL.
    with closing(store.database.connect()) as db:
        db.execute("ALTER TABLE entries DROP COLUMN source_key")
        db.execute("ALTER TABLE source_state DROP COLUMN feed_title")
        db.commit()
        before = [tuple(row) for row in db.execute("SELECT * FROM entries")]
        Database(path)
        backup = path.with_name(path.name + ".pre-source-labels.bak")
        assert backup.stat().st_mode & 0o777 == 0o600
        original_backup = backup.read_bytes()
        with closing(sqlite3.connect(backup)) as saved:
            assert [tuple(row) for row in saved.execute("SELECT * FROM entries")] == before
            assert "source_key" not in {row[1] for row in saved.execute("PRAGMA table_info(entries)")}
            assert "feed_title" not in {
                row[1] for row in saved.execute("PRAGMA table_info(source_state)")
            }
        Database(path)
        assert backup.read_bytes() == original_backup
        assert store.validators(source.key) == {"If-None-Match": "v2"}
        assert store.pending()[0].item.title == "Queued original"
        unknown = output(workflow, store)[0][0]
        assert unknown.find("source") is None
        assert unknown.findtext("title") == "Cached original"

        changed = parse_feed(source_feed("Upstream", ("1", "Changed upstream")), source, TECH)
        assert store.ingest(source.key, changed, {}, [], feed_title="Upstream") == 0
        attributed = output(workflow, store)[0][0]
        assert attributed.findtext("source") == "Upstream"
        assert attributed.findtext("title") == "[Upstream] Cached original"
        assert [tuple(row)[:-1] for row in db.execute("SELECT * FROM entries")] == before
        assert store.pending()[0].item.title == "Queued original"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_release_notes_feed_title_is_trimmed(tmp_path):
    workflow = WorkflowConfig(
        id="releases",
        sources=[{"id": "cpa", "url": "https://example.org/cpa.xml"}],
        interval="1d",
        source_title_prefix=True,
    )
    responses = {
        "https://example.org/cpa.xml": [
            (200, {}, source_feed("Release notes from CLIProxyAPI", ("release", "v1 released")))
        ],
    }
    fetcher = SourceResponses(**responses)
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    items, _ = output(workflow, store)
    assert len(items) == 1
    assert items[0].find("source").text == "CLIProxyAPI"
    assert items[0].find("title").text == "[CLIProxyAPI] v1 released"


@pytest.mark.parametrize("url", [
    "https://example.org/rsshub/path?key=fixture-access-key&limit=10",
    "https://example.org/feed/public-hash.xml?topic=python",
    "https://example.org/feed/public-hash.xml",
])
def test_output_source_url_omits_all_query_parameters_without_changing_fetch(tmp_path, url):
    workflow = WorkflowConfig(
        id="public", sources=[{"url": url, "label": "Public source"}], interval="1d",
    )
    fetcher = SourceResponses(**{url: [(200, {}, source_feed("Upstream", ("1", "Original")))]})
    store = Store(Database(tmp_path / "fixture.sqlite3"), workflow.id)
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    body, _ = _read_feed(workflow, store, "https://pipeline.example/feeds/public.xml")
    source = ET.fromstring(body).find("channel/item/source")
    assert source.attrib["url"] == url.split("?", 1)[0]
    assert source.text == "Public source"
    assert b"key=" not in body and b"fixture-access-key" not in body and b"topic=" not in body
    assert fetcher.requests == [(url, {})]
    assert str(workflow.sources[0].url) == url
