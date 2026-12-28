"""Isolated reader audit data; never opens production config or upstream feeds.

Photo fixture: Unsplash, photo-1464822759023-fed622ff2c3b (images.unsplash.com).
The downloaded JPEG keeps browser checks offline and reproducible.
"""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from reader_views_fixture import fixture_guid


def serve(state, host, port):
    import uvicorn
    from fastapi.responses import FileResponse, Response

    from rss_pipeline.ai_runtime.pricing import PriceSync
    from rss_pipeline.app import create_app
    from rss_pipeline.config import Config
    from rss_pipeline.items import Artifact, Item
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    PriceSync.start = lambda self: None

    catalog = [
        ("engineering", "技术观察", 28),
        ("photography", "山野摄影", 3),
        ("world", "世界各地的城市、建筑与公共空间研究札记", 3),
        ("empty", "稍后更新", 0),
    ]
    settings = Config.model_validate({"workflows": [
        {"id": key, "title": title, "interval": "1d", "keep_latest": 60,
         "sources": [{"url": f"https://fixtures.example.org/{key}.xml"}]}
        for key, title, _ in catalog
    ], "subscriptions": [
        {"id": key, "workflow_id": key, "title": title,
         "view": "article", "kind": "aggregation"}
        for key, title, _ in catalog
    ]})
    os.environ["RSS_PIPELINE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "audit-fixture-only"
    database = Database(state / "_pipeline.sqlite3")
    now = datetime.now(UTC).replace(microsecond=0)
    base = f"http://{host}:{port}"
    for workflow, (_, _, count) in zip(settings.workflows, catalog, strict=True):
        entries = []
        for index in range(count):
            title = f"周末阅读 {index + 1:02d}：从日常细节理解复杂系统"
            content = (
                "<p>当我们走进一座城市，最先记住的往往是街角的树与熟悉的声音。</p>"
                "<p>Good reading tools leave room for thought, even during a busy day.</p>"
            ) * 30
            artifacts = []
            if workflow.id == "engineering":
                title = [
                    "SQLite in production：一次写入队列的排障记录",
                    "Small tools, long lives",
                    "ReleaseNotesForTheDistributedObservabilityPlatform" * 3,
                ][index] if index < 3 else title
                if index == 0:
                    # Eight wrapping columns fit the 720px desktop reading column.
                    # Keep the audit table wide enough to require local scrolling.
                    columns = 16
                    content = (
                        "<h2>写入队列与背压</h2><p>先测量，再决定并发度。</p>"
                        "<pre><code>SELECT workflow_id, COUNT(*) FROM action_runs "
                        "WHERE outcome = 'completed' GROUP BY workflow_id; -- "
                        + "explain_query_plan_" * 15 + "</code></pre>"
                        "<table><thead><tr>"
                        + "".join(f"<th>Worker {n}</th>" for n in range(columns))
                        + "</tr></thead><tbody><tr>"
                        + "<td>12,800 requests / second</td>" * columns
                        + "</tr></tbody></table>" + content
                    )
                    artifacts = [
                        Artifact(kind="summary", position="lead", format="text",
                                 body="批处理减少锁竞争；观测延迟比盲目增加并发更有效。",
                                 action="ai_summary", action_index=0),
                        Artifact(kind="translation", position="lead", format="html",
                                 body="<p>在生产环境中使用 SQLite</p><p>本次排障从写入队列开始。</p>",
                                 action="ai_translate", action_index=1),
                    ]
                if index == 1:
                    content = "<h2>A small beginning</h2><p>First paragraph.</p><p>Second paragraph.</p>"
                if index == 27:
                    title = "只提供标题的行业快讯"
                    content = ""
            elif workflow.id == "photography":
                title = ["山脊上的第一束光 · Alpine light", "相机背后的摄影师", "雨后的山谷"][index]
                image = (
                    f'<img src="{base}/fixtures/mountain.jpg" alt="晨光照亮阿尔卑斯山脊">'
                    if index != 1 else
                    f'<img src="{base}/fixtures/avatar.svg" alt="摄影师头像" width="64" height="64">'
                )
                content = (
                    "<p>清晨五点，从山脚出发。这组照片记录了光线掠过山脊的过程。</p>"
                    f"<figure>{image}<figcaption>光线与山的轮廓 / Field notes</figcaption></figure>"
                    + "<p>耐心等待云层散开，才能看到山谷的层次。</p>" * 20
                )
            entries.append(Item(
                guid=fixture_guid(f"{workflow.id}-{index}"), title=title,
                link=f"https://fixtures.example.org/{workflow.id}/{index}",
                published=now - timedelta(hours=index + (0 if workflow.id == "engineering" else 1)),
                content=content, summary="", source="fixture", artifacts=artifacts,
            ))
        Store(database, workflow.id).ingest(
            workflow.sources[0].key, entries, {}, [],
            feed_title="软件札记" if workflow.id == "engineering" else "Field Notes",
        )
    app = create_app(settings, state, fetcher=FixtureFetcher())

    @app.get("/fixtures/mountain.jpg")
    async def mountain():
        return FileResponse(Path(__file__).parent / "fixtures/reader-mountain.jpg")

    @app.get("/fixtures/avatar.svg")
    async def avatar():
        return Response(
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
            '<rect width="64" height="64" rx="32" fill="#697e87"/>'
            '<circle cx="32" cy="25" r="11" fill="#fff"/>'
            '<path d="M12 58c0-25 40-25 40 0" fill="#fff"/></svg>',
            media_type="image/svg+xml",
        )

    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=True)


if __name__ == "__main__":
    import argparse
    import tempfile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8815)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="reader-audit-") as temporary:
        serve(Path(temporary), "127.0.0.1", args.port)
