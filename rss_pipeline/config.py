import hashlib
import re
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AliasChoices,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    field_validator,
    model_validator,
)

from .ai_catalog import BUILTINS, Protocol, supports_chat

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$")]
AIKind = Literal["chat", "decision", "embedding", "image"]
ProviderID = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OAuthProviderConfig(StrictModel):
    enabled: bool = True
    client_id_env: EnvName
    client_secret_env: EnvName


class AuthConfig(StrictModel):
    # Closed by default. Other registration modes require a separately approved feature.
    registration_mode: Literal["allowlist"] = "allowlist"
    allowlist: list[str] = Field(default_factory=list, max_length=1000)
    providers: dict[Literal["google", "github", "linuxdo"], OAuthProviderConfig] = Field(
        default_factory=dict
    )
    admin_token_web_login: bool = True

    @field_validator("allowlist")
    @classmethod
    def exact_identities(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        for value in normalized:
            kind, _, subject = value.partition(":")
            if kind == "google_email":
                valid = bool(re.fullmatch(r"[^\s@:*]+@[^\s@:*]+\.[^\s@:*]+", subject))
            elif kind == "google":
                valid = bool(re.fullmatch(r"[A-Za-z0-9_-]{1,255}", subject))
            else:
                valid = kind in {"github", "linuxdo"} and bool(re.fullmatch(r"[0-9]{1,64}", subject))
            if not valid:
                raise ValueError("准入项须为 Google 邮箱/sub、GitHub 数字 ID 或 Linux.do 稳定 ID")
        if len(set(normalized)) != len(normalized):
            raise ValueError("准入项重复")
        return normalized


class SourceView(StrEnum):
    ARTICLE = "article"
    SOCIAL = "social"
    PICTURE = "picture"
    VIDEO = "video"
    NOTIFICATION = "notification"
    PODCAST = "podcast"

    @property
    def label(self) -> str:
        return {
            "article": "文章", "social": "社媒", "picture": "图片",
            "video": "视频", "notification": "通知", "podcast": "播客",
        }[self.value]


class FullTextMode(StrEnum):
    AUTO = "auto"
    ON = "on"
    OFF = "off"


def public_source_id(workflow_id: str, source_key: str) -> str:
    """Stable public navigation identity, without exposing a source URL or key."""
    return hashlib.sha256(f"{workflow_id}:{source_key}".encode()).hexdigest()


def endpoint_url(value: HttpUrl) -> HttpUrl:
    if value.username is not None or value.password is not None or value.fragment is not None:
        raise ValueError("URL must omit credentials and fragments")
    return value


class SourceConfig(StrictModel):
    id: Identifier | None = None
    url: HttpUrl
    label: str | None = None
    view: SourceView = SourceView.ARTICLE
    full_text: FullTextMode = FullTextMode.AUTO
    enabled: bool = True
    media_public: bool = False
    full_text_mode: Literal["auto", "on", "off"] | None = None
    full_text_evidence: dict[str, Any] | None = None
    pubdate_offset_hours: float = Field(default=0, ge=-24, le=24, allow_inf_nan=False)

    _without_credentials = field_validator("url")(endpoint_url)

    @field_validator("full_text", mode="before")
    @classmethod
    def _full_text_switch(cls, value: object) -> object:
        # Legacy drafts may still carry a boolean switch. Startup migrations
        # rewrite those to modes before validation; a bare boolean reaching
        # the model keeps its literal on/off meaning.
        if isinstance(value, bool):
            return FullTextMode.ON if value else FullTextMode.OFF
        return value

    @field_validator("label")
    @classmethod
    def nonblank_label(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None

    @property
    def key(self) -> str:
        return self.id or hashlib.sha256(str(self.url).encode()).hexdigest()

    @property
    def extract_full_text(self) -> bool:
        if self.full_text_mode in {"on", "off"}:
            return self.full_text_mode == "on"
        return self.full_text == FullTextMode.ON


class AIModel(StrictModel):
    id: str = Field(min_length=1)
    name: str | None = None
    # Exact Models.dev provider/model identity, independent of this relay's ID/name.
    source_model_id: str | None = Field(default=None, max_length=512)

    @field_validator("source_model_id")
    @classmethod
    def valid_price_alias(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[a-z0-9][a-z0-9_-]*/[^\s\x00-\x1f]+", value):
            raise ValueError("source_model_id must be a Models.dev provider/model ID")
        return value

    @field_validator("id")
    @classmethod
    def nonblank_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("model ID must not be blank")
        return value


class AIProvider(StrictModel):
    id: ProviderID
    name: str = Field(min_length=1)
    source: Literal["builtin", "custom"]
    builtin_id: str | None = None
    api_base: AnyHttpUrl | None = None
    protocol: Protocol | None = None
    models: list[AIModel] = Field(default_factory=list)
    # References only: migrated installations retain their existing stored/env keys.
    legacy_api_key_env: EnvName | None = None
    legacy_id: Identifier | None = None

    @field_validator("api_base", mode="before")
    @classmethod
    def blank_base_is_default(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("api_base")
    @classmethod
    def validate_base_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None:
            if value.scheme not in {"http", "https"}:
                raise ValueError("AI base URL must use HTTP or HTTPS")
            endpoint_url(value)
            if value.query is not None:
                raise ValueError("AI base URL must omit query parameters")
        return value

    @model_validator(mode="after")
    def valid_connection(self) -> Self:
        if self.source == "builtin":
            if self.builtin_id not in BUILTINS:
                raise ValueError("unknown builtin provider")
            if self.protocol is not None:
                raise ValueError("builtin provider protocol is determined by the catalog")
        elif self.builtin_id is not None or self.api_base is None or self.protocol is None:
            raise ValueError("custom providers require api_base and protocol, without builtin_id")
        if len({model.id for model in self.models}) != len(self.models):
            raise ValueError("model IDs must be unique within a provider")
        return self

    @property
    def secret_name(self) -> str:
        return self.id.upper().replace("-", "_") + "_API_KEY"

    @property
    def secret_names(self) -> tuple[str, ...]:
        names = [self.secret_name]
        if self.legacy_api_key_env:
            names.append(self.legacy_api_key_env)
        if self.source == "builtin":
            names.append(BUILTINS[self.builtin_id].key_env)
        return tuple(dict.fromkeys(names))

    @property
    def effective_protocol(self) -> Protocol:
        return BUILTINS[self.builtin_id].protocol if self.source == "builtin" else self.protocol

    @property
    def effective_api_base(self) -> str | None:
        if self.api_base:
            return str(self.api_base).rstrip("/")
        return BUILTINS[self.builtin_id].api_base if self.source == "builtin" else None

    def litellm_model(self, model: str) -> str:
        prefix = (
            BUILTINS[self.builtin_id].prefix
            if self.source == "builtin"
            else {"anthropic": "anthropic/", "gemini": "gemini/"}.get(self.protocol, "openai/")
        )
        return prefix + model


class AIReference(StrictModel):
    provider: ProviderID
    model: str = Field(min_length=1)


class ReaderAIDefaults(StrictModel):
    # Fixed server-side selection. No per-user defaults or model picker.
    summary: AIReference | None = None
    translation: AIReference | None = None


class AIConfig(StrictModel):
    providers: list[AIProvider] = Field(default_factory=list)
    reader_defaults: ReaderAIDefaults = Field(default_factory=ReaderAIDefaults)

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({provider.id for provider in self.providers}) != len(self.providers):
            raise ValueError("AI provider IDs must be unique")
        if len({provider.secret_name for provider in self.providers}) != len(self.providers):
            raise ValueError("AI provider IDs must derive distinct secret names")
        providers = {provider.id: provider for provider in self.providers}
        for kind in ("summary", "translation"):
            reference = getattr(self.reader_defaults, kind)
            if reference is None:
                continue
            label = f"ai.reader_defaults.{kind}"
            provider = providers.get(reference.provider)
            if provider is None:
                raise ValueError(f"{label} references an unknown AI provider")
            if reference.model not in {model.id for model in provider.models}:
                raise ValueError(f"{label} references an unknown provider model")
            if not supports_chat(reference.model):
                raise ValueError(f"{label} requires a chat model")
        return self


class ActionStep(StrictModel):
    # The old `name` alias is used by work already queued in SQLite.
    type: Identifier = Field(validation_alias=AliasChoices("type", "name"))
    # String references are read only for previously queued SQLite action plans.
    ai_config: AIReference | Identifier | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class WorkflowConfig(StrictModel):
    id: Identifier
    title: str | None = None
    view: SourceView = SourceView.ARTICLE
    enabled: bool = True
    kind: Literal["aggregation", "direct"] = "aggregation"
    sources: list[SourceConfig] = Field(min_length=1)
    interval: str
    actions: list[ActionStep] = Field(default_factory=list)
    keep_latest: int = Field(default=50, ge=1, le=1000)
    source_title_prefix: bool = False
    token_env: EnvName | None = None

    @field_validator("token_env", mode="before")
    @classmethod
    def empty_token_env_is_unset(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("interval")
    @classmethod
    def valid_interval(cls, value: str) -> str:
        if not re.fullmatch(r"[1-9][0-9]{0,5}[smhd]", value):
            raise ValueError("interval must be positive, with an s, m, h or d suffix")
        return value

    @property
    def interval_seconds(self) -> int:
        units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
        return int(self.interval[:-1]) * units[self.interval[-1]]

    @property
    def ttl_minutes(self) -> int:
        return max(1, (self.interval_seconds + 59) // 60)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        if len({source.key for source in self.sources}) != len(self.sources):
            raise ValueError("source identities must be unique within a workflow")
        return self


class SubscriptionConfig(StrictModel):
    id: Identifier
    workflow_id: Identifier
    title: str = Field(min_length=1, max_length=300)
    view: SourceView = SourceView.ARTICLE
    enabled: bool = True
    kind: Literal["aggregation", "direct"] = "aggregation"

    @field_validator("title")
    @classmethod
    def nonblank_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title must not be blank")
        return value.strip()


class Config(StrictModel):
    auth: AuthConfig = Field(default_factory=AuthConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    workflows: list[WorkflowConfig] = Field(default_factory=list)
    subscriptions: list[SubscriptionConfig] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def reference_credentials(cls, data):
        from .config_secrets import check_plaintext

        check_plaintext(data)
        return data

    @property
    def secret_names(self) -> set[str]:
        return {name for provider in self.auth.providers.values() for name in (
            provider.client_id_env, provider.client_secret_env,
        )} | {name for provider in self.ai.providers for name in provider.secret_names} | {
            workflow.token_env for workflow in self.workflows if workflow.token_env
        }

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        from .actions import registry

        if len({workflow.id for workflow in self.workflows}) != len(self.workflows):
            raise ValueError("workflow IDs must be unique")
        if len({subscription.id for subscription in self.subscriptions}) != len(self.subscriptions):
            raise ValueError("subscription IDs must be unique")
        if len({s.workflow_id for s in self.subscriptions}) != len(self.subscriptions):
            raise ValueError("subscriptions must point to distinct workflows")
        if "subscriptions" not in self.model_fields_set:
            self.subscriptions = [SubscriptionConfig(
                id=workflow.id, workflow_id=workflow.id, title=workflow.title or workflow.id,
                view=workflow.view, kind=workflow.kind,
            ) for workflow in self.workflows]
        for workflow in self.workflows:
            if workflow.kind == "direct" and (
                len(workflow.sources) != 1 or workflow.actions
            ):
                raise ValueError("direct subscriptions require one source and zero actions")
        workflow_map = {workflow.id: workflow for workflow in self.workflows}
        for subscription in self.subscriptions:
            workflow = workflow_map.get(subscription.workflow_id)
            if workflow is not None and workflow.kind != subscription.kind:
                raise ValueError("subscription kind must match its workflow")
        providers = {provider.id: provider for provider in self.ai.providers}
        actions = registry()
        for workflow in self.workflows:
            for index, step in enumerate(workflow.actions):
                label = f"workflows.{workflow.id}.actions.{index}"
                reference = step.ai_config
                if isinstance(reference, str):
                    raise ValueError(f"{label}.ai_config requires provider and model")
                provider = providers.get(reference.provider) if reference else None
                if reference and provider is None:
                    raise ValueError(f"{label}.ai_config references an unknown AI provider")
                if reference and reference.model not in {model.id for model in provider.models}:
                    raise ValueError(f"{label}.ai_config references an unknown provider model")
                action = actions.get(step.type)
                if action is None:
                    continue
                if action.scope != "item":
                    raise ValueError(f"{label}.type must be an item action")
                if action.requires and provider is None:
                    raise ValueError(f"{label}.ai_config requires an AI provider and model")
                if not action.requires and provider is not None:
                    raise ValueError(f"{label}.ai_config is not supported for this action")
                try:
                    action.schema.model_validate(step.params)
                except ValidationError as exc:
                    issues = []
                    for error in exc.errors(
                        include_input=False, include_context=False, include_url=False
                    ):
                        location = ".".join((label, "params", *map(str, error["loc"])))
                        issues.append(f"{location} · {error['msg']}")
                    raise ValueError("\n".join(issues)) from None
        return self


def load_config() -> Config:
    import os
    from pathlib import Path

    from .config_db import ConfigDB
    from .config_file import ConfigFile
    from .store import Database

    backend = os.getenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
    if backend == "file":
        return ConfigFile.from_env().load()[1]
    if backend != "db":
        raise ValueError("RSS_PIPELINE_CONFIG_BACKEND must be db or file")
    directory = Path(os.getenv("RSS_PIPELINE_STATE_DIR", "data"))
    repository = ConfigDB(Database(directory / "_pipeline.sqlite3"))
    return repository.initialize(ConfigFile.from_env())[1]
