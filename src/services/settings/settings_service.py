"""Connections to AI and photo services, and the limits of the panel."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domain.exceptions import InvalidInputError
from infrastructure.ai.base import AIBadAnswer, AIError, AIUnavailable, Question, TextProvider
from infrastructure.ai.claude_code import ClaudeCode
from infrastructure.ai.comfyui import read_workflow
from infrastructure.ai.local_models import Ollama, OpenAICompatible
from infrastructure.ai.service import TextAI
from infrastructure.database.models.panel.settings import AppSetting, Connection

TextKey = Literal["claude_code", "ollama", "openai_compatible"]


@dataclass(frozen=True)
class Service:
    key: str
    name: str
    used_for: str
    cost: str
    fields: tuple[str, ...]
    base_url: str | None = None
    model: str | None = None

    @property
    def makes_text(self) -> bool:
        return self.key in ("claude_code", "ollama", "openai_compatible")


SERVICES = {s.key: s for s in (
    # A fixed model name, so results only change when someone changes it here on purpose.
    Service("claude_code", "Claude Code", "Finding pages, copying facts, writing cards", "Included in your Claude plan",
            ("model",), model="claude-sonnet-5-6"),
    Service("ollama", "Ollama", "Copying facts and writing cards, on your own computer", "Free",
            ("base_url", "model"), "http://localhost:11434", "qwen3:8b"),
    Service("openai_compatible", "LM Studio or similar", "Copying facts and writing cards, on your own computer", "Free",
            ("base_url", "model"), "http://localhost:1234/v1", "local-model"),
    Service("comfyui", "ComfyUI", "Step photos, on a PC with a graphics card", "Free", ("base_url", "workflow"), "http://localhost:8188"),
    Service("youtube", "YouTube", "Searching videos. Pasting links works without it", "Free, about 100 searches a day", ("secret",)),
)}


class PanelSettings(BaseModel):
    text_service: TextKey = "claude_code"
    at_limit: Literal["wait", "local"] = "wait"
    recipes_per_day: int = Field(40, ge=1, le=10_000)
    recipes_per_site: int = Field(30, ge=1, le=1000)
    target_per_option: int = Field(15, ge=1, le=1000)
    # Publishing several recipes at once is off until enough of them were checked one by one.
    batch_publishing: bool = False


class SettingsService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def settings(self) -> PanelSettings:
        async with self.sessions() as db:
            row = await db.get(AppSetting, "panel")
        return PanelSettings.model_validate(row.value if row else {})

    async def save_settings(self, changes: dict) -> PanelSettings:
        merged = PanelSettings.model_validate({**(await self.settings()).model_dump(), **changes})
        async with self.sessions() as db:
            await db.execute(insert(AppSetting).values(key="panel", value=merged.model_dump()).on_conflict_do_update(
                index_elements=["key"], set_={"value": merged.model_dump()}))
            await db.commit()
        return merged

    async def connection(self, key: str) -> Connection:
        """The saved connection, with the usual address and model where nothing was entered."""
        if key not in SERVICES:
            raise InvalidInputError("This service does not exist.")
        async with self.sessions() as db:
            row = await db.get(Connection, key) or Connection(key=key)
        row.base_url = row.base_url or SERVICES[key].base_url
        row.model = row.model or SERVICES[key].model
        return row

    async def connections(self) -> list[dict]:
        chosen = (await self.settings()).text_service
        async with self.sessions() as db:
            rows = {row.key: row for row in (await db.execute(select(Connection))).scalars()}
        result = []
        for service in SERVICES.values():
            row = rows.get(service.key) or Connection(key=service.key)
            result.append({
                "key": service.key, "name": service.name, "used_for": service.used_for, "cost": service.cost,
                "fields": service.fields, "makes_text": service.makes_text, "chosen": service.key == chosen,
                "base_url": row.base_url or service.base_url, "model": row.model or service.model,
                "has_secret": bool(row.secret),  # The key itself is never sent back.
                "has_workflow": bool(row.workflow),
                "tested_at": row.tested_at, "test_ok": row.test_ok, "test_message": row.test_message,
            })
        return result

    async def save_connection(self, key: str, changes: dict) -> None:
        service = SERVICES.get(key)
        if not service:
            raise InvalidInputError("This service does not exist.")
        values = {name: (value or "").strip() or None for name, value in changes.items() if name in service.fields}
        url = values.get("base_url")
        if url and not url.startswith(("http://", "https://")):
            raise InvalidInputError("The address must start with http:// or https://.")
        if values.get("workflow"):
            try:
                read_workflow(values["workflow"])
            except ValueError as error:
                raise InvalidInputError(str(error)) from None
        await self._write(key, {**values, "tested_at": None, "test_ok": None, "test_message": None})

    async def _write(self, key: str, values: dict) -> None:
        async with self.sessions() as db:
            await db.execute(insert(Connection).values(key=key, **values).on_conflict_do_update(
                index_elements=["key"], set_=values))
            await db.commit()

    async def text_provider(self, key: str | None = None) -> TextProvider:
        row = await self.connection(key or (await self.settings()).text_service)
        if row.key == "claude_code":
            return ClaudeCode(row.model)
        if row.key == "ollama":
            return Ollama(row.base_url, row.model)
        if row.key == "openai_compatible":
            return OpenAICompatible(row.base_url, row.model)
        raise InvalidInputError(f"{SERVICES[row.key].name} cannot write text.")

    async def text_ai(self, key: str | None = None) -> TextAI:
        return TextAI(await self.text_provider(key), self.sessions)

    async def test(self, key: str) -> None:
        row = await self.connection(key)
        try:
            message, ok = await self._check(row), True
        except AIError as error:
            message, ok = str(error), False
        await self._write(key, {"tested_at": datetime.now(timezone.utc), "test_ok": ok, "test_message": message})

    async def _check(self, row: Connection) -> str:
        if SERVICES[row.key].makes_text:
            schema = {"type": "object", "properties": {"minutes": {"type": "integer"}}, "required": ["minutes"],
                      "additionalProperties": False}
            question = Question("You copy facts.", "Boil the pasta for 9 minutes. How many minutes?", schema)
            answer = await (await self.text_provider(row.key)).answer(question, 90)
            if answer.get("minutes") != 9:
                raise AIBadAnswer(f"It answered, but not correctly: {answer}")
            return f"Answered correctly with {row.model}"
        if row.key == "youtube" and not row.secret:
            raise AIUnavailable("No key entered.")
        url, params = ((f"{row.base_url}/system_stats", {}) if row.key == "comfyui" else
                       ("https://www.googleapis.com/youtube/v3/videoCategories", {"part": "id", "id": "26", "key": row.secret}))
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(url, params=params)
        except httpx.HTTPError:
            raise AIUnavailable("It cannot be reached at this address.") from None
        if response.is_error:
            raise AIUnavailable(f"It answered with error {response.status_code}.")
        if row.key == "comfyui" and not row.workflow:
            raise AIUnavailable("ComfyUI answers. Only the workflow is missing, add it under 'Change'.")
        return "Connected"
