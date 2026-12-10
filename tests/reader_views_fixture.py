"""Reader staging fixture: explicit subscriptions, empty/legacy and media cases.

All bodies, GUIDs, URLs and counts are synthetic. Familiar display names exercise
same-name sources and the approved classification; no production data is read.
"""

import hashlib
import os
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path


def fixture_guid(identity):
    return "urn:rss-pipeline:" + hashlib.sha256(identity.encode()).hexdigest()


def build_fixture(state, port):
    from fastapi.responses import FileResponse

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.config_file import dump_yaml
    from rss_pipeline.items import Item
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    # Browser fixtures must not poll Models.dev in the background.
    PriceSync.start = lambda self: None

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    # Reader filters and views belong to subscriptions, not individual RSS
    # <source> nodes. Keep route fixture IDs while giving each filter its own
    # producer; the orphaned legacy item has a separate article subscription.
    catalog = [
        ("articles-zh", "小众软件", "article", "appinn", 18),
        ("solidot", "Solidot 奇客", "article", "solidot", 2),
        ("empty", "阮一峰", "article", "empty", 0),
        ("articles-en", "Anthropic Engineering", "article", "anthropic", 2),
        ("openai", "OpenAI News", "article", "openai", 1),
        ("antigravity-blog", "Antigravity", "article", "blog", 1),
        ("software-updates", "Release notes", "notification", "release", 2),
        ("stash", "Stash", "social", "stash", 1),
        ("x-subscriptions", "Antigravity", "social", "account", 2),
        ("community", "V2EX", "social", "v2ex", 1),
        ("photography", "Bing 每日壁纸", "picture", "bing", 2),
        ("legacy", "旧条目", "article", "legacy", 0),
    ]
    settings = Config.model_validate({
        "workflows": [
            {"id": key, "title": title, "view": view, "interval": "1d", "keep_latest": 100,
             "sources": [{"id": sid, "label": title,
                          "url": f"https://fixtures.example.org/{key}/{sid}.xml"}]}
            for key, title, view, sid, _ in catalog
        ],
        "subscriptions": [
            {"id": key, "workflow_id": key, "title": title, "view": view, "kind": "aggregation"}
            for key, title, view, _, _ in catalog
        ],
    })
    config_path = state / "fixture.yaml"
    config_path.write_text(dump_yaml(settings.model_dump(mode="json")))
    os.environ["RSS_PIPELINE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "views-fixture-only"
    database = Database(state / "_pipeline.sqlite3")
    now = datetime.now(UTC).replace(microsecond=0)
    base = f"http://127.0.0.1:{port}"
    for workflow, (_, label, view, sid, count) in zip(settings.workflows, catalog, strict=True):
        store = Store(database, workflow.id)
        for source in workflow.sources:
            entries = []
            for index in range(count):
                title = f"阅读验证 {index + 1:02d}：从日常细节理解复杂系统"
                content = "<p>这是隔离环境的阅读测试正文，用于核对长文的排版、滚动和导航。</p>" * 45
                if sid == "appinn" and index == 0:
                    title = "[小众软件] 多图阅读验证：文章、图注与原图"
                    content = '<p><strong>AI 摘要</strong></p><p>验证当前文章内的图片顺序和图注。</p><hr><p><strong>原文</strong></p>'
                    for number in range(1, 4):
                        content += (f'<figure><img src="{base}/fixtures/mountain.jpg?preview={number}" '
                                    f'data-full-src="{base}/fixtures/mountain.jpg?full={number}" '
                                    f'alt="图片 {number}"><figcaption>夹具图注 {number}</figcaption></figure>')
                    content += "<p>图片保留自然比例。下滑正文后再返回列表，列表位置也应保留。</p>" * 35
                if sid == "appinn" and index == 17:
                    title, content = "只有标题的夹具条目", ""
                if sid == "anthropic":
                    title = "Small tools, long lives" if index == 0 else "LongUnbrokenTitleForResponsiveReading" * 4
                    content = "<h2>A small beginning</h2><p>First paragraph.</p><p>Second paragraph.</p>" + content
                if view == "social":
                    # No author metadata or [author] prefix: X routes must exercise
                    # T-70's unknown-author fallback, not use this RSS title.
                    title = "引用与媒体顺序验证"
                    content = ('<p>外层条目</p><div class="rsshub-quote"><p class="rsshub-quote-author">引用作者</p>'
                               '<p>引用正文 <a href="https://fixtures.example.org/quote">原帖</a></p>'
                               f'<img src="{base}/fixtures/mountain.jpg" alt="引用图片"></div><p>引用后正文</p>')
                if view == "picture":
                    title = "自然比例摄影夹具" + str(index + 1)
                    content = (f'<figure><img src="{base}/fixtures/mountain.jpg" alt="山脊晨光">'
                               '<figcaption>摄影夹具图注</figcaption></figure><p>保持原图比例与色彩。</p>')
                if view == "notification":
                    title, content = f"Fixture release {index + 1}.0", "<p>Release notes.</p>"
                entries.append(Item(
                    guid=fixture_guid(f"{sid}-{index}"), title=title,
                    link="" if sid == "appinn" and index == 17 else f"https://fixtures.example.org/{sid}/{index}",
                    published=now - timedelta(minutes=index * 60 + (0 if sid == "appinn" else 10)),
                    content=content, summary="", source="fixture",
                ))
            store.ingest(source.key, entries, {}, [], feed_title=label)
        if workflow.id == "legacy":
            store.ingest("removed-legacy-source", [Item(
                guid=fixture_guid("legacy"), title="旧条目仍然可达", link="", published=now - timedelta(days=2),
                content="<p>没有来源元信息的旧正文。</p>", summary="", source="fixture",
            )], {}, [])
            # This case models pre-provenance rows, not a known removed source.
            with closing(database.connect()) as db, db:
                db.execute("UPDATE entries SET source_key=NULL WHERE workflow_id=?",
                           (workflow.id,))
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/mountain.jpg")
    async def mountain():
        return FileResponse(Path(__file__).parent / "fixtures/reader-mountain.jpg")

    return app


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    uvicorn.run(build_fixture(args.state, args.port), host="127.0.0.1", port=args.port,
                log_level="warning", proxy_headers=True)
