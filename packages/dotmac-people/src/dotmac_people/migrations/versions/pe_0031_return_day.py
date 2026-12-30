"""pe_0031_return_day: the later day on which somebody who left comes back.

Revision ID: pe_0031_return_day
Revises: pe_0029_return_group
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0031_return_day"
down_revision = "pe_0029_return_group"
branch_labels = None
depends_on = None

_S = "mod_people"


def upgrade() -> None:
    op.add_column("employees", sa.Column("returns_on", sa.Date()), schema=_S)
    op.add_column("employees", sa.Column("returns_ordered_by", sa.Uuid()), schema=_S)


def downgrade() -> None:
    op.drop_column("employees", "returns_ordered_by", schema=_S)
    op.drop_column("employees", "returns_on", schema=_S)
