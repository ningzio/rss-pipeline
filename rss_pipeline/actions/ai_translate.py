import asyncio
from html import escape
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from ..ai import LANGUAGE_DETECTION_TIMEOUT, LanguageDetection, ResolvedAI
from ..config import AIReference, StrictModel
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
        description="replace：替换标题与正文；bilingual：标题替换，原文前以 <hr> 分隔全文译文。",
    )
    skip_if_same_language: bool = Field(
        default=False, title="同语言跳过翻译",
        description="默认关闭。开启后先判断正文主语言；与目标相同则跳过标题和正文翻译。",
    )
    detection_ai_config: AIReference | None = Field(
        default=None, title="语言检测模型",
        description="留空沿用翻译提供商和模型；可单独选择便宜的对话模型。检测失败时继续翻译。",
        json_schema_extra={"x-ai-reference": True, "x-enabled-by": "skip_if_same_language"},
    )
    detection_max_input_chars: int = Field(
        default=2200, ge=1, le=50_000, title="检测正文字符数",
        description="只发送标题前 300 字及正文前指定字符数；检测超时为 10 秒。",
        json_schema_extra={"x-enabled-by": "skip_if_same_language"},
    )

    @field_validator("target_language")
    @classmethod
    def nonblank_language(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("target language must not be blank")
        return value


async def _language_check(item: Item, params: Params, context: ActionContext):
    # Cache each target comparison on the item, independent of the selected model.
    # Also cache uncertainty/failure: rerunning an item must not bill detection again.
    cache = item.action_state.get("ai_translate.language_detection", {})
    key = params.target_language.strip().casefold()
    cached = key in cache
    if cached:
        detection = cache[key]
    else:
        resolved = context.ai_config
        reference = params.detection_ai_config
        detection = {
            "detected_language": None, "matches_target": False,
            "detection_provider": reference.provider if reference else resolved.provider.id,
            "detection_model": reference.model if reference else resolved.model,
        }
        try:
            if reference:
                provider = context.providers.get(reference.provider)
                if provider is None or reference.model not in {m.id for m in provider.models}:
                    raise LookupError("language detection provider or model unavailable")
                resolved = ResolvedAI(provider, reference.model)
            body = plain_text(item.body)[:params.detection_max_input_chars]
            if body:
                async with asyncio.timeout(LANGUAGE_DETECTION_TIMEOUT):
                    result = await context.ai.detect_language(
                        resolved, {"title": item.title[:300], "body": body}, params.target_language
                    )
                result = LanguageDetection.model_validate(result)
                detection.update(
                    detected_language=result.language,
                    matches_target=result.language is not None and result.matches_target is True,
                    reason="uncertain_language"
                    if result.language is None or result.matches_target is None
                    else "same_language" if result.matches_target else "different_language",
                )
            else:
                detection["reason"] = "uncertain_language"
        except TimeoutError:
            detection.update(reason="detection_timeout", detection_error="TimeoutError")
        except Exception as exc:
            # Never persist provider messages: they may contain credentials or URLs.
            detection.update(reason="detection_failed", detection_error=type(exc).__name__)
        cache = {**cache, key: detection}
        state = {**item.action_state, "ai_translate.language_detection": cache}
        if context.checkpoint_state:
            await context.checkpoint_state(state)
        item = item.model_copy(update={"action_state": state})
    metadata = {
        **detection,
        "detection_cached": cached,
        "translation_status": "skipped" if detection["matches_target"] else "translating",
    }
    context.metadata.update(metadata)
    return item, metadata


async def run(item: Item, params: Params, context: ActionContext) -> ActionResult:
    if context.ai_config is None:
        raise ValueError("AI provider and model are required")
    metadata = {}
    if params.skip_if_same_language:
        item, metadata = await _language_check(item, params, context)
        if metadata["matches_target"]:
            return ActionResult(item, metadata=metadata, skipped=True)
    title = plain_text(await translate_html(escape(item.title), params.target_language, context))
    original = item.body
    translated = await translate_html(original, params.target_language, context)
    if metadata:
        metadata["translation_status"] = "translated"
    # Publish atomically only after every chunk succeeded. Bilingual output never
    # rewrites the body or source excerpt; presentation belongs to feed rendering.
    if params.mode == "bilingual":
        return ActionResult(
            item.model_copy(update={"title": title}),
            metadata=metadata,
            artifacts=[
                ArtifactOutput(
                    kind="translation", position="lead", format="html", body=translated
                )
            ],
        )
    # Keep the legacy description fallback in the body's language for replacement
    # translations without artifacts. This contains only the body, never a merge.
    return ActionResult(
        item.model_copy(update={"title": title, "content": translated, "summary": translated}),
        metadata=metadata,
    )


ACTION = Action(
    "ai_translate",
    Params,
    run,
    requires="chat",
    timeout=None,
    audit_params=("target_language", "mode"),
)
