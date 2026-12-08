import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def media_url(value: str | None, base: str = "") -> str | None:
    if not value or re.search(r"[\x00-\x20\x7f\\]", value):
        return None
    try:
        url = urlsplit(urljoin(base, "https:" + value if value.startswith("//") else value))
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
            return None
        url.port
    except ValueError:
        return None
    return url.geturl()


def video_file_url(value: str | None, base: str = "") -> str | None:
    if not (safe := media_url(value, base)):
        return None
    url = urlsplit(safe)
    suffix = PurePosixPath(url.path).suffix.lower()
    if suffix in {".mp4", ".webm"} or (url.hostname == "video.twimg.com" and not suffix):
        return safe
    return None


def _bilibili(url) -> str | None:
    if url.netloc.lower() != "player.bilibili.com" or url.path != "/player.html":
        return None
    params = parse_qs(url.query, keep_blank_values=True, max_num_fields=32)
    safe = {}
    for key, pattern in (
        ("bvid", r"BV[0-9A-Za-z]{10}"), ("aid", r"[1-9][0-9]{0,19}"),
        ("cid", r"[1-9][0-9]{0,19}"), ("page", r"[1-9][0-9]{0,3}"),
    ):
        values = params.get(key, [])
        if len(values) == 1 and re.fullmatch(pattern, values[0]):
            safe[key] = values[0]
    if safe.get("bvid") or safe.get("aid"):
        return "https://player.bilibili.com/player.html?" + urlencode({**safe, "autoplay": "0"})
    return None


def _youtube(url) -> str | None:
    if url.netloc.lower() in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if url.path == "/watch":
            values = parse_qs(url.query, keep_blank_values=True, max_num_fields=32).get("v", [])
            identifier = values[0] if len(values) == 1 else ""
        elif url.path.startswith("/embed/"):
            identifier = url.path.removeprefix("/embed/")
        else:
            return None
    elif url.netloc.lower() == "youtu.be":
        identifier = url.path.removeprefix("/")
    else:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
        return f"https://www.youtube.com/embed/{identifier}?autoplay=0&playsinline=1"
    return None


@dataclass(frozen=True)
class EmbedProvider:
    provider: str
    normalize: Callable


EMBED_PROVIDERS = (
    EmbedProvider("bilibili", _bilibili),
    EmbedProvider("youtube", _youtube),
)


def resolve_embed(value: str | None) -> tuple[str, str] | None:
    if not (safe := media_url(value)):
        return None
    try:
        url = urlsplit(safe)
        for parser in EMBED_PROVIDERS:
            if normalized := parser.normalize(url):
                return parser.provider, normalized
    except ValueError:
        return None
    return None


def trusted_player_url(value: str | None) -> str | None:
    resolved = resolve_embed(value)
    return resolved[1] if resolved else None


class Enclosure(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str
    mime_type: str = ""
    byte_length: int | None = Field(default=None, ge=0)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not (safe := media_url(value)):
            raise ValueError("invalid enclosure URL")
        return safe


class VideoDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["embed", "file"]
    provider: str
    src: str
    poster: str | None = None

    @model_validator(mode="after")
    def validate_media(self):
        if self.kind == "embed":
            resolved = resolve_embed(self.src)
            if not resolved or resolved != (self.provider, self.src):
                raise ValueError("untrusted video player")
        elif not video_file_url(self.src) or self.provider != "file":
            raise ValueError("unsupported video file")
        if self.poster and not media_url(self.poster):
            raise ValueError("invalid poster URL")
        return self


class _VideoSources(HTMLParser):
    def __init__(self, base: str):
        super().__init__()
        self.base = base
        self.embeds: list[str] = []
        self.files: list[str] = []
        self.poster: str | None = None
        self.image: str | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        values = dict(attrs)
        if tag == "iframe" and (src := values.get("src")):
            self.embeds.append(src)
        if tag == "video":
            self.poster = self.poster or media_url(values.get("poster"), self.base)
        if tag == "img":
            self.image = self.image or media_url(values.get("src"), self.base)
        if tag in {"video", "source", "a"}:
            if src := video_file_url(values.get("href" if tag == "a" else "src"), self.base):
                self.files.append(src)

    def handle_data(self, data: str) -> None:
        for value in re.findall(r'https?://[^\s<>"\']+', data):
            if src := video_file_url(value.rstrip(".,;!?)"), self.base):
                self.files.append(src)


def extract_video(
    markup: str = "", *, base: str = "", link: str = "", player: str | None = None,
    enclosures: Sequence[Enclosure] = (), poster: str | None = None,
) -> VideoDescriptor | None:
    parser = _VideoSources(base)
    parser.feed(markup)
    parser.close()
    cover = media_url(poster, base) or parser.poster or parser.image
    for candidate in [player, *parser.embeds, link]:
        if resolved := resolve_embed(candidate):
            provider, src = resolved
            if not cover and provider == "youtube":
                cover = f"https://i.ytimg.com/vi/{urlsplit(src).path.rsplit('/', 1)[-1]}/hqdefault.jpg"
            return VideoDescriptor(kind="embed", provider=provider, src=src, poster=cover)
    for candidate in [*(entry.url for entry in enclosures), *parser.files, link]:
        if src := video_file_url(candidate, base):
            return VideoDescriptor(kind="file", provider="file", src=src, poster=cover)
    return None


def extract_player_url(markup: str) -> str | None:
    video = extract_video(markup)
    return video.src if video and video.kind == "embed" else None


def extract_enclosures(entry: dict, base: str) -> list[Enclosure]:
    enclosures = []
    for candidate in [*entry.get("enclosures", []), *entry.get("media_content", [])]:
        value = candidate.get("href") or candidate.get("url")
        if not (url := media_url(value, base)) or any(item.url == url for item in enclosures):
            continue
        length = str(candidate.get("length", candidate.get("filesize", "")))
        enclosures.append(Enclosure(
            url=url, mime_type=candidate.get("type", ""),
            byte_length=int(length) if re.fullmatch(r"[0-9]{1,20}", length) else None,
        ))
    return enclosures
