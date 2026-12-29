"""One live reservation for each demand line, and who ended it.

Revision ID: iv_0002_reservation_live_rule
Revises: iv_0001_inventory
Create Date: 2026-12-25

``reservation_ref`` was unique for ever, so a cancelled reference came back as
the old row. It is now unique while the reservation is live, and says whose line
it is: ``demand_source``. Rows from before are this module's own.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0002_reservation_live_rule"
down_revision = "iv_0001_inventory"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inventory"
_TABLE = "stock_reservations"
_LIVE = "status IN ('reserved', 'partially_fulfilled', 'fulfilled')"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "demand_source",
            sa.String(120),
            nullable=False,
            server_default="inventory",
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("ended_by", sa.String(240), nullable=True), schema=_SCHEMA
    )
    op.drop_constraint(
        "uq_inventory_reservation_ref", _TABLE, schema=_SCHEMA, type_="unique"
    )
    op.create_index(
        "uq_inventory_reservation_live",
        _TABLE,
        ["tenant_id", "demand_source", "reservation_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_LIVE),
    )


def downgrade() -> None:
    # Refuses, rather than choosing a row, where a reference has been used again.
    op.create_unique_constraint(
        "uq_inventory_reservation_ref",
        _TABLE,
        ["tenant_id", "reservation_ref"],
        schema=_SCHEMA,
    )
    op.drop_index("uq_inventory_reservation_live", _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "ended_by", schema=_SCHEMA)
    op.drop_column(_TABLE, "demand_source", schema=_SCHEMA)
