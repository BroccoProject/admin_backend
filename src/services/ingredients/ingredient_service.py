from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.exceptions import InvalidInputError
from domain.recipes.matching import tokens
from domain.recipes.rules import has_meat
from domain.recipes.safety import hides_raw
from infrastructure.database.models import Ingredient, Recipe, RecipeIngredient, StepIngredient
from services.ingredients.foods import StartingIngredient, starting_ingredients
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
        if data.get("confirmed") and not data.get("food_group", row.food_group):
            raise InvalidInputError(f"Choose a food group for {name}. Without it nobody notices raw meat or fish.")
        published = (await self.db.execute(select(Recipe).where(
            Recipe.status == "published", Recipe.ingredients.any(RecipeIngredient.ingredient_id == ingredient_id)).order_by(Recipe.title))).scalars().all() if ingredient_id else []
        confirmed, complete = row.confirmed, [recipe for recipe in published if recipe.kcal is not None]
        self.db.add(row)
        for key, value in data.items():
            setattr(row, key, value)
        row.contains_meat = has_meat(row.food_group, row.allergens or [], bool(row.contains_meat))
        await self.db.flush()
        await recalculate_recipes(self.db, using=[row.id])
        # People already cook these, so they cannot lose their nutrition because of a change somewhere else.
        if broken := [recipe.title for recipe in (published if confirmed and not row.confirmed else [r for r in complete if r.kcal is None])]:
            await self.db.rollback()
            raise InvalidInputError(f"Published recipes need the values of {name}: {', '.join(broken)}. Unpublish them first, or keep the ingredient complete and confirmed.")
        await self.db.commit()
        return row.id

    async def add_alias(self, ingredient_id: UUID, alias: str) -> None:
        """Next time this name is known. It never moves a name that belongs to another ingredient."""
        rows = (await self.db.execute(select(Ingredient))).scalars().all()
        if not any(alias == row.name.lower() or alias in row.aliases for row in rows):
            row = next(row for row in rows if row.id == ingredient_id)
            if hides_raw(alias, row.name, row.food_group):
                return
            row.aliases = [*row.aliases, alias]
            await self.db.commit()

    async def confirm(self, ids: list[UUID]) -> int:
        rows = list((await self.db.execute(select(Ingredient).where(Ingredient.id.in_(ids)))).scalars())
        for row in rows:
            if None in (row.kcal, row.protein_g, row.carbs_g, row.fat_g):
                raise InvalidInputError(f"{row.name} has no nutrition values yet.")
            if not row.food_group:
                raise InvalidInputError(f"{row.name} has no food group yet. Choose one under Ingredients.")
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

    @staticmethod
    def _fill(row: Ingredient, item: StartingIngredient) -> None:
        row.kcal, row.protein_g, row.carbs_g, row.fat_g = item.food.kcal, item.food.protein, item.food.carbs, item.food.fat
        row.grams_per_piece, row.grams_per_ml = item.grams_per_piece, item.grams_per_ml
        row.allergens, row.food_group = item.allergens, item.group
        row.contains_meat, row.is_pantry = item.contains_meat, item.is_pantry
        row.fdc_id, row.confirmed = item.food.fdc_id, True
        row.matched_to = item.food.name if item.exact else f"Closest: {item.food.name}"

    async def add_starting_list(self) -> int:
        """Adds what is missing. The list was checked line by line, so nobody has to confirm it again.
        The values of confirmed ingredients never change. One that AI added gets the values of the list as soon as the list has it.
        A longer list also brings more other names. That happens once, so names that a person removes later stay away."""
        rows = {row.name.lower(): row for row in (await self.db.execute(select(Ingredient))).scalars()}
        listed = {tokens(name): item for item in starting_ingredients() for name in (item.name, *item.aliases)}
        missing = {item.name for item in starting_ingredients()} - rows.keys()
        # Blackberries were another name of mixed berries, now they are an ingredient of their own.
        own = {tokens(name) for item in starting_ingredients() if item.name in missing for name in (item.name, *item.aliases)}
        for row in rows.values():
            if any(tokens(a) in own for a in row.aliases):
                row.aliases = [a for a in row.aliases if tokens(a) not in own]
        taken = {alias.lower() for row in rows.values() for alias in row.aliases}
        changed, weighed = [], []
        for item in starting_ingredients():
            row = rows.get(item.name)
            for weight in ("grams_per_piece", "grams_per_ml"):  # An empty weight is only filled, also when the rest is confirmed.
                if row is not None and row.kcal is not None and getattr(row, weight) is None and getattr(item, weight):
                    setattr(row, weight, getattr(item, weight))
                    weighed.append(row)
            if row is not None and missing and (new := [a for a in item.aliases if a not in rows and a not in taken]):
                row.aliases = [*row.aliases, *new]
                taken.update(new)
            if row is None:
                row = Ingredient(name=item.name, aliases=[a for a in item.aliases if a not in rows and a not in taken])
                self.db.add(row)
                self._fill(row, item)
                changed.append(row)
        for row in rows.values():  # Also "brown mushrooms", which the list knows as mushrooms.
            if not row.confirmed and (item := listed.get(tokens(row.name))):
                self._fill(row, item)
                changed.append(row)
        await self.db.flush()
        await recalculate_recipes(self.db, using=[row.id for row in changed + weighed])
        await self.db.commit()
        return len(changed)
