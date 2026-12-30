"""Whose a customer's device is, and what has to come back.

Revision ID: pn_0009_whose_and_due_back
Revises: pn_0008_fibre_end
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0009_whose_and_due_back"
down_revision = "pn_0008_fibre_end"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"
_COLUMNS = ("owner", "due_back_since", "due_back_from", "to_charge")


def upgrade() -> None:
    op.add_column("onts", sa.Column("owner", sa.String(8)), schema=_SCHEMA)
    op.add_column(
        "onts",
        sa.Column("due_back_since", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column("onts", sa.Column("due_back_from", sa.String(200)), schema=_SCHEMA)
    op.add_column(
        "onts",
        sa.Column("to_charge", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    # what was still out stays on the list
    op.execute(
        "UPDATE mod_pon.onts SET due_back_since = service_ended_at, "
        "due_back_from = service_subject_ref WHERE service_ended_at IS NOT NULL"
    )


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("onts", name, schema=_SCHEMA)
