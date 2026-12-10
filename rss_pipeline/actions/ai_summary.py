from pydantic import Field

from ..config import StrictModel
from ..items import ArtifactOutput, Item, plain_text
from . import Action, ActionContext, ActionResult


class Params(StrictModel):
    lang: str = Field(default="zh", min_length=1, max_length=50)
    max_input_chars: int = Field(default=6000, ge=1, le=50_000)


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if context.ai_config is None:
        raise ValueError("AI provider and model are required")
    article = plain_text(item.body)
    if not article:
        return ActionResult(item, metadata={"reason": "empty_article"})
    summary = await context.ai.summarize(
        context.ai_config, article[: params.max_input_chars], params.lang
    )
    if summary.strip() == "NO_SUMMARY":
        return ActionResult(item, metadata={"reason": "no_substantive_content"})
    if " ".join(summary.split()) == article:
        return ActionResult(item, metadata={"reason": "summary_repeats_body"})
    return ActionResult(
        item,
        artifacts=[ArtifactOutput(kind="summary", position="lead", format="text", body=summary)],
    )


ACTION = Action(
    "ai_summary", Params, run, requires="chat", audit_params=("lang", "max_input_chars"),
)
