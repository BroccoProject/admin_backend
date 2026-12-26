"""Adds the starting ingredients and techniques. Nothing that exists is changed. Used by dev.py."""
import asyncio

from infrastructure.database.connection import AsyncSessionLocal
from services.ingredients.ingredient_service import IngredientService
from services.recipes.technique_service import TechniqueService


async def main() -> None:
    async with AsyncSessionLocal() as db:
        print(await IngredientService(db).add_starting_list(), "ingredients,", await TechniqueService(db).add_starting_list(), "techniques")


asyncio.run(main())
