from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from domain.exceptions import InvalidInputError
from domain.roadmaps.rules import MIN_STAGES, Dish, RoadmapInput, Stage, checks
from domain.taxonomy import OPTIONS, SKILLS
from infrastructure.ai.base import AIError
from infrastructure.database.models import Category, Recipe, RoadmapNode
from services.recipes.recipe_service import list_row
from services.roadmaps.generator import Candidate, Generator
from services.settings.settings_service import SettingsService

ENOUGH_FOR_IDEA = 6


def as_input(roadmap: Category) -> RoadmapInput:
    names = [*roadmap.stages, *[""] * (max((n.map_column for n in roadmap.nodes), default=-1) + 1 - len(roadmap.stages))]
    nodes = sorted((n for n in roadmap.nodes if n.recipe_id), key=lambda n: n.map_row)
    # No validation here, so an old roadmap that breaks a rule can still be opened and repaired.
    return RoadmapInput.model_construct(title=roadmap.title, goal=roadmap.subtitle or "", stages=[
        Stage.model_construct(name=name, dishes=[n.recipe_id for n in nodes if n.map_column == i]) for i, name in enumerate(names)])


class RoadmapService:
    """Roadmaps are stored as categories with nodes, because the published app reads those tables."""

    def __init__(self, db: AsyncSession, settings: SettingsService):
        self.db, self.settings = db, settings

    async def _all(self) -> list[Category]:
        query = select(Category).options(selectinload(Category.nodes)).order_by(Category.title).execution_options(populate_existing=True)
        return list((await self.db.execute(query)).scalars())

    async def _get(self, roadmap_id: UUID) -> Category:
        if not (roadmap := next((r for r in await self._all() if r.id == roadmap_id), None)):
            raise InvalidInputError("This roadmap does not exist any more.")
        return roadmap

    async def _others(self, but: UUID | None = None) -> list[tuple[str, set[UUID]]]:
        return [(r.title, {n.recipe_id for n in r.nodes if n.recipe_id}) for r in await self._all() if r.id != but]

    async def _recipes(self, ids: list[UUID]) -> dict[UUID, Recipe]:
        return {r.id: r for r in (await self.db.execute(select(Recipe).where(Recipe.id.in_(ids)))).scalars()}

    @staticmethod
    def _dishes(recipes: dict[UUID, Recipe]) -> dict[UUID, Dish]:
        return {r.id: Dish(r.title, r.difficulty_level, r.main_protein, r.status == "published") for r in recipes.values()}

    async def all(self) -> list[dict]:
        roadmaps = await self._all()
        dishes = self._dishes(await self._recipes([n.recipe_id for r in roadmaps for n in r.nodes if n.recipe_id]))
        sets = {r.id: (r.title, {n.recipe_id for n in r.nodes if n.recipe_id}) for r in roadmaps}
        result = []
        for roadmap in roadmaps:
            data = as_input(roadmap)
            found = checks(data, dishes, [other for key, other in sets.items() if key != roadmap.id])
            result.append({"id": roadmap.id, "title": data.title, "goal": data.goal, "status": roadmap.status, "stages": len(data.stages),
                           "dishes": len(data.dishes), "problems": sum(not c["ok"] for c in found)})
        return result

    async def detail(self, roadmap_id: UUID) -> dict:
        roadmap = await self._get(roadmap_id)
        data = as_input(roadmap)
        recipes = await self._recipes(data.dishes)
        return {"id": roadmap.id, "status": roadmap.status, "data": data, "dishes": [list_row(r) for r in recipes.values()],
                "checks": checks(data, self._dishes(recipes), await self._others(roadmap_id))}

    async def check(self, roadmap_id: UUID, data: RoadmapInput) -> list[dict]:
        """The checks for changes that are not saved yet."""
        return checks(data, self._dishes(await self._recipes(data.dishes)), await self._others(roadmap_id))

    async def create(self, data: RoadmapInput) -> UUID:
        data.stages += [Stage() for _ in range(MIN_STAGES - len(data.stages))]
        roadmap = Category(id=uuid4(), title=data.title, nodes=[])
        self.db.add(roadmap)
        await self._write(roadmap, data)
        return roadmap.id

    async def save(self, roadmap_id: UUID, data: RoadmapInput) -> dict:
        await self._write(await self._get(roadmap_id), data)
        return await self.detail(roadmap_id)

    async def _write(self, roadmap: Category, data: RoadmapInput) -> None:
        if len(set(data.dishes)) != len(data.dishes):
            raise InvalidInputError("The same dish is on this roadmap twice.")
        recipes = await self._recipes(data.dishes)
        if len(recipes) != len(data.dishes):
            raise InvalidInputError("A dish of this roadmap was deleted. Remove it and save again.")
        if roadmap.status == "published":
            await self._refuse_problems(roadmap.id, data)
        # Finished dishes of users point at the id of a node, so a dish that stays also keeps its node.
        old = {node.recipe_id: node for node in roadmap.nodes}
        roadmap.nodes[:] = [node for node in roadmap.nodes if node.recipe_id in recipes]
        before: list[UUID] = []
        for column, stage in enumerate(data.stages):
            nodes = []
            for row, dish in enumerate(stage.dishes):
                node = old.get(dish)
                if node is None:
                    node = RoadmapNode(id=uuid4(), recipe_id=dish)
                    roadmap.nodes.append(node)
                node.title, node.preview_image_url = recipes[dish].title, recipes[dish].image_url
                node.map_column, node.map_row, node.prerequisite_ids = column, row, before
                nodes.append(node)
            before = [node.id for node in nodes] or before
        roadmap.title, roadmap.subtitle, roadmap.stages = data.title, data.goal or None, [stage.name.strip() for stage in data.stages]
        roadmap.total_nodes, roadmap.updated_at = len(data.dishes), datetime.now(timezone.utc)
        await self.db.commit()

    async def _refuse_problems(self, roadmap_id: UUID, data: RoadmapInput) -> None:
        if failed := [c for c in await self.check(roadmap_id, data) if c["needed"] and not c["ok"]]:
            raise InvalidInputError(f"{data.title} cannot be published like this. {failed[0]['problem']}.")

    async def set_status(self, roadmap_id: UUID, published: bool) -> dict:
        roadmap = await self._get(roadmap_id)
        if published:
            await self._refuse_problems(roadmap_id, as_input(roadmap))
        roadmap.status = "published" if published else "draft"
        await self.db.commit()
        return await self.detail(roadmap_id)

    async def delete(self, roadmap_id: UUID) -> None:
        await self.db.delete(await self._get(roadmap_id))
        await self.db.commit()

    # AI
    async def _candidates(self) -> list[Candidate]:
        columns = (Recipe.id, Recipe.title, Recipe.duration_minutes, Recipe.difficulty_level, Recipe.main_protein, Recipe.meal_type, Recipe.options, Recipe.skills)
        return [Candidate(*row) for row in await self.db.execute(select(*columns).where(Recipe.status == "published"))]

    async def _generator(self, but: UUID | None = None) -> Generator:
        recipes = await self._candidates()
        if len(recipes) < MIN_STAGES:
            raise InvalidInputError(f"AI only uses published recipes, and there are {len(recipes)}. A roadmap needs at least {MIN_STAGES}.")
        return Generator(await self.settings.text_ai(), recipes, await self._others(but))

    async def draft(self, wish: str) -> dict:
        generator = await self._generator()
        try:
            data, missing = await generator.draft(wish)
        except AIError as error:
            raise InvalidInputError(str(error)) from None
        return {"id": await self.create(data), "missing": missing}

    async def improve(self, roadmap_id: UUID, data: RoadmapInput, locked: set[UUID], wish: str) -> dict:
        """Returns a proposal. Nothing is saved until someone saves it in the editor."""
        generator = await self._generator(roadmap_id)
        try:
            better, missing = await generator.improve(data, locked & set(data.dishes), wish)
        except AIError as error:
            raise InvalidInputError(str(error)) from None
        return {"stages": better.stages, "dishes": [list_row(r) for r in (await self._recipes(better.dishes)).values()], "missing": missing}

    async def ideas(self) -> list[dict]:
        """Themes with enough published dishes that are not on any roadmap yet. Counted by code, without AI."""
        used = {dish for _, dishes in await self._others() for dish in dishes}
        free = [r for r in await self._candidates() if r.id not in used]
        counts = [{"name": name, "dishes": sum(key in (*r.options, *r.skills) for r in free)} for key, name in {**OPTIONS, **SKILLS}.items()]
        return sorted((c for c in counts if c["dishes"] >= ENOUGH_FOR_IDEA), key=lambda c: -c["dishes"])[:5]
