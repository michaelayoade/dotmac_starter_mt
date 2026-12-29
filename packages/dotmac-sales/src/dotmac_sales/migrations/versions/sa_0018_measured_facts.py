"""What sales is measured by: a first contact and a first taking up are marked,
who sent a quote and whose it was when won are kept. Added columns; what
happened before is left unmarked and is not measured.

Revision ID: sa_0018_measured_facts
Revises: sa_0017_lead_forms
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0018_measured_facts"
down_revision = "sa_0017_lead_forms"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def _columns() -> tuple[tuple[str, sa.Column[object]], ...]:
    return (
        (
            "lead_moments",
            sa.Column(
                "is_first", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        ),
        ("lead_moments", sa.Column("since_at", sa.DateTime(timezone=True))),
        ("quotes", sa.Column("sent_by_id", sa.Uuid())),
        ("sales_orders", sa.Column("sold_by_id", sa.Uuid())),
    )


def upgrade() -> None:
    for table, column in _columns():
        op.add_column(table, column, schema=_SCHEMA)


def downgrade() -> None:
    for table, column in reversed(_columns()):
        op.drop_column(table, column.name, schema=_SCHEMA)
