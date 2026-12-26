"""Recipe sites and the dishes on their page lists. It only helps to find dishes, the recipes themselves are read again for every run."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from infrastructure.database.connection_admin import AdminBase


class Site(AdminBase):
    __tablename__ = "sites"

    name: Mapped[str] = mapped_column(Text, primary_key=True)  # "natashaskitchen.com"
    # waiting -> ready, or unusable with the reason in "message".
    status: Mapped[str] = mapped_column(Text, default="waiting", server_default="waiting", nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SitePage(AdminBase):
    """A page whose address sounds like a dish."""
    __tablename__ = "site_pages"

    url: Mapped[str] = mapped_column(Text, primary_key=True)
    site: Mapped[str] = mapped_column(ForeignKey("sites.name", ondelete="CASCADE"), index=True, nullable=False)
    dish: Mapped[str] = mapped_column(Text, index=True, nullable=False)  # The same words on every site: "chicken parmesan"
    name: Mapped[str] = mapped_column(Text, nullable=False)


class DishPreview(AdminBase):
    """What code found on one page of a dish, to choose a balanced mix before AI starts. Without facts there was no usable recipe."""
    __tablename__ = "dish_previews"

    dish: Mapped[str] = mapped_column(Text, primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    facts: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
