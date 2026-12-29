"""confirmed email addresses, and access requests that belong to an account

Approving now needs an administrator who is signed in, so the tokens of the old mail links go away.

Revision ID: f1a6c83d2b57
Revises: e90b3c5d7a14
Create Date: 2026-12-28 02:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f1a6c83d2b57"
down_revision: Union[str, Sequence[str], None] = "e90b3c5d7a14"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIME = postgresql.TIMESTAMP(timezone=True)


def upgrade() -> None:
    op.add_column("admin_profiles", sa.Column("email_confirmed_at", TIME, nullable=True))
    op.add_column("admin_profiles", sa.Column("confirmation_sent_at", TIME, nullable=True))
    # Google and GitHub confirmed their addresses, and an administrator already trusted everybody with a role.
    op.execute("UPDATE admin_profiles SET email_confirmed_at = now() WHERE auth_provider <> 'local' OR role <> 'viewer'")
    # Open requests under an address that nobody confirmed for their account cannot be trusted. These people can ask again.
    op.execute("""DELETE FROM access_requests r WHERE status = 'pending' AND NOT EXISTS (
                  SELECT 1 FROM admin_profiles p WHERE p.id = r.profile_id AND lower(p.email) = lower(r.email) AND p.email_confirmed_at IS NOT NULL)""")
    op.drop_index("ix_access_requests_email_pending", table_name="access_requests")
    op.create_index("ix_access_requests_profile_pending", "access_requests", ["profile_id"], unique=True, postgresql_where=sa.text("status = 'pending'"))
    for column in ("token", "token_used", "token_expires_at"):
        op.drop_column("access_requests", column)


def downgrade() -> None:
    op.add_column("access_requests", sa.Column("token", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False, unique=True))
    op.add_column("access_requests", sa.Column("token_used", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.add_column("access_requests", sa.Column("token_expires_at", TIME, server_default=sa.text("now() + interval '48 hours'"), nullable=False))
    op.drop_index("ix_access_requests_profile_pending", table_name="access_requests")
    op.create_index("ix_access_requests_email_pending", "access_requests", ["email"], unique=True, postgresql_where=sa.text("status = 'pending'"))
    op.drop_column("admin_profiles", "confirmation_sent_at")
    op.drop_column("admin_profiles", "email_confirmed_at")
