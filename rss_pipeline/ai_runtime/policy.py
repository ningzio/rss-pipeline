"""Policy extension point; reader authentication is enforced before this hook."""

from dataclasses import dataclass

from .models import ReaderAIKind


@dataclass(frozen=True)
class AIRequestContext:
    user_id: str | None
    feed_id: str
    guid: str
    kind: ReaderAIKind
    language: str


class ReaderAIPolicy:
    async def check(self, context: AIRequestContext) -> None:
        """Extension point for request policy; cache-miss quotas are enforced separately.

        Article visibility is checked by the generation service before any
        cached artifact or original article body is accessed.
        """
