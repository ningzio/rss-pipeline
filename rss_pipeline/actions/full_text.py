import asyncio
from collections.abc import Mapping

import trafilatura

from ..config import StrictModel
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

    extracted = await asyncio.to_thread(
        trafilatura.extract,
        reply.body,
        url=reply.url,
        output_format="html",
        include_comments=False,
        include_links=True,
        include_images=True,
        include_formatting=True,
    )
    if extracted:
        article = clean_html(extracted, reply.url)
        if len(plain_text(article)) >= max(100, len(plain_text(item.content))):
            return ActionResult(item.model_copy(update={"content": article}))
    return ActionResult(item, metadata={"reason": "extraction_too_short"})


def _header(headers: Mapping[str, str], name: str) -> str:
    return next((value for key, value in headers.items() if key.lower() == name), "")


ACTION = Action("full_text", Params, run)
