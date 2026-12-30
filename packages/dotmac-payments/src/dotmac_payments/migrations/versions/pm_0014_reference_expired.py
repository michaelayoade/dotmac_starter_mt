"""A payment reference may have expired, and may have been got outside, with
nothing sent for it.

Revision ID: pm_0014_reference_expired
Revises: pm_0013_service_types
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0014_reference_expired"
down_revision = "pm_0013_service_types"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_references"
_CHECK = "ck_payment_references_status"
_NUMBER = "uq_payment_references_number"


def _states(*names: str) -> str:
    return "status IN (" + ",".join(f"'{name}'" for name in names) + ")"


def upgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        _states("waiting", "paid", "cancelled", "expired", "failed"),
        schema=_SCHEMA,
    )
    op.alter_column(_TABLE, "delivery_id", nullable=True, schema=_SCHEMA)
    # Fails where one number stands twice: a person says which one is right.
    op.create_index(
        _NUMBER,
        _TABLE,
        ["tenant_id", "number"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("number IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(_NUMBER, table_name=_TABLE, schema=_SCHEMA)
    # Fails where one has expired or was got outside: nothing is rewritten.
    op.alter_column(_TABLE, "delivery_id", nullable=False, schema=_SCHEMA)
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        _states("waiting", "paid", "cancelled", "failed"),
        schema=_SCHEMA,
    )
