import hashlib
import re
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


def endpoint_url(value: HttpUrl) -> HttpUrl:
    if value.username is not None or value.password is not None or value.fragment is not None:
        raise ValueError("URL must omit credentials and fragments")
    return value


class SourceConfig(StrictModel):
    id: Identifier | None = None
    url: HttpUrl
    label: str | None = None
    full_text: bool = False

    _without_credentials = field_validator("url")(endpoint_url)

    @field_validator("label")
    @classmethod
    def nonblank_label(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None

    @property
    def key(self) -> str:
        return self.id or hashlib.sha256(str(self.url).encode()).hexdigest()


class AIModel(StrictModel):
    id: str = Field(min_length=1)
    name: str | None = None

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


class AIConfig(StrictModel):
    providers: list[AIProvider] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({provider.id for provider in self.providers}) != len(self.providers):
            raise ValueError("AI provider IDs must be unique")
        if len({provider.secret_name for provider in self.providers}) != len(self.providers):
            raise ValueError("AI provider IDs must derive distinct secret names")
        return self


class AIReference(StrictModel):
    provider: ProviderID
    model: str = Field(min_length=1)


class ActionStep(StrictModel):
    # The old `name` alias is used by work already queued in SQLite.
    type: Identifier = Field(validation_alias=AliasChoices("type", "name"))
    # String references are read only for previously queued SQLite action plans.
    ai_config: AIReference | Identifier | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class WorkflowConfig(StrictModel):
    id: Identifier
    title: str | None = None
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


class Config(StrictModel):
    ai: AIConfig = Field(default_factory=AIConfig)
    workflows: list[WorkflowConfig] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def reference_credentials(cls, data):
        from .config_secrets import check_plaintext

        check_plaintext(data)
        return data

    @property
    def secret_names(self) -> set[str]:
        return {name for provider in self.ai.providers for name in provider.secret_names} | {
            workflow.token_env for workflow in self.workflows if workflow.token_env
        }

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        from .actions import registry

        if len({workflow.id for workflow in self.workflows}) != len(self.workflows):
            raise ValueError("workflow IDs must be unique")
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
                    params = action.schema.model_validate(step.params)
                except ValidationError as exc:
                    issues = []
                    for error in exc.errors(
                        include_input=False, include_context=False, include_url=False
                    ):
                        location = ".".join((label, "params", *map(str, error["loc"])))
                        issues.append(f"{location} · {error['msg']}")
                    raise ValueError("\n".join(issues)) from None
                # Optional secondary models use the same registry references as
                # the action's primary AI model (e.g. translation language checks).
                for name in type(params).model_fields:
                    secondary = getattr(params, name)
                    if not isinstance(secondary, AIReference):
                        continue
                    provider = providers.get(secondary.provider)
                    location = f"{label}.params.{name}"
                    if provider is None:
                        raise ValueError(f"{location} references an unknown AI provider")
                    if secondary.model not in {model.id for model in provider.models}:
                        raise ValueError(f"{location} references an unknown provider model")
                    if not supports_chat(secondary.model):
                        raise ValueError(f"{location} requires a chat model")
        return self


def load_config() -> Config:
    from .config_file import ConfigFile

    return ConfigFile.from_env().load()[1]
