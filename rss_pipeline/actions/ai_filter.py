import hashlib

from pydantic import Field

from ..config import StrictModel
from ..items import Item, plain_text
from . import Action, ActionContext, ActionResult

DEFAULT_CRITERIA = """保留
- 科技领域的重大新闻，包括重要技术突破、行业变化及有实质影响的事件。
- 产品、服务或开源项目的正式发布和重要更新，且包含具体功能、变化或使用信息。
- 有事实、数据、技术细节或清晰论证支撑的实质分析、评测与经验分享。

丢弃
- 与科技资讯无关的日常闲聊、情绪表达或缺乏实质内容的观点。
- 以广告、促销、引流为主，缺少具体技术或产品信息的营销内容。
- 仅转发标题、链接或重复已有说法，没有新增事实、背景或分析的内容。

判定要点
- 结合标题、来源和正文片段，判断内容是否提供具体、可理解的新信息。
- 依据实际内容判断，不因标题夸张、来源知名或提到热门话题就直接保留或丢弃。
- 只有明确符合丢弃条件时才丢弃；信息不足或无法确定时保留。"""


class Params(StrictModel):
    criteria: str = Field(
        default=DEFAULT_CRITERIA, min_length=1, max_length=10_000,
        json_schema_extra={"format": "multiline", "x-prompt-assist": True},
    )
    threshold: float = Field(default=0.85, gt=0.5, le=1)
    max_input_chars: int = Field(default=2200, ge=1, le=50_000)


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if context.ai_config is None:
        raise ValueError("AI provider and model are required")
    # Deliberately judge only the current body (or source excerpt fallback), not
    # summaries/translations in artifacts, regardless of action-chain order.
    excerpt = plain_text(item.body)[: params.max_input_chars]
    probability = await context.ai.decide(
        context.ai_config,
        {"title": item.title, "source": item.source, "excerpt": excerpt},
        params.criteria,
    )
    return ActionResult(
        item,
        dropped=probability >= params.threshold,
        metadata={
            "probability": probability,
            "threshold": params.threshold,
            "model": context.ai_config.model,
            "criteria_hash": hashlib.sha256(params.criteria.encode()).hexdigest(),
        },
    )


ACTION = Action("ai_filter", Params, run, requires="decision")
