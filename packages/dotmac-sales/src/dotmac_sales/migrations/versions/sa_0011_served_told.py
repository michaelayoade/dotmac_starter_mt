"""When who asked to be told was told. One added column.

Revision ID: sa_0011_served_told
Revises: sa_0010_role_rights
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0011_served_told"
down_revision = "sa_0010_role_rights"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("tell_when_served_told_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("leads", "tell_when_served_told_at", schema=_SCHEMA)
