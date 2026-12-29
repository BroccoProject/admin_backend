"""step photos

Revision ID: d7e25b90a4f1
Revises: c41d9a6b7e02
Create Date: 2026-12-26 22:10:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d7e25b90a4f1"
down_revision: Union[str, Sequence[str], None] = "c41d9a6b7e02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "step_photos",
        sa.Column("step_id", sa.Uuid(), primary_key=True),
        sa.Column("recipe_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("made_for", sa.Text(), server_default="", nullable=False),
        sa.Column("status", sa.Text(), server_default="idle", nullable=False, index=True),
        sa.Column("message", sa.Text()),
        sa.Column("new_url", sa.Text()),
        sa.Column("queued_at", sa.DateTime(timezone=True)),
    )
    op.add_column("connections", sa.Column("workflow", sa.Text()))


def downgrade() -> None:
    op.drop_column("connections", "workflow")
    op.drop_table("step_photos")
