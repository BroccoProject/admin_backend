"""how hard a technique is

Code uses it to say how hard a dish is. Only adds a column, so the current app keeps working.

Revision ID: b3f8d24c6a91
Revises: a7d1c0e52f38
Create Date: 2026-12-28 01:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b3f8d24c6a91"
down_revision: Union[str, Sequence[str], None] = "a7d1c0e52f38"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# From the starting list. All others are easy.
HARDER = {
    "Intermediate": ["Sear", "Deglaze", "Stir-fry", "Finish pasta in the sauce", "Reduce a sauce", "Thicken with starch", "Braise", "Fold in",
                     "Cream butter and sugar", "Slice against the grain"],
    "Master Chef": ["Poach eggs", "Knead dough"],
}


def upgrade() -> None:
    op.add_column("techniques", sa.Column("difficulty", sa.Text(), server_default="Beginner", nullable=False))
    techniques = sa.table("techniques", sa.column("name", sa.Text()), sa.column("difficulty", sa.Text()))
    for difficulty, names in HARDER.items():
        op.execute(techniques.update().where(techniques.c.name.in_(names)).values(difficulty=difficulty))


def downgrade() -> None:
    op.drop_column("techniques", "difficulty")
