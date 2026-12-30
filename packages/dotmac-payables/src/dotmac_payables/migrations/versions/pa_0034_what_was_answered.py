"""A payment keeps what the company had answered about withholding tax.

Payments made before this say nothing: one that is approved and not paid yet is
cancelled and prepared again.

Revision ID: pa_0034_what_was_answered
Revises: pa_0033_own_visit_copies
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0034_what_was_answered"
down_revision = "pa_0033_own_visit_copies"
branch_labels = None
depends_on = None

_S = "mod_payables"
_PAYMENTS = "supplier_payments"
_CHECK = "ck_supplier_payments_withholding"
_SAID = (
    "(withholding_answer IS NULL AND withholding_authority IS NULL"
    " AND withholding_base IS NULL)"
    " OR (withholding_answer IS NOT NULL AND ("
    "(withholding_answer = 'no' AND withholding_authority IS NULL"
    " AND withholding_base IS NULL AND wht_amount = 0)"
    " OR (withholding_answer = 'yes' AND withholding_authority IS NOT NULL"
    " AND withholding_base IS NOT NULL AND withholding_base >= 0)))"
)


def upgrade() -> None:
    for column in (
        sa.Column("withholding_answer", sa.String(8)),
        sa.Column("withholding_authority", sa.Uuid()),
        sa.Column("withholding_base", sa.Numeric(20, 6)),
    ):
        op.add_column(_PAYMENTS, column, schema=_S)
    op.create_check_constraint(_CHECK, _PAYMENTS, _SAID, schema=_S)


def downgrade() -> None:
    op.drop_constraint(_CHECK, _PAYMENTS, schema=_S, type_="check")
    for name in ("withholding_base", "withholding_authority", "withholding_answer"):
        op.drop_column(_PAYMENTS, name, schema=_S)
