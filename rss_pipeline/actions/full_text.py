import asyncio
import re
from collections.abc import Mapping
from copy import deepcopy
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
# growth even then, allowing up to 16k characters for title-only excerpts.
# Furniture cleanup is the primary defense for short articles; this ceiling also
# bounds gross extraction failures.
MIN_INFLATION_BASE = 1000
MAX_EXTRACTION_RATIO = 16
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
_REFERENCE_HEADINGS = {
    "citation", "citations", "endnote", "endnotes", "footnote", "footnotes",
    "note", "notes", "reference", "references",
}
_REFERENCE_MARKER = re.compile(
    r"(?:^|[\s_-])(?:citation|citations|endnotes?|footnotes?|notes?|references?)(?:$|[\s_-])",
    re.I,
)
_HEADING_TAGS = {f"h{level}" for level in range(1, 7)}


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


def _reference_heading(element) -> bool:
    if not isinstance(element.tag, str) or element.tag.lower() not in _HEADING_TAGS:
        return False
    label = " ".join("".join(element.itertext()).split()).strip().rstrip(":").casefold()
    return label in _REFERENCE_HEADINGS


def _reference_scope(heading) -> bool:
    ancestors = [heading, *heading.iterancestors()]
    in_article = any(element.tag == "article" for element in ancestors)
    if not in_article and any(
        element.tag in {"nav", "aside", "footer", "form"} for element in ancestors
    ):
        return False
    return in_article or any(
        _REFERENCE_MARKER.search(" ".join(
            element.get(name, "")
            for name in ("id", "class", "data-testid", "aria-label")
        ))
        for element in ancestors
    )


def _has_reference_text(element) -> bool:
    entries = []
    for child in element.iter():
        if child.tag in {"li", "dt", "dd", "p"}:
            if child.tag == "li" and any(
                nested.tag in {"ol", "ul", "dl", "p"}
                for nested in child.iterdescendants()
            ):
                continue
            entries.append(" ".join("".join(child.itertext()).split()))
    text = " ".join(entries)
    text = re.sub(r"\b\d+\b", "", text)
    return len(" ".join(text.split())) >= 20


def _reference_content_after(heading) -> list:
    """Find the note list or paragraphs immediately following a reference heading."""
    current = heading
    while current.getparent() is not None and current.tag not in {"article", "main", "body"}:
        sibling = current.getnext()
        if sibling is not None:
            if _reference_heading(sibling):
                return []
            if sibling.xpath(".//ol//li | .//ul//li | .//dl//dt | .//dl//dd"):
                return [sibling] if _has_reference_text(sibling) else []
            if sibling.tag == "p" and _has_reference_text(sibling):
                blocks = [sibling]
                sibling = sibling.getnext()
                while sibling is not None and sibling.tag == "p" and _has_reference_text(sibling):
                    blocks.append(sibling)
                    sibling = sibling.getnext()
                return blocks
            if sibling.xpath(".//p") and _has_reference_text(sibling):
                return [sibling]
            return []
        current = current.getparent()
    return []


def _strip_ordered_list_markers(element) -> None:
    """Avoid displaying source-provided numbers twice beside an HTML ordered list."""
    for ordered_list in element.iter("ol"):
        try:
            first_number = int(ordered_list.get("start", "1"))
        except ValueError:
            first_number = 1
        for number, item in enumerate(ordered_list.findall("li"), first_number):
            marker = re.compile(rf"^\s*{number}(?:[.)])?\s*$")
            if item.text and re.match(rf"^\s*{number}[.)]?\s+", item.text):
                item.text = re.sub(rf"^(\s*){number}[.)]?\s+", r"\1", item.text, count=1)
                continue
            if not item.text or not item.text.strip():
                first = item[0] if len(item) else None
                if first is not None and first.tag in {"span", "sup", "b", "strong"}:
                    text = " ".join("".join(first.itertext()).split())
                    if marker.fullmatch(text):
                        first.drop_tree()


def _take_reference_sections(tree) -> list[list]:
    """Preserve semantic footnote/reference blocks that article extraction omits."""
    fragments = []
    if tree is None:
        return fragments
    for heading in list(tree.iter()):
        if not _reference_heading(heading) or not _reference_scope(heading):
            continue
        content = _reference_content_after(heading)
        if not content:
            continue
        fragments.append([deepcopy(heading), *(deepcopy(node) for node in content)])
        for node in fragments[-1][1:]:
            _strip_ordered_list_markers(node)
        heading.drop_tree()
        for node in content:
            if node.getparent() is not None:
                node.drop_tree()
    return fragments


def _extract_html(body: bytes, url: str) -> str | None:
    tree = trafilatura.load_html(body)
    image_attributes: dict[str, dict[str, str]] = {}
    reference_sections = []
    if tree is not None:
        reference_sections = _take_reference_sections(tree)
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
    article_body = article.find("body")
    if article_body is None:
        article_body = article
    for section in reference_sections:
        for node in section:
            article_body.append(node)
    for image in article.iter("img"):
        if attributes := image_attributes.get(urljoin(url, image.get("src", ""))):
            for attribute, value in attributes.items():
                image.set(attribute, value)
    # The caller sanitizes the restored attributes along with the article.
    return tostring(article, encoding="unicode", method="html")


def _header(headers: Mapping[str, str], name: str) -> str:
    return next((value for key, value in headers.items() if key.lower() == name), "")


ACTION = Action("full_text", Params, run)
