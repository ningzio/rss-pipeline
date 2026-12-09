"""Legacy provenance regressions from the supplied T-208 production feedback.

Only the public GUIDs/links below come from the feedback. All stored content,
configuration and source history are synthetic; no production database is read.
"""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_entry_visibility import NotModified, guid_nodes, item, save, snapshot
from test_pipeline import UnusedAI

from rss_pipeline.app import create_app
from rss_pipeline.audio import native_id
from rss_pipeline.config import Config, SourceView
from rss_pipeline.store import Database, Store

REMOVED_POSTS = [
    ("urn:rss-pipeline:157e1a404d7800dcfd0bbdcc2a5657f27ed6c91312383168ddb2dd32cd7b1b39",
     "https://x.com/lookonchain/status/2129387869953544224"),
    ("urn:rss-pipeline:4085316212e0182ca4112d153323a29a9621f3e44798ba5685e21587eeb5d979",
     "https://x.com/WuBlockchain/status/2129175771587723476"),
    ("urn:rss-pipeline:7ad1f1bd1cfcc6296c5eb4854fca89a0db88805ba2dd91fe23819544bf66e6c9",
     "https://x.com/WuBlockchain/status/2129165664384381289"),
    ("urn:rss-pipeline:008fe4c8c61a990b456cea752b5d651be48942acdc9fce60e085ea43af664f32",
     "https://x.com/op7418/status/2129035451457794543"),
    ("urn:rss-pipeline:e686a98116c15976c570f39d09eae9657d8ca55d17bfbab4b67da93198eb168d",
     "https://x.com/op7418/status/2128709448449610115"),
]
CURRENT_POST = (
    "urn:rss-pipeline:6a2f5e7907838859fb81e6fce3b205d0424e2726cbcb193f106dd1e24e22d2bb",
    "https://x.com/emollick/status/2129275970515263620",
)
REMOVED_ACCOUNTS = ("lookonchain", "wublockchain", "op7418", "dotey", "zachxbt", "mingchikuo")


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "visibility-fixture-only")


def settings(view="social", keep_latest=100):
    return Config.model_validate({"workflows": [{
        "id": "x-subscriptions", "view": view, "interval": "1d", "enabled": False,
        "keep_latest": keep_latest,
        "sources": [{"id": "emollick", "url": "https://fixture.example/twitter/user/emollick",
                     "media_public": True}],
    }]})


def seed_history(database, *, workflow_id="x-subscriptions"):
    store = Store(database, workflow_id)
    for account in REMOVED_ACCOUNTS:
        store.ingest(account, [item("known-" + account, days=3)], {}, [])
    return store


def seed_null(store, values, *, audio=False):
    store.ingest("legacy", [item(guid, link=link, audio=audio) for guid, link in values], {}, [])
    with closing(store.database.connect()) as db, db:
        db.execute("UPDATE entries SET source_key=NULL WHERE workflow_id=? AND source_key='legacy'",
                   (store.workflow_id,))


@pytest.mark.parametrize("view", list(SourceView))
def test_feedback_null_posts_use_workflow_history_and_current_post_survives(tmp_path, view):
    config = settings(view)
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    null_values = [*REMOVED_POSTS, CURRENT_POST,
                   ("unknown", "https://x.com/neverconfigured/status/123"), ("unidentified", "")]
    seed_null(store, null_values, audio=True)
    before = snapshot(database)
    with TestClient(create_app(config, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        nodes = guid_nodes(client.get("/feeds/x-subscriptions.xml"))
        expected = {CURRENT_POST[0], "unknown", "unidentified"}
        assert set(nodes) == expected
        assert nodes[CURRENT_POST[0]].find("source") is not None
        assert {asset["guid"] for asset in client.get("/reader/api/audio").json()["assets"]} \
            == expected
        # Adding the sources back recovers keyed and legacy history without a refetch.
        draft = config.model_dump(mode="json")
        draft["workflows"][0]["sources"].extend([
            {"id": key, "url": f"https://fixture.example/twitter/user/{key}"}
            for key in REMOVED_ACCOUNTS
        ])
        save(client, draft)
        assert set(guid_nodes(client.get("/feeds/x-subscriptions.xml"))) == {
            *(guid for guid, _ in null_values), *("known-" + key for key in REMOVED_ACCOUNTS),
        }
    assert snapshot(database) == before


@pytest.mark.parametrize("history_table", ["entries", "source_state"])
def test_historical_identity_can_come_from_either_table_outside_feed_window(
    tmp_path, history_table,
):
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    with closing(database.connect()) as db, db:
        if history_table == "entries":
            db.execute("DELETE FROM source_state")
        else:
            db.execute("DELETE FROM entries")
    # The hidden NULL is newest. A valid older row must still fill keep_latest=1.
    store.ingest("emollick", [item("older-current", days=1)], {}, [])
    seed_null(store, [REMOVED_POSTS[1]])
    before = snapshot(database)
    with TestClient(create_app(settings(keep_latest=1), tmp_path,
                               fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/x-subscriptions.xml"))) == {"older-current"}
    assert snapshot(database) == before


@pytest.mark.parametrize("link", [
    "https://x.com/LOOKONCHAIN/status/123?ref=fixture#post",
    "https://twitter.com/LookOnChain/status/123",
])
def test_removed_user_matching_is_case_insensitive_for_x_and_twitter(tmp_path, link):
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    seed_null(store, [("legacy", link)])
    with TestClient(create_app(settings(), tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert not guid_nodes(client.get("/feeds/x-subscriptions.xml"))


@pytest.mark.parametrize("link", [
    "", "https://x.com/lookonchain/status/not-numeric",
    "https://example.org/lookonchain/status/123", "https://x.com/lookonchain_extra/status/123",
    "https://x.com/lookonchain/status/123", "https://github.com/old/repo/releases/tag/v1",
])
def test_unknown_nulls_do_not_borrow_history_from_another_workflow(tmp_path, link):
    database = Database(tmp_path / "_pipeline.sqlite3")
    seed_history(database, workflow_id="other-workflow")
    store = Store(database, "x-subscriptions")
    seed_null(store, [("legacy", link)])
    with TestClient(create_app(settings(), tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/x-subscriptions.xml"))) == {"legacy"}


def test_nine_current_github_nulls_survive_with_removed_account_history(tmp_path):
    repositories = {"rsshub": "DIYgod/RSSHub", "cpa": "router-for-me/CLIProxyAPI",
                    "karakeep": "karakeep-app/karakeep", "claude-code": "anthropics/claude-code"}
    config = Config.model_validate({"workflows": [{
        "id": "software-updates", "interval": "1d", "enabled": False, "view": "notification",
        "sources": [{"id": key, "url": f"https://github.com/{repo}/releases.atom"}
                    for key, repo in repositories.items()],
    }]})
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database, workflow_id="software-updates")
    values = [(f"github-{index}", f"https://github.com/{repo}/releases/tag/v{index}")
              for index, repo in enumerate([*repositories.values()] * 2 + [repositories["rsshub"]])]
    seed_null(store, values)
    before = snapshot(database)
    with TestClient(create_app(config, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        nodes = guid_nodes(client.get("/feeds/software-updates.xml"))
        assert set(nodes) == {guid for guid, _ in values}
        assert all(node.find("source") is not None for node in nodes.values())
    assert snapshot(database) == before


@pytest.mark.parametrize("keys", [("replacement",), ("replacement", "duplicate")])
def test_current_x_url_wins_over_removed_historical_key(tmp_path, keys):
    config = settings()
    draft = config.model_dump(mode="json")
    draft["workflows"][0]["sources"].extend([
        {"id": key, "url": f"https://fixture.example/twitter/user/LookOnChain?variant={key}",
         "enabled": index == 0}
        for index, key in enumerate(keys)
    ])
    config = Config.model_validate(draft)
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    seed_null(store, [REMOVED_POSTS[0]])
    before = snapshot(database)
    with TestClient(create_app(config, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/x-subscriptions.xml"))) == {REMOVED_POSTS[0][0]}
    assert snapshot(database) == before


def test_null_direct_subscription_identity_keeps_its_history(tmp_path):
    config = Config.model_validate({
        "workflows": [{"id": "direct-lookonchain", "kind": "direct", "view": "social",
                       "enabled": False, "interval": "1d",
                       "sources": [{"url": "https://fixture.example/direct.xml"}]}],
        "subscriptions": [{"id": "lookonchain", "workflow_id": "direct-lookonchain",
                           "kind": "direct", "view": "social", "title": "Direct fixture"}],
    })
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database, workflow_id="direct-lookonchain")
    seed_null(store, [REMOVED_POSTS[0]])
    before = snapshot(database)
    with TestClient(create_app(config, tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/direct-lookonchain.xml"))) == {
            "known-lookonchain", REMOVED_POSTS[0][0],
        }
    assert snapshot(database) == before


@pytest.mark.parametrize("link", [
    "https://x.com/lookonchain_extra/status/123",
    "https://x.com/lookonchain/status/not-numeric",
    "https://example.org/lookonchain/status/123",
    "https://github.com/lookonchain/repo/releases/tag/v1",
])
def test_local_history_does_not_hide_links_without_exact_x_identity(tmp_path, link):
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    seed_null(store, [("legacy", link)])
    with TestClient(create_app(settings(), tmp_path, fetcher=NotModified(), ai=UnusedAI())) as client:
        assert set(guid_nodes(client.get("/feeds/x-subscriptions.xml"))) == {"legacy"}


@pytest.mark.parametrize("limit, expected", [(0, set()), (1, {"newer"}),
                                            (-1, {"older", "newer"})])
def test_legacy_filter_preserves_store_limit_semantics(tmp_path, limit, expected):
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), "fixture")
    store.ingest("current", [item("older", days=1), item("newer")], {}, [])
    assert {entry.item.guid for entry in store.latest_entries(limit, include=lambda entry: True)} \
        == expected


def test_cached_null_audio_and_private_podcast_feed_use_same_history_rule(tmp_path):
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = seed_history(database)
    values = [REMOVED_POSTS[0], CURRENT_POST, ("unknown", "")]
    seed_null(store, values, audio=True)
    before = snapshot(database)
    with TestClient(create_app(settings("podcast", keep_latest=1), tmp_path,
                               fetcher=NotModified(), ai=UnusedAI())) as client:
        audio = client.app.state.audio
        for guid, link in values:
            asset_id = native_id("x-subscriptions", guid)
            # Model previously cached assets, including parents outside the RSS window.
            audio._register("x-subscriptions", item(guid, link=link, audio=True), "native", asset_id)
            folder = audio.root / asset_id
            folder.mkdir()
            path = folder / "fixture.mp3"
            path.write_bytes(b"fixture audio")
            audio.store.update_asset(asset_id, storage_key=str(path.relative_to(audio.root)),
                                     state="cached", duration=10)
            audio.store.set_library(asset_id, True)
        expected = {CURRENT_POST[0], "unknown"}
        assert {asset["guid"] for asset in client.get("/reader/api/audio").json()["assets"]} \
            == expected
        token = audio.store.rotate_token()
        assert set(guid_nodes(client.get(f"/podcast/p/{token}/feed.xml"))) == {
            "urn:rss-audio:" + native_id("x-subscriptions", guid) for guid in expected
        }
        assert len(audio.store.assets()) == 3
        assert len(audio.store.library()["entries"]) == 3
    assert snapshot(database) == before
