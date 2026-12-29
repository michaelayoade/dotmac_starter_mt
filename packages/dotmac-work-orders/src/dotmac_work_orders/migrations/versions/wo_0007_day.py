"""The order of a technician's day, when they left a visit, and when a visit was
called off.

Revision ID: wo_0007_day
Revises: wo_0006_first_agreed
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0007_day"
down_revision = "wo_0006_first_agreed"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"
_INDEX = "ix_work_orders_tenant_day_order"


def upgrade() -> None:
    op.add_column("work_orders", sa.Column("day_order", sa.String(16)), schema=_SCHEMA)
    op.add_column(
        "work_orders",
        sa.Column("left_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column(
        "work_orders",
        sa.Column("canceled_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.create_index(_INDEX, "work_orders", ["tenant_id", "day_order"], schema=_SCHEMA)


def downgrade() -> None:
    op.drop_index(_INDEX, "work_orders", schema=_SCHEMA)
    op.drop_column("work_orders", "canceled_at", schema=_SCHEMA)
    op.drop_column("work_orders", "left_at", schema=_SCHEMA)
    op.drop_column("work_orders", "day_order", schema=_SCHEMA)
