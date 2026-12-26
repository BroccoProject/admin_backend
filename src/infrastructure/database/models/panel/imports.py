"""Runs that add recipes. Texts from other websites stay here and never reach the app's database."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from infrastructure.database.connection_admin import AdminBase

# waiting -> running -> review -> published or discarded. "skipped" and "failed" end earlier.
STATUSES = ("waiting", "running", "review", "published", "discarded", "skipped", "failed")


class ImportBatch(AdminBase):
    __tablename__ = "import_batches"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
    items: Mapped[list["ImportItem"]] = relationship(back_populates="batch", order_by="ImportItem.position", cascade="all, delete-orphan")


class ImportItem(AdminBase):
    """One dish of a run. It is also the job: the worker takes items that wait and saves the result of every step."""
    __tablename__ = "import_items"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("import_batches.id", ondelete="CASCADE"), index=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    link: Mapped[str | None] = mapped_column(Text)
    pasted_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="waiting", server_default="waiting", index=True, nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    # Step name -> its result. A step with a result is never done again.
    results: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # What a person has to look at: [{key, text, solved}]
    problems: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    wish: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recipe_id: Mapped[UUID | None] = mapped_column(index=True)
    changed_by_hand: Mapped[bool | None] = mapped_column(Boolean)
    batch: Mapped[ImportBatch] = relationship(back_populates="items")
