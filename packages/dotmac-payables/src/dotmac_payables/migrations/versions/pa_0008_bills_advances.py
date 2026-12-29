"""Bills typed on a page, supplier bank accounts and advances; what a bill
line bills, one supplier number however typed, and the account fixed at approval.

Revision ID: pa_0008_bills_advances
Revises: pa_0007_separation_policy
Create Date: 2026-12-26

``document_key`` is left empty on earlier invoices: their exact number stays
unique by the earlier rule.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0008_bills_advances"
down_revision = "pa_0007_separation_policy"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)
_NEW = (
    "supplier_payment_sheet_lines",
    "supplier_payment_sheets",
    "supplier_advance_uses",
    "supplier_advances",
    "supplier_bill_lines",
    "supplier_bills",
    "supplier_bank_accounts",
)


def _record(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        *parts,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        schema=_S,
    )
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def _link(table: str, column: str, target: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_{column}",
        table,
        target,
        ["tenant_id", column],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{table}_{column}", table, ["tenant_id", column], schema=_S)


def _status(name: str, *values: str) -> tuple[Any, ...]:
    listed = ", ".join(f"'{value}'" for value in values)
    return (
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(f"status IN ({listed})", name=f"ck_{name}_status"),
    )


def _supplier(table: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_supplier",
        table,
        "parties",
        ["tenant_id", "supplier"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{table}_supplier", table, ["tenant_id", "supplier"], schema=_S)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "supplier_invoices",
        sa.Column("document_key", sa.String(120), nullable=True),
        schema=_S,
    )
    op.add_column(
        "supplier_invoices",
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        schema=_S,
    )
    op.drop_constraint(
        "uq_supplier_invoices_supplier_document",
        "supplier_invoices",
        schema=_S,
        type_="unique",
    )
    for name, column in (
        ("uq_supplier_invoices_supplier_document", "supplier_document_number"),
        ("uq_supplier_invoices_document_key", "document_key"),
    ):
        op.create_index(
            name,
            "supplier_invoices",
            ["tenant_id", "supplier_ref", column],
            unique=True,
            postgresql_where=sa.text("status <> 'VOID' AND reversed_at IS NULL"),
            schema=_S,
        )
    for column in ("order_id", "order_line_id", "receipt_id"):
        op.add_column(
            "supplier_invoice_lines",
            sa.Column(column, sa.Uuid(), nullable=True),
            schema=_S,
        )
    op.add_column(
        "supplier_payments",
        sa.Column("supplier_bank_account_id", sa.Uuid(), nullable=True),
        schema=_S,
    )
    op.add_column(
        "supplier_payments",
        sa.Column("supplier_bank_number_changed_at", sa.DateTime(timezone=True)),
        schema=_S,
    )
    _record(
        "supplier_bank_accounts",
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("account_name", sa.String(160), nullable=False),
        sa.Column("bank_code", sa.String(20), nullable=False),
        sa.Column("number_secret_sealed", sa.Text(), nullable=True),
        sa.Column("number_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    _supplier("supplier_bank_accounts")
    op.create_index(
        "uq_supplier_bank_accounts_active",
        "supplier_bank_accounts",
        ["tenant_id", "supplier"],
        unique=True,
        postgresql_where=sa.text("active"),
        schema=_S,
    )
    _record(
        "supplier_bills",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("supplier_number", sa.String(120), nullable=False),
        sa.Column("billed_on", sa.Date(), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("rate", _FIGURE, nullable=True),
        sa.Column("liability_account", sa.String(36), nullable=False),
        sa.Column("explanation", sa.String(500), nullable=True),
        sa.Column("approval_run", sa.String(36), nullable=True),
        *_status(
            "supplier_bills", "draft", "waiting", "booked", "cancelled", "reversed"
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_supplier_bills_number"),
    )
    _supplier("supplier_bills")
    _record(
        "supplier_bill_lines",
        sa.Column("bill", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("billed", _FIGURE, nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("unit_price", _FIGURE, nullable=False),
        sa.Column("tax", _FIGURE, nullable=True),
        sa.Column("expense_account", sa.String(36), nullable=False),
        sa.Column("tax_account", sa.String(36), nullable=True),
        sa.Column("order_line", sa.String(36), nullable=True),
        sa.Column("receipt", sa.String(36), nullable=True),
        sa.CheckConstraint("billed >= 0", name="ck_supplier_bill_lines_billed"),
        sa.UniqueConstraint(
            "tenant_id", "bill", "line", name="uq_supplier_bill_lines_line"
        ),
    )
    _link("supplier_bill_lines", "bill", "supplier_bills")
    _record(
        "supplier_payment_sheets",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("value_date", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("paid_from_account", sa.String(36), nullable=False),
        sa.Column("paid_from", sa.String(120), nullable=False),
        sa.Column("reference", sa.String(120), nullable=True),
        sa.Column("payment", sa.String(36), nullable=True),
        sa.Column("paid_by", sa.String(8), nullable=True),
        *_status(
            "supplier_payment_sheets",
            "draft",
            "approved",
            "paid",
            "cancelled",
            "reversed",
        ),
        sa.UniqueConstraint(
            "tenant_id", "number", name="uq_supplier_payment_sheets_number"
        ),
    )
    _supplier("supplier_payment_sheets")
    _record(
        "supplier_payment_sheet_lines",
        sa.Column("sheet", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("bill", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("pay", _FIGURE, nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "sheet", "line", name="uq_supplier_payment_sheet_lines_line"
        ),
    )
    _link("supplier_payment_sheet_lines", "sheet", "supplier_payment_sheets")
    _link("supplier_payment_sheet_lines", "bill", "supplier_bills")
    _record(
        "supplier_advances",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("paid", _FIGURE, nullable=False),
        sa.Column("used", _FIGURE, nullable=True),
        sa.Column("purchase_order", sa.String(36), nullable=True),
        sa.Column("paid_from_account", sa.String(36), nullable=False),
        sa.Column("advance_account", sa.String(36), nullable=False),
        sa.Column("reference", sa.String(120), nullable=True),
        *_status("supplier_advances", "draft", "paid", "cancelled", "reversed"),
        sa.CheckConstraint(
            "used >= 0 AND used <= paid", name="ck_supplier_advances_used"
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_supplier_advances_number"),
    )
    _supplier("supplier_advances")
    _record(
        "supplier_advance_uses",
        sa.Column("advance", sa.Uuid(), nullable=False),
        sa.Column("obligation", sa.String(36), nullable=False),
        sa.Column("used_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("taken", _FIGURE, nullable=False),
        *_status("supplier_advance_uses", "draft", "applied", "cancelled", "reversed"),
        sa.CheckConstraint("taken > 0", name="ck_supplier_advance_uses_taken"),
    )
    _link("supplier_advance_uses", "advance", "supplier_advances")


def downgrade() -> None:
    bind = op.get_bind()
    for table in _NEW:
        held = sa.select(sa.literal(1)).select_from(sa.table(table, schema=_S))
        if bind.scalar(held.limit(1)):
            raise RuntimeError(f"{table} holds records: nothing is taken away")
    for table in _NEW:
        op.drop_table(table, schema=_S)
    op.drop_column("supplier_payments", "supplier_bank_number_changed_at", schema=_S)
    op.drop_column("supplier_payments", "supplier_bank_account_id", schema=_S)
    for column in ("receipt_id", "order_line_id", "order_id"):
        op.drop_column("supplier_invoice_lines", column, schema=_S)
    # refuses by itself when two bills now share a number
    op.drop_index(
        "uq_supplier_invoices_supplier_document", "supplier_invoices", schema=_S
    )
    op.create_unique_constraint(
        "uq_supplier_invoices_supplier_document",
        "supplier_invoices",
        ["tenant_id", "supplier_ref", "supplier_document_number"],
        schema=_S,
    )
    op.drop_column("supplier_invoices", "reversed_at", schema=_S)
    op.drop_index("uq_supplier_invoices_document_key", "supplier_invoices", schema=_S)
    op.drop_column("supplier_invoices", "document_key", schema=_S)
