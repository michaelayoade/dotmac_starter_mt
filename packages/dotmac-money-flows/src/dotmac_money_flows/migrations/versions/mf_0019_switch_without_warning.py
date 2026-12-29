"""The switch that charges keeps the choice "stops without warning", made at a
press and ending with the switch.

Revision ID: mf_0019_switch_without_warning
Revises: mf_0018_switch_database_mark
Create Date: 2026-12-27

Every row there is says no.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0019_switch_without_warning"
down_revision = "mf_0018_switch_database_mark"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    op.add_column(
        "charging_switches",
        sa.Column(
            "without_warning", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("charging_switches", "without_warning", schema=_SCHEMA)
