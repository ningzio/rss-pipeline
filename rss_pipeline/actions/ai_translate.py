from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from ..config import StrictModel
from ..items import ArtifactOutput, Item
from . import Action, ActionContext, ActionResult
from ._translation import translate_html


class Params(StrictModel):
    """将当前位置的正文翻译为独立产物，保留 HTML、链接、图片与代码。"""

    model_config = ConfigDict(title="AI 翻译")

    target_language: str = Field(default="简体中文", min_length=1, max_length=80, title="目标语言")
    mode: Literal["replace", "bilingual"] = Field(
        default="replace",
        title="翻译模式",
        description="兼容旧配置；两种模式均保存独立译文，标题、摘要与正文保持不变。",
    )

    @field_validator("target_language")
    @classmethod
    def nonblank_language(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("target language must not be blank")
        return value


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if context.ai_config is None:
        raise ValueError("AI provider and model are required")
    translated = await translate_html(item.body, params.target_language, context)
    # Return the complete output only after every chunk passed validation. The
    # explicit audit flag distinguishes modern compatibility modes from legacy
    # replace actions whose original body was irreversibly overwritten.
    return ActionResult(
        item,
        metadata={"body_rewritten": False},
        artifacts=[
            ArtifactOutput(kind="translation", position="lead", format="html", body=translated)
        ],
    )


ACTION = Action(
    "ai_translate",
    Params,
    run,
    requires="chat",
    timeout=None,
    audit_params=("target_language", "mode"),
)
