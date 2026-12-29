"""A whole recipe as the editor sends it and as the pipeline makes it."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from domain.recipes.units import UNITS
from domain.taxonomy import CUISINES, DIFFICULTIES, DISH_TYPES, MEAL_TYPES, METHODS, OCCASIONS, SKILLS

LONGEST_TIMER = 172_800  # Two days, in seconds.
MOST_MINUTES = 7 * 24 * 60
MOST_PORTIONS = 200  # Cookies are counted one by one.


def known(values: list[str], allowed: dict) -> list[str]:
    if unknown := [v for v in values if v not in allowed]:
        raise ValueError(f"'{unknown[0]}' is not allowed here")
    return [key for key in allowed if key in values]


class IngredientLine(BaseModel):
    ingredient_id: UUID
    amount: float | None = Field(None, gt=0, le=100_000)
    unit: Literal[UNITS] | None = None
    prep_note: str | None = None


class StepIngredientLine(BaseModel):
    ingredient_id: UUID
    # How much this step needs. Empty means that the app only shows the name, for example because an earlier step used it all.
    amount: float | None = Field(None, gt=0, le=100_000)
    unit: Literal[UNITS] | None = None


class StepLine(BaseModel):
    id: UUID | None = None
    title: str = ""
    instruction: str = ""
    done_when: str | None = None
    duration_seconds: int | None = Field(None, ge=1, le=LONGEST_TIMER)
    technique_id: UUID | None = None
    image_url: str | None = None
    image_is_ai: bool = False
    ingredients: list[StepIngredientLine] = []


class VideoLine(BaseModel):
    youtube_id: str = Field(pattern=r"^[\w-]{11}$")
    title: str
    channel: str | None = None
    thumbnail_url: str | None = None
    start_seconds: int = Field(0, ge=0)
    note: str | None = None


class RecipeInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str | None = None
    difficulty_level: str | None = None
    duration_minutes: int | None = Field(None, ge=1, le=MOST_MINUTES)
    servings: int | None = Field(None, ge=1, le=MOST_PORTIONS)
    meal_type: str | None = None
    cuisine: str | None = None
    dish_type: str | None = None
    methods: list[str] = []
    occasions: list[str] = []
    skills: list[str] = []  # The main skill first.
    image_url: str | None = None
    image_source_url: str | None = None
    image_credit: str | None = None
    image_license: str | None = None
    source_url: str | None = None
    cooked_by_us: bool = False
    ingredients: list[IngredientLine] = []
    steps: list[StepLine] = []
    videos: list[VideoLine] = []

    @field_validator("title", "description", "image_url", "image_source_url", "image_credit", "image_license", "source_url", mode="before")
    @classmethod
    def tidy(cls, value):
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("methods")
    @classmethod
    def check_methods(cls, value):
        return known(value, METHODS)

    @field_validator("occasions")
    @classmethod
    def check_occasions(cls, value):
        return known(value, OCCASIONS)

    @field_validator("skills")
    @classmethod
    def check_skills(cls, value):
        known(value, SKILLS)
        return list(dict.fromkeys(value))

    @field_validator("meal_type")
    @classmethod
    def check_meal_type(cls, value):
        return known([value], MEAL_TYPES)[0] if value else None

    @field_validator("cuisine")
    @classmethod
    def check_cuisine(cls, value):
        return known([value], CUISINES)[0] if value else None

    @field_validator("dish_type")
    @classmethod
    def check_dish_type(cls, value):
        return known([value], DISH_TYPES)[0] if value else None

    @field_validator("difficulty_level")
    @classmethod
    def check_difficulty(cls, value):
        return known([value], DIFFICULTIES)[0] if value else None
