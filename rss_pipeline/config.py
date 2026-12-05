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

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$")]
AIKind = Literal["chat", "decision", "embedding", "image"]
AI_KINDS = ("chat", "decision", "embedding", "image")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def endpoint_url(value: HttpUrl) -> HttpUrl:
    if value.username is not None or value.password is not None or value.fragment is not None:
        raise ValueError("URL must omit credentials and fragments")
    return value


class SourceConfig(StrictModel):
    id: Identifier | None = None
    url: HttpUrl
    full_text: bool = False

    _without_credentials = field_validator("url")(endpoint_url)

    @property
    def key(self) -> str:
        return self.id or hashlib.sha256(str(self.url).encode()).hexdigest()


class AIProfile(StrictModel):
    id: Identifier
    kind: AIKind
    provider: Literal["openai-compatible", "gemini-decisions"]
    base_url: AnyHttpUrl | None = None
    api_key_env: EnvName
    model: str = Field(min_length=1)

    @field_validator("base_url")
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
    def provider_matches_kind(self) -> Self:
        if (self.kind == "decision") != (self.provider == "gemini-decisions"):
            raise ValueError("decision profiles use the gemini-decisions provider")
        return self


class AIConfig(StrictModel):
    configs: list[AIProfile] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({profile.id for profile in self.configs}) != len(self.configs):
            raise ValueError("AI profile IDs must be unique")
        return self


class ActionStep(StrictModel):
    # The old `name` alias is used by work already queued in SQLite.
    type: Identifier = Field(validation_alias=AliasChoices("type", "name"))
    ai_config: Identifier | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class WorkflowConfig(StrictModel):
    id: Identifier
    title: str | None = None
    sources: list[SourceConfig] = Field(min_length=1)
    interval: str
    actions: list[ActionStep] = Field(default_factory=list)
    keep_latest: int = Field(default=50, ge=1, le=1000)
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
        return {profile.api_key_env for profile in self.ai.configs} | {
            workflow.token_env for workflow in self.workflows if workflow.token_env
        }

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        from .actions import registry

        if len({workflow.id for workflow in self.workflows}) != len(self.workflows):
            raise ValueError("workflow IDs must be unique")
        profiles = {profile.id: profile for profile in self.ai.configs}
        actions = registry()
        for workflow in self.workflows:
            for index, step in enumerate(workflow.actions):
                label = f"workflows.{workflow.id}.actions.{index}"
                profile = profiles.get(step.ai_config) if step.ai_config else None
                if step.ai_config and profile is None:
                    raise ValueError(f"{label}.ai_config references an unknown AI profile")
                action = actions.get(step.type)
                if action is None:
                    continue
                if action.scope != "item":
                    raise ValueError(f"{label}.type must be an item action")
                if action.requires and (profile is None or profile.kind != action.requires):
                    raise ValueError(
                        f"{label}.ai_config requires an AI profile of kind {action.requires}"
                    )
                if not action.requires and profile is not None:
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
    from .config_file import ConfigFile

    return ConfigFile.from_env().load()[1]
