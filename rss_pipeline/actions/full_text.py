import asyncio
import re
from collections.abc import Mapping
from urllib.parse import urljoin

import trafilatura
from lxml.etree import tostring

from ..config import StrictModel
from ..image_sources import IMAGE_HINT_ATTRIBUTES
from ..items import Item, clean_html, plain_text
from ..network import Fetcher
from ..rsshub_html import STRUCTURAL_CLASSES
from . import Action, ActionContext, ActionResult


class Params(StrictModel):
    pass


MIN_ARTICLE_TEXT = 100
# A summary can legitimately be much shorter than its article. Bound extreme
# growth even then, allowing up to 12k characters for title-only excerpts (seen
# in InfoQ and other summary feeds). Furniture cleanup is the primary defense
# for short articles; this ceiling also bounds gross extraction failures.
MIN_INFLATION_BASE = 1000
MAX_EXTRACTION_RATIO = 12
_FURNITURE_MARKER = re.compile(
    r"(?:^|[\s_-])(?:byline|post[-_]meta|article[-_]meta|author(?:[-_]info)?|share|sharing|"
    r"social[-_]share|view[-_]count|views|talk[-_]time|sidebar|block[-_]r)(?:$|[\s_-])", re.I,
)
_FURNITURE_TEXT = re.compile(
    r"(?:[\d,]+\s*(?:次)?(?:阅读|浏览)|(?:阅读|浏览)(?:次数|量)?\s*[:：]?\s*[\d,]+"
    r"|本文已被查看\s*[\d,]+\s*次"
    r"|(?:作者\s*[:：]?\s*.+?\s*)?(?:发表|发布)于\s*.+"
    r"|由\s*.+?\s*(?:发表|发布)于\s*.+|分享到\s*[:：]?.*)", re.I,
)
_SHARE_URL = re.compile(
    r"(?:service\.weibo\.com/share|(?:sns\.)?qzone\.qq\.com/.*qzshare|"
    r"(?:twitter\.com|x\.com)/intent/(?:tweet|post)|facebook\.com/sharer)", re.I,
)
_TOPIC_IMAGE = re.compile(r"/images/topics/|(?:^|[/_-])topic[_-](?:icon|logo)", re.I)
_TEXT_BOUNDARY = re.compile(
    r"</?(?:article|section|div|p|h[1-6]|blockquote|pre|li|ul|ol|dl|dt|dd|table|tr|td|th)"
    r"\b[^>]*>|<br\b[^>]*>", re.I,
)
_URL_ONLY = re.compile(r"(?:https?://\S+\s*)+", re.I)


def comparison_text(content: str, title: str = "") -> str:
    """Plain prose for length checks, excluding a repeated title and URL-only references.

    Semantic HTML line boundaries matter here: a source citation on its own line
    adds no article prose. Ordinary inline links and all original HTML remain
    untouched. Both feed and extracted bodies use exactly the same metric.
    """
    normalized_title = " ".join(title.split())
    lines = (plain_text(part) for part in _TEXT_BOUNDARY.split(content))
    return " ".join(
        line for line in lines
        if line and line != normalized_title and not _URL_ONLY.fullmatch(line)
    )


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if not context.full_text or not item.link:
        return ActionResult(item, metadata={"reason": "disabled_or_missing_link"})
    article = await extract_article(context.fetcher, item.link)
    feed_length = len(comparison_text(item.body, item.title))
    extracted_length = len(comparison_text(article or "", item.title))
    metadata = {
        "feed_text_length": feed_length, "extracted_text_length": extracted_length,
        "feed_raw_text_length": len(plain_text(item.body)),
        "extracted_raw_text_length": len(plain_text(article or "")),
    }
    if extracted_length < MIN_ARTICLE_TEXT or extracted_length <= feed_length:
        return ActionResult(item, metadata={**metadata, "reason": "extraction_too_short"})
    if extracted_length > max(MIN_INFLATION_BASE, feed_length) * MAX_EXTRACTION_RATIO:
        return ActionResult(item, metadata={**metadata, "reason": "extraction_inflation_limit"})
    return ActionResult(item.model_copy(update={"content": article}), metadata=metadata)


async def extract_article(fetcher: Fetcher, url: str) -> str | None:
    """Fetch and clean an article for sampling or replacement, without length guards."""
    reply = await fetcher.get(url, max_bytes=2 * 1024 * 1024)
    if reply.status != 200:
        raise ValueError(f"article HTTP {reply.status}")
    content_type = _header(reply.headers, "content-type").split(";", 1)[0].strip().lower()
    if content_type not in {"text/html", "application/xhtml+xml", ""}:
        raise ValueError("article response is not HTML")

    extracted = await asyncio.to_thread(_extract_html, reply.body, reply.url)
    return clean_html(extracted, reply.url) if extracted else None


def _remove_furniture(tree) -> None:
    """Remove identifiable page chrome before extraction loses class/URL context."""
    for element in list(tree.iter()):
        if element.getparent() is None or not isinstance(element.tag, str):
            continue
        marker = " ".join(element.get(name, "") for name in ("class", "id", "rel"))
        remove = element.tag in {"nav", "aside", "footer", "form"}
        remove = remove or bool(_FURNITURE_MARKER.search(marker))
        if element.tag == "a":
            remove = remove or bool(_SHARE_URL.search(element.get("href", "")))
        if element.tag == "img":
            remove = remove or bool(_TOPIC_IMAGE.search(element.get("src", "")))
            remove = remove or bool(re.search(
                r"(?:^|[\s_-])(?:topic|section)(?:[\s_-](?:icon|logo))?(?:$|[\s_-])",
                marker, re.I,
            ))
        if element.tag in {"p", "div", "span", "small", "b", "strong"}:
            text = " ".join("".join(element.itertext()).split())
            # Never classify a large article container from a short metadata line.
            if len(text) <= 200:
                remove = remove or bool(_FURNITURE_TEXT.fullmatch(text))
        if remove:
            element.drop_tree()


def _extract_html(body: bytes, url: str) -> str | None:
    tree = trafilatura.load_html(body)
    image_attributes: dict[str, dict[str, str]] = {}
    if tree is not None:
        _remove_furniture(tree)
        for image in tree.iter("img"):
            if src := image.get("src"):
                key = urljoin(url, src)
                attributes = {
                    name: image.get(name)
                    for name in {"width", "height"} | IMAGE_HINT_ATTRIBUTES
                    if image.get(name) is not None
                }
                # Extraction discards classes; restore only audited inline glyph
                # semantics, using the same ambiguity check as the image hints.
                classes = set(image.get("class", "").split()) & STRUCTURAL_CLASSES["img"]
                if classes:
                    attributes["class"] = " ".join(sorted(classes))
                # Keep only unambiguous hints when a URL occurs more than once.
                if key not in image_attributes:
                    image_attributes[key] = attributes
                elif previous := image_attributes[key]:
                    image_attributes[key] = {
                        name: value for name, value in previous.items()
                        if attributes.get(name) == value
                    }
                    if any(previous.get(name) != attributes.get(name) for name in ("width", "height")):
                        for name in ("width", "height"):
                            image_attributes[key].pop(name, None)

    extracted = trafilatura.extract(
        tree if tree is not None else body,
        url=url,
        output_format="html",
        include_comments=False,
        include_links=True,
        include_images=True,
        include_formatting=True,
        favor_precision=True,
    )
    if not extracted:
        return extracted
    article = trafilatura.load_html(extracted)
    if article is None:
        return extracted
    _remove_furniture(article)
    for image in article.iter("img"):
        if attributes := image_attributes.get(urljoin(url, image.get("src", ""))):
            for attribute, value in attributes.items():
                image.set(attribute, value)
    # The caller sanitizes the restored attributes along with the article.
    return tostring(article, encoding="unicode", method="html")


def _header(headers: Mapping[str, str], name: str) -> str:
    return next((value for key, value in headers.items() if key.lower() == name), "")


ACTION = Action("full_text", Params, run)
