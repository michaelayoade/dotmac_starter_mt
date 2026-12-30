"""Stock movements with lines, units, places, posting accounts; item and
warehouse additions; below zero only where a warehouse allows it.

Revision ID: iv_0004_stock_movements
Revises: iv_0003_item_categories
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0004_stock_movements"
down_revision = "iv_0003_item_categories"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_QTY = sa.Numeric(20, 6)

#: (table, constraint, rule before, rule after)
_CHECKS = (
    (
        "stock_balances",
        "ck_inventory_stock_on_hand_nonnegative",
        "quantity_on_hand >= 0",
    ),
    (
        "stock_balances",
        "ck_inventory_stock_reserved_lte_on_hand",
        "quantity_reserved <= quantity_on_hand",
    ),
    ("stock_balances", "ck_inventory_stock_value_nonnegative", "total_value >= 0"),
    (
        "stock_movements",
        "ck_inventory_movement_after_nonnegative",
        "quantity_after >= 0",
    ),
    (
        "stock_movements",
        "ck_inventory_movement_value_after_nonnegative",
        "value_after >= 0",
    ),
)


def _flag(name: str, default: bool) -> sa.Column[Any]:
    return sa.Column(
        name,
        sa.Boolean(),
        nullable=False,
        server_default=sa.true() if default else sa.false(),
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


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    for column in (
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("item_type", sa.String(16), nullable=False, server_default="stock"),
        _flag("is_purchased", True),
        _flag("is_sold", True),
        sa.Column("reorder_at", _QTY, nullable=True),
        sa.Column("lowest_stock", _QTY, nullable=True),
        sa.Column("stock_account", sa.String(36), nullable=True),
        sa.Column("cost_account", sa.String(36), nullable=True),
    ):
        op.add_column("items", column, schema=_S)
    op.create_foreign_key(
        "fk_inventory_items_category",
        "items",
        "item_categories",
        ["tenant_id", "category_id"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.add_column("warehouses", _flag("allow_negative", False), schema=_S)
    op.add_column("stock_balances", _flag("negative_allowed", False), schema=_S)
    op.add_column("stock_movements", _flag("negative_allowed", False), schema=_S)
    op.add_column(
        "stock_movements",
        sa.Column("reversal_of", sa.Uuid(), nullable=True),
        schema=_S,
    )
    op.add_column(
        "stock_movements", sa.Column("note", sa.Text(), nullable=True), schema=_S
    )
    op.create_index(
        "uq_inventory_movement_reversal",
        "stock_movements",
        ["tenant_id", "reversal_of"],
        unique=True,
        postgresql_where=sa.text("reversal_of IS NOT NULL"),
        schema=_S,
    )
    for table, name, rule in _CHECKS:
        op.drop_constraint(name, table, schema=_S, type_="check")
        op.create_check_constraint(
            name, table, f"{rule} OR negative_allowed", schema=_S
        )

    _record(
        "stock_units",
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        _flag("active", True),
        sa.UniqueConstraint("tenant_id", "code", name="uq_stock_units_code"),
    )
    _record(
        "warehouse_places",
        sa.Column("warehouse", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("zone", sa.String(80), nullable=True),
        _flag("no_picking", False),
        _flag("active", True),
        sa.UniqueConstraint(
            "tenant_id", "warehouse", "code", name="uq_warehouse_places_code"
        ),
    )
    _link("warehouse_places", "warehouse", "warehouses")
    _record(
        "stock_posting_accounts",
        sa.Column("name", sa.String(80), nullable=False),
        _flag("books", True),
        sa.Column("stock_account", sa.String(36), nullable=True),
        sa.Column("cost_account", sa.String(36), nullable=True),
        sa.Column("intake_account", sa.String(36), nullable=True),
        sa.Column("adjustment_account", sa.String(36), nullable=True),
        sa.Column("difference_account", sa.String(36), nullable=True),
        sa.UniqueConstraint("tenant_id", name="uq_stock_posting_accounts_company"),
    )
    _record(
        "stock_documents",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("movement", sa.String(10), nullable=False),
        sa.Column("happened_on", sa.Date(), nullable=False),
        sa.Column("from_warehouse", sa.Uuid(), nullable=True),
        sa.Column("to_warehouse", sa.Uuid(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("reference", sa.String(120), nullable=True),
        sa.Column("caused_by_kind", sa.String(60), nullable=True),
        sa.Column("caused_by", sa.String(36), nullable=True),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "movement IN ('receipt', 'issue', 'transfer', 'count', 'correction')",
            name="ck_stock_documents_movement",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'booked', 'cancelled', 'reversed')",
            name="ck_stock_documents_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_stock_documents_number"),
    )
    _link("stock_documents", "from_warehouse", "warehouses")
    _link("stock_documents", "to_warehouse", "warehouses")
    op.create_index(
        "uq_stock_documents_cause",
        "stock_documents",
        ["tenant_id", "caused_by_kind", "caused_by"],
        unique=True,
        postgresql_where=sa.text(
            "caused_by IS NOT NULL AND status IN ('draft', 'booked')"
        ),
        schema=_S,
    )
    _record(
        "stock_document_lines",
        sa.Column("document", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("item", sa.Uuid(), nullable=False),
        sa.Column("quantity", _QTY, nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("unit_cost", _QTY, nullable=True),
        sa.Column("lot", sa.Uuid(), nullable=True),
        sa.Column("lot_code", sa.String(100), nullable=True),
        sa.Column("serial", sa.Uuid(), nullable=True),
        sa.Column("serial_numbers", sa.Text(), nullable=True),
        sa.Column("place", sa.Uuid(), nullable=True),
        sa.Column("reservation", sa.String(36), nullable=True),
        sa.Column("cause_line", sa.String(36), nullable=True),
        sa.Column("expected", _QTY, nullable=True),
        sa.Column("value", _QTY, nullable=True),
        sa.Column("booked_value", _QTY, nullable=True),
        sa.Column("difference", _QTY, nullable=True),
        sa.Column("remainder", _QTY, nullable=True),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$'",
            name="ck_stock_document_lines_currency_code",
        ),
        sa.CheckConstraint(
            "unit_cost IS NULL OR currency_code IS NOT NULL",
            name="ck_stock_document_lines_unit_cost",
        ),
        sa.UniqueConstraint(
            "tenant_id", "document", "line", name="uq_stock_document_lines_line"
        ),
    )
    _link("stock_document_lines", "document", "stock_documents")
    _link("stock_document_lines", "item", "items")
    _link("stock_document_lines", "place", "warehouse_places")
    _link("stock_document_lines", "lot", "lots")
    _link("stock_document_lines", "serial", "serials")


def downgrade() -> None:
    for table in (
        "stock_document_lines",
        "stock_documents",
        "stock_posting_accounts",
        "warehouse_places",
        "stock_units",
    ):
        op.drop_table(table, schema=_S)
    for table, name, rule in _CHECKS:
        op.drop_constraint(name, table, schema=_S, type_="check")
        op.create_check_constraint(name, table, rule, schema=_S)
    op.drop_index("uq_inventory_movement_reversal", "stock_movements", schema=_S)
    op.drop_column("stock_movements", "reversal_of", schema=_S)
    op.drop_column("stock_movements", "note", schema=_S)
    op.drop_column("stock_movements", "negative_allowed", schema=_S)
    op.drop_column("stock_balances", "negative_allowed", schema=_S)
    op.drop_column("warehouses", "allow_negative", schema=_S)
    op.drop_constraint(
        "fk_inventory_items_category", "items", schema=_S, type_="foreignkey"
    )
    for name in (
        "category_id",
        "item_type",
        "is_purchased",
        "is_sold",
        "reorder_at",
        "lowest_stock",
        "stock_account",
        "cost_account",
    ):
        op.drop_column("items", name, schema=_S)
