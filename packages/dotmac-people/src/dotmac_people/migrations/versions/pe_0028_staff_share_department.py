"""The department's name in what another application may read of the staff.

Revision ID: pe_0028_staff_share_department
Revises: pe_0030_decision_withdrawn
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0028_staff_share_department"
down_revision = "pe_0030_decision_withdrawn"
branch_labels = None
depends_on = None

_S = "mod_people"


def upgrade() -> None:
    op.add_column(
        "staff_shares",
        sa.Column("department", sa.String(100), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("staff_shares", "department", schema=_S)
