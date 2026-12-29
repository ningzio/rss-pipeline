import asyncio
import json
import math
import shutil
import threading
import time
from array import array
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from rss_pipeline.ai import AIClients, ResolvedAI, SpeechChunk
from rss_pipeline.app import _render_feed, create_app
from rss_pipeline.audio import AudioService, narration_text, native_id, split_narration
from rss_pipeline.audio_media import PublicMedia
from rss_pipeline.audio_routes import ITUNES_NS
from rss_pipeline.config import Config, SourceConfig
from rss_pipeline.config_db import ConfigDB
from rss_pipeline.items import Artifact, AudioEnclosure, Item, PodcastMetadata, parse_source_feed
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, FeedEntry, Store

AUTH = {"Authorization": "Bearer audio-fixture-only"}
MODEL = "gemini-3.8-flash-tts"


def article(guid="urn:fixture:article", **overrides):
    return Item(guid=guid, title="中英混排的文章 Gemini API", link="https://fixture.example/article",
                published=datetime(2026, 12, 1, tzinfo=UTC), source="夹具声音",
                content=overrides.pop("content", "<p>原文正文。Chinese and English stay together.</p>"),
                summary="", **overrides)


class NotModified:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


class FixtureSpeech:
    def __init__(self):
        self.calls = []

    async def synthesize(self, model, text, voice):
        self.calls.append((model.model, text, voice))
        second = array("h", (int(3000 * math.sin(index * 2 * math.pi * 440 / 24000))
                             for index in range(24000))).tobytes()
        from rss_pipeline.audio import narration_seconds
        data = second * max(1, math.ceil(narration_seconds(text)))
        return SpeechChunk(data, {"prompt_tokens": 12, "completion_tokens": 13})


@pytest.fixture
def audio_app(tmp_path, monkeypatch):
    monkeypatch.setenv("RSS_PIPELINE_ADMIN_TOKEN", "audio-fixture-only")
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    config = Config.model_validate({
        "ai": {"providers": [{"id": "fixture", "source": "custom", "name": "Fixture CPA",
                              "protocol": "openai-chat", "api_base": "https://fixture.example/v1",
                              "models": [{"id": MODEL}]}]},
        "workflows": [{"id": "articles", "interval": "1d", "sources": [
            {"id": "source", "url": "https://fixture.example/rss"},
        ]}],
    })
    database = Database(tmp_path / "_pipeline.sqlite3")
    store = Store(database, "articles")
    store.ingest("source", [article(), article("native", audio=[AudioEnclosure(
        url="https://cdn.fixture.example/program.mp3?signature=fixture-private", mime_type="audio/mpeg",
        byte_length=20000,
    )], podcast=PodcastMetadata(duration_seconds=42, image_url="https://cdn.fixture.example/cover.jpg"))],
                 {}, [])
    ai = FixtureSpeech()
    app = create_app(config, tmp_path, fetcher=NotModified(), ai=ai)
    return app, config, ai, database


def wait_for(client, asset_id, state="ready"):
    for _ in range(500):
        assets = client.get("/reader/api/audio").json()["assets"]
        asset = next((asset for asset in assets if asset["id"] == asset_id), None)
        if asset and asset["state"] == state:
            return asset
        time.sleep(0.02)
    raise AssertionError(f"asset did not become {state}: {asset}")


@pytest.mark.parametrize("atom", [False, True])
def test_native_enclosures_and_itunes_survive_parse_storage_and_output(tmp_path, atom):
    inner = ('<itunes:duration>01:02:03</itunes:duration><itunes:season>2</itunes:season>'
             '<itunes:episode>18</itunes:episode><itunes:episodeType>bonus</itunes:episodeType>'
             '<itunes:explicit>yes</itunes:explicit><itunes:author>Host &amp; Guest</itunes:author>'
             '<itunes:image href="/episode.jpg"/>')
    if atom:
        xml = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:itunes="' + ITUNES_NS + '">'
               '<title>节目</title><entry><id>episode-1</id><title>原声</title>'
               '<link rel="enclosure" href="/episode.mp3?sig=fixture" type="audio/mpeg" length="20000"/>'
               '<content type="html">节目说明</content>' + inner + '</entry></feed>')
    else:
        xml = ('<rss version="2.0" xmlns:itunes="' + ITUNES_NS + '"><channel><title>节目</title>'
               '<itunes:image href="/show.jpg"/><item><guid>episode-1</guid><title>原声</title>'
               '<description>节目说明</description>'
               '<enclosure url="/episode.mp3?sig=fixture" type="audio/mpeg" length="20000"/>'
               '<enclosure url="/movie.mp4" type="video/mp4"/>' + inner + '</item></channel></rss>')
    source = SourceConfig(id="fixture", url="https://fixture.example/rss", media_public=True,
                          view="podcast")
    parsed = parse_source_feed(xml.encode(), source, str(source.url))
    item = parsed.items[0]
    assert item.audio[0].url == "https://fixture.example/episode.mp3?sig=fixture"
    assert len(item.audio) == 1
    assert item.audio[0].byte_length == 20000
    assert item.podcast.duration_seconds == 3723
    assert item.podcast.season == 2 and item.podcast.episode == 18
    assert item.podcast.explicit is True
    assert item.podcast.image_url == "https://fixture.example/episode.jpg"
    store = Store(Database(tmp_path / "data.sqlite3"), "show")
    store.ingest(source.key, [item], {}, [])
    assert store.latest(1)[0] == item
    config = Config(workflows=[{"id": "show", "sources": [source], "interval": "1d"}])
    body = _render_feed(config.workflows[0], "https://reader.example/feeds/show.xml",
                        [FeedEntry(item, source.key, parsed.title)])
    output = ET.fromstring(body).find("channel/item")
    assert output.find("enclosure").attrib == {
        "url": item.audio[0].url, "type": "audio/mpeg", "length": "20000",
    }
    assert output.findtext(f"{{{ITUNES_NS}}}duration") == "3723"
    assert output.findtext(f"{{{ITUNES_NS}}}explicit") == "true"
    assert output.findtext(f"{{{ITUNES_NS}}}author") == "Host & Guest"
    config.workflows[0].sources[0].media_public = False
    private_body = _render_feed(config.workflows[0], "https://reader.example/rss",
                                [FeedEntry(item, source.key, parsed.title)])
    assert item.audio[0].url.encode() not in private_body
    private_output = ET.fromstring(private_body).find("channel/item")
    assert [enclosure.get("type") for enclosure in private_output.findall("enclosure")] == (
        [] if atom else ["video/mp4"]
    )
    assert private_output.find(f"{{{ITUNES_NS}}}duration") is None


@pytest.mark.parametrize("player_markup", [
    '<description><![CDATA[<iframe src="https://player.bilibili.com/player.html?bvid=BV1xx411c7mD">'
    '</iframe><p>Upstream body</p>]]></description>',
    '<media:player url="https://player.bilibili.com/player.html?bvid=BV1xx411c7mD"/>',
])
def test_audio_and_video_metadata_coexist_on_backfill_and_output(tmp_path, player_markup):
    source = SourceConfig(id="mixed", url="https://fixture.example/rss", media_public=True)
    xml = ('<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" '
           f'xmlns:itunes="{ITUNES_NS}"><channel><title>Mixed media</title><item>'
           '<guid>mixed-episode</guid><title>Video with audio edition</title>' + player_markup
           + '<enclosure url="/episode.mp3" type="audio/mpeg" length="20000"/>'
           '<itunes:duration>01:02</itunes:duration></item></channel></rss>')
    item = parse_source_feed(xml.encode(), source, str(source.url)).items[0]
    player_url = "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&autoplay=0"
    assert item.embed_url == player_url
    assert item.audio[0].url == "https://fixture.example/episode.mp3"
    assert item.podcast.duration_seconds == 62
    assert "iframe" not in item.content
    original = item.model_copy(update={"audio": [], "podcast": None, "video": None, "enclosures": [],
                                       "content": "<p>Already processed body</p>"})
    fetched_at = datetime(2026, 12, 1, tzinfo=UTC)
    store = Store(Database(tmp_path / "mixed.sqlite3"), "mixed")
    assert store.ingest(source.key, [original], {}, [], fetched_at=fetched_at) == 1
    assert store.ingest(source.key, [item], {}, []) == 0
    entries = store.latest_entries(10)
    assert len(entries) == 1
    saved = entries[0].item
    assert saved.content == original.content
    assert saved.published is None
    assert (saved.embed_url, saved.audio, saved.podcast) == (item.embed_url, item.audio, item.podcast)
    config = Config(workflows=[{"id": "mixed", "sources": [source], "interval": "1d"}])
    output = ET.fromstring(_render_feed(config.workflows[0], "https://reader.example/rss",
                                       entries)).find("channel/item")
    assert output.find("{http://search.yahoo.com/mrss/}player").get("url") == player_url
    assert len(output.findall("enclosure")) == 1
    assert output.find("enclosure").attrib == {
        "url": item.audio[0].url, "type": "audio/mpeg", "length": "20000",
    }
    assert output.findtext(f"{{{ITUNES_NS}}}duration") == "62"
    assert parsedate_to_datetime(output.findtext("pubDate")) == fetched_at
    assert output.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") == original.content


def test_projected_audio_article_preserves_video_descriptor(audio_app):
    app, _, ai, database = audio_app
    store = Store(database, "articles")
    item = store.published_item("native")
    video_item = Item.model_validate({
        **item.model_dump(),
        "embed_url": "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD",
    })
    assert store.ingest("source", [video_item], {}, []) == 0
    with TestClient(app) as client:
        assets = client.get("/reader/api/audio").json()["assets"]
        native = next(asset for asset in assets if asset["kind"] == "native")
        response = client.get(f"/reader/api/audio/assets/{native['id']}/article")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "html": item.body, "video": video_item.video.model_dump(mode="json"),
        }
        assert not ai.calls


@pytest.mark.parametrize("content", ["<p>Original audio article.</p>", ""])
def test_projected_audio_article_never_merges_ai_artifacts(audio_app, content):
    app, _, ai, database = audio_app
    store = Store(database, "articles")
    item = store.published_item("native").model_copy(update={
        "content": content, "summary": "Source excerpt", "artifacts": [
            Artifact(kind="translation", position="lead", format="html", body="<p>译文</p>",
                     action="ai_translate", action_index=0),
        ],
    })
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET item=? WHERE workflow_id='articles' AND guid='native'",
                   (item.model_dump_json(),))
    with TestClient(app) as client:
        assets = client.get("/reader/api/audio").json()["assets"]
        native = next(asset for asset in assets if asset["kind"] == "native")
        response = client.get(f"/reader/api/audio/assets/{native['id']}/article")
        assert response.status_code == 200
        assert response.json()["html"] == (content or item.summary)
        assert store.published_item("native") == item
        assert not ai.calls


def test_metadata_backfill_does_not_rewrite_body_publish_or_run_actions(tmp_path):
    store = Store(Database(tmp_path / "data.sqlite3"), "test")
    before = article(content="<p>Already rewritten body</p>")
    store.ingest("s", [before], {"etag": '"fixture"'}, [])
    after = before.model_copy(update={"content": "<p>Original upstream body</p>", "audio": [
        AudioEnclosure(url="https://fixture.example/file.mp3", mime_type="audio/mpeg"),
    ]})
    with closing(store.database.connect()) as db, db:
        snapshot = tuple(db.execute("SELECT id,sort_date,state,plan,next_action FROM entries").fetchone())
        db.execute("UPDATE source_state SET audio_version=0")
    assert store.needs_audio_refresh("s")
    assert store.validators("s") == {"If-None-Match": '"fixture"'}
    assert store.ingest("s", [after], {"etag": '"fixture-v2"'}, []) == 0
    with closing(store.database.connect()) as db:
        assert snapshot == tuple(db.execute("SELECT id,sort_date,state,plan,next_action FROM entries").fetchone())
        assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0
    assert store.latest(1)[0].content == before.content
    assert store.latest(1)[0].audio == after.audio
    assert store.validators("s") == {"If-None-Match": '"fixture-v2"'}
    assert not store.needs_audio_refresh("s")


def test_snapshot_normalizes_body_without_artifacts_and_bounds_long_segments():
    item = article(content="<p>正文 Chinese 3.14 API.</p><pre>print(secret)</pre><table><tr><td>table data</td></tr></table>")
    text = narration_text(item)
    assert "print" not in text and "table data" not in text
    assert "正文 Chinese 3.14 API." in text
    parts = split_narration("段落文字。" * 700 + "\n\nGemini API 3.14, Dr. Smith reads English. " * 40)
    assert all(0 < len(part) <= 650 for part in parts)
    assert len(parts) > 5


def test_anonymous_generation_and_csrf_cannot_create_a_paid_job(audio_app):
    app, _, ai, database = audio_app
    with TestClient(app, base_url="https://testserver") as client:
        for url in ("/reader/api/audio", "/reader/api/audio"):
            response = client.get(url)
            assert response.status_code == 200 and not response.json()["authenticated"]
            assert "signature=fixture-private" not in response.text
        value = {"workflow_id": "articles", "guid": article().guid}
        origin = {"Origin": "https://testserver"}
        assert client.post("/reader/api/audio/jobs", json=value, headers=origin).status_code == 401
        assert client.post("/reader/api/audio/assets/unknown/retry", headers=origin).status_code == 401
        with closing(database.connect()) as db:
            for table in ("ai_usage", "reader_ai_generations", "audio_jobs"):
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert client.post("/reader/api/auth/login", json={"token": "audio-fixture-only"},
                           headers={"Origin": "https://testserver"}).status_code == 200
        assert client.post("/reader/api/audio/jobs", json=value).status_code == 403
        assert client.post("/reader/api/audio/jobs", json=value,
                           headers={"Origin": "https://other.example"}).status_code == 403
        assert not ai.calls
        with closing(database.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM audio_jobs").fetchone()[0] == 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
def test_tts_dedup_real_encoding_public_range_and_private_token_lifecycle(audio_app):
    app, _, ai, database = audio_app
    with TestClient(app, base_url="https://testserver") as client:
        data = {"workflow_id": "articles", "guid": article().guid}
        first = client.post("/reader/api/audio/jobs", json=data, headers=AUTH)
        assert first.status_code == 202
        asset_id = first.json()["id"]
        assert client.post("/reader/api/audio/jobs", json=data, headers=AUTH).json()["id"] == asset_id
        asset = wait_for(client, asset_id)
        assert len(ai.calls) == 1 and ai.calls[0][0] == MODEL
        assert asset["duration"] > 0 and asset["byte_length"] > 100
        assert client.post("/reader/api/audio/jobs", json=data, headers=AUTH).json()["state"] == "ready"
        assert len(ai.calls) == 1
        public = client.get(asset["media_url"])
        assert public.status_code == 200 and public.headers["content-type"] == "audio/mpeg"
        assert public.headers["accept-ranges"] == "bytes"
        for method in (client.get, client.head):
            ranged = method(asset["media_url"], headers={"Range": "bytes=0-1"})
            assert ranged.status_code == 206 and ranged.headers["content-length"] == "2"
        assert client.get(asset["media_url"], headers={"Range": "bytes=99999999-"}).status_code == 416
        subscription = client.post("/reader/api/audio/subscription", headers=AUTH).json()["url"]
        xml = client.get(subscription)
        assert xml.status_code == 200 and xml.headers["referrer-policy"] == "no-referrer"
        assert ET.fromstring(xml.content).findtext("channel/title") == "我的听单 · 漫读"
        item = ET.fromstring(xml.content).find("channel/item")
        enclosure = item.find("enclosure")
        assert enclosure.attrib["length"] == str(len(public.content))
        private_url = enclosure.attrib["url"]
        assert client.get(private_url).content == public.content
        assert client.head(private_url).headers["content-length"] == str(len(public.content))
        assert client.get(private_url, headers={"Range": "bytes=0-1"}).status_code == 206
        guid = item.findtext("guid")
        old_etag = xml.headers["etag"]
        assert client.get(subscription, headers={"If-None-Match": "W/" + old_etag}).status_code == 304
        replacement = client.post("/reader/api/audio/subscription", headers=AUTH).json()["url"]
        assert client.get(subscription, headers={"If-None-Match": old_etag}).status_code == 404
        assert client.get(private_url).status_code == 404
        assert ET.fromstring(client.get(replacement).content).findtext("channel/item/guid") == guid
        assert client.get("/reader/api/audio/library", headers=AUTH).json()["feed_enabled"]
        assert subscription not in client.get("/reader/api/audio/library", headers=AUTH).text
        with closing(database.connect()) as db:
            assert subscription.rsplit("/", 2)[1] not in str(list(db.execute("SELECT * FROM podcast_tokens")))
            assert db.execute("SELECT text_snapshot FROM audio_jobs").fetchone()[0].startswith(article().title)
        assert client.delete("/reader/api/audio/subscription", headers=AUTH).status_code == 200
        assert client.get(replacement).status_code == 404


def test_native_playback_does_not_create_tts_and_progress_cas_is_independent(audio_app):
    app, _, ai, database = audio_app
    with TestClient(app) as client:
        assets = client.get("/reader/api/audio").json()["assets"]
        native = next(asset for asset in assets if asset["kind"] == "native")
        assert native["state"] == "available" and native["total_segments"] is None
        assert client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": "native"},
                           headers=AUTH).status_code == 409
        value = {"position": 30, "completed": False, "version": 0}
        assert client.put("/reader/api/audio/progress/" + native["id"], json=value).status_code == 401
        assert client.put("/reader/api/audio/progress/" + native["id"], json=value, headers=AUTH).json() == {"version": 1}
        assert client.put("/reader/api/audio/progress/" + native["id"], json=value, headers=AUTH).status_code == 409
        value.update(position=12, version=1)
        assert client.put("/reader/api/audio/progress/" + native["id"], json=value, headers=AUTH).status_code == 200
        queue = {"items": [native["id"], native["id"]], "version": 0}
        assert client.put("/reader/api/audio/queue", json=queue, headers=AUTH).status_code == 200
        saved = client.get("/reader/api/audio/library", headers=AUTH).json()
        assert saved["queue"] == [native["id"]]
        assert saved["progress"][native["id"]]["position"] == 12
        assert client.put("/reader/api/audio/queue", json=queue, headers=AUTH).status_code == 409
        assert not ai.calls
        with closing(database.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM action_runs").fetchone()[0] == 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
def test_failed_segment_retry_reuses_pcm_and_restart_never_replays_paid_calls(audio_app):
    app, _, ai, database = audio_app
    item = article(content="<p>长文分段不会重复收费。" * 150 + "</p>")
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET item=? WHERE guid=?", (item.model_dump_json(), item.guid))
    calls = []
    original = ai.synthesize
    async def flaky(model, text, voice):
        calls.append(text)
        if len(calls) == 2:
            raise ValueError("provider-specific private details")
        return await original(model, text, voice)
    ai.synthesize = flaky
    with TestClient(app) as client:
        asset_id = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": item.guid},
                               headers=AUTH).json()["id"]
        failed = wait_for(client, asset_id, "failed")
        assert failed["completed_segments"] == 1 and failed["error"] == "generation_failed"
        retry = f"/reader/api/audio/assets/{asset_id}/retry"
        job = app.state.audio.store.job(asset_id)
        assert client.post(retry, headers={"Origin": "http://testserver"}).status_code == 401
        assert app.state.audio.store.job(asset_id) == job and len(calls) == 2
        assert client.post(retry, headers=AUTH).status_code == 200
        wait_for(client, asset_id)
        assert calls.count(calls[0]) == 1
    count = len(calls)
    with TestClient(app) as client:
        assert client.get("/reader/api/audio").status_code == 200
        assert len(calls) == count


def test_litellm_audio_adapter_uses_registry_and_returns_only_valid_audio(monkeypatch):
    provider = Config.model_validate({"ai": {"providers": [{"id": "cpa", "name": "CPA",
        "source": "custom", "api_base": "https://fixture.example/v1", "protocol": "openai-chat",
        "models": [{"id": MODEL}]}]}}).ai.providers[0]
    fake = AsyncMock(return_value={"content": b"RIFF" + b"\0\0" * 2400,
                                  "usage": {"prompt_tokens": 7, "private_key": "must-not-store"}})
    import litellm
    monkeypatch.setattr(litellm, "aspeech", fake)
    result = asyncio.run(AIClients({"CPA_API_KEY": "fixture-only"}).synthesize(
        ResolvedAI(provider, MODEL), "中文 English API", "Kore",
    ))
    assert result.data == b"RIFF" + b"\0\0" * 2400 and result.usage == {"prompt_tokens": 7}
    arguments = fake.call_args.kwargs
    assert arguments["model"] == "openai/" + MODEL
    assert arguments["input"] == "中文 English API"
    assert arguments["voice"] == "Kore" and arguments["response_format"] == "wav"
    assert arguments["max_retries"] == 0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
@pytest.mark.parametrize(("status", "attempts"), [(None, 2), (408, 2), (429, 4)])
def test_paid_retries_bound_uncertain_calls_and_persist_submission(audio_app, monkeypatch, status, attempts):
    from rss_pipeline.audio import _retry_delay

    app, _, ai, database = audio_app
    submissions = []

    async def failed_speech(model, text, voice):
        with closing(database.connect()) as db:
            usage = json.loads(db.execute("SELECT usage FROM audio_jobs").fetchone()[0])
        submissions.append(usage[-1])
        assert usage[-1]["state"] == "submitted"
        error = TimeoutError("private upstream response") if status is None else RuntimeError("private upstream response")
        if status is not None:
            error.status_code = status
        raise error

    ai.synthesize = failed_speech
    monkeypatch.setattr("rss_pipeline.audio._retry_delay", lambda error, attempt:
                        0 if _retry_delay(error, attempt) is not None else None)
    with TestClient(app) as client:
        response = client.post("/reader/api/audio/jobs", headers=AUTH,
                               json={"workflow_id": "articles", "guid": article().guid})
        asset_id = response.json()["id"]
        failed = wait_for(client, asset_id, "failed")
        assert failed["error"] == "generation_failed"
        assert len(submissions) == attempts
        usage = json.loads(app.state.audio.store.job(asset_id)["usage"])
        assert [entry["attempt"] for entry in usage] == list(range(1, attempts + 1))
        assert {entry["state"] for entry in usage} == {"uncertain" if status != 429 else "failed"}
        assert all(entry["possible_duplicate_billing"] is (status != 429) for entry in usage)
        assert "private upstream" not in json.dumps(usage)


@pytest.mark.parametrize("url", ["http://127.0.0.1/file.mp3", "http://169.254.169.254/metadata",
                                 "file:///private/file.mp3", "https://user:pass@example.org/a"])
def test_media_gateway_rejects_non_public_or_credentialed_targets(url):
    media = PublicMedia(None)
    with pytest.raises(ValueError):
        asyncio.run(media.open(url))


def test_podcast_config_migration_is_private_idempotent_and_preserves_data(audio_app):
    app, config, _, database = audio_app
    with TestClient(app):
        repository = ConfigDB(database)
        before = repository.load()[1]
    with closing(database.connect()) as db, db:
        for table in ("config_sources", "config_subscriptions"):
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            sql = sql.replace(table, table + "_old", 1).replace(", 'podcast'", "").replace(",'podcast'", "")
            db.execute(sql)
            db.execute(f"INSERT INTO {table}_old SELECT * FROM {table}")
            db.execute(f"DROP TABLE {table}")
            db.execute(f"ALTER TABLE {table}_old RENAME TO {table}")
    repository = ConfigDB(database)
    assert repository.load()[1] == before
    backup = database.path.with_name(database.path.name + ".pre-podcast-config.bak")
    assert backup.is_file() and backup.stat().st_mode & 0o777 == 0o600
    modified = backup.stat().st_mtime_ns
    ConfigDB(database)
    assert backup.stat().st_mtime_ns == modified
    assert native_id("articles", "native") != native_id("other", "native")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
def test_code_and_table_omissions_require_explicit_confirmation(audio_app):
    app, _, ai, database = audio_app
    item = article(content="<p>保留这段正文与有意义的图注。</p><pre>do_not_read_fixture_code()</pre>"
                           "<table><tr><td>omit_fixture_table</td></tr></table>"
                           "<figure><img src='https://fixture.example/photo'><figcaption>有意义图注</figcaption></figure>")
    with closing(database.connect()) as db, db:
        db.execute("UPDATE entries SET item=? WHERE guid=?", (item.model_dump_json(), item.guid))
    with TestClient(app) as client:
        value = {"workflow_id": "articles", "guid": item.guid}
        response = client.post("/reader/api/audio/jobs", json=value, headers=AUTH)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "confirm_omissions"
        assert not ai.calls
        value["confirm_omissions"] = True
        asset_id = client.post("/reader/api/audio/jobs", json=value, headers=AUTH).json()["id"]
        asset = wait_for(client, asset_id)
        assert asset["metadata"]["omissions"]
        assert "有意义图注" in ai.calls[0][1]
        assert "omit_fixture_table" not in ai.calls[0][1] and "do_not_read" not in ai.calls[0][1]


def test_cancel_and_restart_do_not_replay_ambiguous_paid_requests(audio_app):
    app, _, _, database = audio_app
    class SlowSpeech:
        calls = 0
        async def synthesize(self, *args):
            self.calls += 1
            await asyncio.Event().wait()
    slow = SlowSpeech()
    with TestClient(app) as client:
        app.state.audio_ai = slow
        asset_id = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": article().guid},
                               headers=AUTH).json()["id"]
        wait_for(client, asset_id, "generating")
        assert client.post("/reader/api/audio/assets/" + asset_id + "/cancel", headers=AUTH).status_code == 200
        wait_for(client, asset_id, "cancelled")
        assert slow.calls == 1
        with closing(database.connect()) as db:
            assert db.execute("SELECT state FROM entries WHERE guid=?", (article().guid,)).fetchone()[0] == "published"
    with TestClient(app) as client:
        wait_for(client, asset_id, "cancelled")
        assert slow.calls == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
def test_native_snapshot_starts_only_after_library_and_feed_opt_in(audio_app):
    app, _, ai, _ = audio_app
    with TestClient(app) as client:
        asset_id = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": article().guid},
                               headers=AUTH).json()["id"]
        tts = wait_for(client, asset_id)
        media = client.get(tts["media_url"]).content
        class DownloadFixture:
            calls = 0
            async def download(self, url, path, max_bytes):
                self.calls += 1
                assert max_bytes == 256 << 20
                path.write_bytes(media)
        downloader = DownloadFixture()
        app.state.audio.media = downloader
        native = next(a for a in client.get("/reader/api/audio").json()["assets"] if a["kind"] == "native")
        assert client.put("/reader/api/audio/library/" + native["id"], json={"present": True}, headers=AUTH).status_code == 200
        assert downloader.calls == 0
        url = client.post("/reader/api/audio/subscription", headers=AUTH).json()["url"]
        ready = wait_for(client, native["id"], "cached")
        assert downloader.calls == 1 and ready["cached"]
        assert len(ai.calls) == 1
        metadata = {"author": "Host & Guest", "season": 2, "episode": 18,
                    "episode_type": "bonus", "explicit": True}
        app.state.audio.store.update_asset(native["id"], metadata=json.dumps(metadata))
        channel = ET.fromstring(client.get(url).content).find("channel")
        items = channel.findall("item")
        assert len(items) == 2
        assert all(item.find("enclosure").attrib["url"].endswith(".mp3") for item in items)
        assert channel.findtext(f"{{{ITUNES_NS}}}block") == "yes"
        assert channel.findtext(f"{{{ITUNES_NS}}}explicit") == "true"
        native_item = next(item for item in items if item.findtext("title") == native["title"])
        assert native_item.findtext(f"{{{ITUNES_NS}}}author") == "Host & Guest"
        assert native_item.findtext(f"{{{ITUNES_NS}}}season") == "2"
        assert native_item.findtext(f"{{{ITUNES_NS}}}episode") == "18"
        assert native_item.findtext(f"{{{ITUNES_NS}}}episodeType") == "bonus"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required for audio integration")
def test_retired_feed_episode_keeps_seven_day_download_lease(audio_app, monkeypatch):
    app, _, _, _ = audio_app
    with TestClient(app) as client:
        asset_id = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": article().guid},
                               headers=AUTH).json()["id"]
        wait_for(client, asset_id)
        feed_url = client.post("/reader/api/audio/subscription", headers=AUTH).json()["url"]
        enclosure = ET.fromstring(client.get(feed_url).content).find("channel/item/enclosure").attrib["url"]
        assert client.put("/reader/api/audio/library/" + asset_id, json={"present": False}, headers=AUTH).status_code == 200
        assert not ET.fromstring(client.get(feed_url).content).findall("channel/item")
        assert client.get(enclosure).status_code == 200
        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now + 8 * 86400)
        assert client.get(enclosure).status_code == 404


def test_cleanup_protects_queue_pins_feed_and_recent_distribution(audio_app, monkeypatch):
    app, _, _, _ = audio_app
    cleanup_finished = threading.Event()
    cleanup = AudioService.cleanup

    def synchronized_cleanup(audio):
        try:
            cleanup(audio)
        finally:
            cleanup_finished.set()

    # The app starts maintenance as soon as the TestClient lifespan begins.
    # Wait for its initial pass before creating old files, otherwise that pass
    # can delete a file before the test has registered its protection relation.
    monkeypatch.setattr(AudioService, "cleanup", synchronized_cleanup)
    with TestClient(app) as client:
        assert cleanup_finished.wait(timeout=5)
        audio = app.state.audio
        ids = ("unreferenced", "pinned", "queued", "published", "grace")
        for asset_id in ids:
            audio._register("articles", article(asset_id), "tts", asset_id,
                            last_access=time.time() - 40 * 86400)
            path = audio.root / asset_id
            path.mkdir()
            (path / "episode.mp3").write_bytes(b"fixture bytes")
            audio.store.update_asset(asset_id, storage_key=asset_id + "/episode.mp3", state="ready")
        audio.store.set_library("pinned", True, pinned=True)
        audio.store.set_library("published", True)
        audio.store.save_queue(["queued"], True, 0)
        audio.store.rotate_token()
        audio.store.sync_episodes()
        audio.store.update_asset("grace", protect_until=time.time() + 86400)
        audio.cleanup()
        assert audio.store.asset("unreferenced")["state"] == "expired"
        assert not audio.file(audio.store.asset("unreferenced"))
        for asset_id in ids[1:]:
            assert audio.file(audio.store.asset(asset_id))
        assert client.get("/reader/api/audio/assets/unreferenced/media").status_code == 404


def test_quota_rejects_new_generation_without_model_call(audio_app, monkeypatch):
    app, _, ai, _ = audio_app
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.audio, "storage_bytes", lambda: 12 * 1024**3)
        response = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": article().guid}, headers=AUTH)
        assert response.status_code == 507
        assert not ai.calls


def test_obviously_truncated_speech_is_rejected_before_publication(audio_app):
    app, _, _, _ = audio_app
    class TruncatedSpeech:
        async def synthesize(self, *args):
            return SpeechChunk(b"\0\0" * 2400, {})
    with TestClient(app) as client:
        app.state.audio_ai = TruncatedSpeech()
        asset_id = client.post("/reader/api/audio/jobs", json={"workflow_id": "articles", "guid": article().guid}, headers=AUTH).json()["id"]
        asset = wait_for(client, asset_id, "failed")
        assert asset["error"] == "invalid_audio"
        assert client.get(asset["media_url"]).status_code == 404


def test_protected_workflow_never_becomes_a_public_audio_endpoint(audio_app, monkeypatch):
    app, config, ai, _ = audio_app
    monkeypatch.setenv("FIXTURE_FEED_TOKEN", "fixture-feed-only")
    config.workflows[0].token_env = "FIXTURE_FEED_TOKEN"
    with TestClient(app) as client:
        assert not client.get("/reader/api/audio").json()["assets"]
        assert client.get("/reader/api/audio/assets/" + native_id("articles", "native") + "/media").status_code == 404
        assert not ai.calls


def test_removing_library_entry_atomically_removes_queue_and_rejects_old_queue_version(audio_app):
    app, _, ai, _ = audio_app
    with TestClient(app) as client:
        native = client.get("/reader/api/audio").json()["assets"][0]
        asset_id = native["id"]
        client.put("/reader/api/audio/library/" + asset_id, json={"present": True}, headers=AUTH)
        assert client.put("/reader/api/audio/queue", json={"items": [asset_id], "version": 0},
                          headers=AUTH).status_code == 200
        result = client.put("/reader/api/audio/library/" + asset_id,
                            json={"present": False}, headers=AUTH)
        assert result.json()["queue"] == [] and result.json()["queue_version"] == 2
        assert client.put("/reader/api/audio/queue", json={"items": [asset_id], "version": 1},
                          headers=AUTH).status_code == 409
        assert not ai.calls


def test_native_snapshot_retry_requires_library_and_feed_consent(audio_app):
    app, _, ai, _ = audio_app
    with TestClient(app) as client:
        native = client.get("/reader/api/audio").json()["assets"][0]
        endpoint = "/reader/api/audio/assets/" + native["id"] + "/retry"
        assert client.post(endpoint, headers=AUTH).status_code == 409
        client.put("/reader/api/audio/library/" + native["id"], json={"present": True}, headers=AUTH)
        assert client.post(endpoint, headers=AUTH).status_code == 409
        assert not app.state.audio.tasks and not ai.calls


def test_storage_pressure_evicts_lru_but_preserves_queue_pins_readers_and_leases(audio_app):
    app, _, _, _ = audio_app
    with TestClient(app) as client:
        client.get("/reader/api/audio")
        audio = app.state.audio
        now = time.time()
        ids = []
        for index in range(5):
            asset_id = str(index)
            audio._register("articles", article(str(index)), "tts", asset_id,
                            last_access=now - (5 - index) * 60)
            folder = audio.root / asset_id
            folder.mkdir()
            path = folder / "fixture.mp3"
            path.write_bytes(b"fixture" * 100)
            audio.store.update_asset(asset_id, storage_key=str(path.relative_to(audio.root)),
                                     state="ready")
            ids.append(asset_id)
        audio.store.save_queue([ids[1]], True, 0)
        audio.store.set_library(ids[2], True, pinned=True)
        audio.acquire_file(audio.store.asset(ids[3]))
        audio.store.update_asset(ids[4], protect_until=now + 86400)
        audio.soft_bytes = 1
        audio.cleanup()
        assert audio.store.asset(ids[0])["state"] == "expired"
        assert all(audio.file(audio.store.asset(asset_id)) for asset_id in ids[1:])
        audio.release_file(ids[3])


def test_native_catalog_refreshes_declared_metadata_without_replacing_cached_identity(audio_app):
    app, _, _, database = audio_app
    with TestClient(app) as client:
        initial = client.get("/reader/api/audio").json()["assets"][0]
        store = Store(database, "articles")
        original = store.published_item("native")
        changed = original.model_copy(update={
            "podcast": original.podcast.model_copy(update={"duration_seconds": 60}),
            "audio": [AudioEnclosure(url="https://cdn.fixture.example/new.mp3?signature=refreshed",
                                     mime_type="audio/mpeg", byte_length=30000)],
        })
        store.ingest("source", [changed], {}, [])
        refreshed = client.get("/reader/api/audio").json()["assets"][0]
        assert refreshed["id"] == initial["id"] and refreshed["duration"] == 60
        assert refreshed["byte_length"] == 30000 and "signature" not in str(refreshed)
        audio = app.state.audio
        folder = audio.root / refreshed["id"]
        folder.mkdir()
        path = folder / "fixed.mp3"
        path.write_bytes(b"immutable fixture")
        audio.store.update_asset(refreshed["id"], storage_key=str(path.relative_to(audio.root)),
                                 duration=59, byte_length=17, state="cached")
        cached = client.get("/reader/api/audio").json()["assets"][0]
        assert cached["duration"] == 59 and cached["byte_length"] == 17


def test_real_litellm_speech_transport_uses_registered_cpa_http_contract():
    """Exercise the installed SDK, not an aspeech mock; all traffic stays local."""
    received = []
    wav = b"RIFF" + b"\0\0" * 2400
    class SpeechHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))) )
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.end_headers()
            self.wfile.write(wav)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SpeechHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        provider = Config.model_validate({"ai": {"providers": [{
            "id": "fixture", "source": "custom", "name": "Fixture CPA", "protocol": "openai-chat",
            "api_base": f"http://127.0.0.1:{server.server_port}/v1", "models": [{"id": MODEL}],
        }]}}).ai.providers[0]
        result = asyncio.run(AIClients({provider.secret_name: "fixture-only"}).synthesize(
            ResolvedAI(provider, MODEL), "中文 English API", "Kore",
        ))
        assert result.data == wav and result.format == "wav"
        assert len(received) == 1 and received[0][0] == "/v1/audio/speech"
        assert received[0][1]["model"] == MODEL and received[0][1]["voice"] == "Kore"
        assert received[0][1]["input"] == "中文 English API" and received[0][1]["response_format"] == "wav"
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
