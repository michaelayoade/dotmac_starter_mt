"""A bill line says its tax code; the booked line keeps what of it is claimed.

Revision ID: pa_0016_tax_on_bills
Revises: pa_0015_order_prices
Create Date: 2026-12-27

Lines already booked keep nothing: all their tax stayed on the tax account and
none of it is in the register.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0016_tax_on_bills"
down_revision = "pa_0015_order_prices"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_BOOKED = ("supplier_invoice_lines", "credit_note_lines")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    bill = "supplier_bill_lines"
    op.add_column(bill, sa.Column("tax_code", sa.Uuid()), schema=_S)
    op.add_column(bill, sa.Column("tax_code_name", sa.String(200)), schema=_S)
    op.add_column(
        bill,
        sa.Column(
            "tax_not_deductible",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_S,
    )
    op.add_column(
        "supplier_invoice_lines", sa.Column("tax_code_id", sa.Uuid()), schema=_S
    )
    for table in _BOOKED:
        op.add_column(table, sa.Column("deductible_tax", sa.Numeric(20, 6)), schema=_S)
        op.create_check_constraint(
            f"ck_{table}_deductible",
            table,
            "deductible_tax IS NULL OR "
            "(deductible_tax >= 0 AND deductible_tax <= tax_amount)",
            schema=_S,
        )


def downgrade() -> None:
    for table in _BOOKED:
        op.drop_constraint(f"ck_{table}_deductible", table, schema=_S)
        op.drop_column(table, "deductible_tax", schema=_S)
    op.drop_column("supplier_invoice_lines", "tax_code_id", schema=_S)
    for column in ("tax_not_deductible", "tax_code_name", "tax_code"):
        op.drop_column("supplier_bill_lines", column, schema=_S)
