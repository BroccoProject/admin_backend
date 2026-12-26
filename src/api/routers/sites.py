from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from api.dependencies.auth import CanReadRecipes, CanRunAgent
from api.dependencies.services import get_catalogue_service
from services.pipeline.catalogue import CatalogueService
from services.pipeline.import_service import MAX_LINES

router = APIRouter(prefix="/sites", tags=["Recipe sites"])


class NewSite(BaseModel):
    site: str = Field(min_length=2, max_length=300)


Service = Depends(get_catalogue_service)


@router.get("", dependencies=[CanReadRecipes])
async def list_sites(service: CatalogueService = Service):
    return await service.overview()


@router.post("", dependencies=[CanRunAgent])
async def add_site(new: NewSite, service: CatalogueService = Service):
    return {"name": await service.add(new.site)}


@router.get("/dishes", dependencies=[CanReadRecipes])
async def find_dishes(count: int = Query(20, ge=1, le=MAX_LINES), site: list[str] = Query([]), service: CatalogueService = Service):
    return await service.dishes(count, site)


@router.post("/{name}/read", status_code=204, dependencies=[CanRunAgent])
async def read_again(name: str, service: CatalogueService = Service):
    await service.read_again(name)


@router.delete("/{name}", status_code=204, dependencies=[CanRunAgent])
async def remove_site(name: str, service: CatalogueService = Service):
    await service.remove(name)
