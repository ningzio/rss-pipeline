import hashlib

from pydantic import Field

from ..config import StrictModel
from ..items import Item, plain_text
from . import Action, ActionContext, ActionResult


class Params(StrictModel):
    criteria: str = Field(min_length=1, max_length=10_000)
    threshold: float = Field(default=0.85, gt=0.5, le=1)
    max_input_chars: int = Field(default=2200, ge=1, le=50_000)
    model: str = Field(default="gemini-decision-1", min_length=1)


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    excerpt = plain_text(item.content or item.summary)[: params.max_input_chars]
    probability = await context.ai.decide(
        params.model,
        {"title": item.title, "source": item.source, "excerpt": excerpt},
        params.criteria,
    )
    return ActionResult(
        item,
        dropped=probability >= params.threshold,
        metadata={
            "probability": probability,
            "threshold": params.threshold,
            "model": params.model,
            "criteria_hash": hashlib.sha256(params.criteria.encode()).hexdigest(),
        },
    )


ACTION = Action("ai_filter", Params, run, is_ai=True)
