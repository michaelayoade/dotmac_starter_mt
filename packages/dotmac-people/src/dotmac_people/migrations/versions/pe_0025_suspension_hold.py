"""The hold on a person's access that a suspension placed.

Revision ID: pe_0025_suspension_hold
Revises: pe_0024_correction_times
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0025_suspension_hold"
down_revision = "pe_0024_correction_times"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    op.add_column(
        "suspensions", sa.Column("hold_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("suspensions", "hold_id", schema=_SCHEMA)
