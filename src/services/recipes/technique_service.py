import json
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from domain.exceptions import InvalidInputError
from infrastructure.database.models import RecipeStep, Technique, VideoLink
from services.ingredients.foods import DATA

FIELDS = ("name", "skill", "difficulty", "how_to", "done_when", "common_mistake", "image_url", "words")
VIDEO_FIELDS = ("youtube_id", "title", "channel", "thumbnail_url", "start_seconds", "note")


class TechniqueService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def all(self) -> list[dict]:
        used = dict((await self.db.execute(
            select(RecipeStep.technique_id, func.count(RecipeStep.recipe_id.distinct())).group_by(RecipeStep.technique_id))).all())
        rows = (await self.db.execute(select(Technique).options(selectinload(Technique.videos)).order_by(Technique.name))).scalars()
        return [{"id": t.id, **{f: getattr(t, f) for f in FIELDS}, "recipes": used.get(t.id, 0),
                 "videos": [{f: getattr(v, f) for f in VIDEO_FIELDS} for v in sorted(t.videos, key=lambda v: v.sort_order)]} for t in rows]

    async def save(self, technique_id: UUID | None, data: dict) -> None:
        videos = data.pop("videos", [])
        same_name = select(Technique.id).where(func.lower(Technique.name) == data["name"].lower())
        if technique_id:
            same_name = same_name.where(Technique.id != technique_id)
        if (await self.db.execute(same_name)).first():
            raise InvalidInputError("There is already a technique with this name.")
        row = (await self.db.get(Technique, technique_id, options=[selectinload(Technique.videos)]) if technique_id
               else Technique(videos=[]))
        if row is None:
            raise InvalidInputError("This technique does not exist any more.")
        self.db.add(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.videos[:] = [VideoLink(**video, sort_order=i) for i, video in enumerate(videos)]
        await self.db.commit()

    async def delete(self, technique_id: UUID) -> None:
        if row := await self.db.get(Technique, technique_id, options=[selectinload(Technique.videos)]):
            await self.db.delete(row)
            await self.db.commit()

    async def add_starting_list(self) -> int:
        have = {name.lower() for name in (await self.db.execute(select(Technique.name))).scalars()}
        new = [t for t in json.loads((DATA / "techniques.json").read_text(encoding="utf-8")) if t["name"].lower() not in have]
        self.db.add_all(Technique(**t) for t in new)
        await self.db.commit()
        return len(new)
