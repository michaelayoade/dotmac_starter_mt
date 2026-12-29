"""A payment reference keeps who gave it and whom to ask.

Revision ID: pm_0017_reference_connection
Revises: pm_0016_payment_choices

Three columns, empty on rows that are there. Such a reference is asked only
once a connection of the same account is chosen for asking, and no row says who
gave it, so none is asked by itself: a person ends it. Nothing here is live.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0017_reference_connection"
down_revision = "pm_0016_payment_choices"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_references"


def upgrade() -> None:
    for column in (
        sa.Column("issued_by_connection_id", sa.Uuid()),
        sa.Column("connection_id", sa.Uuid()),
        sa.Column("live", sa.Boolean()),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)


def downgrade() -> None:
    for name in ("live", "connection_id", "issued_by_connection_id"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
