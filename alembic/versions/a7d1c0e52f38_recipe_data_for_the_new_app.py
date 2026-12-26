"""recipe data for the new app

Only adds things, so the current app keeps working on the same database.

Revision ID: a7d1c0e52f38
Revises: 7e3e6f42e1c5
Create Date: 2026-12-26 19:40:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7d1c0e52f38"
down_revision: Union[str, Sequence[str], None] = "7e3e6f42e1c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NOW = sa.text("now()")


def text_list(name: str) -> sa.Column:
    return sa.Column(name, sa.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False)


def flag(name: str) -> sa.Column:
    return sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False)


COLUMNS = {
    "recipes": lambda: [
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("servings", sa.Integer()),
        sa.Column("kcal", sa.Numeric()),
        sa.Column("protein_g", sa.Numeric()),
        sa.Column("carbs_g", sa.Numeric()),
        sa.Column("fat_g", sa.Numeric()),
        sa.Column("meal_type", sa.Text()),
        sa.Column("main_protein", sa.Text()),
        text_list("methods"), text_list("occasions"), text_list("skills"), text_list("options"), text_list("allergens"),
        sa.Column("image_source_url", sa.Text()),
        sa.Column("image_credit", sa.Text()),
        sa.Column("image_license", sa.Text()),
        sa.Column("origin", sa.Text(), server_default="legacy", nullable=False),
        flag("cooked_by_us"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
    ],
    "recipe_steps": lambda: [
        sa.Column("title", sa.Text()),
        sa.Column("done_when", sa.Text()),
        sa.Column("technique_id", sa.Uuid(), sa.ForeignKey("techniques.id", ondelete="SET NULL")),
        sa.Column("image_url", sa.Text()),
        flag("image_is_ai"),
    ],
    "recipe_ingredients": lambda: [sa.Column("prep_note", sa.Text())],
    "ingredients": lambda: [
        sa.Column("kcal", sa.Numeric()),
        sa.Column("protein_g", sa.Numeric()),
        sa.Column("carbs_g", sa.Numeric()),
        sa.Column("fat_g", sa.Numeric()),
        sa.Column("grams_per_piece", sa.Numeric()),
        sa.Column("grams_per_ml", sa.Numeric()),
        text_list("aliases"), text_list("allergens"),
        sa.Column("food_group", sa.Text()),
        flag("contains_meat"), flag("is_pantry"),
        sa.Column("fdc_id", sa.Integer()),
        sa.Column("matched_to", sa.Text()),
        flag("confirmed"),
    ],
    "categories": lambda: [
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        text_list("stages"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    ],
}


def upgrade() -> None:
    op.create_table(
        "techniques",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("skill", sa.Text(), nullable=False),
        sa.Column("how_to", sa.Text(), nullable=False),
        sa.Column("done_when", sa.Text()),
        sa.Column("common_mistake", sa.Text()),
        sa.Column("image_url", sa.Text()),
        text_list("words"),
    )
    for table, columns in COLUMNS.items():
        for column in columns():
            op.add_column(table, column)
    op.create_table(
        "video_links",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("recipe_id", sa.Uuid(), sa.ForeignKey("recipes.id", ondelete="CASCADE"), index=True),
        sa.Column("technique_id", sa.Uuid(), sa.ForeignKey("techniques.id", ondelete="CASCADE"), index=True),
        sa.Column("youtube_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text()),
        sa.Column("thumbnail_url", sa.Text()),
        sa.Column("start_seconds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.CheckConstraint("(recipe_id IS NULL) <> (technique_id IS NULL)", name="video_links_one_owner"),
    )
    op.create_index("ix_recipes_status", "recipes", ["status"])
    op.create_index("ix_recipes_options", "recipes", ["options"], postgresql_using="gin")
    op.create_index("roadmap_nodes_recipe_once", "roadmap_nodes", ["category_id", "recipe_id"], unique=True)
    op.alter_column("recipes", "origin", server_default="manual")


def downgrade() -> None:
    op.drop_index("roadmap_nodes_recipe_once", "roadmap_nodes")
    op.drop_index("ix_recipes_options", "recipes")
    op.drop_index("ix_recipes_status", "recipes")
    op.drop_table("video_links")
    for table, columns in COLUMNS.items():
        for column in columns():
            op.drop_column(table, column.name)
    op.drop_table("techniques")
