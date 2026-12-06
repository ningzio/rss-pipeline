from html import escape
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from ..config import StrictModel
from ..items import ArtifactOutput, Item, plain_text
from . import Action, ActionContext, ActionResult
from ._translation import translate_html


class Params(StrictModel):
    """翻译当前位置的标题与正文，保留 HTML、链接、图片与代码。"""

    model_config = ConfigDict(title="AI 翻译")

    target_language: str = Field(default="简体中文", min_length=1, max_length=80, title="目标语言")
    mode: Literal["replace", "bilingual"] = Field(
        default="replace",
        title="翻译模式",
        description="replace：替换标题与正文；bilingual：标题替换，原文后以 <hr> 附上全文译文。",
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
    title = plain_text(await translate_html(escape(item.title), params.target_language, context))
    original = item.body
    translated = await translate_html(original, params.target_language, context)
    # Publish atomically only after every chunk succeeded. Bilingual output never
    # rewrites the body or source excerpt; presentation belongs to feed rendering.
    if params.mode == "bilingual":
        return ActionResult(
            item.model_copy(update={"title": title}),
            artifacts=[
                ArtifactOutput(
                    kind="translation", position="trail", format="html", body=translated
                )
            ],
        )
    # Keep the legacy description fallback in the body's language for replacement
    # translations without artifacts. This contains only the body, never a merge.
    return ActionResult(
        item.model_copy(update={"title": title, "content": translated, "summary": translated})
    )


ACTION = Action(
    "ai_translate",
    Params,
    run,
    requires="chat",
    timeout=None,
    audit_params=("target_language", "mode"),
)
