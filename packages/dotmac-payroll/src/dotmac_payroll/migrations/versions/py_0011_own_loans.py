"""py_0011_own_loans: whose a loan is, as a person of the company, so that they
see it as their own.

Revision ID: py_0011_own_loans
Revises: py_0010_leave_paid
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0011_own_loans"
down_revision = "py_0010_leave_paid"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.add_column(
        "loans",
        sa.Column("borrower_party_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_loans_borrower",
        "loans",
        "parties",
        ["tenant_id", "borrower_party_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_loans_borrower",
        "loans",
        ["tenant_id", "borrower_party_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_loans_borrower", table_name="loans", schema=_SCHEMA)
    op.drop_constraint("fk_loans_borrower", "loans", schema=_SCHEMA, type_="foreignkey")
    op.drop_column("loans", "borrower_party_id", schema=_SCHEMA)
