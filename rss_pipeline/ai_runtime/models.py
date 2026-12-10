"""Capture server-selected models and clients together across configuration reloads."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from ..ai import AIClients, ResolvedAI
from ..auth import fail
from ..config import AIConfig

ReaderAIKind = Literal["summary", "translation"]


@dataclass(frozen=True)
class ReaderAIModels:
    clients: AIClients = field(repr=False)
    _models: Mapping[ReaderAIKind, ResolvedAI | None] = field(repr=False)
    _ready: frozenset[str]

    @classmethod
    def capture(cls, settings: AIConfig, clients: AIClients, credentials: Mapping[str, str]):
        providers = {provider.id: provider for provider in settings.providers}
        models = {}
        for kind in ("summary", "translation"):
            reference = getattr(settings.reader_defaults, kind)
            models[kind] = (
                ResolvedAI(providers[reference.provider].model_copy(deep=True), reference.model)
                if reference else None
            )
        ready = frozenset(
            provider.id for provider in settings.providers
            if any(credentials.get(name) for name in provider.secret_names)
        )
        return cls(clients, MappingProxyType(models), ready)

    def resolve(self, kind: ReaderAIKind) -> ResolvedAI:
        # Call only on a cache miss: a stored artifact needs no configured model.
        model = self._models[kind]
        if model is None:
            fail("ai_model_unconfigured", 503, "尚未配置此 AI 功能的模型")
        if model.provider.id not in self._ready:
            fail("ai_provider_unavailable", 503, "AI 提供商暂不可用")
        return ResolvedAI(model.provider.model_copy(deep=True), model.model)
