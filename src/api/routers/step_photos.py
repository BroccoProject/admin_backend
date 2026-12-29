from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.dependencies.auth import CanReadRecipes, CanRunAgent, CanWriteRecipes
from api.dependencies.services import get_step_photo_service
from domain.auth.models import AdminUser
from services.step_photos.step_photo_service import StepPhotoService

router = APIRouter(prefix="/recipes/{recipe_id}/step-photos", tags=["Step photos"])


class Description(BaseModel):
    description: str = Field(max_length=600)


class Steps(BaseModel):
    steps: list[UUID] = Field(min_length=1, max_length=50)


class Use(BaseModel):
    # Only photos that this server stored.
    url: str = Field(pattern=r"^/media/[0-9a-f]+\.webp$")
    is_ai: bool


Service = Depends(get_step_photo_service)


@router.get("", dependencies=[CanReadRecipes])
async def step_photos(recipe_id: UUID, service: StepPhotoService = Service):
    return await service.detail(recipe_id)


@router.post("/describe", dependencies=[CanRunAgent])
async def describe(recipe_id: UUID, service: StepPhotoService = Service):
    await service.describe(recipe_id)
    return await service.detail(recipe_id)


@router.post("/create", dependencies=[CanRunAgent])
async def create(recipe_id: UUID, body: Steps, service: StepPhotoService = Service):
    await service.create(recipe_id, body.steps)
    return await service.detail(recipe_id)


@router.post("/stop", dependencies=[CanRunAgent])
async def stop(recipe_id: UUID, service: StepPhotoService = Service):
    await service.stop(recipe_id)
    return await service.detail(recipe_id)


@router.put("/{step_id}", dependencies=[CanWriteRecipes])
async def set_description(recipe_id: UUID, step_id: UUID, body: Description, service: StepPhotoService = Service):
    await service.set_description(recipe_id, step_id, body.description)
    return await service.detail(recipe_id)


@router.post("/{step_id}/use")
async def use(recipe_id: UUID, step_id: UUID, body: Use, user: AdminUser = CanWriteRecipes, service: StepPhotoService = Service):
    await service.use(recipe_id, step_id, body.url, body.is_ai, user.email)
    return await service.detail(recipe_id)


@router.post("/{step_id}/discard", dependencies=[CanWriteRecipes])
async def discard(recipe_id: UUID, step_id: UUID, service: StepPhotoService = Service):
    await service.discard(recipe_id, step_id)
    return await service.detail(recipe_id)
