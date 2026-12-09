"""Isolated podcast staging fixture. All content, keys and audio are synthetic.

Run with an explicit --state directory outside the repository. No source or
model requests are made. Tone files test real media playback and Range handling;
they are intentionally not samples of Gemini's voice quality.
"""

import argparse
import hashlib
import json
import math
import os
import wave
from array import array
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, Response

from rss_pipeline.ai import SpeechChunk
from rss_pipeline.app import READER_ASSETS, create_app
from rss_pipeline.audio import native_id, run_media_tool
from rss_pipeline.config import Config
from rss_pipeline.items import AudioEnclosure, Item, PodcastMetadata
from rss_pipeline.network import FetchResponse
from rss_pipeline.store import Database, Store

ROOT = Path(__file__).resolve().parents[1]


def guid(name):
    return "urn:rss-pipeline:" + hashlib.sha256(name.encode()).hexdigest()


class FixtureSpeech:
    async def synthesize(self, model, text, voice):
        import asyncio

        from rss_pipeline.audio import narration_seconds
        await asyncio.sleep(0.3)
        second = array("h", (int(3000 * math.sin(index * 2 * math.pi * 440 / 24000))
                             for index in range(24000))).tobytes()
        return SpeechChunk(second * max(1, math.ceil(narration_seconds(text))), {"prompt_tokens": 50})


class FixtureFetcher:
    async def get(self, url, **kwargs):
        return FetchResponse(304, {}, b"", url)


def build_fixture(state: Path):
    state = state.resolve()
    assert not state.is_relative_to(ROOT), "Fixture data must stay outside git"
    state.mkdir(parents=True, exist_ok=True)
    os.environ["RSS_PIPELINE_ADMIN_TOKEN"] = "audio-fixture-only"
    os.environ["RSS_PIPELINE_CONFIG_BACKEND"] = "db"
    settings = Config.model_validate({
        "ai": {"providers": [{"id": "fixture", "name": "合成音频夹具", "source": "custom",
                              "api_base": "https://models.example.invalid/v1", "protocol": "openai-chat",
                              "models": [{"id": "gemini-3.8-flash-tts"}]}]},
        "workflows": [
            {"id": name, "title": title, "view": view, "interval": "1d", "keep_latest": 100,
             "sources": [{"id": name, "label": title,
                          "url": f"https://feeds.example.invalid/{name}.xml", "view": view}]}
            for name, title, view in [("essays", "文章夹具", "article"), ("show", "城市之间 · 播客夹具", "podcast"),
                                      ("mixed", "混合来源夹具", "article")]
        ],
    })
    database = Database(state / "_pipeline.sqlite3")
    now = datetime.now(UTC)
    entries = {}
    specifications = {
        "essays": [("long", "把一段通勤时间，留给还没读完的文章", None),
                   ("ready", "慢一点理解复杂系统：从日常细节开始", None),
                   ("failed", "一篇关于城市与远方的长文 · 失败状态夹具", None),
                   ("working", "让技术成为日常生活的一部分 · 生成状态夹具", None)],
        "show": [("native", "从奉贤到市区：城市是如何连接起来的", 3180),
                 ("native2", "路上的声音：与一位建筑师聊公共空间", 2460),
                 ("notes", "节目公告：本条只有说明，没有音频", None)],
        "mixed": [("mixed", "一篇文章，也有作者的原声讲述", 960)],
    }
    for workflow in settings.workflows:
        values = []
        for index, (identity, title, length) in enumerate(specifications[workflow.id]):
            item = Item(
                guid=guid(identity), title=title, published=now - timedelta(hours=index + 1),
                link="https://articles.example.invalid/" + identity, source=workflow.title,
                content="<p>这是用于隔离验证的合成文章和节目说明。播放内容为测试音，不代表模型音质。</p>"
                        + "<p>在出发前准备好听单，让路上的时间可以连续收听。中文与 English API 混排保持原样。</p>" * 22,
                summary="隔离验证夹具。",
                audio=[AudioEnclosure(url="https://audio.example.invalid/" + identity + ".mp3?signature=fixture",
                                      mime_type="audio/mpeg", byte_length=100000)] if length else [],
                podcast=PodcastMetadata(duration_seconds=length, show_title=workflow.title, season=2, episode=index + 1) if length else None,
            )
            entries[identity] = (workflow.id, item)
            values.append(item)
        Store(database, workflow.id).ingest(workflow.id, values, {}, [])
    app = create_app(settings, state, fetcher=FixtureFetcher(), ai=FixtureSpeech())
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def fixture_lifespan(application):
        async with original_lifespan(application):
            audio = application.state.audio
            await audio.catalog()
            wav = state / "fixture.wav"
            with wave.open(str(wav), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(24000)
                output.writeframes(array("h", (int(2500 * math.sin(i * 2 * math.pi * 440 / 24000))
                                               for i in range(24000 * 20))).tobytes())
            await run_media_tool("ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "24000",
                                 "-codec:a", "libmp3lame", "-b:a", "64k", str(state / "fixture.mp3"))
            data = (state / "fixture.mp3").read_bytes()
            for identity in ("native", "native2", "mixed", "ready", "failed", "working"):
                workflow_id, item = entries[identity]
                kind = "native" if item.audio else "tts"
                asset_id = native_id(workflow_id, item.guid) if kind == "native" else hashlib.sha256(identity.encode()).hexdigest()
                if kind == "tts":
                    audio._register(workflow_id, item, kind, asset_id,
                                    created_at=now.timestamp() - 7200 - len(identity))
                    if not audio.store.job(asset_id):
                        audio.store.create_job({"id": identity, "asset_id": asset_id,
                        "text_snapshot": item.title + "。" * 3000,
                        "segments": json.dumps(["声音夹具。"] * 6),
                        "ai": json.dumps({"provider": "fixture", "model": "gemini-3.8-flash-tts"}),
                            "state": {"ready": "ready", "failed": "failed", "working": "generating"}[identity]})
                    audio.store.update_job(identity, completed=2 if identity == "working" else 0)
                if kind == "native" or identity == "ready":
                    folder = audio.root / asset_id
                    folder.mkdir(exist_ok=True)
                    path = folder / "episode.mp3"
                    path.write_bytes(data)
                    audio.store.update_asset(asset_id, storage_key=str(path.relative_to(audio.root)),
                                             state="cached" if kind == "native" else "ready",
                                             duration=20, byte_length=len(data))
                audio.store.set_library(asset_id, True)
            yield

    app.router.lifespan_context = fixture_lifespan

    @app.get("/fixtures/podcast/{scene}")
    async def scene_page(scene: str):
        text = READER_ASSETS.with_name("reader_page.html").read_text()
        text = text.replace('/reader/assets/reader.js?v=20261209.176', "/fixtures/audio-boot.js?scene=" + scene)
        return HTMLResponse(text, headers={"Cache-Control": "no-store"})

    @app.get("/fixtures/audio-boot.js")
    async def bootstrap(scene: str = "list"):
        script = """
history.replaceState({readerVersion:2,list:{view:'podcast',source:'*'}},'', '/reader');
const scene = SCENE;
if(['player','queue','reader'].includes(scene)){
 localStorage.setItem('rss-reader:audio:v1:guest:current',JSON.stringify(NATIVE));
 localStorage.setItem('rss-reader:audio:v1:guest:progress',JSON.stringify({[NATIVE]:{position:6,completed:false}}));
}
await import('/reader/assets/reader.js?v=20261209.176');
const until = async (fn) => { for(let i=0;i<100;i++){if(fn())return;await new Promise(r=>setTimeout(r,50));} };
await until(()=>document.querySelectorAll('.podcast-entry').length >= 6);
await document.fonts.ready;
if(scene==='player'||scene==='queue'||scene==='reader'){
 await until(()=>document.querySelector('#audio-bar .audio-bar-title'));
 if(scene==='queue'){
  for(const b of [...document.querySelectorAll('.podcast-actions button')].filter(b=>b.textContent==='入队').slice(1,3)) b.click();
  document.querySelector('#audio-bar button[title^="播放队列"]')?.click();
 }else if(scene==='player')document.querySelector('#audio-bar .audio-bar-title')?.click();
 else document.querySelector('.podcast-title')?.click();
}
if(scene==='tts') [...document.querySelectorAll('#podcast-filters button')].find(b=>b.textContent==='AI 朗读')?.click();
if(scene==='subscription') [...document.querySelectorAll('#podcast-filters button')].find(b=>b.textContent==='私有订阅')?.click();
""".replace("SCENE", json.dumps(scene)).replace("NATIVE", json.dumps(native_id("show", guid("native"))))
        return Response(script, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/fixtures/mountain.jpg")
    async def image():
        return FileResponse(ROOT / "tests/fixtures/reader-mountain.jpg")

    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8898)
    args = parser.parse_args()
    uvicorn.run(build_fixture(args.state), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
