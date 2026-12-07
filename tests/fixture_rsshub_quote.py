"""An isolated RSSHub X quote fixture; never loads application config or data.

The public sample text/media are from status 2129829758095753410, rendered in
RSSHub's default quote layout. The optional translation file is action output
from a staging model; the default translator is deterministic and offline.
"""

import argparse
import asyncio
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions.ai_translate import Params, run
from rss_pipeline.ai import ResolvedAI
from rss_pipeline.config import AIProvider, Config
from rss_pipeline.items import Artifact, parse_feed

FIXTURE = Path(__file__).with_name("fixtures") / "rsshub-x-quote.xml"
SOURCE = "https://fixtures.example.org/twitter/user/wongmjane"
TRANSLATIONS = {
    "You can even make the New Chat button 9000 taps away and I still won’t use Dots":
        "就算把「新聊天」按钮藏到要点 9000 次的地方，我也不会用 Dots。",
    "We removed the explicit “New chat” button as part of simplifying @ChatGPT on mobile "
    "(it's in the ... menu)":
        "为了简化移动端 @ChatGPT，我们移除了直接显示的「新聊天」按钮（它在 … 菜单里）。",
    "I've seen some people missing it, so sharing 3 less obvious ways to start a fresh chat":
        "看到有人想念这个按钮，所以分享三种不太显眼的开启新聊天的方法。",
    "Do these start to feel natural or still looking for the explicit entry point?":
        "这些方式用起来开始顺手了吗？还是仍在寻找明确的入口？",
}


def translate_fixture(source):
    for original, translated in TRANSLATIONS.items():
        source = source.replace(original, translated)
    return source


def settings():
    return Config.model_validate({"workflows": [{
        "id": "x-subscriptions", "title": "X 订阅", "interval": "1d", "keep_latest": 10,
        "sources": [{"url": SOURCE, "label": "Jane Manchun Wong"}],
    }]})


def sample():
    source = settings().workflows[0].sources[0]
    return parse_feed(FIXTURE.read_bytes(), source, SOURCE)[0]


async def bilingual_item(item, translation_file=None):
    provider = AIProvider.model_validate({
        "id": "fixture", "name": "Offline fixture", "source": "custom",
        "protocol": "openai-chat", "api_base": "https://fixtures.example.org/v1",
        "models": [{"id": "fixture-model"}],
    })

    async def translate(_, source, language):
        return translate_fixture(source)

    result = await run(item, Params(mode="bilingual"), ActionContext(
        None, SimpleNamespace(translate=translate), False, ResolvedAI(provider, "fixture-model"),
    ))
    item = result.item.model_copy(update={"guid": "bilingual"})
    item.artifacts = [Artifact(**a.model_dump(), action="ai_translate", action_index=0)
                      for a in result.artifacts]
    if translation_file:
        saved = json.loads(translation_file.read_text())
        item.title = saved["title"]
        item.artifacts[0] = item.artifacts[0].model_copy(update={"body": saved["body"]})
    return item


def serve(state, host, port, translation_file=None):
    import uvicorn

    from rss_pipeline.app import create_app
    from rss_pipeline.network import FetchResponse
    from rss_pipeline.store import Database, Store

    class FixtureFetcher:
        async def get(self, url, **kwargs):
            return FetchResponse(304, {}, b"", url)

    for key in ("RSS_PIPELINE_CONFIG", "RSS_PIPELINE_EDITABLE_CONFIG"):
        os.environ[key] = str(state / "fixture.yaml")
    os.environ["RSS_PIPELINE_STATE_DIR"] = str(state)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "rsshub-quote-fixture-only"
    config = settings()
    workflow = config.workflows[0]
    original = sample().model_copy(update={"guid": "original"})
    bilingual = asyncio.run(bilingual_item(original, translation_file))
    bilingual.published = original.published - timedelta(seconds=1)
    # A stored pre-fix entry, whose class was already stripped at ingestion.
    from xml.etree import ElementTree as ET

    raw = ET.fromstring(FIXTURE.read_bytes()).findtext("channel/item/description")
    legacy = original.model_copy(update={
        "guid": "legacy", "title": "旧条目 · 已被剥掉 class 的引用",
        "content": raw.replace(' class="rsshub-quote"', ""), "summary": "",
        "published": original.published - timedelta(seconds=2),
    })
    Store(Database(state / "_pipeline.sqlite3"), workflow.id).ingest(
        workflow.sources[0].key, [original, bilingual, legacy], {}, [],
        feed_title="Jane Manchun Wong / X",
    )
    uvicorn.run(create_app(config, state, fetcher=FixtureFetcher()), host=host, port=port,
                proxy_headers=True, log_level="warning")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--translation-file", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="rsshub-quote-fixture-") as temporary:
        serve(Path(temporary), args.host, args.port, args.translation_file)
