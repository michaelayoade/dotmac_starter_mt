"""What is measured of an outage is kept when it happens.

Columns only; going back drops them and loses what was kept in them.

Revision ID: na_0002_outage_facts
Revises: na_0001_network_assurance
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "na_0002_outage_facts"
down_revision = "na_0001_network_assurance"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netassure"
_NAMES = ("confirmed_at", "told_at", "customers_hit", "planned", "cause")


def upgrade() -> None:
    columns = (
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("told_at", sa.DateTime(timezone=True)),
        sa.Column("customers_hit", sa.Integer()),
        sa.Column("planned", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cause", sa.String(200)),
    )
    for column in columns:
        op.add_column("incidents", column, schema=_SCHEMA)


def downgrade() -> None:
    for name in reversed(_NAMES):
        op.drop_column("incidents", name, schema=_SCHEMA)
