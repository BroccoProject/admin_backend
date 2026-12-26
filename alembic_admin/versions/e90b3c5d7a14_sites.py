"""recipe sites and their dishes

Revision ID: e90b3c5d7a14
Revises: d7e25b90a4f1
Create Date: 2026-12-27 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e90b3c5d7a14"
down_revision: Union[str, Sequence[str], None] = "d7e25b90a4f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Tested in December 2026: their page list can be read, and they do not block Claude.
SITES = """natashaskitchen.com themediterraneandish.com spendwithpennies.com onceuponachef.com loveandlemons.com feelgoodfoodie.net wellplated.com
downshiftology.com pinchofyum.com twopeasandtheirpod.com cafedelites.com dinneratthezoo.com lecremedelacrumb.com iheartnaptime.net khinskitchen.com
effortlessfoodie.com""".split()


def upgrade() -> None:
    sites = op.create_table(
        "sites",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), server_default="waiting", nullable=False),
        sa.Column("message", sa.Text()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "site_pages",
        sa.Column("url", sa.Text(), primary_key=True),
        sa.Column("site", sa.Text(), sa.ForeignKey("sites.name", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("dish", sa.Text(), nullable=False, index=True),
        sa.Column("name", sa.Text(), nullable=False),
    )
    op.create_table(
        "dish_previews",
        sa.Column("dish", sa.Text(), primary_key=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("facts", postgresql.JSONB(none_as_null=True)),
    )
    op.bulk_insert(sites, [{"name": name} for name in SITES])


def downgrade() -> None:
    for table in ("dish_previews", "site_pages", "sites"):
        op.drop_table(table)
