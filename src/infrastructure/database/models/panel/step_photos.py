"""AI pictures for recipe steps, until someone approves them."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Text
from sqlalchemy.orm import Mapped, mapped_column

from infrastructure.database.connection_admin import AdminBase


class StepPhoto(AdminBase):
    """One row for each step: what the picture should show, and the newest picture that waits for a decision."""
    __tablename__ = "step_photos"

    # No foreign keys, because recipes are in the other database.
    step_id: Mapped[UUID] = mapped_column(primary_key=True)
    recipe_id: Mapped[UUID] = mapped_column(index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # The text of the step when the description was written, to notice when it changes afterwards.
    made_for: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # idle -> waiting -> running -> ready (or failed). Approving goes back to idle.
    status: Mapped[str] = mapped_column(Text, default="idle", server_default="idle", index=True, nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    new_url: Mapped[str | None] = mapped_column(Text)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
