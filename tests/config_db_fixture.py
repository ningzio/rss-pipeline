"""Synthetic six-workflow configuration for migration and staging checks."""

from html import escape

from rss_pipeline.network import FetchResponse


def six_workflow_config() -> dict:
    views = ("article", "social", "picture", "video", "notification")
    return {
        "ai": {
            "providers": [
                {
                    "id": "fixture-proxy",
                    "name": "Fixture proxy",
                    "source": "custom",
                    "protocol": "openai-chat",
                    "api_base": "https://models.fixture.example/v1",
                    "legacy_api_key_env": "FIXTURE_LEGACY_AI_KEY",
                    "models": [{"id": "fixture-chat", "name": "Fixture chat"}],
                },
                {
                    "id": "fixture-google",
                    "name": "Fixture decision provider",
                    "source": "builtin",
                    "builtin_id": "google",
                    "models": [{"id": "gemini-decision-1"}],
                },
            ],
        },
        "workflows": [
            {
                "id": f"fixture-{index}",
                "title": f"演示订阅 {index} & notes",
                "interval": "1d",
                "keep_latest": 3 + index % 2,
                "source_title_prefix": index % 2 == 0,
                "token_env": "FIXTURE_FEED_TOKEN" if index == 0 else None,
                "sources": [
                    {
                        **({"id": f"source-{index}-{source}"} if source == 0 else {}),
                        "url": f"https://feeds.fixture.example/{index}/{source}.xml",
                        "label": f"来源 {index}/{source}" if source == 0 else None,
                        "view": views[(index + source) % len(views)],
                        "full_text": "on" if (index + source) % 2 == 0 else "off",
                        "pubdate_offset_hours": (-8, 0, 8, 5.5, -3.5, 1)[index],
                    }
                    for source in range(2)
                ],
                "actions": [
                    {
                        "type": "ai_filter",
                        "ai_config": {
                            "provider": "fixture-google", "model": "gemini-decision-1",
                        },
                        "params": {"criteria": "保留技术文章", "threshold": 0.85},
                    },
                    {"type": "full_text", "params": {}},
                    {
                        "type": "ai_summary",
                        "ai_config": {"provider": "fixture-proxy", "model": "fixture-chat"},
                        "params": {"lang": "zh", "max_input_chars": 6000},
                    },
                ],
            }
            for index in range(6)
        ],
    }


class FixtureFeeds:
    """Only in-memory fixture responses; first fetch contains two existing items."""

    def __init__(self):
        self.requests: list[str] = []

    async def get(self, url, *, headers=None, max_bytes):
        self.requests.append(url)
        if headers and headers.get("If-None-Match") == '"fixture-initial"':
            return FetchResponse(304, {}, b"", url)
        identifier = url.rsplit(".xml", 1)[0].rsplit("/", 2)[-2:]
        workflow, source = map(int, identifier)
        rows = "".join(
            "<item>"
            f"<guid isPermaLink='false'>{workflow}-{source}-{item}</guid>"
            f"<title>{escape(f'Article {workflow}/{source}/{item} & details')}</title>"
            f"<link>https://articles.fixture.example/{workflow}/{source}/{item}</link>"
            f"<pubDate>Mon, 01 Dec 2025 {10 + source:02}:{item:02}:00 GMT</pubDate>"
            "<description>Fixture body</description></item>"
            for item in range(2)
        )
        body = (
            f"<rss version='2.0'><channel><title>Upstream {workflow}/{source}</title>"
            f"{rows}</channel></rss>"
        )
        return FetchResponse(200, {"etag": '"fixture-initial"'}, body.encode(), url)
