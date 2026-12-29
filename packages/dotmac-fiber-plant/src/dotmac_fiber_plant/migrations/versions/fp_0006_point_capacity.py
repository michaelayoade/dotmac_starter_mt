"""How many cable ends a fibre point takes, where somebody said it.

Revision ID: fp_0006_point_capacity
Revises: fp_0005_traces_changes
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0006_point_capacity"
down_revision = "fp_0005_traces_changes"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"


def upgrade() -> None:
    op.add_column("structures", sa.Column("capacity", sa.Integer()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("structures", "capacity", schema=_SCHEMA)
