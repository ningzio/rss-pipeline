"""Isolated T-68 HTTPS staging fixture; all entries, credentials and AI are synthetic.

Run from the repository with .venv/bin/python tests/settings_fixture.py
--state <scratch directory> --port <port> --cert <PEM cert> --key <PEM key>.
Never point this harness at an existing installation's state directory.
"""

import argparse
import hashlib
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi.responses import FileResponse

from rss_pipeline.app import create_app
from rss_pipeline.config import Config
from rss_pipeline.config_file import dump_yaml
from rss_pipeline.config_secrets import SecretStore
from rss_pipeline.items import Item
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, Store

FIXTURE_TOKEN = "settings-fixture-only"
CATALOG = [
    ("x-subscriptions", "X 订阅", "social", 5),
    ("photography", "摄影直通", "picture", 4),
    ("articles-zh", "中文文章", "article", 25),
    ("articles-en", "英文文章", "article", 5),
    ("community", "社区直通", "social", 4),
    ("software-updates", "软件更新", "notification", 5),
    ("antigravity-blog", "Antigravity 博客", "article", 4),
]


class FixtureAI:
    """No LLM provider receives a request from this local fixture."""

    def __init__(self, *args, **kwargs):
        pass

    async def decide(self, *args):
        return 0.05

    async def summarize(self, *args):
        return "这是隔离夹具生成的摘要，用于验证附加内容与原文的边界。"

    async def translate(self, *args):
        return "This is a synthetic translation used by the local staging fixture."

    async def optimize_prompt(self, config, text):
        return text + "\n\n仅在事实明确符合规则时过滤；信息不足时保留。（隔离夹具）"


def fixture_items(identifier, title, view, count, base, now):
    result = []
    for index in range(count):
        item_title = f"隔离阅读夹具 {index + 1:02d}：从日常细节理解复杂系统"
        paragraph = "这是隔离环境的阅读测试正文，用于核对长文排版、滚动和导航。"
        content = "<p>" + paragraph + "</p>"
        if view == "article":
            content += ("<p>" + paragraph * 3 + "</p>") * 35
        elif view == "social":
            content += ('<blockquote><p>合成引用正文，保留原文顺序。</p></blockquote>'
                        '<p>图片与引用共同用于检查社媒列表。</p>')
        elif view == "notification":
            item_title = f"Fixture release {index + 1}.0"
            content = "<p>隔离版本发布与更新日志，不对应实际项目。</p>"
        if view in {"social", "picture"}:
            content += (f'<figure><img src="{base}/fixtures/mountain.jpg" alt="山脊摄影夹具">'
                        '<figcaption>本地摄影测试图。</figcaption></figure>')
        result.append(Item(
            guid="urn:rss-pipeline:" + hashlib.sha256(f"{identifier}-fixture-{index}".encode()).hexdigest(), title=item_title,
            link=f"https://fixtures.example/{identifier}/article/{index}",
            published=now - timedelta(minutes=index * 30),
            content=content, summary=paragraph, source=title,
        ))
    return result


class FixtureFetcher:
    def __init__(self, entries):
        self.entries = entries

    async def get(self, url, **kwargs):
        path = urlsplit(url).path
        if path.endswith("preparing.xml"):
            return FetchResponse(503, {}, b"", url)
        if path.endswith(".xml") or path.endswith("/feed"):
            identifier = Path(path).stem
            title, entries = self.entries.get(identifier, self.entries["articles-zh"])
            body = ['<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>',
                    f"<title>{escape(title)}</title><description>隔离夹具</description>"]
            for entry in entries[:3]:
                body.append(
                    f"<item><guid>{escape(entry.guid)}</guid><title>{escape(entry.title)}</title>"
                    f"<link>{escape(entry.link)}</link><description>"
                    f"{escape(entry.summary + '…')}</description></item>"
                )
            body.append("</channel></rss>")
            return FetchResponse(200, {"Content-Type": "application/rss+xml"},
                                 "".join(body).encode(), url)
        body = ("<!doctype html><html><head><title>本地文章夹具</title></head><body><article>"
                "<h1>用于全文比较的隔离文章</h1>" +
                "<p>完整的隔离文章包含更多上下文，采样用于比较 RSS 摘要与原文长度。</p>" * 55 +
                "</article></body></html>")
        return FetchResponse(200, {"Content-Type": "text/html"}, body.encode(), url)


def build_fixture(state, port):
    state.mkdir(parents=True, exist_ok=True)
    if (state / "_pipeline.sqlite3").exists() and not (state / "T68-FIXTURE").exists():
        raise RuntimeError("Refusing an existing state database without the fixture marker")
    (state / "T68-FIXTURE").write_text("Synthetic T-68 staging only\n")
    base = f"https://127.0.0.1:{port}"
    now = datetime.now(UTC).replace(microsecond=0)
    entries = {
        identifier: (title, fixture_items(identifier, title, view, count, base, now))
        for identifier, title, view, count in CATALOG
    }
    workflows = [{
        "id": identifier, "title": title, "view": view, "interval": "1d", "keep_latest": 100,
        "sources": [{"id": "fixture-source", "url": f"https://fixtures.example/{identifier}.xml",
                     "label": "隔离夹具来源", "view": view, "full_text": True}],
        "actions": [
            {"type": "full_text", "params": {}},
            {"type": "ai_filter", "ai_config": {"provider": "fixture-custom", "model": "decision-fixture"},
             "params": {"criteria": "仅过滤重复和广告；信息不足时保留。", "threshold": 0.85}},
            {"type": "ai_summary", "ai_config": {"provider": "fixture-openai", "model": "chat-fixture"}, "params": {}},
        ] if identifier == "articles-zh" else [],
    } for identifier, title, view, _ in CATALOG]
    workflows += [
        {"id": "fixture-paused", "title": "暂停阅读夹具", "view": "article", "kind": "direct",
         "enabled": False, "interval": "1d", "sources": [{"id": "paused", "url": "https://fixtures.example/paused.xml"}]},
        {"id": "fixture-preparing", "title": "准备中夹具", "view": "article", "kind": "direct",
         "interval": "1d", "sources": [{"id": "preparing", "url": "https://fixtures.example/preparing.xml"}]},
    ]
    subscriptions = [
        {"id": w["id"], "workflow_id": w["id"], "title": w["title"], "view": w["view"],
         "kind": w.get("kind", "aggregation"), "enabled": w.get("enabled", True)}
        for w in workflows
    ] + [{"id": "fixture-invalid", "workflow_id": "deleted-fixture", "title": "失效订阅夹具",
          "view": "article", "kind": "aggregation"}]
    settings = Config.model_validate({
        "workflows": workflows, "subscriptions": subscriptions,
        "ai": {"providers": [
            {"id": "fixture-openai", "name": "OpenAI（隔离夹具）", "source": "builtin", "builtin_id": "openai",
             "models": [{"id": "chat-fixture", "name": "对话模型（夹具）"}]},
            {"id": "fixture-custom", "name": "自定义提供商（隔离夹具）", "source": "custom",
             "api_base": "https://fixtures.example/v1", "protocol": "openai-chat",
             "models": [{"id": "decision-fixture", "name": "决策模型（夹具）"},
                        {"id": "chat-fixture", "name": "对话模型（夹具）"}]},
        ]},
    })
    config_path = state / "fixture.yaml"
    config_path.write_text(dump_yaml(settings.model_dump(mode="json")))
    config_path.chmod(0o600)
    os.environ["RSS_PIPELINE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_EDITABLE_CONFIG"] = str(config_path)
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = FIXTURE_TOKEN
    secrets = SecretStore(state / "secrets.json")
    secrets.write("FIXTURE_OPENAI_API_KEY", "synthetic-openai-key-for-local-fixture")
    secrets.write("FIXTURE_CUSTOM_API_KEY", "synthetic-custom-key-for-local-fixture")
    database = Database(state / "_pipeline.sqlite3")
    for workflow in settings.workflows:
        if workflow.id == "fixture-preparing":
            continue
        title, items = entries.get(workflow.id, entries["articles-zh"])
        Store(database, workflow.id).ingest(workflow.sources[0].key, items, {}, [], feed_title=title)
    # One new post follows an initialized source, so the real runner records all
    # three action outcomes and the summary artifact using the local AI stub.
    entries["articles-zh"][1].insert(0, Item(
        guid="urn:rss-pipeline:" + hashlib.sha256(b"articles-zh-action-outcome-fixture").hexdigest(), title="隔离运行记录：动作链合成验证",
        link="https://fixtures.example/articles-zh/article/action-outcomes",
        published=now, content="<p>这是用于全文提取和动作记录的合成摘要…</p>",
        summary="合成摘要…", source="中文文章",
    ))
    app = create_app(state_dir=state, fetcher=FixtureFetcher(entries), ai=FixtureAI())
    # Provider-model discovery and rule optimization remain local too.
    from rss_pipeline import admin

    admin.AIClients = FixtureAI
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
                "data": [{"id": "chat-fixture"}, {"id": "decision-fixture"}, {"id": "extra-fixture"}],
            }))
            async with httpx.AsyncClient(transport=transport) as model_http:
                application.state.model_http = model_http
                yield

    app.router.lifespan_context = lifespan

    @app.get("/fixtures/mountain.jpg")
    async def mountain():
        return FileResponse(Path(__file__).parent / "fixtures/reader-mountain.jpg")

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    uvicorn.run(build_fixture(args.state.resolve(), args.port), host="127.0.0.1", port=args.port,
                ssl_certfile=str(args.cert), ssl_keyfile=str(args.key), proxy_headers=True,
                log_level="warning")
