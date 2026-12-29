from uuid import UUID, uuid4
from sqlalchemy import ARRAY, Boolean, Integer, Numeric, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from infrastructure.database.connection import Base

class Ingredient(Base):
    __tablename__ = "ingredients"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name_i18n: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    default_unit: Mapped[str | None] = mapped_column(Text)

    # Per 100 g
    kcal: Mapped[float | None] = mapped_column(Numeric)
    protein_g: Mapped[float | None] = mapped_column(Numeric)
    carbs_g: Mapped[float | None] = mapped_column(Numeric)
    fat_g: Mapped[float | None] = mapped_column(Numeric)
    grams_per_piece: Mapped[float | None] = mapped_column(Numeric)
    grams_per_ml: Mapped[float | None] = mapped_column(Numeric)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"), default=list, nullable=False)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"), default=list, nullable=False)
    food_group: Mapped[str | None] = mapped_column(Text)
    contains_meat: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), default=False, nullable=False)
    is_pantry: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), default=False, nullable=False)
    # The entry of the US food database that the values come from.
    fdc_id: Mapped[int | None] = mapped_column(Integer)
    matched_to: Mapped[str | None] = mapped_column(Text)
    # Set by a person after checking the values above.
    confirmed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), default=False, nullable=False)
