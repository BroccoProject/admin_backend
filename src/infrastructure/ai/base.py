from dataclasses import dataclass
from typing import Protocol


class AIError(Exception):
    """The message is shown in the panel, so it says what happened and what to do."""


class AIUnavailable(AIError):
    """The service is not installed, not running or not signed in. Trying again right away does not help."""


class AICannot(AIUnavailable):
    """This service can never do this, for example a local model that has to search the web. Waiting does not help."""


class AILimitReached(AIError):
    """The plan's limit is used up for now. Wait and continue later."""


class AIBadAnswer(AIError):
    """No answer, or one that does not have the asked form. Trying again can help."""


@dataclass(frozen=True)
class Question:
    system: str
    prompt: str
    schema: dict
    web_search: bool = False
    picture: bytes | None = None  # JPEG


class TextProvider(Protocol):
    key: str
    model: str

    async def answer(self, question: Question, timeout: float) -> dict:
        """Return an object that should follow question.schema. Raises an AIError."""
        ...
