"""A dimension may follow another module's records.

Revision ID: ac_0012_followed_dimensions
Revises: ac_0011_unsettled_payments
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0012_followed_dimensions"
down_revision = "ac_0011_unsettled_payments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def upgrade() -> None:
    op.add_column(
        "accounting_dimensions",
        sa.Column("record_kind", sa.String(120), nullable=False, server_default=""),
        schema=_SCHEMA,
    )
    op.add_column(
        "accounting_dimension_values",
        sa.Column("record_id", sa.Uuid()),
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_accounting_dimension_values_record",
        "accounting_dimension_values",
        ["tenant_id", "dimension_id", "record_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_accounting_dimension_values_record",
        "accounting_dimension_values",
        schema=_SCHEMA,
    )
    op.drop_column("accounting_dimension_values", "record_id", schema=_SCHEMA)
    op.drop_column("accounting_dimensions", "record_kind", schema=_SCHEMA)
