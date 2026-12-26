from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from api.dependencies.db import get_admin_db, get_db
from infrastructure.database.repositories.category_repository import SQLCategoryRepository
from services.categories.category_service import CategoryService
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from services.ingredients.ingredient_service import IngredientService
from services.recipes.recipe_service import RecipeService
from services.recipes.technique_service import TechniqueService
from services.settings.settings_service import SettingsService

def get_category_service(db: AsyncSession = Depends(get_db)) -> CategoryService:
    repository = SQLCategoryRepository(db)
    return CategoryService(repository)

def get_settings_service() -> SettingsService:
    return SettingsService(AsyncAdminSessionLocal)

def get_recipe_service(db: AsyncSession = Depends(get_db), admin_db: AsyncSession = Depends(get_admin_db)) -> RecipeService:
    return RecipeService(db, admin_db)

def get_ingredient_service(db: AsyncSession = Depends(get_db)) -> IngredientService:
    return IngredientService(db)

def get_technique_service(db: AsyncSession = Depends(get_db)) -> TechniqueService:
    return TechniqueService(db)
