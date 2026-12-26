from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.dependencies.auth import CanDeleteRecipes, CanReadRecipes, CanRunAgent, CanWriteRecipes
from api.dependencies.services import get_roadmap_service
from domain.roadmaps.rules import RoadmapInput
from services.roadmaps.roadmap_service import RoadmapService

router = APIRouter(prefix="/roadmaps", tags=["Roadmaps"])


class Wish(BaseModel):
    wish: str = Field(min_length=3, max_length=300)


class Improve(BaseModel):
    data: RoadmapInput
    locked: set[UUID] = set()
    wish: str = Field("", max_length=300)


Service = Depends(get_roadmap_service)


@router.get("", dependencies=[CanReadRecipes])
async def list_roadmaps(service: RoadmapService = Service):
    return await service.all()


@router.get("/ideas", dependencies=[CanReadRecipes])
async def ideas(service: RoadmapService = Service):
    return await service.ideas()


@router.post("", dependencies=[CanWriteRecipes])
async def create_roadmap(data: RoadmapInput, service: RoadmapService = Service):
    return {"id": await service.create(data)}


@router.post("/draft", dependencies=[CanRunAgent])
async def draft(body: Wish, service: RoadmapService = Service):
    return await service.draft(body.wish)


@router.get("/{roadmap_id}", dependencies=[CanReadRecipes])
async def get_roadmap(roadmap_id: UUID, service: RoadmapService = Service):
    return await service.detail(roadmap_id)


@router.put("/{roadmap_id}", dependencies=[CanWriteRecipes])
async def save_roadmap(roadmap_id: UUID, data: RoadmapInput, service: RoadmapService = Service):
    return await service.save(roadmap_id, data)


@router.post("/{roadmap_id}/check", dependencies=[CanReadRecipes])
async def check(roadmap_id: UUID, data: RoadmapInput, service: RoadmapService = Service):
    return await service.check(roadmap_id, data)


@router.post("/{roadmap_id}/improve", dependencies=[CanRunAgent])
async def improve(roadmap_id: UUID, body: Improve, service: RoadmapService = Service):
    return await service.improve(roadmap_id, body.data, body.locked, body.wish)


@router.post("/{roadmap_id}/publish", dependencies=[CanWriteRecipes])
async def publish(roadmap_id: UUID, service: RoadmapService = Service):
    return await service.set_status(roadmap_id, True)


@router.post("/{roadmap_id}/unpublish", dependencies=[CanWriteRecipes])
async def unpublish(roadmap_id: UUID, service: RoadmapService = Service):
    return await service.set_status(roadmap_id, False)


@router.delete("/{roadmap_id}", status_code=204, dependencies=[CanDeleteRecipes])
async def delete_roadmap(roadmap_id: UUID, service: RoadmapService = Service):
    await service.delete(roadmap_id)
