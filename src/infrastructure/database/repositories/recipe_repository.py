from uuid import UUID

from sqlalchemy import ARRAY, Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from domain.exceptions import InvalidInputError
from domain.recipes.models import RecipeInput
from infrastructure.database.models import (
    Ingredient, Recipe, RecipeIngredient, RecipeStep, RoadmapNode, StepIngredient, VideoLink,
)

LINES = {"ingredients", "steps", "videos"}
SORT = {"title": func.lower(Recipe.title), "duration_minutes": Recipe.duration_minutes, "protein_g": Recipe.protein_g,
        "kcal": Recipe.kcal, "updated_at": Recipe.updated_at}


class RecipeRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def find(self, *, search: str = "", option: str = "", status: str = "", sort: str = "title", down: bool = False,
                   page: int = 1, page_size: int = 50) -> tuple[list[tuple[Recipe, int]], int]:
        """Recipes with the number of roadmaps they are on, and how many there are in total."""
        query = select(Recipe)
        if search:
            query = query.where(Recipe.title.icontains(search, autoescape=True))
        if option:
            query = query.where(Recipe.options.op("@>")(cast([option], ARRAY(Text))))
        if status:
            query = query.where(Recipe.status == status)
        total = (await self.db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
        maps = select(func.count()).where(RoadmapNode.recipe_id == Recipe.id).scalar_subquery()
        column = SORT.get(sort, SORT["title"])
        rows = await self.db.execute(
            query.add_columns(maps).order_by(column.desc().nulls_last() if down else column.asc().nulls_last(), Recipe.id)
            .offset((page - 1) * page_size).limit(page_size))
        return [tuple(row) for row in rows], total

    async def get_many(self, ids: list[UUID], lock: bool = False) -> list[Recipe]:
        """With a lock nobody else can change these recipes until this transaction ends. Everybody locks in the same order, so nobody waits in a circle."""
        query = select(Recipe).where(Recipe.id.in_(ids)).order_by(Recipe.id)
        return list((await self.db.execute(
            (query.with_for_update(key_share=True) if lock else query).options(
                selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ingredient),
                selectinload(Recipe.steps).selectinload(RecipeStep.ingredients).selectinload(StepIngredient.ingredient),
                selectinload(Recipe.steps).selectinload(RecipeStep.technique),
                selectinload(Recipe.steps).selectinload(RecipeStep.items),
                selectinload(Recipe.videos),
            ).execution_options(populate_existing=True))).scalars())

    async def get(self, recipe_id: UUID, lock: bool = False) -> Recipe:
        if not (found := await self.get_many([recipe_id], lock)):
            raise InvalidInputError("This recipe does not exist any more.")
        return found[0]

    async def add(self, title: str, origin: str, recipe_id: UUID | None = None) -> Recipe:
        recipe = Recipe(title=title, origin=origin, **({"id": recipe_id} if recipe_id else {}))
        self.db.add(recipe)
        await self.db.flush()
        return await self.get(recipe.id)

    async def write(self, recipe: Recipe, data: RecipeInput) -> None:
        """Make the recipe match the data. Rows that still exist are kept, so translations survive."""
        for field in RecipeInput.model_fields.keys() - LINES:
            value = getattr(data, field)
            if field in ("title", "description") and value != getattr(recipe, field):
                setattr(recipe, f"{field}_i18n", {})
            setattr(recipe, field, value)
        # The published app reads its video from this older column.
        recipe.youtube_url = f"https://www.youtube.com/watch?v={data.videos[0].youtube_id}" if data.videos else None

        ids = [line.ingredient_id for line in data.ingredients]
        if len(set(ids)) != len(ids):
            raise InvalidInputError("An ingredient is on the list twice. Put both amounts in one line.")
        known = set((await self.db.execute(select(Ingredient.id).where(Ingredient.id.in_(ids)))).scalars())
        if set(ids) - known:
            raise InvalidInputError("An ingredient of this recipe was deleted. Choose another one.")
        self._sync(recipe.ingredients, data.ingredients, RecipeIngredient, ("amount", "unit", "prep_note"))
        for order, line in enumerate(data.ingredients):
            next(row for row in recipe.ingredients if row.ingredient_id == line.ingredient_id).sort_order = order

        by_id = {step.id: step for step in recipe.steps}
        steps = [by_id.pop(line.id, None) or RecipeStep(instruction_i18n={}, ingredients=[], items=[]) for line in data.steps]
        # Two steps can swap numbers, which the unique rule only allows through temporary numbers.
        for index, step in enumerate(recipe.steps):
            step.step_number = -1 - index
        recipe.steps[:] = [step for step in recipe.steps if step in steps]
        await self.db.flush()
        for number, (line, step) in enumerate(zip(data.steps, steps), 1):
            if step.instruction != line.instruction:
                step.instruction_i18n = {}
            step.step_number = number
            for field in ("title", "instruction", "done_when", "duration_seconds", "technique_id", "image_url", "image_is_ai"):
                setattr(step, field, getattr(line, field) or (None if field not in ("title", "instruction", "image_is_ai") else
                                                               False if field == "image_is_ai" else ""))
            if set(i.ingredient_id for i in line.ingredients) - set(ids):
                raise InvalidInputError(f"Step {number} uses an ingredient that is not on the list.")
            self._sync(step.ingredients, line.ingredients, StepIngredient, ("amount", "unit"))
            if step not in recipe.steps:
                recipe.steps.append(step)

        old = {video.youtube_id: video for video in recipe.videos}
        recipe.videos[:] = [old.get(line.youtube_id) or VideoLink() for line in {v.youtube_id: v for v in data.videos}.values()]
        for order, (video, line) in enumerate(zip(recipe.videos, {v.youtube_id: v for v in data.videos}.values())):
            for field, value in line.model_dump().items():
                setattr(video, field, value)
            video.sort_order = order
        await self.db.flush()

    @staticmethod
    def _sync(rows: list, wanted: list, model: type, fields: tuple[str, ...]) -> None:
        """Update, add and remove rows, matched by their ingredient."""
        keys = {line.ingredient_id for line in wanted}
        rows[:] = [row for row in rows if row.ingredient_id in keys]
        existing = {row.ingredient_id: row for row in rows}
        for line in wanted:
            row = existing.get(line.ingredient_id)
            if row is None:
                row = existing[line.ingredient_id] = model(ingredient_id=line.ingredient_id)
                rows.append(row)
            for field in fields:
                setattr(row, field, getattr(line, field))
