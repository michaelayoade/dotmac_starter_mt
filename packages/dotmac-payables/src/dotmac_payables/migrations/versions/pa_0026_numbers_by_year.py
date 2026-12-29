"""A supplier who starts its numbers again each year: said per supplier, off at
the start. Its bills and credit notes are then once per number and year; every other supplier's
keep year 0, so nothing changes for them.

Revision ID: pa_0026_numbers_by_year
Revises: pa_0025_said_paid
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0026_numbers_by_year"
down_revision = "pa_0025_said_paid"
branch_labels = None
depends_on = None

_S = "mod_payables"
_WHERE = sa.text("status <> 'VOID' AND reversed_at IS NULL")
_INDEXES = (
    ("uq_supplier_invoices_supplier_document", "supplier_document_number"),
    ("uq_supplier_invoices_document_key", "document_key"),
)


def _indexes(*more: str) -> None:
    for name, column in _INDEXES:
        op.drop_index(name, "supplier_invoices", schema=_S)
        op.create_index(
            name,
            "supplier_invoices",
            ["tenant_id", "supplier_ref", column, *more],
            unique=True,
            schema=_S,
            postgresql_where=_WHERE,
        )


def _credit_rule(*more: str) -> None:
    name = "uq_credit_notes_supplier_document"
    op.drop_constraint(name, "credit_notes", schema=_S, type_="unique")
    op.create_unique_constraint(
        name,
        "credit_notes",
        ["tenant_id", "supplier_ref", "supplier_document_number", *more],
        schema=_S,
    )


def upgrade() -> None:
    op.add_column(
        "supplier_terms",
        sa.Column(
            "number_restarts_yearly",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_S,
    )
    op.add_column(
        "supplier_invoices",
        sa.Column("number_year", sa.Integer(), nullable=False, server_default="0"),
        schema=_S,
    )
    _indexes("number_year")
    op.add_column(
        "credit_notes",
        sa.Column("number_year", sa.Integer(), nullable=False, server_default="0"),
        schema=_S,
    )
    _credit_rule("number_year")


def downgrade() -> None:
    # refused by the database where two years already share a number
    _indexes()
    _credit_rule()
    op.drop_column("credit_notes", "number_year", schema=_S)
    op.drop_column("supplier_invoices", "number_year", schema=_S)
    op.drop_column("supplier_terms", "number_restarts_yearly", schema=_S)
