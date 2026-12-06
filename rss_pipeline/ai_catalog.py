"""Provider connection defaults shared by configuration, runtime and the admin UI."""

import re
from dataclasses import asdict, dataclass
from typing import Literal

Protocol = Literal["openai-chat", "openai-responses", "anthropic", "gemini"]

# Model catalogs store IDs/names, not capability metadata. Exclude known dedicated
# non-chat families, sharing the same rule with the schema-driven admin picker.
NON_CHAT_MODEL_PATTERN = (
    r"(?:^|[/_.:-])(?:decisions?|embeddings?|rerank(?:er)?|imagen|veo|"
    r"whisper|tts|transcribe|imagegen)(?:$|[/_.:-])|"
    r"(?:^|/)(?:dall-e|gpt-image|text-moderation|omni-moderation)(?:$|[-.])"
)


def supports_chat(model: str) -> bool:
    return re.search(NON_CHAT_MODEL_PATTERN, model, re.IGNORECASE) is None


@dataclass(frozen=True)
class BuiltinProvider:
    id: str
    name: str
    prefix: str
    protocol: Protocol
    api_base: str | None
    key_env: str
    model_fetch: str
    default_models: tuple = ()


BUILTINS = {
    entry.id: entry
    for entry in (
        BuiltinProvider(
            "openai",
            "OpenAI",
            "openai/",
            "openai-chat",
            "https://api.openai.com/v1",
            "OPENAI_API_KEY",
            "openai",
        ),
        BuiltinProvider(
            "anthropic",
            "Anthropic",
            "anthropic/",
            "anthropic",
            "https://api.anthropic.com",
            "ANTHROPIC_API_KEY",
            "anthropic",
        ),
        BuiltinProvider(
            "google",
            "Google Gemini",
            "gemini/",
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta",
            "GEMINI_API_KEY",
            "gemini",
        ),
        BuiltinProvider(
            "deepseek",
            "DeepSeek",
            "deepseek/",
            "openai-chat",
            "https://api.deepseek.com/v1",
            "DEEPSEEK_API_KEY",
            "openai",
        ),
        BuiltinProvider(
            "kimi",
            "Kimi",
            "moonshot/",
            "openai-chat",
            "https://api.moonshot.cn/v1",
            "MOONSHOT_API_KEY",
            "openai",
        ),
        BuiltinProvider(
            "openrouter",
            "OpenRouter",
            "openrouter/",
            "openai-chat",
            "https://openrouter.ai/api/v1",
            "OPENROUTER_API_KEY",
            "openai",
        ),
        BuiltinProvider(
            "xai", "xAI", "xai/", "openai-chat", "https://api.x.ai/v1", "XAI_API_KEY", "openai"
        ),
        BuiltinProvider(
            "mistral",
            "Mistral",
            "mistral/",
            "openai-chat",
            "https://api.mistral.ai/v1",
            "MISTRAL_API_KEY",
            "openai",
        ),
        BuiltinProvider(
            "bedrock",
            "Amazon Bedrock",
            "bedrock/",
            "openai-chat",
            None,
            "AWS_BEARER_TOKEN_BEDROCK",
            "bedrock",
        ),
    )
}


def catalog_data() -> list[dict]:
    return [asdict(entry) for entry in BUILTINS.values()]
