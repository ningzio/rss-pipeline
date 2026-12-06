from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import cache
from importlib import import_module
from pkgutil import iter_modules
from typing import Any, Literal

from pydantic import BaseModel

from ..ai import AIClients, ResolvedAI
from ..config import AIKind, AIProvider
from ..items import ArtifactOutput, Item
from ..network import Fetcher


@dataclass(frozen=True)
class ActionContext:
    fetcher: Fetcher
    ai: AIClients
    full_text: bool
    ai_config: ResolvedAI | None = None
    providers: dict[str, AIProvider] = field(default_factory=dict)
    # Shared with the runner so diagnostics survive a later action failure.
    metadata: dict[str, Any] = field(default_factory=dict)
    checkpoint_state: Callable[[dict[str, Any]], Awaitable[None]] | None = None


@dataclass(frozen=True)
class ActionResult:
    item: Item
    dropped: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    # A delta to append; the runner supplies action identity and persists it.
    artifacts: list[ArtifactOutput] = field(default_factory=list)
    skipped: bool = False


@dataclass(frozen=True)
class Action:
    name: str
    schema: type[BaseModel]
    run: Callable[[Item, Any, ActionContext], Awaitable[ActionResult]]
    scope: Literal["item", "feed"] = "item"
    requires: AIKind | None = None
    timeout: float | None = 30
    audit_params: tuple[str, ...] = ()
    # Artifact input is opt-in by kind. Undeclared outputs stay hidden from actions.
    consumes_artifacts: tuple[str, ...] = ()


@cache
def registry() -> dict[str, Action]:
    actions: dict[str, Action] = {}
    for module in iter_modules(__path__):
        if module.name.startswith("_"):
            continue
        definition = getattr(import_module(f"{__name__}.{module.name}"), "ACTION", None)
        if definition is None:
            continue
        if not isinstance(definition, Action) or definition.name in actions:
            raise ValueError(f"invalid or duplicate action in {module.name}")
        actions[definition.name] = definition
    return actions
