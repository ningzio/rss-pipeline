import hashlib
import os
import re
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceConfig(StrictModel):
    id: Identifier | None = None
    url: HttpUrl
    full_text: bool = False

    @field_validator("url")
    @classmethod
    def without_credentials(cls, value: HttpUrl) -> HttpUrl:
        if value.username is not None or value.password is not None or value.fragment is not None:
            raise ValueError("source URL must omit credentials and fragments")
        return value

    @property
    def key(self) -> str:
        return self.id or hashlib.sha256(str(self.url).encode()).hexdigest()


class ActionStep(StrictModel):
    name: str
    params: dict[str, Any]


class OutputConfig(StrictModel):
    keep_latest: int = Field(default=50, ge=1, le=1000)
    token_env: EnvName


class WorkflowConfig(StrictModel):
    id: Identifier
    title: str | None = None
    sources: list[SourceConfig] = Field(min_length=1)
    interval: str
    actions: list[ActionStep] = Field(default_factory=list)
    output: OutputConfig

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

    @field_validator("actions", mode="before")
    @classmethod
    def parse_actions(cls, entries: Any) -> list[ActionStep]:
        from .actions import registry

        if not isinstance(entries, list):
            raise ValueError("actions must be a list")
        actions = registry()
        result = []
        for entry in entries:
            if isinstance(entry, str):
                name, params = entry, {}
            elif isinstance(entry, dict) and len(entry) == 1:
                name, params = next(iter(entry.items()))
            else:
                raise ValueError(
                    "each action must be a name or a single name-to-parameters mapping"
                )
            action = actions.get(name)
            if action is None or action.scope != "item":
                raise ValueError(f"unknown item action: {name}")
            validated = action.schema.model_validate({} if params is None else params)
            result.append(ActionStep(name=name, params=validated.model_dump(mode="json")))
        return result

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        keys = {source.key for source in self.sources}
        if len(keys) != len(self.sources):
            raise ValueError("source identities must be unique within a workflow")
        return self


class Config(StrictModel):
    workflows: list[WorkflowConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_workflows(self) -> Self:
        if len({workflow.id for workflow in self.workflows}) != len(self.workflows):
            raise ValueError("workflow IDs must be unique")
        return self


def load_config() -> Config:
    path = Path(os.environ.get("RSS_PIPELINE_CONFIG", "config.yaml"))
    return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
