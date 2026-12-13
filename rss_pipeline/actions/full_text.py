import asyncio
import re
from collections.abc import Mapping
from urllib.parse import urljoin, urlsplit

import trafilatura
from lxml.etree import tostring

from ..config import StrictModel
from ..image_sources import IMAGE_HINT_ATTRIBUTES
from ..items import Item, clean_html, plain_text
from . import Action, ActionContext, ActionResult

# A ratio is meaningful for a body, but not for a feed's "view full article"
# placeholder. Explicit short teasers get a bounded allowance instead.
MIN_TEXT_LENGTH = 100
MAX_EXPANSION_RATIO = 2
MAX_TEASER_LENGTH = 500
MAX_TEASER_EXPANSION = 10_000
_READ_MORE = re.compile(
    r"(?:点击|前往)?(?:查看|阅读)(?:全文|原文)|read\s+(?:more|the\s+full\s+article)", re.I,
)
_FURNITURE_CLASS = re.compile(
    r"(?:^|\s)(?:byline|(?:entry|post|article)-(?:meta|author)|"
    r"(?:social-)?shar(?:e|ing)(?:-\w+)*|social-links|follow-us|newsletter|"
    r"donate(?:btn)?|(?:post-)?(?:wechat|weixin)-(?:qr|share)(?:-\w+)*)(?:\s|$)", re.I,
)
_DECORATIVE_IMAGE = re.compile(
    r"(?:^|\s)(?:site-logo|brand-logo|avatar|(?:category|topic|section)-icon)(?:\s|$)", re.I,
)
_COUNTER = re.compile(
    r"(?:本文)?(?:已被)?(?:浏览|阅读|查看)(?:次数|量|数)?\s*[:：]?\s*[\d,，]+\s*次?"
    r"|[\d,]+\s+(?:views|reads)", re.I,
)
_BYLINE = re.compile(
    r"^.{1,80}(?:发表于|发布于)\s*\d{4}(?:年|[-/.])\d{1,2}(?:月|[-/.])\d{1,2}",
)
_FOLLOW = re.compile(r"[/\s]*关注.{0,60}(?:微信公众号|公众号).{0,60}[/\s]*")
_SHARE_LABEL = re.compile(
    r"(?:(?:新浪微博|微博|微信|QQ空间|QQ|Facebook|Twitter|X)?分享"
    r"|分享[到至](?:新浪微博|微博|微信|QQ空间|QQ|Facebook|Twitter|X)"
    r"|share(?:\s+(?:on|to)\s+\w+)?)", re.I,
)


class Params(StrictModel):
    pass


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if not context.full_text or not item.link:
        return ActionResult(item, metadata={"reason": "disabled_or_missing_link"})
    reply = await context.fetcher.get(item.link, max_bytes=2 * 1024 * 1024)
    if reply.status != 200:
        raise ValueError(f"article HTTP {reply.status}")
    content_type = _header(reply.headers, "content-type").split(";", 1)[0].strip().lower()
    if content_type not in {"text/html", "application/xhtml+xml", ""}:
        raise ValueError("article response is not HTML")

    extracted = await asyncio.to_thread(_extract_html, reply.body, reply.url)
    if extracted:
        article = clean_html(extracted, reply.url)
        feed_length = len(plain_text(item.body))
        article_length = len(plain_text(article))
        limit = _expansion_limit(item.body, item.link)
        lengths = {"feed_text_length": feed_length, "extracted_text_length": article_length,
                   "max_text_length": limit}
        if article_length > limit:
            return ActionResult(item, metadata={"reason": "extraction_inflated", **lengths})
        if article_length >= max(MIN_TEXT_LENGTH, feed_length):
            return ActionResult(item.model_copy(update={"content": article}), metadata=lengths)
        return ActionResult(item, metadata={"reason": "extraction_too_short", **lengths})
    return ActionResult(item, metadata={"reason": "extraction_too_short"})


def _expansion_limit(feed: str, url: str) -> int:
    length = len(plain_text(feed))
    if length < MIN_TEXT_LENGTH:
        return MAX_TEASER_EXPANSION
    if length <= MAX_TEASER_LENGTH and (tree := trafilatura.load_html(feed)) is not None:
        article = urlsplit(url)
        for link in tree.iter("a"):
            label = " ".join(link.itertext()).strip().rstrip(".。…>›» ")
            href = link.get("href")
            if not href:
                continue
            try:
                target = urlsplit(urljoin(url, href))
            except ValueError:
                continue
            # Keep the query: /story?sid=1 and /story?sid=2 are different articles.
            if (_READ_MORE.fullmatch(label) and target.netloc == article.netloc
                    and target.scheme == article.scheme
                    and target.path == article.path and target.query == article.query):
                return MAX_TEASER_EXPANSION
    return MAX_EXPANSION_RATIO * length


def _remove(node) -> None:
    # lxml's drop_tree keeps the tail: an inline button must not eat the prose
    # immediately following it.
    if node.getparent() is not None:
        node.drop_tree()


def _prune_furniture(tree) -> None:
    for node in list(tree.iter()):
        if not isinstance(node.tag, str):
            continue
        # Code can legitimately demonstrate markup, counters or sharing APIs.
        if node.tag in {"pre", "code"} or any(
            parent.tag in {"pre", "code"} for parent in node.iterancestors()
        ):
            continue
        classes = node.get("class", "").replace("_", "-")
        if (node.tag in {"nav", "header", "footer", "aside", "form", "button"}
                or _FURNITURE_CLASS.search(classes)
                or node.get("itemprop") in {"author", "datePublished", "dateModified"}
                or "author" in node.get("rel", "").split()):
            _remove(node)
            continue
        text = " ".join(" ".join(node.itertext()).split())
        if (node.tag in {"p", "div", "span", "small", "b", "strong", "li", "time"}
                and not node.xpath(".//pre|.//code")):
            if len(text) <= 240 and (
                _COUNTER.fullmatch(text) or _FOLLOW.fullmatch(text)
                or (_BYLINE.match(text) and not re.search(r"[。！？!?]", text))
            ):
                _remove(node)
                continue
        if node.tag == "a":
            label = node.get("title", "") or text
            if _SHARE_LABEL.fullmatch(label.strip()):
                _remove(node)
                continue
            try:
                target = urlsplit(node.get("href", ""))
            except ValueError:
                continue
            if (node.xpath(".//img") and not text and (
                "tag" in node.get("rel", "").split()
                or re.match(r"^/(?:category|tag|topic)(?:/|$)", target.path)
                or (target.path == "/search" and re.search(r"(?:^|&)(?:tid|cat|tag)=", target.query))
            )):
                _remove(node)
                continue
        if node.tag == "img" and _DECORATIVE_IMAGE.search(classes):
            _remove(node)


def _extract_html(body: bytes, url: str) -> str | None:
    tree = trafilatura.load_html(body)
    image_attributes: dict[str, dict[str, str]] = {}
    if tree is not None:
        _prune_furniture(tree)
        for image in tree.iter("img"):
            if src := image.get("src"):
                key = urljoin(url, src)
                attributes = {
                    name: image.get(name)
                    for name in {"width", "height"} | IMAGE_HINT_ATTRIBUTES
                    if image.get(name) is not None
                }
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
    _prune_furniture(article)
    for image in article.iter("img"):
        if attributes := image_attributes.get(urljoin(url, image.get("src", ""))):
            for attribute, value in attributes.items():
                image.set(attribute, value)
    # The caller sanitizes the restored attributes along with the article.
    return tostring(article, encoding="unicode", method="html")


def _header(headers: Mapping[str, str], name: str) -> str:
    return next((value for key, value in headers.items() if key.lower() == name), "")


ACTION = Action("full_text", Params, run)
