"""Trusted player metadata, kept separate from sanitized article HTML."""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit


def trusted_player_url(value: str | None) -> str | None:
    if not value or re.search(r"[\x00-\x20\x7f\\]", value):
        return None
    try:
        url = urlsplit("https:" + value if value.startswith("//") else value)
        if (
            url.scheme not in {"http", "https"}
            or url.netloc.lower() != "player.bilibili.com"
            or url.path != "/player.html"
        ):
            return None
        params = parse_qs(url.query, max_num_fields=32)
    except ValueError:
        return None
    # Rebuild from video identifiers only: discard tracking, redirects and any
    # future player options supplied by untrusted feeds. Never autoplay.
    safe = {}
    for key, pattern in (
        ("bvid", r"BV[0-9A-Za-z]{10}"), ("aid", r"[1-9][0-9]{0,19}"),
        ("cid", r"[1-9][0-9]{0,19}"), ("page", r"[1-9][0-9]{0,3}"),
    ):
        values = params.get(key, [])
        if len(values) == 1 and re.fullmatch(pattern, values[0]):
            safe[key] = values[0]
    if not (safe.get("bvid") or safe.get("aid")):
        return None
    return "https://player.bilibili.com/player.html?" + urlencode({**safe, "autoplay": "0"})


class _PlayerExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.url: str | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "iframe" and self.url is None:
            self.url = trusted_player_url(dict(attrs).get("src"))


def extract_player_url(markup: str) -> str | None:
    parser = _PlayerExtractor()
    parser.feed(markup)
    parser.close()
    return parser.url
