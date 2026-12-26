from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.exceptions import InvalidInputError
from infrastructure.database.models import Ingredient, RecipeIngredient, StepIngredient
from services.ingredients.foods import starting_ingredients
from services.recipes.recalculate import recalculate_recipes

VALUES = ("kcal", "protein_g", "carbs_g", "fat_g", "grams_per_piece", "grams_per_ml", "aliases", "allergens", "food_group",
          "contains_meat", "is_pantry", "fdc_id", "matched_to")


class IngredientService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def all(self) -> list[dict]:
        used = dict((await self.db.execute(
            select(RecipeIngredient.ingredient_id, func.count()).group_by(RecipeIngredient.ingredient_id))).all())
        rows = (await self.db.execute(select(Ingredient).order_by(Ingredient.name))).scalars()
        return [{**{key: getattr(row, key) for key in ("id", "name", "confirmed", *VALUES)}, "recipes": used.get(row.id, 0)}
                for row in rows]

    async def save(self, ingredient_id: UUID | None, data: dict) -> UUID:
        name = data["name"] = data["name"].strip().lower()
        if not name:
            raise InvalidInputError("An ingredient needs a name.")
        data["aliases"] = [a for a in dict.fromkeys(x.strip().lower() for x in data.get("aliases", [])) if a and a != name]
        # A name may point to one ingredient only, or matching a recipe would depend on luck.
        for other in (await self.db.execute(select(Ingredient).where(Ingredient.id != ingredient_id))).scalars() \
                if ingredient_id else (await self.db.execute(select(Ingredient))).scalars():
            if taken := {name, *data["aliases"]} & {other.name.lower(), *(a.lower() for a in other.aliases)}:
                raise InvalidInputError(f"'{sorted(taken)[0]}' already belongs to {other.name}.")
        row = await self.db.get(Ingredient, ingredient_id) if ingredient_id else Ingredient()
        if row is None:
            raise InvalidInputError("This ingredient does not exist any more.")
        self.db.add(row)
        for key, value in data.items():
            setattr(row, key, value)
        await self.db.flush()
        await recalculate_recipes(self.db, using=[row.id])
        await self.db.commit()
        return row.id

    async def add_alias(self, ingredient_id: UUID, alias: str) -> None:
        """Next time this name is known. It never moves a name that belongs to another ingredient."""
        rows = (await self.db.execute(select(Ingredient))).scalars().all()
        if not any(alias == row.name.lower() or alias in row.aliases for row in rows):
            row = next(row for row in rows if row.id == ingredient_id)
            row.aliases = [*row.aliases, alias]
            await self.db.commit()

    async def confirm(self, ids: list[UUID]) -> int:
        rows = list((await self.db.execute(select(Ingredient).where(Ingredient.id.in_(ids)))).scalars())
        for row in rows:
            if None in (row.kcal, row.protein_g, row.carbs_g, row.fat_g):
                raise InvalidInputError(f"{row.name} has no nutrition values yet.")
            row.confirmed = True
        await self.db.commit()
        return len(rows)

    async def delete(self, ingredient_id: UUID) -> None:
        for model in (RecipeIngredient, StepIngredient):
            if (await self.db.execute(select(model.id).where(model.ingredient_id == ingredient_id).limit(1))).first():
                raise InvalidInputError("A recipe still uses this ingredient.")
        if row := await self.db.get(Ingredient, ingredient_id):
            await self.db.delete(row)
            await self.db.commit()

    async def add_starting_list(self) -> int:
        """Adds what is missing and fills ingredients that have no values. Confirmed ingredients never change."""
        rows = {row.name.lower(): row for row in (await self.db.execute(select(Ingredient))).scalars()}
        taken = {alias.lower() for row in rows.values() for alias in row.aliases}
        changed = []
        for item in starting_ingredients():
            row = rows.get(item.name)
            if row is not None and not row.confirmed and row.kcal is not None and row.grams_per_ml is None:
                row.grams_per_ml = item.grams_per_ml
                changed.append(row)
            if row is None and item.name in taken or row is not None and (row.confirmed or row.kcal is not None):
                continue
            if row is None:
                row = Ingredient(name=item.name)
                self.db.add(row)
            row.kcal, row.protein_g, row.carbs_g, row.fat_g = item.food.kcal, item.food.protein, item.food.carbs, item.food.fat
            row.grams_per_piece, row.grams_per_ml = item.grams_per_piece, item.grams_per_ml
            row.allergens, row.food_group = item.allergens, item.group
            row.contains_meat, row.is_pantry = item.contains_meat, item.is_pantry
            row.aliases = [a for a in item.aliases if a not in rows and a not in taken]
            row.fdc_id = item.food.fdc_id
            row.matched_to = item.food.name if item.exact else f"Closest: {item.food.name}"
            changed.append(row)
        await self.db.flush()
        await recalculate_recipes(self.db, using=[row.id for row in changed])
        await self.db.commit()
        return len(changed)
