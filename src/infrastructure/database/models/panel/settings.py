"""Tables that only the panel uses. They live in the admin database, the app never sees them."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, Numeric, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from infrastructure.database.connection_admin import AdminBase


class Connection(AdminBase):
    __tablename__ = "connections"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    base_url: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    secret: Mapped[str | None] = mapped_column(Text)
    # Only ComfyUI: the exported steps that make a picture.
    workflow: Mapped[str | None] = mapped_column(Text)
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    test_ok: Mapped[bool | None] = mapped_column(Boolean)
    test_message: Mapped[str | None] = mapped_column(Text)


class AppSetting(AdminBase):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)


class AIAnswer(AdminBase):
    """Every AI answer is kept, so the same question is never asked twice."""
    __tablename__ = "ai_answers"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    task: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[dict] = mapped_column(JSONB, nullable=False)
    seconds: Mapped[float] = mapped_column(Numeric, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)


class RecipeVersion(AdminBase):
    """The whole recipe after each save, so an edit can be taken back."""
    __tablename__ = "recipe_versions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # No foreign key, because the recipe is in the other database.
    recipe_id: Mapped[UUID] = mapped_column(index=True, nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    why: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
