"""A contractor hands in their own invoice or asks an advance: what it is, its
order, who made it and who sees it; an offer may become an advance.

Revision ID: pa_0031_contractor_own
Revises: pa_0030_contractor_invoices
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0031_contractor_own"
down_revision = "pa_0030_contractor_invoices"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_INVOICES = "contractor_invoices"
_WHAT = "what IN ('invoice', 'advance')"
_FIGURE = sa.Numeric(20, 6)
#: What finance says is left of a paid advance, on both sides.
_AHEAD = ("contractor_invoices", "invoice_answer_shares")


def _flag(name: str) -> sa.Column[bool]:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())


def _what() -> sa.Column[str]:
    return sa.Column("what", sa.String(7), nullable=False, server_default="invoice")


def _numbers(*columns: str) -> None:
    op.create_index(
        "uq_contractor_invoices_number",
        _INVOICES,
        ["tenant_id", *columns],
        unique=True,
        schema=_S,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )


def _checked(table: str, name: str, said: str) -> None:
    op.drop_constraint(name, table, schema=_S, type_="check")
    op.create_check_constraint(name, table, said, schema=_S)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for column in (
        _what(),
        sa.Column("purchase_order_id", sa.Uuid()),
        _flag("from_portal"),
        _flag("contractor_sees"),
        sa.Column("sent_back_why", sa.String(300)),
        _flag("said_here"),
    ):
        op.add_column(_INVOICES, column, schema=_S)
    op.create_check_constraint(
        "ck_contractor_invoices_what", _INVOICES, _WHAT, schema=_S
    )
    _checked(
        _INVOICES,
        "ck_contractor_invoices_status",
        "status IN ('draft', 'handed_in', 'approved', 'cancelled')",
    )
    op.create_index(
        "ix_contractor_invoices_order",
        _INVOICES,
        ["tenant_id", "purchase_order_id"],
        schema=_S,
    )
    op.drop_index("uq_contractor_invoices_number", _INVOICES, schema=_S)
    _numbers("supplier", "what", "number_key")
    for column in (
        _what(),
        sa.Column("advance_id", sa.Uuid()),
        sa.Column("advance_number", sa.String(60)),
    ):
        op.add_column("invoice_offers", column, schema=_S)
    op.create_check_constraint(
        "ck_invoice_offers_what", "invoice_offers", _WHAT, schema=_S
    )
    _checked(
        "invoice_offers",
        "ck_invoice_offers_standing",
        "standing IN ('waiting', 'on_bill', 'advance', 'refused')",
    )
    op.add_column("contractor_invoice_shares", _what(), schema=_S)
    for table in _AHEAD:
        op.add_column(table, sa.Column("ahead_left", _FIGURE), schema=_S)
    op.add_column("contractor_work", _flag("rest_here"), schema=_S)


def downgrade() -> None:
    op.drop_column("contractor_work", "rest_here", schema=_S)
    for table in _AHEAD:
        op.drop_column(table, "ahead_left", schema=_S)
    op.drop_column("contractor_invoice_shares", "what", schema=_S)
    _checked(
        "invoice_offers",
        "ck_invoice_offers_standing",
        "standing IN ('waiting', 'on_bill', 'refused')",
    )
    op.drop_constraint(
        "ck_invoice_offers_what", "invoice_offers", schema=_S, type_="check"
    )
    for name in ("advance_number", "advance_id", "what"):
        op.drop_column("invoice_offers", name, schema=_S)
    op.drop_index("uq_contractor_invoices_number", _INVOICES, schema=_S)
    _numbers("supplier", "number_key")
    op.drop_index("ix_contractor_invoices_order", _INVOICES, schema=_S)
    _checked(
        _INVOICES,
        "ck_contractor_invoices_status",
        "status IN ('draft', 'approved', 'cancelled')",
    )
    op.drop_constraint(
        "ck_contractor_invoices_what", _INVOICES, schema=_S, type_="check"
    )
    for name in (
        "said_here",
        "sent_back_why",
        "contractor_sees",
        "from_portal",
        "purchase_order_id",
        "what",
    ):
        op.drop_column(_INVOICES, name, schema=_S)
