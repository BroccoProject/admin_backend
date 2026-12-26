from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.dependencies.auth import CanManageUsers, CanReadRecipes
from api.dependencies.services import get_settings_service
from domain import taxonomy
from services.settings.settings_service import PanelSettings, SettingsService

router = APIRouter(tags=["Settings"])


class ConnectionUpdate(BaseModel):
    base_url: str | None = None
    model: str | None = None
    secret: str | None = None
    workflow: str | None = Field(None, max_length=500_000)


@router.get("/taxonomy", dependencies=[CanReadRecipes])
async def get_taxonomy():
    return taxonomy.as_response()


@router.get("/settings", response_model=PanelSettings, dependencies=[CanReadRecipes])
async def get_settings(service: SettingsService = Depends(get_settings_service)):
    return await service.settings()


@router.patch("/settings", response_model=PanelSettings, dependencies=[CanManageUsers])
async def save_settings(changes: dict, service: SettingsService = Depends(get_settings_service)):
    return await service.save_settings(changes)


@router.get("/connections", dependencies=[CanReadRecipes])
async def list_connections(service: SettingsService = Depends(get_settings_service)):
    return await service.connections()


@router.patch("/connections/{key}", dependencies=[CanManageUsers])
async def save_connection(key: str, changes: ConnectionUpdate, service: SettingsService = Depends(get_settings_service)):
    await service.save_connection(key, changes.model_dump(exclude_unset=True))
    return await service.connections()


@router.post("/connections/{key}/test", dependencies=[CanManageUsers])
async def test_connection(key: str, service: SettingsService = Depends(get_settings_service)):
    await service.test(key)
    return await service.connections()
