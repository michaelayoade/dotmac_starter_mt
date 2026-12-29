"""pe_0009_payslip_address: which address a person's payslips go to, so that a
change is noticed, told to the old one and waits for the person.

Revision ID: pe_0009_payslip_address
Revises: pe_0008_dates_quiet
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0009_payslip_address"
down_revision = "pe_0008_dates_quiet"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    for name in (
        "payslip_address",
        "payslip_address_new",
        "payslip_address_answered",
    ):
        op.add_column("employees", sa.Column(name, sa.String(320)), schema=_SCHEMA)
    op.add_column(
        "employees",
        sa.Column("payslip_address_since", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in (
        "payslip_address_answered",
        "payslip_address_since",
        "payslip_address_new",
        "payslip_address",
    ):
        op.drop_column("employees", name, schema=_SCHEMA)
