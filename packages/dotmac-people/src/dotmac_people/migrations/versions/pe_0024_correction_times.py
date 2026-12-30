"""pe_0024_correction_times: the check-in or check-out a correction asks for.

Revision ID: pe_0024_correction_times
Revises: pe_0023_ending_marks
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0024_correction_times"
down_revision = "pe_0023_ending_marks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "attendance_corrections"


def upgrade() -> None:
    for name in ("came_time", "left_time"):
        op.add_column(_TABLE, sa.Column(name, sa.Time()), schema=_SCHEMA)


def downgrade() -> None:
    for name in ("left_time", "came_time"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
