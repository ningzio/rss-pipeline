import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from html.parser import HTMLParser
from io import BytesIO
from typing import Literal
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import feedparser
import nh3
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from yarl import URL

from .config import SourceConfig
from .github_images import github_image_url
from .image_sources import (
    IMAGE_HINT_ATTRIBUTES,
    IMAGE_SRCSET_ATTRIBUTES,
    IMAGE_URL_ATTRIBUTES,
    clean_image_srcset,
    safe_image_url,
)
from .network import _public_url
from .publication import shift_publication
from .rsshub_html import STRUCTURAL_CLASSES, normalize_rsshub_quotes
from .video_embeds import Enclosure, VideoDescriptor, extract_enclosures, extract_video

TAGS = {
    "a",
    "article",
    "b",
    "blockquote",
    "br",
    "caption",
    "code",
    "dd",
    "del",
    "div",
    "dl",
    "dt",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "section",
    "small",
    "source",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
    "video",
}
BLOCKS = TAGS - {
    "a",
    "b",
    "code",
    "del",
    "em",
    "i",
    "s",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
}
# Bound layout hints while allowing large photos and panoramas. CSS units,
# percentages, signs and non-ASCII digits are not intrinsic pixel dimensions.
MAX_IMAGE_DIMENSION = 32768


def _html_attribute(tag: str, attribute: str, value: str, base: str) -> str | None:
    if tag == "img":
        if attribute in IMAGE_URL_ATTRIBUTES:
            return safe_image_url(value, base)
        if attribute in IMAGE_SRCSET_ATTRIBUTES:
            return clean_image_srcset(value, base)
    if (tag, attribute) in {("img", "src"), ("a", "href")}:
        return github_image_url(value)
    if tag in {"img", "video"} and attribute in {"width", "height"}:
        if not re.fullmatch(r"[0-9]+", value):
            return None
        digits = value.lstrip("0")
        if not digits or len(digits) > 5:
            return None
        dimension = int(digits)
        return str(dimension) if 0 < dimension <= MAX_IMAGE_DIMENSION else None
    return value


class ArtifactOutput(BaseModel):
    """Append-only action output, without feed presentation or runner provenance."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(min_length=1)
    position: Literal["lead", "trail"]
    format: Literal["text", "html"]
    body: str


class Artifact(ArtifactOutput):
    action: str = Field(min_length=1)
    action_index: int = Field(ge=0)


class AudioEnclosure(BaseModel):
    url: str
    mime_type: str
    byte_length: int | None = Field(default=None, ge=0, le=2**63 - 1)


class PodcastMetadata(BaseModel):
    duration_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    image_url: str | None = None
    show_title: str | None = None
    author: str | None = None
    season: int | None = Field(default=None, gt=0)
    episode: int | None = Field(default=None, gt=0)
    episode_type: Literal["full", "bonus", "trailer"] | None = None
    explicit: bool | None = None


class Item(BaseModel):
    guid: str
    title: str
    link: str
    published: datetime | None
    content: str
    summary: str
    source: str
    artifacts: list[Artifact] = Field(default_factory=list)
    video: VideoDescriptor | None = None
    enclosures: list[Enclosure] = Field(default_factory=list)
    audio: list[AudioEnclosure] = Field(default_factory=list)
    podcast: PodcastMetadata | None = None

    @model_validator(mode="before")
    @classmethod
    def recover_video(cls, value):
        if isinstance(value, dict) and not value.get("video"):
            enclosures = [Enclosure.model_validate(entry) for entry in value.get("enclosures", [])]
            video = extract_video(
                value.get("content", "") + value.get("summary", ""),
                base=value.get("link", ""), link=value.get("link", ""),
                player=value.get("embed_url"), enclosures=enclosures,
            )
            if video:
                value = {**value, "video": video}
        return value

    @property
    def embed_url(self) -> str | None:
        return self.video.src if self.video and self.video.kind == "embed" else None

    @property
    def body(self) -> str:
        """Current body, falling back to the source excerpt when content is absent."""
        return self.content or self.summary


@dataclass(frozen=True)
class ParsedFeed:
    items: list[Item]
    title: str | None
    image_url: str | None = None


def _sanitize_html(value: str, base: str, *, keep_classes: bool = True) -> str:
    return nh3.clean(
        value,
        tags=TAGS,
        clean_content_tags={"script", "style"},
        attributes={
            "a": {"href", "title"},
            "img": {"src", "alt", "title", "width", "height"} | IMAGE_HINT_ATTRIBUTES,
            "video": {"src", "poster", "width", "height"},
            "source": {"src", "type"},
        },
        set_tag_attribute_values={"video": {"controls": "", "preload": "none"}},
        allowed_classes=STRUCTURAL_CLASSES if keep_classes else {},
        attribute_filter=lambda tag, attr, value: _html_attribute(tag, attr, value, base),
        url_schemes={"http", "https", "mailto"},
        url_relative=lambda value: urljoin(base, value),
    )


def clean_html(value: str, base: str) -> str:
    return normalize_rsshub_quotes(_sanitize_html(value, base))


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in BLOCKS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in BLOCKS:
            self.parts.append(" ")


def plain_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return " ".join("".join(extractor.parts).split())


def xml_text(value: str) -> str:
    return re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", value)


def _as_html(value: str, detail: dict) -> str:
    return escape(value) if detail.get("type") == "text/plain" else value


_TITLE_LIMIT = 80
_SENTENCE_END = re.compile(r"[。！？!?][\"'”’」』）》】]*|\.(?=\s|$)")
_TITLE_BOUNDARY = re.compile(r"\s+|(?<=[\u3400-\u9fff，、；：])")


def normalize_title(title: str, body: str) -> str:
    """Shorten long body-as-title posts before actions can translate either field."""
    normalized = " ".join(title.split())
    if len(normalized) <= _TITLE_LIMIT or not plain_text(body).startswith(normalized):
        return title
    end = _TITLE_LIMIT - 1  # Reserve one character for the ellipsis.
    sentence = _SENTENCE_END.search(normalized)
    if sentence and sentence.end() <= end:
        end = sentence.end()
    else:
        # Prefer a word boundary for Latin text and a character boundary for CJK.
        end = max(
            (match.start() for match in _TITLE_BOUNDARY.finditer(normalized[:end + 1])
             if match.start() <= end),
            default=end,
        )
    return normalized[:end].rstrip() + "…"
def _feed_image_dimensions(entry: dict, base: str) -> dict[str, dict[str, str]]:
    candidates: dict[str, list[dict[str, str]]] = {}
    for image in [*entry.get("media_content", []), *entry.get("media_thumbnail", []),
                  *entry.get("enclosures", [])]:
        url = safe_image_url(image.get("url") or image.get("href") or "", base)
        dimensions = {key: _html_attribute("img", key, str(image.get(key, "")), base)
                      for key in ("width", "height")}
        if url and all(dimensions.values()):
            candidates.setdefault(url, []).append(dimensions)
    # A thumbnail and a full image may share a URL but disagree on dimensions.
    return {url: values[0] for url, values in candidates.items()
            if all(value == values[0] for value in values)}


def _with_image_dimensions(content: str, dimensions: dict[str, dict[str, str]]) -> str:
    if not dimensions:
        return content
    images = _ImageSources()
    images.feed(content)
    for tag, attributes in images.tags:
        hints = dimensions.get(attributes.get("src"), {})
        if not hints or any(attributes.get(key, value) != value for key, value in hints.items()):
            continue
        missing = "".join(f' {key}="{value}"' for key, value in hints.items()
                          if key not in attributes)
        if missing:
            # Input is already sanitized HTML. Change only this image's missing
            # layout hints, preserving all surrounding markup and body text.
            content = content.replace(tag, tag[:-1] + missing + ">")
    return content


def _with_image_enclosures(
    content: str, entry: dict, base: str, dimensions: dict[str, dict[str, str]],
) -> str:
    # Image feeds (notably NASA IOTD) often put the photograph only in an
    # enclosure. Keep it in the body so every downstream action/reader sees it.
    images = _ImageSources()
    images.feed(content)
    seen = {urljoin(base, src) for src in images.sources}
    additions = []
    for enclosure in entry.get("enclosures", []):
        if not enclosure.get("type", "").lower().startswith("image/"):
            continue
        url = urljoin(base, enclosure.get("href", ""))
        if not enclosure.get("href") or urlsplit(url).scheme not in {"http", "https"}:
            continue
        if url not in seen:
            hints = "".join(f' {key}="{value}"' for key, value in dimensions.get(url, {}).items())
            additions.append(f'<p><img src="{escape(url, quote=True)}" alt=""{hints}></p>')
            seen.add(url)
    return content + "".join(additions)


class _ImageSources(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []
        self.tags: list[tuple[str, dict]] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "img" and (src := dict(attrs).get("src")):
            self.sources.append(src)
            self.tags.append((self.get_starttag_text(), dict(attrs)))


def parse_source_feed(body: bytes, source: SourceConfig, url: str | HttpUrl) -> ParsedFeed:
    # Feedparser and urllib require a string base URI, not a Pydantic URL object.
    url = str(url)
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ValueError("invalid RSS or Atom document") from exc
    root_name = root.tag.rsplit("}", 1)[-1].lower()
    if root_name != "feed" and (root_name not in {"rss", "rdf"} or root.find("{*}channel") is None):
        raise ValueError("invalid RSS or Atom document")
    # nh3 below owns HTML sanitizing. Feedparser's older HTML allowlist drops
    # srcset/data image hints before our URL-aware sanitizer can validate them.
    parsed = feedparser.parse(
        BytesIO(body), response_headers={"content-location": url}, sanitize_html=False,
    )
    if not parsed.version or (root_name == "feed" and not parsed.feed and not parsed.entries):
        raise ValueError("invalid RSS or Atom document")

    feed_title = _as_html(parsed.feed.get("title", ""), parsed.feed.get("title_detail", {}))
    source_title = plain_text(feed_title) or None
    source_name = source_title or source.id or urlsplit(url).hostname
    items = []
    for entry in parsed.entries:
        link = urljoin(url, entry.link) if entry.get("link") else ""
        if link and urlsplit(link).scheme not in {"http", "https"}:
            link = ""
        timestamp = entry.get("published_parsed") or entry.get("updated_parsed")
        original_published = datetime(*timestamp[:6], tzinfo=UTC) if timestamp else None
        published = shift_publication(original_published, source.pubdate_offset_hours)
        entry_title = _as_html(entry.get("title", ""), entry.get("title_detail", {}))
        title = plain_text(entry_title) or link or "Untitled"
        entry_summary = _as_html(entry.get("summary", ""), entry.get("summary_detail", {}))
        summary = clean_html(entry_summary, link or url)
        content = next(
            (
                escape(part.value) if part.get("type") == "text/plain" else part.value
                for part in entry.get("content", [])
                if part.get("value")
            ),
            entry_summary,
        )
        enclosures = extract_enclosures(entry, link or url)
        video = extract_video(
            content + entry_summary, base=link or url, link=link,
            player=entry.get("media_player", {}).get("url"), enclosures=enclosures,
            poster=next((image.get("url") for image in entry.get("media_thumbnail", [])), None),
        )
        # A correction must not create new GUIDs for entries without an ID/link.
        identity = entry.get("id") or link
        if not identity:
            # Keep the pre-structure-cleanup identity for sources without IDs or
            # links: fixing their presentation must not republish old entries.
            identity_summary = _sanitize_html(entry_summary, url, keep_classes=False)
            identity = f"{title}\0{original_published}\0{identity_summary}"
        guid = hashlib.sha256(f"{source.key}\0{identity}".encode()).hexdigest()
        dimensions = _feed_image_dimensions(entry, link or url)
        content = _with_image_dimensions(clean_html(content, link or url), dimensions)
        summary = _with_image_dimensions(summary, dimensions)
        items.append(
            Item(
                guid=f"urn:rss-pipeline:{guid}",
                title=normalize_title(title, content or summary),
                link=link,
                published=published,
                content=_with_image_enclosures(content, entry, link or url, dimensions),
                summary=summary,
                source=source_name or "RSS",
                video=video,
                enclosures=enclosures,
                audio=_audio_enclosures(entry, url),
                podcast=_podcast_metadata(entry, parsed.feed, url),
            )
        )
    feed_image = parsed.feed.get("image")
    image = (
        (feed_image.get("href") or feed_image.get("url") if isinstance(feed_image, dict) else None)
        or parsed.feed.get("logo")
        or parsed.feed.get("icon")
    )
    return ParsedFeed(
        items,
        source_title,
        safe_image_url(image, url) if isinstance(image, str) and image else None,
    )


def audio_duration(value: object) -> float | None:
    """iTunes accepts seconds, MM:SS and HH:MM:SS, never negative/NaN."""
    try:
        parts = str(value).strip().split(":")
        if not 1 <= len(parts) <= 3 or any(not re.fullmatch(r"[0-9]+", p) for p in parts):
            return None
        if len(parts) > 1 and any(int(p) >= 60 for p in parts[1:]):
            return None
        return float(sum(int(part) * 60**index for index, part in enumerate(reversed(parts))))
    except (ValueError, OverflowError):
        return None


def _media_url(value: str | None, base: str) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit(urljoin(base, value))
        if parsed.scheme in {"https", "http"} and parsed.hostname and parsed.username is None:
            _public_url(URL(parsed.geturl()))
            return parsed._replace(fragment="").geturl()
    except ValueError:
        pass
    return None


def _audio_enclosures(entry: dict, base: str) -> list[AudioEnclosure]:
    result = []
    seen = set()
    for enclosure in entry.get("enclosures", []):
        mime = enclosure.get("type", "").lower().partition(";")[0].strip()
        url = _media_url(enclosure.get("href"), base)
        if not url or not mime.startswith("audio/") or url in seen:
            continue
        length = str(enclosure.get("length", ""))
        size = int(length) if re.fullmatch(r"[0-9]{1,19}", length) else None
        result.append(AudioEnclosure(
            url=url, mime_type=mime, byte_length=size if size is not None and size < 2**63 else None,
        ))
        seen.add(url)
    return result


def _podcast_metadata(entry: dict, feed: dict, base: str) -> PodcastMetadata | None:
    if not _audio_enclosures(entry, base) and not any(k.startswith("itunes_") for k in entry):
        return None
    def positive(value):
        return int(value) if re.fullmatch(r"[0-9]{1,9}", str(value)) and int(value) > 0 else None
    image = entry.get("image", {}).get("href") or feed.get("image", {}).get("href")
    explicit = entry.get("itunes_explicit", feed.get("itunes_explicit"))
    explicit = {"yes": True, "true": True, "explicit": True,
                "no": False, "false": False, "clean": False}.get(str(explicit).lower())
    episode_type = entry.get("itunes_episodetype")
    return PodcastMetadata(
        duration_seconds=audio_duration(entry.get("itunes_duration")),
        image_url=_media_url(image, base), show_title=plain_text(feed.get("title", "")) or None,
        author=plain_text(entry.get("author", feed.get("author", ""))) or None,
        season=positive(entry.get("itunes_season")), episode=positive(entry.get("itunes_episode")),
        episode_type=episode_type if episode_type in {"full", "bonus", "trailer"} else None,
        explicit=explicit,
    )


def parse_feed(body: bytes, source: SourceConfig, url: str | HttpUrl) -> list[Item]:
    return parse_source_feed(body, source, url).items
