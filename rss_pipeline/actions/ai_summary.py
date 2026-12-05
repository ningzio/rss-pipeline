from html import escape

from pydantic import Field

from ..config import StrictModel
from ..items import Item, plain_text
from . import Action, ActionContext, ActionResult


class Params(StrictModel):
    lang: str = Field(default="zh", min_length=1, max_length=50)
    max_input_chars: int = Field(default=6000, ge=1, le=50_000)
    model: str = Field(default="gemini-flash-lite-latest", min_length=1)


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    article = plain_text(item.content or item.summary)
    if not article:
        return ActionResult(item, metadata={"reason": "empty_article"})
    summary = await context.ai.summarize(
        params.model, article[: params.max_input_chars], params.lang
    )
    content = f"<p><strong>AI 摘要</strong></p><p>{escape(summary)}</p><hr>{item.content}"
    return ActionResult(item.model_copy(update={"content": content}))


ACTION = Action("ai_summary", Params, run, is_ai=True)
