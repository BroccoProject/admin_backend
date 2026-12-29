from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import ARRAY, Boolean, DateTime, Index, Integer, Numeric, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from infrastructure.database.connection import Base

def text_list() -> Mapped[list[str]]:
    return mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"), default=list, nullable=False)


class Recipe(Base):
    __tablename__ = "recipes"
    __table_args__ = (
        Index("ix_recipes_status", "status"),
        Index("ix_recipes_options", "options", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    title_i18n: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    description_i18n: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    image_url: Mapped[str | None] = mapped_column(Text)
    difficulty_level: Mapped[str | None] = mapped_column(Text)
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    youtube_url: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # The first app had these two columns already, under other names.
    dish_type: Mapped[str | None] = mapped_column("category", Text)
    cuisine: Mapped[str | None] = mapped_column("area", Text)
    source_url: Mapped[str | None] = mapped_column(Text)

    status: Mapped[str] = mapped_column(Text, server_default="draft", default="draft", nullable=False)
    servings: Mapped[int | None] = mapped_column(Integer)
    # Per serving. Calculated from the ingredients, never typed in.
    kcal: Mapped[float | None] = mapped_column(Numeric)
    protein_g: Mapped[float | None] = mapped_column(Numeric)
    carbs_g: Mapped[float | None] = mapped_column(Numeric)
    fat_g: Mapped[float | None] = mapped_column(Numeric)
    meal_type: Mapped[str | None] = mapped_column(Text)
    main_protein: Mapped[str | None] = mapped_column(Text)
    methods: Mapped[list[str]] = text_list()
    occasions: Mapped[list[str]] = text_list()
    skills: Mapped[list[str]] = text_list()
    # Calculated: all options from domain/taxonomy.py that fit, and all allergens of the ingredients.
    options: Mapped[list[str]] = text_list()
    allergens: Mapped[list[str]] = text_list()
    image_source_url: Mapped[str | None] = mapped_column(Text)
    image_credit: Mapped[str | None] = mapped_column(Text)
    image_license: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text, server_default="manual", default="manual", nullable=False)
    cooked_by_us: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), onupdate=func.now(), nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    ingredients = relationship("RecipeIngredient", back_populates="recipe", cascade="all, delete-orphan")
    steps = relationship("RecipeStep", back_populates="recipe", cascade="all, delete-orphan")
    videos = relationship("VideoLink", cascade="all, delete-orphan")
