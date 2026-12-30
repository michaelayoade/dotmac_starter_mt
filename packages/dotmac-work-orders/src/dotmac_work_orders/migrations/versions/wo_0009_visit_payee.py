"""Who is paid for a visit, fixed when its amount is approved.

Revision ID: wo_0009_visit_payee
Revises: wo_0008_material_back
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0009_visit_payee"
down_revision = "wo_0008_material_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"


def upgrade() -> None:
    op.add_column(
        "work_orders", sa.Column("earning_payee_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "work_orders",
        sa.Column(
            "earning_own_staff",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("work_orders", "earning_own_staff", schema=_SCHEMA)
    op.drop_column("work_orders", "earning_payee_id", schema=_SCHEMA)
