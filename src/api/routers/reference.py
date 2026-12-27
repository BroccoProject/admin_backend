"""Ingredients and techniques: lists that all recipes share."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.dependencies.auth import CanDeleteRecipes, CanReadRecipes, CanWriteRecipes
from api.dependencies.services import get_ingredient_service, get_technique_service
from domain.recipes.models import VideoLine
from domain.taxonomy import ALLERGENS, DIFFICULTIES, FOOD_GROUPS, SKILLS
from services.ingredients.foods import search_foods
from services.ingredients.ingredient_service import IngredientService
from services.recipes.technique_service import TechniqueService

router = APIRouter(tags=["Reference data"])


class IngredientInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kcal: float | None = Field(None, ge=0, le=902)
    protein_g: float | None = Field(None, ge=0, le=100)
    carbs_g: float | None = Field(None, ge=0, le=100)
    fat_g: float | None = Field(None, ge=0, le=100)
    grams_per_piece: float | None = Field(None, gt=0, le=10_000)
    grams_per_ml: float | None = Field(None, gt=0, le=3)
    aliases: list[str] = []
    allergens: list[Literal[tuple(ALLERGENS)]] = []
    food_group: Literal[tuple(FOOD_GROUPS)] | None = None
    contains_meat: bool = False
    is_pantry: bool = False
    fdc_id: int | None = None
    matched_to: str | None = None
    confirmed: bool = False


class Ids(BaseModel):
    ids: list[UUID]


class TechniqueInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    skill: Literal[tuple(SKILLS)]
    difficulty: Literal[tuple(DIFFICULTIES)] = "Beginner"
    how_to: str = Field(min_length=1)
    done_when: str | None = None
    common_mistake: str | None = None
    image_url: str | None = None
    words: list[str] = []
    videos: list[VideoLine] = []


@router.get("/ingredients", dependencies=[CanReadRecipes])
async def list_ingredients(service: IngredientService = Depends(get_ingredient_service)):
    return await service.all()


@router.get("/foods", dependencies=[CanReadRecipes])
async def find_food(search: str):
    return search_foods(search)


@router.post("/ingredients", dependencies=[CanWriteRecipes])
async def add_ingredient(data: IngredientInput, service: IngredientService = Depends(get_ingredient_service)):
    return {"id": await service.save(None, data.model_dump())}


@router.post("/ingredients/confirm", dependencies=[CanWriteRecipes])
async def confirm_ingredients(data: Ids, service: IngredientService = Depends(get_ingredient_service)):
    return {"confirmed": await service.confirm(data.ids)}


@router.post("/ingredients/starting-list", dependencies=[CanWriteRecipes])
async def add_starting_ingredients(service: IngredientService = Depends(get_ingredient_service)):
    return {"added": await service.add_starting_list()}


@router.put("/ingredients/{ingredient_id}", dependencies=[CanWriteRecipes])
async def save_ingredient(ingredient_id: UUID, data: IngredientInput, service: IngredientService = Depends(get_ingredient_service)):
    return {"id": await service.save(ingredient_id, data.model_dump())}


@router.delete("/ingredients/{ingredient_id}", status_code=204, dependencies=[CanDeleteRecipes])
async def delete_ingredient(ingredient_id: UUID, service: IngredientService = Depends(get_ingredient_service)):
    await service.delete(ingredient_id)


@router.get("/techniques", dependencies=[CanReadRecipes])
async def list_techniques(service: TechniqueService = Depends(get_technique_service)):
    return await service.all()


@router.post("/techniques", dependencies=[CanWriteRecipes])
async def add_technique(data: TechniqueInput, service: TechniqueService = Depends(get_technique_service)):
    await service.save(None, data.model_dump())
    return await service.all()


@router.post("/techniques/starting-list", dependencies=[CanWriteRecipes])
async def add_starting_techniques(service: TechniqueService = Depends(get_technique_service)):
    return {"added": await service.add_starting_list()}


@router.put("/techniques/{technique_id}", dependencies=[CanWriteRecipes])
async def save_technique(technique_id: UUID, data: TechniqueInput, service: TechniqueService = Depends(get_technique_service)):
    await service.save(technique_id, data.model_dump())
    return await service.all()


@router.delete("/techniques/{technique_id}", status_code=204, dependencies=[CanDeleteRecipes])
async def delete_technique(technique_id: UUID, service: TechniqueService = Depends(get_technique_service)):
    await service.delete(technique_id)
