"""An ask made from a pay link keeps who typed it, as a mark, and whether that
is somebody else than the customer."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0012_ask_payer"
down_revision = "pm_0011_reference_booking"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_intents"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("payer_mark", sa.String(64), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE,
        sa.Column(
            "another_payer", sa.Boolean(), nullable=False, server_default="false"
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("another_payer", "payer_mark"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
