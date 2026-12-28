from uuid import UUID

from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from api.dependencies.auth import CanDeleteRecipes, CanReadRecipes, CanWriteRecipes
from api.dependencies.services import get_import_service, get_recipe_service, get_settings_service
from domain.auth.models import AdminUser
from domain.recipes.models import RecipeInput
from infrastructure.storage import MAX_BYTES, save_photo
from services.pipeline.import_service import ImportService
from services.recipes.recipe_service import RecipeService
from services.recipes.videos import look_up, search
from services.settings.settings_service import SettingsService

router = APIRouter(tags=["Recipes"])


class NewRecipe(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class EditedRecipe(BaseModel):
    revision: str  # Of the recipe that the person opened. The answer to every request about a recipe has it.
    data: RecipeInput


class Link(BaseModel):
    url: str


class Words(BaseModel):
    words: str = Field(min_length=2, max_length=100)


class Chosen(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=1000)


@router.get("/overview", dependencies=[CanReadRecipes])
async def overview(service: RecipeService = Depends(get_recipe_service)):
    return await service.overview()


@router.get("/recipes", dependencies=[CanReadRecipes])
async def list_recipes(search: str = "", option: str = "", status: str = "", sort: str = "title", down: bool = False,
                       page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                       service: RecipeService = Depends(get_recipe_service)):
    return await service.find(search=search, option=option, status=status, sort=sort, down=down, page=page, page_size=page_size)


@router.post("/recipes")
async def create_recipe(new: NewRecipe, user: AdminUser = CanWriteRecipes, service: RecipeService = Depends(get_recipe_service)):
    return {"id": await service.create(RecipeInput(title=new.title), origin="own", by=user.email)}


@router.post("/recipes/delete", dependencies=[CanDeleteRecipes])
async def delete_recipes(chosen: Chosen, service: RecipeService = Depends(get_recipe_service)):
    return await service.delete_many(chosen.ids)


@router.get("/recipes/{recipe_id}", dependencies=[CanReadRecipes])
async def get_recipe(recipe_id: UUID, service: RecipeService = Depends(get_recipe_service)):
    return await service.detail(recipe_id)


@router.put("/recipes/{recipe_id}")
async def save_recipe(recipe_id: UUID, edited: EditedRecipe, user: AdminUser = CanWriteRecipes,
                      service: RecipeService = Depends(get_recipe_service)):
    return await service.save(recipe_id, edited.data, edited.revision, by=user.email)


@router.post("/recipes/{recipe_id}/publish", dependencies=[CanWriteRecipes])
async def publish_recipe(recipe_id: UUID, service: ImportService = Depends(get_import_service)):
    return await service.publish_recipe(recipe_id)


@router.post("/recipes/{recipe_id}/unpublish", dependencies=[CanWriteRecipes])
async def unpublish_recipe(recipe_id: UUID, service: RecipeService = Depends(get_recipe_service)):
    return await service.set_status(recipe_id, published=False)


@router.delete("/recipes/{recipe_id}", status_code=204, dependencies=[CanDeleteRecipes])
async def delete_recipe(recipe_id: UUID, service: RecipeService = Depends(get_recipe_service)):
    await service.delete(recipe_id)


@router.get("/recipes/{recipe_id}/versions", dependencies=[CanReadRecipes])
async def list_versions(recipe_id: UUID, service: RecipeService = Depends(get_recipe_service)):
    return await service.versions(recipe_id)


@router.post("/recipes/{recipe_id}/versions/{version_id}/restore")
async def restore_version(recipe_id: UUID, version_id: UUID, user: AdminUser = CanWriteRecipes,
                          service: RecipeService = Depends(get_recipe_service)):
    return await service.restore(recipe_id, version_id, by=user.email)


@router.post("/photos", dependencies=[CanWriteRecipes])
async def upload_photo(file: UploadFile):
    return {"url": await run_in_threadpool(save_photo, await file.read(MAX_BYTES + 1))}


@router.post("/videos/search", dependencies=[CanWriteRecipes])
async def search_videos(body: Words, settings: SettingsService = Depends(get_settings_service)):
    return await search(body.words, (await settings.connection("youtube")).secret)


@router.post("/videos/look-up", dependencies=[CanWriteRecipes])
async def look_up_video(link: Link):
    return await look_up(link.url)
