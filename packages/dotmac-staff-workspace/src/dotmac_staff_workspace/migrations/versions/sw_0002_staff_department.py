"""The department the other application says a staff member works in.

Revision ID: sw_0002_staff_department
Revises: sw_0001_staff_feed
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sw_0002_staff_department"
down_revision = "sw_0001_staff_feed"
branch_labels = None
depends_on = None

_S = "mod_staffws"


def upgrade() -> None:
    op.add_column(
        "staff_offers",
        sa.Column("department", sa.String(100), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("staff_offers", "department", schema=_S)
