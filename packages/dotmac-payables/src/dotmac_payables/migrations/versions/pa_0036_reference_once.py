"""A bank reference is used once for each bank account, and once in the company
where the account is not known: kept as it is compared, on payments and advances.

What was paid before keeps no such key and is compared as it was: by the payment
code, on "Paid from" and the reference as typed.

Revision ID: pa_0036_reference_once
Revises: pa_0035_what_a_step_says
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0036_reference_once"
down_revision = "pa_0035_what_a_step_says"
branch_labels = None
depends_on = None

_S = "mod_payables"
_TABLES = ("supplier_payments", "supplier_advances")
_BEFORE = "uq_supplier_payments_bank_reference"


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("reference_key", sa.String(600)), schema=_S)
        op.create_unique_constraint(
            f"uq_{table}_reference_key",
            table,
            ["tenant_id", "reference_key"],
            schema=_S,
        )
    op.drop_constraint(_BEFORE, "supplier_payments", schema=_S, type_="unique")


def downgrade() -> None:
    # refused by the database where two bank accounts used one reference since
    op.create_unique_constraint(
        _BEFORE,
        "supplier_payments",
        ["tenant_id", "payer_instrument_ref", "bank_reference"],
        schema=_S,
    )
    for table in _TABLES:
        op.drop_constraint(
            f"uq_{table}_reference_key", table, schema=_S, type_="unique"
        )
        op.drop_column(table, "reference_key", schema=_S)
