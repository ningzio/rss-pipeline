import asyncio
from collections.abc import Mapping
from urllib.parse import urljoin

import trafilatura
from lxml.etree import tostring

from ..config import StrictModel
from ..image_sources import IMAGE_HINT_ATTRIBUTES
from ..items import Item, clean_html, plain_text
from . import Action, ActionContext, ActionResult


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
        if len(plain_text(article)) >= max(100, len(plain_text(item.content))):
            return ActionResult(item.model_copy(update={"content": article}))
    return ActionResult(item, metadata={"reason": "extraction_too_short"})


def _extract_html(body: bytes, url: str) -> str | None:
    tree = trafilatura.load_html(body)
    image_attributes: dict[str, dict[str, str]] = {}
    if tree is not None:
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
    )
    if not extracted or not image_attributes:
        return extracted
    article = trafilatura.load_html(extracted)
    if article is None:
        return extracted
    for image in article.iter("img"):
        if attributes := image_attributes.get(urljoin(url, image.get("src", ""))):
            for attribute, value in attributes.items():
                image.set(attribute, value)
    # The caller sanitizes the restored attributes along with the article.
    return tostring(article, encoding="unicode", method="html")


def _header(headers: Mapping[str, str], name: str) -> str:
    return next((value for key, value in headers.items() if key.lower() == name), "")


ACTION = Action("full_text", Params, run)
