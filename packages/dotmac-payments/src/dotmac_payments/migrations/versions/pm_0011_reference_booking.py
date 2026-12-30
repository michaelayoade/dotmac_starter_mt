"""What a payment reference has come to, apart from whether it is booked.

Revision ID: pm_0011_reference_booking
Revises: pm_0009_references
Create Date: 2026-12-26

New columns on one table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0011_reference_booking"
down_revision = "pm_0009_references"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_references"


def upgrade() -> None:
    for name, kind in (
        ("last_asked_at", sa.DateTime(timezone=True)),
        ("booked_at", sa.DateTime(timezone=True)),
        ("cancel_asked_at", sa.DateTime(timezone=True)),
        ("cancelled_at", sa.DateTime(timezone=True)),
        ("not_booked", sa.String(500)),
    ):
        op.add_column(_TABLE, sa.Column(name, kind, nullable=True), schema=_SCHEMA)
    op.add_column(
        _TABLE,
        sa.Column(
            "amount_differs", sa.Boolean(), nullable=False, server_default="false"
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in (
        "amount_differs",
        "not_booked",
        "cancelled_at",
        "cancel_asked_at",
        "booked_at",
        "last_asked_at",
    ):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
