"""What a daily total says of VAT is kept with its receipt (D-606, D-609).

Revision ID: ac_0023_total_vat
Revises: ac_0022_refused_entry
Create Date: 2026-12-27

Five new columns; what arrived before has nothing to place. The application may
change only whether the figures are in the register and why not.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0023_total_vat"
down_revision = "ac_0022_refused_entry"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TABLE = "received_totals"


def upgrade() -> None:
    for column in (
        sa.Column("fingerprint", sa.String(64), nullable=True),
        sa.Column("total_id", sa.String(64), nullable=True),
        sa.Column("day", sa.Date(), nullable=True),
        sa.Column("figures", sa.JSON(), nullable=True),
        sa.Column("vat_placed", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("vat_note", sa.String(500), server_default="", nullable=False),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    op.execute(f"GRANT UPDATE (vat_placed, vat_note) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.execute(
        f"REVOKE UPDATE (vat_placed, vat_note) ON {_SCHEMA}.{_TABLE} FROM app_user"
    )
    for name in ("vat_note", "vat_placed", "figures", "day", "total_id", "fingerprint"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
