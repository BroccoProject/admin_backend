from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import ARRAY, CheckConstraint, DateTime, ForeignKey, Integer, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infrastructure.database.connection import Base


class Technique(Base):
    """A short how-to that is written once and used in every recipe."""
    __tablename__ = "techniques"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    skill: Mapped[str] = mapped_column(Text, nullable=False)
    difficulty: Mapped[str] = mapped_column(Text, server_default="Beginner", default="Beginner", nullable=False)
    how_to: Mapped[str] = mapped_column(Text, nullable=False)
    done_when: Mapped[str | None] = mapped_column(Text)
    common_mistake: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    # Words in a recipe that point to this technique, such as "sear" and "brown the meat".
    words: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False)

    videos = relationship("VideoLink", cascade="all, delete-orphan")


class VideoLink(Base):
    """A YouTube video that belongs to one recipe or one technique. Only the link is stored, never the video."""
    __tablename__ = "video_links"
    __table_args__ = (CheckConstraint("(recipe_id IS NULL) <> (technique_id IS NULL)", name="video_links_one_owner"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    recipe_id: Mapped[UUID | None] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    technique_id: Mapped[UUID | None] = mapped_column(ForeignKey("techniques.id", ondelete="CASCADE"), index=True)
    youtube_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str | None] = mapped_column(Text)
    thumbnail_url: Mapped[str | None] = mapped_column(Text)
    start_seconds: Mapped[int] = mapped_column(Integer, server_default="0", default=0, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0", default=0, nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
