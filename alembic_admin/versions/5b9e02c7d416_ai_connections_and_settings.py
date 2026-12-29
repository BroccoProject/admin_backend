"""ai connections and settings

Revision ID: 5b9e02c7d416
Revises: 47ca11f61414
Create Date: 2026-12-26 19:45:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "5b9e02c7d416"
down_revision: Union[str, Sequence[str], None] = "47ca11f61414"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "connections",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("base_url", sa.Text()),
        sa.Column("model", sa.Text()),
        sa.Column("secret", sa.Text()),
        sa.Column("tested_at", sa.DateTime(timezone=True)),
        sa.Column("test_ok", sa.Boolean()),
        sa.Column("test_message", sa.Text()),
    )
    op.create_table(
        "app_settings",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("value", JSONB(), nullable=False),
    )
    op.create_table(
        "ai_answers",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("answer", JSONB(), nullable=False),
        sa.Column("seconds", sa.Numeric(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ai_answers")
    op.drop_table("app_settings")
    op.drop_table("connections")
