"""runs that add recipes

Revision ID: c41d9a6b7e02
Revises: 8c1f7a34be20
Create Date: 2026-12-26 21:30:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "c41d9a6b7e02"
down_revision: Union[str, Sequence[str], None] = "8c1f7a34be20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "import_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_table(
        "import_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("batch_id", sa.Uuid(), sa.ForeignKey("import_batches.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("link", sa.Text()),
        sa.Column("pasted_text", sa.Text()),
        sa.Column("status", sa.Text(), server_default="waiting", nullable=False, index=True),
        sa.Column("message", sa.Text()),
        sa.Column("results", JSONB(), server_default="{}", nullable=False),
        sa.Column("problems", JSONB(), server_default="[]", nullable=False),
        sa.Column("wish", sa.Text()),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("recipe_id", sa.Uuid(), index=True),
        sa.Column("changed_by_hand", sa.Boolean()),
    )


def downgrade() -> None:
    op.drop_table("import_items")
    op.drop_table("import_batches")
