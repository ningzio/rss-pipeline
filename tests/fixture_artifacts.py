"""Exercise summary -> bilingual translation over HTTP with isolated fixture state.

Run: .venv/bin/python tests/fixture_artifacts.py --output /tmp/rss-artifacts-evidence
No upstream requests are made. The feed, description, item, and AI inputs are saved.
"""

import argparse
import asyncio
import json
import socket
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

import httpx
import uvicorn

from rss_pipeline.ai import AIClients
from rss_pipeline.app import CONTENT_NS, create_app
from rss_pipeline.config import Config
from rss_pipeline.network import FetchResponse

BODY = "<p>Read the guide.</p>"
TRANSLATION = "<p>阅读指南。</p>"
SUMMARY = "要点：保留 <原文> & 事实。"


def fixture_config():
    reference = {"provider": "fixture", "model": "fixture-chat"}
    return Config.model_validate({
        "ai": {"providers": [{
            "id": "fixture", "name": "Fixture AI", "source": "custom",
            "protocol": "openai-chat", "api_base": "https://fixtures.example.net/v1",
            "models": [{"id": "fixture-chat"}],
        }]},
        "workflows": [{
            "id": "fixture-artifacts", "interval": "1d",
            "sources": [{"url": "https://fixtures.example.net/source.xml"}],
            "actions": [
                {"type": "ai_summary", "ai_config": reference},
                {"type": "ai_translate", "ai_config": reference, "params": {"mode": "bilingual"}},
            ],
        }],
    })


class FixtureFetcher:
    def __init__(self):
        self.polls = 0

    async def get(self, url, **kwargs):
        self.polls += 1
        entries = [("old", "Existing article")]
        if self.polls > 1:
            entries.insert(0, ("new", "A title"))
        rows = "".join(
            f"<item><guid>{guid}</guid><title>{title}</title>"
            f"<link>https://fixtures.example.net/{guid}</link>"
            "<description>Source excerpt.</description>"
            f"<content:encoded><![CDATA[{BODY}]]></content:encoded></item>"
            for guid, title in entries
        )
        feed = (
            f'<rss version="2.0" xmlns:content="{CONTENT_NS}">'
            f"<channel><title>Fixture source</title>{rows}</channel></rss>"
        )
        return FetchResponse(200, {"etag": f"fixture-{self.polls}"}, feed.encode(), url)


def check(output: Path, state: Path):
    calls = []

    async def complete(**kwargs):
        instructions = kwargs["messages"][0]["content"]
        source = kwargs["messages"][-1]["content"]
        operation = "summary" if instructions.startswith("Summarize") else "translation"
        calls.append({"operation": operation, "input": source})
        text = SUMMARY if operation == "summary" else source.replace(
            "A title", "标题"
        ).replace("Read the guide.", "阅读指南。")
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}

    app = create_app(
        fixture_config(), state, fetcher=FixtureFetcher(),
        ai=AIClients({"FIXTURE_API_KEY": "fixture-only-key"}),
    )

    @app.post("/fixture/poll")
    async def poll():
        poller = app.state.pollers["fixture-artifacts"]
        await poller.run_once(run_id="fixture-new-item")
        item = (await asyncio.to_thread(poller.store.latest, 1))[0]
        return {
            "item": item.model_dump(mode="json"),
            "run": await asyncio.to_thread(poller.store.run_detail, "fixture-new-item"),
        }

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=True))
        with patch("rss_pipeline.ai.import_module", return_value=SimpleNamespace(acompletion=complete)):
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("fixture server did not start")
                    time.sleep(0.02)
                with httpx.Client(base_url=base, trust_env=False) as client:
                    path = "/feeds/fixture-artifacts.xml"
                    while True:
                        first = client.get(path)
                        first.raise_for_status()
                        if ET.fromstring(first.content).find("channel/item") is not None:
                            break
                        if time.monotonic() >= deadline:
                            raise TimeoutError("fixture first fetch did not publish")
                        time.sleep(0.02)
                    assert calls == []  # Existing source entries bypass the chain.
                    processed = client.post("/fixture/poll")
                    processed.raise_for_status()
                    evidence = processed.json()
                    feed = client.get(path)
                    feed.raise_for_status()
                    conditional = client.get(path, headers={"If-None-Match": "W/" + feed.headers["etag"]})
                    assert conditional.status_code == 304
                items = ET.fromstring(feed.content).findall("channel/item")
                (new,) = [item for item in items if item.findtext("title") == "标题"]
                description = new.findtext("description")
                expected = (
                    "<p><strong>AI 摘要</strong></p><p>要点：保留 &lt;原文&gt; &amp; 事实。</p><hr>"
                    "<p><strong>AI 翻译</strong></p>" + TRANSLATION
                    + "<hr><p><strong>原文</strong></p>" + BODY
                )
                assert description == new.findtext(f"{{{CONTENT_NS}}}encoded") == expected
                assert evidence["item"]["content"] == BODY
                assert evidence["item"]["summary"] == "Source excerpt."
                assert [a["kind"] for a in evidence["item"]["artifacts"]] == ["summary", "translation"]
                assert [a["position"] for a in evidence["item"]["artifacts"]] == ["lead", "lead"]
                assert calls == [
                    {"operation": "summary", "input": "Read the guide."},
                    {"operation": "translation", "input": "A title"},
                    {"operation": "translation", "input": BODY},
                ]
                assert evidence["run"]["status"] == "ok"
                assert len(items) == 2
                output.mkdir(parents=True, exist_ok=True)
                (output / "feed.xml").write_bytes(feed.content)
                (output / "description.html").write_text(description)
                (output / "evidence.json").write_text(json.dumps({
                    **evidence, "ai_calls": calls, "feed_status": feed.status_code,
                    "conditional_status": conditional.status_code,
                }, ensure_ascii=False, indent=2))
                print(json.dumps({
                    "result": "passed", "feed_status": feed.status_code,
                    "conditional_status": conditional.status_code, "ai_calls": len(calls),
                    "description": description, "output": str(output),
                }, ensure_ascii=False, indent=2))
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                if thread.is_alive():
                    raise TimeoutError("fixture server did not stop")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/rss-artifacts-evidence"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="rss-artifacts-fixture-") as directory:
        check(args.output, Path(directory))


if __name__ == "__main__":
    main()
