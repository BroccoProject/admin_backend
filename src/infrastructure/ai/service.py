import hashlib
import json
import time
from typing import TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from infrastructure.ai.base import AIBadAnswer, Question, TextProvider
from infrastructure.database.models.panel.settings import AIAnswer

Form = TypeVar("Form", bound=BaseModel)
ATTEMPTS = 3


def strict_schema(form: type[BaseModel]) -> dict:
    """JSON schema where every field is required and nothing else is allowed. Small models need it that strict."""
    schema = form.model_json_schema()
    definitions = schema.pop("$defs", {})

    def tidy(node):
        if isinstance(node, list):
            return [tidy(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return tidy(definitions[node["$ref"].rsplit("/", 1)[-1]])
        # Field names are kept apart, because "title" is both a description in the schema and a field on a card.
        fields = node.get("properties")
        result = {k: tidy(v) for k, v in node.items() if k not in ("title", "default", "properties")}
        if fields is not None:
            result |= {"properties": {name: tidy(field) for name, field in fields.items()},
                       "required": list(fields), "additionalProperties": False}
        return result

    return tidy(schema)


class TextAI:
    """Asks the chosen AI a question, checks the form of the answer and remembers it."""

    def __init__(self, provider: TextProvider, sessions: async_sessionmaker[AsyncSession]):
        self.provider = provider
        self.sessions = sessions

    async def ask(self, form: type[Form], *, task: str, version: str, system: str, prompt: str,
                  web_search: bool = False, picture: bytes | None = None, timeout: float = 180) -> Form:
        question = Question(system=system, prompt=prompt, schema=strict_schema(form), web_search=web_search, picture=picture)
        parts = [self.provider.key, self.provider.model, task, version, system, prompt, question.schema, web_search]
        if picture:
            parts.append(hashlib.sha256(picture).hexdigest())
        key = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        async with self.sessions() as db:
            # A search is always done again, because the web changes and the last one may have found nothing.
            known = None if web_search else await db.get(AIAnswer, key)
        if known:
            return form.model_validate(known.answer)

        for attempt in range(1, ATTEMPTS + 1):
            started = time.monotonic()
            try:
                answer = await self.provider.answer(question, timeout)
                result = form.model_validate(answer)
                break
            except ValidationError as error:
                problem = AIBadAnswer(f"The answer had the wrong form: {error.errors()[0]['msg']}")
            except AIBadAnswer as error:
                problem = error
            if attempt == ATTEMPTS:
                raise AIBadAnswer(f"{problem} Tried {ATTEMPTS} times.")

        async with self.sessions() as db:
            await db.execute(insert(AIAnswer).values(
                key=key, task=task, version=version, provider=self.provider.key, model=self.provider.model,
                answer=result.model_dump(mode="json"), seconds=round(time.monotonic() - started, 1),
            ).on_conflict_do_nothing())
            await db.commit()
        return result
