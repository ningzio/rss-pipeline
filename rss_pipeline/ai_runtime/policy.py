"""Policy extension point; reader authentication is enforced before this hook."""

from dataclasses import dataclass

from .models import ReaderAIKind


@dataclass(frozen=True)
class AIRequestContext:
    user_id: str
    feed_id: str
    guid: str
    kind: ReaderAIKind
    language: str


class ReaderAIPolicy:
    async def check(self, context: AIRequestContext) -> None:
        """Allow by default; future quota/access checks raise stable API errors here.

        The user is authenticated independently of this hook. Article visibility
        must still be checked by the generation service before accessing content.
        """
