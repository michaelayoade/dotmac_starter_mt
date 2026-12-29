"""Who said a booked bill paid a visit, or took that back, when and why.

Revision ID: pa_0025_said_paid
Revises: pa_0024_received_visits
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0025_said_paid"
down_revision = "pa_0024_received_visits"
branch_labels = None
depends_on = None

_S = "mod_payables"
_COLUMNS = (
    ("said_bill", sa.Uuid()),
    ("said_by", sa.String(64)),
    ("said_at", sa.DateTime(timezone=True)),
    ("said_why", sa.String(250)),
    # the bill line that carries a visit without a line of its own
    ("carried_by", sa.Uuid()),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column(
            "supplier_visits", sa.Column(name, kind, nullable=True), schema=_S
        )


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("supplier_visits", name, schema=_S)
