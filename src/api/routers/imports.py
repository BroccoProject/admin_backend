from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.dependencies.auth import CanReadRecipes, CanRunAgent, CanWriteRecipes
from api.dependencies.services import get_import_service
from domain.auth.models import AdminUser
from services.pipeline.import_service import ImportService

router = APIRouter(prefix="/imports", tags=["Add recipes and review"])


class NewRun(BaseModel):
    lines: list[str]
    option: str | None = None
    sites: list[str] = []  # Only these may be the base recipe. Empty means any site.


class Paste(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    text: str
    link: str | None = Field(None, pattern=r"^(https?://\S+)?$")


class Suggest(BaseModel):
    option: str | None = None
    without: list[str] = []


class Paused(BaseModel):
    paused: bool


class Key(BaseModel):
    key: str


class Number(BaseModel):
    number: int


class Words(BaseModel):
    words: str = Field(min_length=2, max_length=100)


class Ids(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=50)


class Wish(BaseModel):
    wish: str = Field(min_length=3, max_length=1000)


Service = Depends(get_import_service)


@router.get("", dependencies=[CanReadRecipes])
async def list_runs(service: ImportService = Service):
    return await service.runs()


@router.post("")
async def start_run(new: NewRun, user: AdminUser = CanRunAgent, service: ImportService = Service):
    return {"id": await service.start(new.lines, new.option, user.email, new.sites)}


@router.post("/paste")
async def paste_recipe(new: Paste, user: AdminUser = CanRunAgent, service: ImportService = Service):
    return {"id": await service.paste(new.name, new.text, new.link, user.email)}


@router.post("/suggest", dependencies=[CanRunAgent])
async def suggest_names(wanted: Suggest, service: ImportService = Service):
    return {"names": await service.suggest(wanted.option, wanted.without)}


@router.get("/trust", dependencies=[CanReadRecipes])
async def trust(service: ImportService = Service):
    return await service.trust()


@router.get("/review", dependencies=[CanReadRecipes])
async def review_queue(service: ImportService = Service):
    return await service.queue()


@router.get("/review/ingredients", dependencies=[CanReadRecipes])
async def new_ingredients(service: ImportService = Service):
    return await service.new_ingredients()


@router.post("/review/publish", dependencies=[CanWriteRecipes])
async def publish(chosen: Ids, service: ImportService = Service):
    return {"published": await service.publish(chosen.ids)}


@router.get("/review/{item_id}", dependencies=[CanReadRecipes])
async def review_item(item_id: UUID, service: ImportService = Service):
    return await service.item(item_id)


@router.post("/review/{item_id}/solve", dependencies=[CanWriteRecipes])
async def solve(item_id: UUID, body: Key, service: ImportService = Service):
    await service.solve(item_id, body.key)
    return await service.item(item_id)


@router.post("/review/{item_id}/photo")
async def choose_photo(item_id: UUID, body: Number, user: AdminUser = CanWriteRecipes, service: ImportService = Service):
    await service.choose_photo(item_id, body.number, user.email)
    return await service.item(item_id)


@router.post("/review/{item_id}/find-photos", dependencies=[CanWriteRecipes])
async def find_photos(item_id: UUID, body: Words, service: ImportService = Service):
    await service.find_photos(item_id, body.words)
    return await service.item(item_id)


@router.post("/review/{item_id}/change", status_code=204, dependencies=[CanRunAgent])
async def change(item_id: UUID, body: Wish, service: ImportService = Service):
    await service.change(item_id, body.wish)


@router.post("/review/{item_id}/fix", status_code=204, dependencies=[CanRunAgent])
async def fix(item_id: UUID, service: ImportService = Service):
    await service.fix(item_id)


@router.post("/review/{item_id}/discard", status_code=204, dependencies=[CanWriteRecipes])
async def discard(item_id: UUID, service: ImportService = Service):
    await service.discard(item_id)


@router.post("/items/{item_id}/again", status_code=204, dependencies=[CanRunAgent])
async def again(item_id: UUID, service: ImportService = Service):
    await service.again(item_id)


@router.get("/{batch_id}", dependencies=[CanReadRecipes])
async def get_run(batch_id: UUID, service: ImportService = Service):
    return await service.run(batch_id)


@router.post("/{batch_id}/pause", status_code=204, dependencies=[CanRunAgent])
async def pause(batch_id: UUID, body: Paused, service: ImportService = Service):
    await service.pause(batch_id, body.paused)
