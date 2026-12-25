import asyncio
import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from lxml.html import fromstring

from rss_pipeline.app import create_app
from rss_pipeline.config import Config, WorkflowConfig, public_source_id
from rss_pipeline.config_file import validate_config
from rss_pipeline.items import parse_feed
from rss_pipeline.network import FetchResponse
from rss_pipeline.poller import Poller
from rss_pipeline.store import Database, Store

TECH = "https://example.org/tech.xml"
BLOG = "https://example.com/blog.xml"


def rss(*entries):
    rows = "".join(
        f"<item><guid isPermaLink='false'>{guid}</guid><title>{title}</title>"
        f"<link>https://example.org/{guid}</link><description>Feed body</description></item>"
        for guid, title in entries
    )
    return f'<rss version="2.0"><channel><title>Example</title>{rows}</channel></rss>'.encode()


def config(*urls, actions=(), keep_latest=10):
    return Config.model_validate(
        {
            "ai": {
                "providers": [
                    {
                        "id": "decision", "name": "Google", "source": "builtin",
                        "builtin_id": "google", "models": [{"id": "gemini-decision-1"}],
                    },
                    {
                        "id": "chat", "name": "Chat", "source": "custom",
                        "protocol": "openai-chat", "api_base": "https://cpa.example.net/v1",
                        "models": [{"id": "gpt-6.1-sol"}],
                    },
                ]
            },
            "workflows": [
                {
                    "id": "tech",
                    "sources": [{"url": url} for url in urls],
                    "interval": "10m",
                    "actions": list(actions),
                    "keep_latest": keep_latest,
                    "token_env": "TEST_FEED_TOKEN",
                }
            ],
        }
    )


class SourceResponses:
    def __init__(self, **responses):
        self.responses = responses
        self.requests = []

    async def get(self, url, *, headers=None, max_bytes):
        self.requests.append((url, dict(headers or {})))
        reply = self.responses[url].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return FetchResponse(reply[0], reply[1], reply[2], url)


class UnusedAI:
    async def decide(self, *args):
        raise AssertionError("unexpected AI call")

    async def summarize(self, *args):
        raise AssertionError("unexpected AI call")


def test_first_success_is_per_source_and_guids_do_not_collide(tmp_path):
    workflow = config(TECH, BLOG).workflows[0]
    fetcher = SourceResponses(
        **{
            TECH: [(200, {"etag": "t1"}, rss(("same", "Tech"))), (304, {}, b"")],
            BLOG: [OSError("offline"), (200, {"etag": "b1"}, rss(("same", "Blog")))],
        }
    )
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetcher, UnusedAI())
    asyncio.run(poller.run_once())
    assert [item.title for item in store.latest(10)] == ["Tech"]
    asyncio.run(poller.run_once())
    items = store.latest(10)
    assert {item.title for item in items} == {"Tech", "Blog"}
    assert len({item.guid for item in items}) == 2
    assert fetcher.requests[2:] == [(TECH, {"If-None-Match": "t1"}), (BLOG, {})]


def test_304_drains_a_durable_queue_after_restart(tmp_path):
    workflow = config(TECH).workflows[0]
    database = tmp_path / "_pipeline.sqlite3"
    source = workflow.sources[0]
    store = Store(Database(database), workflow.id)
    store.ingest(source.key, [], {}, [])
    items = parse_feed(rss(("new", "New article")), source, TECH)
    store.ingest(source.key, items, {"etag": "t2", "last-modified": "yesterday"}, [])
    assert store.latest(10) == []

    restarted = Store(Database(database), workflow.id)
    fetcher = SourceResponses(**{TECH: [(304, {}, b"")]})
    asyncio.run(Poller(workflow, restarted, fetcher, UnusedAI()).run_once())
    assert fetcher.requests == [(TECH, {"If-None-Match": "t2", "If-Modified-Since": "yesterday"})]
    assert [item.title for item in restarted.latest(10)] == ["New article"]


def test_invalid_response_leaves_source_validators_intact(tmp_path):
    workflow = config(TECH).workflows[0]
    fetcher = SourceResponses(
        **{
            TECH: [
                (200, {"etag": "t1"}, rss(("1", "Original"))),
                (200, {"etag": "bad"}, b"<html>proxy error</html>"),
                (304, {}, b""),
            ],
        }
    )
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetcher, UnusedAI())
    for _ in range(3):
        asyncio.run(poller.run_once())
    assert fetcher.requests[-1] == (TECH, {"If-None-Match": "t1"})
    assert [item.title for item in store.latest(5)] == ["Original"]


def test_rss_endpoint_checks_token_and_only_serves_latest(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    settings = config(TECH, keep_latest=1)
    fetcher = SourceResponses(
        **{TECH: [(200, {}, rss(("2", "New &amp; noteworthy"), ("1", "Older")))]}
    )
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), settings.workflows[0].id)
    asyncio.run(Poller(settings.workflows[0], store, fetcher, UnusedAI()).run_once())
    app = create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())
    with TestClient(app) as client:
        assert client.get("/feeds/tech.xml").status_code == 404
        assert client.get("/feeds/tech.xml?token=wrong").status_code == 404
        path = "/feeds/tech.xml?token=sample-token"
        reply = client.get(path)
        assert reply.status_code == 200
        assert reply.headers["content-type"].startswith("application/rss+xml")
        items = ET.fromstring(reply.content).findall("channel/item")
        assert [item.findtext("title") for item in items] == ["New & noteworthy"]
        assert items[0].findtext("guid").startswith("urn:rss-pipeline:")
        assert client.get(path, headers={"If-None-Match": reply.headers["etag"]}).status_code == 304


def test_rss_endpoint_is_public_when_workflow_has_no_token(tmp_path):
    settings = config(TECH)
    workflow = settings.workflows[0].model_copy(update={"token_env": None})
    settings = Config(workflows=[workflow])
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("1", "Public feed")))]})
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    app = create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())

    with TestClient(app) as client:
        reply = client.get("/feeds/tech.xml")
        assert reply.status_code == 200
        assert "Public feed" in reply.text


def test_reader_page_and_shell_routes_are_public(tmp_path, monkeypatch):
    monkeypatch.delenv("RSS_PIPELINE_ADMIN_TOKEN", raising=False)
    settings = Config(workflows=[config(TECH).workflows[0].model_copy(update={"token_env": None})])
    app = create_app(settings, tmp_path, fetcher=SourceResponses(**{TECH: []}), ai=UnusedAI())
    with TestClient(app) as client:
        page = client.get("/reader")
        slash_page = client.get("/reader/")
        assert page.status_code == 200
        assert slash_page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert "管理令牌" not in page.text
        assert "/reader/assets/reader.css?v=" in page.text
        manifest = client.get("/reader/manifest.webmanifest")
        assert manifest.status_code == 200
        worker = client.get("/reader/sw.js")
        assert worker.status_code == 200
        assert worker.headers["service-worker-allowed"] == "/reader"
        # The page, manifest and PWA shell must use the same cache-busted assets.
        assets = set(re.findall(r'"(/reader/assets/[^" ]+\?v=[^" ]+)"', page.text))
        assert len(assets) == 6
        versions = {asset.rsplit("?v=", 1)[1] for asset in assets}
        assert len(versions) == 1
        version = versions.pop()
        assert version == "20261220.001"
        assert f'"rss-reader-shell-{version}"' in worker.text
        manifest_url = f"/reader/manifest.webmanifest?v={version}"
        assert f'href="{manifest_url}"' in page.text
        assert f'"{manifest_url}"' in worker.text
        assert client.get(manifest_url).json() == manifest.json()
        script = client.get(f"/reader/assets/reader.js?v={version}").text
        assert f'"/reader/sw.js?v={version}"' in script
        assert client.get(f"/reader/sw.js?v={version}").text == worker.text
        for shell in (page.text, manifest.text, worker.text, script):
            assert "20261207.5" not in shell
        for asset in assets:
            assert f'"{asset}"' in worker.text
            response = client.get(asset)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
        for icon in manifest.json()["icons"]:
            assert icon["src"] in assets


def test_reader_fonts_are_public_self_hosted_versioned_assets(tmp_path):
    app = create_app(config(TECH), tmp_path, fetcher=SourceResponses(**{TECH: []}), ai=UnusedAI())
    with TestClient(app) as client:
        page = client.get("/reader").text
        version = re.search(r'reader.css\?v=([^" ]+)', page).group(1)
        css = client.get(f"/reader/assets/reader.css?v={version}").text
        assert f'fonts.css?v={version}' in css
        fonts = client.get(f"/reader/assets/fonts.css?v={version}")
        assert fonts.headers["cache-control"] == "no-store"
        assert "Reader Song" in fonts.text and "Literata" in fonts.text
        worker = client.get("/reader/sw.js").text
        assert f'"/reader/assets/fonts.css?v={version}"' in worker
        resources = re.findall(r"url\('([^']+)'\)", fonts.text)
        assert len(resources) == 4
        for resource in resources:
            assert resource.startswith("fonts/") and resource.endswith(f".woff2?v={version}")
            response = client.get("/reader/assets/" + resource)
            assert response.status_code == 200
            assert response.content.startswith(b"wOF2")
            assert response.headers["cache-control"] == "no-store"


def test_page_favicons_share_reader_brand_asset(tmp_path):
    app = create_app(config(TECH), tmp_path, fetcher=SourceResponses(**{TECH: []}), ai=UnusedAI())
    with TestClient(app) as client:
        reader = fromstring(client.get("/reader").text)
        logo_url, = reader.xpath('//link[@rel="icon"]/@href')
        assert "?v=" in logo_url
        brand, = reader.xpath('//a[@class="rail-brand"]')
        mark, = brand.xpath('./span[@class="reader-brand-mark"]')
        assert mark.get("aria-hidden") == "true"
        assert mark.xpath('.//*[local-name()="svg"]/*[local-name()="path"]')
        assert reader.xpath('//span[@class="mobile-brand-label"]/img/@src') == [logo_url]
        for path in ("/reader", "/reader/", "/reader/settings", "/admin", "/admin/"):
            page = client.get(path)
            assert page.status_code == 200
            assert page.headers["cache-control"] == "no-store"
            icons = fromstring(page.text).xpath('//link[@rel="icon"]')
            assert len(icons) == 1
            assert icons[0].get("href") == logo_url
            assert icons[0].get("type") == "image/svg+xml"
        icon = client.get(logo_url)
        assert icon.status_code == 200
        assert icon.headers["content-type"].startswith("image/svg+xml")
        assert icon.headers["cache-control"] == "no-store"


def test_product_name_on_reader_settings_auth_and_pwa(tmp_path):
    app = create_app(config(TECH), tmp_path, fetcher=SourceResponses(**{TECH: []}), ai=UnusedAI())
    with TestClient(app) as client:
        for path in ("/reader", "/reader/login", "/reader/account", "/reader/account/sessions"):
            page = fromstring(client.get(path).text)
            assert page.findtext("head/title") == "阅读 · 漫读"
            assert page.xpath('//a[@class="rail-brand"]/@aria-label') == ["漫读首页"]
            for brand_class in ("continuity-brand", "sources-brand", "mobile-brand-label"):
                brand, = page.xpath(f'//span[@class="{brand_class}"]')
                assert brand.text_content() == "漫读"
            assert page.xpath('//meta[@name="apple-mobile-web-app-title"]/@content') == ["漫读"]
            assert page.xpath('//meta[@name="description"]/@content') == ["阅读漫读发布的文章。"]
        for path in ("/reader/settings", "/admin", "/admin/"):
            assert fromstring(client.get(path).text).findtext("head/title") == "设置 · 漫读"
        manifest = client.get("/reader/manifest.webmanifest").json()
        assert manifest["name"] == manifest["short_name"] == "漫读"
        assert manifest["description"] == "阅读漫读发布的文章。"
        assert client.get("/openapi.json").json()["info"]["title"] == "漫读"


def test_reader_feed_directory_exposes_only_safe_navigation_metadata(tmp_path):
    public = config(TECH).workflows[0].model_copy(
        update={"title": "公开阅读", "token_env": None}
    )
    protected = config(BLOG).workflows[0].model_copy(
        update={"id": "private", "title": "私有工作流", "token_env": "PRIVATE_FEED_TOKEN"}
    )
    settings = Config(workflows=[public, protected])
    app = create_app(settings, tmp_path, fetcher=SourceResponses(**{TECH: [], BLOG: []}), ai=UnusedAI())
    with TestClient(app) as client:
        reply = client.get("/reader/api/feeds")
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        assert reply.json() == [
            {"id": "tech", "title": "公开阅读", "sources": [{
                "id": public_source_id("tech", public.sources[0].key),
                "title": "未命名来源", "view": "article",
            }]},
            {"id": "private", "title": "私有工作流", "sources": [{
                "id": public_source_id("private", protected.sources[0].key),
                "title": "未命名来源", "view": "article",
            }]},
        ]
        assert "PRIVATE_FEED_TOKEN" not in reply.text
        assert "https://example" not in reply.text


@pytest.mark.parametrize("token_env", [None, ""])
def test_workflow_token_env_may_be_unset(token_env):
    settings = validate_config(
        {
            "workflows": [
                {
                    "id": "tech",
                    "sources": [{"url": TECH}],
                    "interval": "10m",
                    "token_env": token_env,
                }
            ]
        }
    )
    assert settings.workflows[0].token_env is None
    assert settings.secret_names == set()


@pytest.mark.parametrize(
    ("interval", "expected"),
    [("30s", 1), ("10m", 10), ("30m", 30), ("90m", 90), ("1h", 60), ("2d", 2880)],
)
def test_ttl_minutes_derives_from_interval(interval, expected):
    workflow = WorkflowConfig.model_validate(
        {
            "id": "tech",
            "sources": [{"url": TECH}],
            "interval": interval,
            "token_env": "TEST_FEED_TOKEN",
        }
    )
    assert workflow.ttl_minutes == expected


def test_rss_output_carries_workflow_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    settings = config(TECH)
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("1", "One")))]})
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), settings.workflows[0].id)
    asyncio.run(Poller(settings.workflows[0], store, fetcher, UnusedAI()).run_once())
    app = create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())
    with TestClient(app) as client:
        reply = client.get("/feeds/tech.xml?token=<redacted>")
        assert reply.status_code == 200
        channel = ET.fromstring(reply.content).find("channel")
        assert channel.findtext("ttl") == "10"


def test_window_eviction_does_not_make_an_item_new_again(tmp_path):
    workflow = config(TECH, keep_latest=1).workflows[0]
    old = ("1", "Original")
    fetcher = SourceResponses(
        **{
            TECH: [
                (200, {}, rss(old)),
                (200, {}, rss(old, ("2", "New"))),
                (200, {}, rss(("1", "Changed upstream"))),
            ]
        }
    )
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    poller = Poller(workflow, store, fetcher, UnusedAI())
    for _ in range(3):
        asyncio.run(poller.run_once())
    assert [item.title for item in store.latest(1)] == ["New"]


def test_unreadable_shared_database_returns_503_for_all_feeds(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    # Explicit file rollback can start without the DB config repository, while
    # unavailable content still produces the same per-feed 503 responses.
    monkeypatch.setenv("RSS_PIPELINE_CONFIG_BACKEND", "file")
    tech = config(TECH).workflows[0]
    blog = config(BLOG).workflows[0].model_copy(update={"id": "blog"})
    (tmp_path / "_pipeline.sqlite3").write_text("damaged SQLite file")
    settings = Config(workflows=[tech, blog])

    with TestClient(
        create_app(settings, tmp_path, fetcher=SourceResponses(), ai=UnusedAI())
    ) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/feeds/tech.xml?token=sample-token").status_code == 503
        assert client.get("/feeds/blog.xml?token=sample-token").status_code == 503


def test_atom_plain_text_preserves_literal_angle_brackets():
    source = config(TECH).workflows[0].sources[0]
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <title type="text">Example</title>
      <entry>
        <id>urn:entry:one</id>
        <title type="text">How &lt;component&gt; works</title>
        <summary type="text">Use &lt;component&gt; directly.</summary>
        <updated>2026-01-02T03:04:05Z</updated>
      </entry>
    </feed>"""
    (item,) = parse_feed(atom, source, TECH)
    assert item.title == "How <component> works"
    assert item.content == "Use &lt;component&gt; directly."


def test_rss_without_a_channel_is_not_a_successful_empty_feed():
    source = config(TECH).workflows[0].sources[0]
    with pytest.raises(ValueError, match="invalid RSS or Atom document"):
        parse_feed(b'<rss version="2.0"/>', source, TECH)
    assert parse_feed(rss(), source, TECH) == []


def test_sqlite_writer_wait_does_not_block_the_async_scheduler(tmp_path):
    async def scenario():
        workflow = config(TECH).workflows[0]
        store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
        fetcher = SourceResponses(**{TECH: [(200, {}, rss(("1", "Published after unlock")))]})
        poller = Poller(workflow, store, fetcher, UnusedAI())

        with closing(sqlite3.connect(store.database.path)) as busy_writer:
            busy_writer.execute("BEGIN IMMEDIATE")

            async def release_writer():
                await asyncio.sleep(0.05)
                busy_writer.rollback()

            await asyncio.gather(poller.run_once(), release_writer())
        assert [item.title for item in store.latest(5)] == ["Published after unlock"]

    asyncio.run(scenario())


def test_an_undated_newest_first_feed_preserves_source_order(tmp_path):
    workflow = config(TECH, keep_latest=1).workflows[0]
    store = Store(Database(tmp_path / "_pipeline.sqlite3"), workflow.id)
    fetcher = SourceResponses(**{TECH: [(200, {}, rss(("2", "Newer"), ("1", "Older")))]})
    asyncio.run(Poller(workflow, store, fetcher, UnusedAI()).run_once())
    assert [item.title for item in store.latest(1)] == ["Newer"]


def test_app_creates_one_database_for_all_workflows(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FEED_TOKEN", "sample-token")
    tech = config(TECH).workflows[0]
    blog = config(BLOG).workflows[0].model_copy(update={"id": "blog"})
    fetcher = SourceResponses(
        **{TECH: [(200, {}, rss()), (304, {}, b"")], BLOG: [(200, {}, rss())]}
    )
    settings = Config(workflows=[tech, blog])

    with TestClient(create_app(settings, tmp_path, fetcher=fetcher, ai=UnusedAI())) as client:
        assert client.get("/feeds/tech.xml?token=sample-token").status_code == 200
        assert client.get("/feeds/blog.xml?token=sample-token").status_code == 200

    assert sorted(path.name for path in tmp_path.glob("*.sqlite3")) == ["_pipeline.sqlite3"]


def test_shared_database_isolates_validators_and_filter_results_for_same_source(tmp_path):
    async def scenario():
        tech = config(
            TECH,
            actions=[
                {
                    "type": "ai_filter",
                    "ai_config": {"provider": "decision", "model": "gemini-decision-1"},
                    "params": {"criteria": "Skip releases"},
                }
            ],
        ).workflows[0]
        blog = config(
            TECH,
            actions=[
                {
                    "type": "ai_filter",
                    "ai_config": {"provider": "decision", "model": "gemini-decision-1"},
                    "params": {"criteria": "Keep releases"},
                }
            ],
        ).workflows[0]
        blog = blog.model_copy(update={"id": "blog"})
        entry = rss(("release", "A new release"))
        tech_fetch = SourceResponses(
            **{TECH: [(200, {"etag": "tech-v1"}, rss()), (200, {"etag": "tech-v2"}, entry)]}
        )
        blog_fetch = SourceResponses(
            **{TECH: [(200, {"etag": "blog-v1"}, rss()), (200, {"etag": "blog-v2"}, entry)]}
        )

        class DecideReleases:
            async def decide(self, model, article, criteria):
                assert article["title"] == "A new release"
                return {"Skip releases": 0.98, "Keep releases": 0.02}[criteria]

        db = Database(tmp_path / "_pipeline.sqlite3")
        tech_store = Store(db, tech.id)
        blog_store = Store(db, blog.id)
        decisions = DecideReleases()
        profiles = {profile.id: profile for profile in config(TECH).ai.providers}
        tech_poller = Poller(tech, tech_store, tech_fetch, decisions, profiles)
        blog_poller = Poller(blog, blog_store, blog_fetch, decisions, profiles)

        for _ in range(2):
            await asyncio.gather(tech_poller.run_once(), blog_poller.run_once())

        assert tech_fetch.requests == [(TECH, {}), (TECH, {"If-None-Match": "tech-v1"})]
        assert blog_fetch.requests == [(TECH, {}), (TECH, {"If-None-Match": "blog-v1"})]
        assert tech_store.latest(10) == []
        (published,) = blog_store.latest(10)
        assert published.title == "A new release"
        with closing(db.connect()) as connection:
            runs = connection.execute(
                """
                SELECT entries.workflow_id, entries.guid, action_runs.outcome
                FROM action_runs JOIN entries ON entries.id=action_runs.entry_id
                ORDER BY entries.workflow_id
                """
            ).fetchall()
        assert [tuple(row) for row in runs] == [
            ("blog", published.guid, "completed"),
            ("tech", published.guid, "dropped"),
        ]

    asyncio.run(scenario())
