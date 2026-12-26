from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from domain.recipes.rules import Calculated, Food, calculate
from infrastructure.database.models import Recipe, RecipeIngredient

FOOD_FIELDS = ("kcal", "protein_g", "carbs_g", "fat_g", "grams_per_piece", "grams_per_ml", "food_group", "allergens",
               "contains_meat", "is_pantry", "confirmed")


def foods_of(recipe: Recipe) -> list[Food]:
    return [Food(name=row.ingredient.name, amount=row.amount, unit=row.unit, prep_note=row.prep_note,
                 **{key: getattr(row.ingredient, key) for key in FOOD_FIELDS})
            for row in sorted(recipe.ingredients, key=lambda r: r.sort_order)]


def recalculate(recipe: Recipe) -> Calculated:
    """Fill in all calculated columns. The ingredients have to be loaded."""
    result = calculate(foods_of(recipe), recipe.servings, recipe.duration_minutes, recipe.methods, recipe.occasions)
    for key in ("kcal", "protein_g", "carbs_g", "fat_g", "options", "allergens", "main_protein"):
        if getattr(recipe, key) != getattr(result, key):
            setattr(recipe, key, getattr(result, key))
    return result


async def recalculate_recipes(db: AsyncSession, using: list[UUID]) -> None:
    """After an ingredient changed, all its recipes get new values."""
    recipes = await db.execute(
        select(Recipe).where(Recipe.ingredients.any(RecipeIngredient.ingredient_id.in_(using)))
        .options(selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ingredient)))
    for recipe in recipes.scalars():
        recalculate(recipe)
