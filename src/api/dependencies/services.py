from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession
from api.dependencies.db import get_admin_db, get_db
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from services.ingredients.ingredient_service import IngredientService
from services.pipeline.catalogue import CatalogueService
from services.pipeline.import_service import ImportService
from services.pipeline.photos import PhotoFinder
from services.recipes.recipe_service import RecipeService
from services.recipes.technique_service import TechniqueService
from services.roadmaps.roadmap_service import RoadmapService
from services.settings.settings_service import SettingsService
from services.step_photos.step_photo_service import StepPhotoService

def get_settings_service() -> SettingsService:
    return SettingsService(AsyncAdminSessionLocal)

def get_recipe_service(db: AsyncSession = Depends(get_db), admin_db: AsyncSession = Depends(get_admin_db)) -> RecipeService:
    return RecipeService(db, admin_db)

def get_ingredient_service(db: AsyncSession = Depends(get_db)) -> IngredientService:
    return IngredientService(db)

def get_technique_service(db: AsyncSession = Depends(get_db)) -> TechniqueService:
    return TechniqueService(db)

def get_import_service(db: AsyncSession = Depends(get_db), admin_db: AsyncSession = Depends(get_admin_db),
                       settings: SettingsService = Depends(get_settings_service)) -> ImportService:
    return ImportService(db, admin_db, settings, PhotoFinder())

def get_catalogue_service(db: AsyncSession = Depends(get_db), admin_db: AsyncSession = Depends(get_admin_db),
                          settings: SettingsService = Depends(get_settings_service)) -> CatalogueService:
    return CatalogueService(db, admin_db, settings)

def get_roadmap_service(db: AsyncSession = Depends(get_db), settings: SettingsService = Depends(get_settings_service)) -> RoadmapService:
    return RoadmapService(db, settings)

def get_step_photo_service(db: AsyncSession = Depends(get_db), admin_db: AsyncSession = Depends(get_admin_db),
                           settings: SettingsService = Depends(get_settings_service)) -> StepPhotoService:
    return StepPhotoService(db, admin_db, settings)
