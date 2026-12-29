"""Goods receipts, change orders and returns with lines; an order names its
supplier as a party, may stand without a source and may be received above the
ordered quantity (how far is a setting).

Revision ID: pc_0002_goods_receipts
Revises: pc_0001_procurement
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0002_goods_receipts"
down_revision = "pc_0001_procurement"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_QTY = sa.Numeric(20, 6)
_SOURCE = "source_requisition_id IS NOT NULL OR source_evaluation_id IS NOT NULL"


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


#: An approved change order is the one thing that writes an order that left
#: draft: its command names the order for its own transaction.
_CHANGEABLE = (
    """
        CREATE OR REPLACE FUNCTION mod_procurement.protect_purchase_order_snapshot()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP <> 'DELETE' AND current_setting(
             'dotmac.purchase_order_change', true) = NEW.id::text
             AND EXISTS (
               SELECT 1 FROM mod_procurement.purchase_order_changes c
               WHERE c.tenant_id = NEW.tenant_id AND c.purchase_order = NEW.id
                 AND c.status IN ('waiting', 'approved')
             )
          THEN
            RETURN NEW;
          END IF;
          IF TG_OP = 'DELETE' THEN
            IF OLD.status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order is immutable';
            END IF;
            RETURN OLD;
          END IF;
          IF OLD.status <> 'draft' AND (
             NEW.id IS DISTINCT FROM OLD.id OR
             NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_number IS DISTINCT FROM OLD.order_number OR
             NEW.supplier_ref IS DISTINCT FROM OLD.supplier_ref OR
             NEW.ordered_on IS DISTINCT FROM OLD.ordered_on OR
             NEW.expected_delivery_date IS DISTINCT FROM OLD.expected_delivery_date OR
             NEW.currency_code IS DISTINCT FROM OLD.currency_code OR
             NEW.subtotal IS DISTINCT FROM OLD.subtotal OR
             NEW.tax_amount IS DISTINCT FROM OLD.tax_amount OR
             NEW.total_amount IS DISTINCT FROM OLD.total_amount OR
             NEW.source_requisition_id IS DISTINCT FROM OLD.source_requisition_id OR
             NEW.source_evaluation_id IS DISTINCT FROM OLD.source_evaluation_id OR
             NEW.created_by_ref IS DISTINCT FROM OLD.created_by_ref OR
             NEW.ship_to_ref IS DISTINCT FROM OLD.ship_to_ref OR
             NEW.terms IS DISTINCT FROM OLD.terms OR
             NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR
             NEW.submitted_at IS DISTINCT FROM OLD.submitted_at OR
             NEW.created_at IS DISTINCT FROM OLD.created_at
          ) THEN
            RAISE EXCEPTION 'submitted purchase order is immutable';
          END IF;
          RETURN NEW;
        END;
        $$;
    """,
    """
        CREATE OR REPLACE FUNCTION mod_procurement.protect_purchase_order_line()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          old_parent_status text;
          new_parent_status text;
        BEGIN
          IF TG_OP <> 'DELETE' AND current_setting(
             'dotmac.purchase_order_change', true) = NEW.order_id::text
             AND EXISTS (
               SELECT 1 FROM mod_procurement.purchase_order_changes c
               WHERE c.tenant_id = NEW.tenant_id AND c.purchase_order = NEW.order_id
                 AND c.status IN ('waiting', 'approved')
             )
          THEN
            RETURN NEW;
          END IF;
          IF TG_OP = 'DELETE' THEN
            SELECT status INTO old_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = OLD.tenant_id AND id = OLD.order_id;
            IF old_parent_status IS NOT NULL AND old_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
            RETURN OLD;
          END IF;
          IF TG_OP = 'INSERT' THEN
            SELECT status INTO new_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = NEW.tenant_id AND id = NEW.order_id;
            IF new_parent_status IS NOT NULL AND new_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
            RETURN NEW;
          END IF;
          SELECT status INTO old_parent_status FROM mod_procurement.purchase_orders
          WHERE tenant_id = OLD.tenant_id AND id = OLD.order_id;
          IF old_parent_status IS NOT NULL AND old_parent_status <> 'draft' AND (
             NEW.id IS DISTINCT FROM OLD.id OR
             NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_id IS DISTINCT FROM OLD.order_id OR
             NEW.line_number IS DISTINCT FROM OLD.line_number OR
             NEW.description IS DISTINCT FROM OLD.description OR
             NEW.quantity_ordered IS DISTINCT FROM OLD.quantity_ordered OR
             NEW.unit IS DISTINCT FROM OLD.unit OR
             NEW.unit_price IS DISTINCT FROM OLD.unit_price OR
             NEW.line_amount IS DISTINCT FROM OLD.line_amount OR
             NEW.tax_amount IS DISTINCT FROM OLD.tax_amount OR
             NEW.item_ref IS DISTINCT FROM OLD.item_ref OR
             NEW.item_id IS DISTINCT FROM OLD.item_id OR
             NEW.expense_ref IS DISTINCT FROM OLD.expense_ref OR
             NEW.asset_ref IS DISTINCT FROM OLD.asset_ref OR
             NEW.cost_center_ref IS DISTINCT FROM OLD.cost_center_ref OR
             NEW.subject_ref IS DISTINCT FROM OLD.subject_ref OR
             NEW.expected_delivery_date IS DISTINCT FROM OLD.expected_delivery_date
          ) THEN
            RAISE EXCEPTION 'submitted purchase order lines are immutable';
          END IF;
          IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_id IS DISTINCT FROM OLD.order_id
          THEN
            SELECT status INTO new_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = NEW.tenant_id AND id = NEW.order_id;
            IF new_parent_status IS NOT NULL AND new_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
          END IF;
          RETURN NEW;
        END;
        $$;
    """,
)
#: The guards as released, for the way down.
_AS_RELEASED = (
    """
        CREATE OR REPLACE FUNCTION mod_procurement.protect_purchase_order_snapshot()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            IF OLD.status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order is immutable';
            END IF;
            RETURN OLD;
          END IF;
          IF OLD.status <> 'draft' AND (
             NEW.id IS DISTINCT FROM OLD.id OR
             NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_number IS DISTINCT FROM OLD.order_number OR
             NEW.supplier_ref IS DISTINCT FROM OLD.supplier_ref OR
             NEW.ordered_on IS DISTINCT FROM OLD.ordered_on OR
             NEW.expected_delivery_date IS DISTINCT FROM OLD.expected_delivery_date OR
             NEW.currency_code IS DISTINCT FROM OLD.currency_code OR
             NEW.subtotal IS DISTINCT FROM OLD.subtotal OR
             NEW.tax_amount IS DISTINCT FROM OLD.tax_amount OR
             NEW.total_amount IS DISTINCT FROM OLD.total_amount OR
             NEW.source_requisition_id IS DISTINCT FROM OLD.source_requisition_id OR
             NEW.source_evaluation_id IS DISTINCT FROM OLD.source_evaluation_id OR
             NEW.created_by_ref IS DISTINCT FROM OLD.created_by_ref OR
             NEW.ship_to_ref IS DISTINCT FROM OLD.ship_to_ref OR
             NEW.terms IS DISTINCT FROM OLD.terms OR
             NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR
             NEW.submitted_at IS DISTINCT FROM OLD.submitted_at OR
             NEW.created_at IS DISTINCT FROM OLD.created_at
          ) THEN
            RAISE EXCEPTION 'submitted purchase order is immutable';
          END IF;
          RETURN NEW;
        END;
        $$;
    """,
    """
        CREATE OR REPLACE FUNCTION mod_procurement.protect_purchase_order_line()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          old_parent_status text;
          new_parent_status text;
        BEGIN
          IF TG_OP = 'DELETE' THEN
            SELECT status INTO old_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = OLD.tenant_id AND id = OLD.order_id;
            IF old_parent_status IS NOT NULL AND old_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
            RETURN OLD;
          END IF;
          IF TG_OP = 'INSERT' THEN
            SELECT status INTO new_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = NEW.tenant_id AND id = NEW.order_id;
            IF new_parent_status IS NOT NULL AND new_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
            RETURN NEW;
          END IF;
          SELECT status INTO old_parent_status FROM mod_procurement.purchase_orders
          WHERE tenant_id = OLD.tenant_id AND id = OLD.order_id;
          IF old_parent_status IS NOT NULL AND old_parent_status <> 'draft' AND (
             NEW.id IS DISTINCT FROM OLD.id OR
             NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_id IS DISTINCT FROM OLD.order_id OR
             NEW.line_number IS DISTINCT FROM OLD.line_number OR
             NEW.description IS DISTINCT FROM OLD.description OR
             NEW.quantity_ordered IS DISTINCT FROM OLD.quantity_ordered OR
             NEW.unit IS DISTINCT FROM OLD.unit OR
             NEW.unit_price IS DISTINCT FROM OLD.unit_price OR
             NEW.line_amount IS DISTINCT FROM OLD.line_amount OR
             NEW.tax_amount IS DISTINCT FROM OLD.tax_amount OR
             NEW.item_ref IS DISTINCT FROM OLD.item_ref OR
             NEW.expense_ref IS DISTINCT FROM OLD.expense_ref OR
             NEW.asset_ref IS DISTINCT FROM OLD.asset_ref OR
             NEW.cost_center_ref IS DISTINCT FROM OLD.cost_center_ref OR
             NEW.subject_ref IS DISTINCT FROM OLD.subject_ref OR
             NEW.expected_delivery_date IS DISTINCT FROM OLD.expected_delivery_date
          ) THEN
            RAISE EXCEPTION 'submitted purchase order lines are immutable';
          END IF;
          IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_id IS DISTINCT FROM OLD.order_id
          THEN
            SELECT status INTO new_parent_status FROM mod_procurement.purchase_orders
            WHERE tenant_id = NEW.tenant_id AND id = NEW.order_id;
            IF new_parent_status IS NOT NULL AND new_parent_status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order lines are immutable';
            END IF;
          END IF;
          RETURN NEW;
        END;
        $$;
    """,
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    # stock is optional: the ids of its records have no key
    for table in ("purchase_requisition_lines", "purchase_order_lines"):
        op.add_column(table, sa.Column("item_id", sa.Uuid()), schema=_S)
    op.add_column(
        "purchase_orders",
        sa.Column("supplier_party_id", sa.Uuid(), nullable=True),
        schema=_S,
    )
    op.add_column(
        "purchase_orders",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        schema=_S,
    )
    op.create_foreign_key(
        "fk_purchase_orders_supplier_party",
        "purchase_orders",
        "parties",
        ["tenant_id", "supplier_party_id"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        "ck_purchase_orders_source_required",
        "purchase_orders",
        schema=_S,
        type_="check",
    )
    op.drop_constraint(
        "ck_purchase_order_lines_received",
        "purchase_order_lines",
        schema=_S,
        type_="check",
    )
    op.create_check_constraint(
        "ck_purchase_order_lines_received",
        "purchase_order_lines",
        "quantity_received >= 0",
        schema=_S,
    )
    op.drop_constraint(
        "ck_purchase_order_lines_quantity",
        "purchase_order_lines",
        schema=_S,
        type_="check",
    )
    op.create_check_constraint(
        "ck_purchase_order_lines_quantity",
        "purchase_order_lines",
        "quantity_ordered >= 0",
        schema=_S,
    )
    _record(
        "goods_receipts",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("purchase_order", sa.Uuid(), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("warehouse", sa.String(160), nullable=True),
        sa.Column("warehouse_id", sa.Uuid(), nullable=True),
        sa.Column("delivery_note", sa.String(120), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "status IN ('draft', 'accepted', 'cancelled', 'reversed')",
            name="ck_goods_receipts_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_goods_receipts_number"),
    )
    _link("goods_receipts", "purchase_order", "purchase_orders")
    _record(
        "goods_receipt_lines",
        sa.Column("receipt", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("order_line", sa.Uuid(), nullable=False),
        sa.Column("received", _QTY, nullable=False),
        sa.Column("refused", _QTY, nullable=True),
        sa.Column("why", sa.String(500), nullable=True),
        sa.Column("lot_code", sa.String(100), nullable=True),
        sa.Column("serial_numbers", sa.Text(), nullable=True),
        sa.CheckConstraint("received >= 0", name="ck_goods_receipt_lines_received"),
        sa.CheckConstraint("refused >= 0", name="ck_goods_receipt_lines_refused"),
        sa.UniqueConstraint(
            "tenant_id", "receipt", "line", name="uq_goods_receipt_lines_line"
        ),
    )
    _link("goods_receipt_lines", "receipt", "goods_receipts")
    _link("goods_receipt_lines", "order_line", "purchase_order_lines")
    _record(
        "purchase_order_changes",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("purchase_order", sa.Uuid(), nullable=False),
        sa.Column("explanation", sa.String(500), nullable=False),
        sa.Column("approval_run", sa.String(36), nullable=True),
        sa.Column("status", sa.String(8), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "status IN ('draft', 'waiting', 'approved', 'refused')",
            name="ck_purchase_order_changes_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_purchase_order_changes_no"),
    )
    _link("purchase_order_changes", "purchase_order", "purchase_orders")
    op.create_index(
        "uq_purchase_order_changes_open",
        "purchase_order_changes",
        ["tenant_id", "purchase_order"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'waiting')"),
        schema=_S,
    )
    _record(
        "purchase_order_change_lines",
        sa.Column("change_order", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("order_line", sa.Uuid(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("ordered", _QTY, nullable=False),
        sa.Column("unit", sa.String(40), nullable=True),
        sa.Column("unit_price", _QTY, nullable=False),
        sa.Column("tax", _QTY, nullable=True),
        sa.Column("item_ref", sa.String(255), nullable=True),
        sa.Column("item_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("ordered >= 0", name="ck_purchase_order_change_lines_q"),
        sa.CheckConstraint("unit_price >= 0", name="ck_purchase_order_change_lines_p"),
        sa.CheckConstraint("tax >= 0", name="ck_purchase_order_change_lines_t"),
        sa.UniqueConstraint(
            "tenant_id",
            "change_order",
            "line",
            name="uq_purchase_order_change_lines_line",
        ),
    )
    _link("purchase_order_change_lines", "change_order", "purchase_order_changes")
    _link("purchase_order_change_lines", "order_line", "purchase_order_lines")
    _record(
        "supplier_returns",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("receipt", sa.Uuid(), nullable=False),
        sa.Column("returned_on", sa.Date(), nullable=False),
        sa.Column("explanation", sa.String(500), nullable=False),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "status IN ('draft', 'sent', 'cancelled', 'reversed')",
            name="ck_supplier_returns_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_supplier_returns_number"),
    )
    _link("supplier_returns", "receipt", "goods_receipts")
    _record(
        "supplier_return_lines",
        sa.Column("supplier_return", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("receipt_line", sa.Uuid(), nullable=False),
        sa.Column("returned", _QTY, nullable=False),
        sa.Column("serial_numbers", sa.Text(), nullable=True),
        sa.Column("serial_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("returned >= 0", name="ck_supplier_return_lines_returned"),
        sa.UniqueConstraint(
            "tenant_id",
            "supplier_return",
            "line",
            name="uq_supplier_return_lines_line",
        ),
    )
    _link("supplier_return_lines", "supplier_return", "supplier_returns")
    _link("supplier_return_lines", "receipt_line", "goods_receipt_lines")
    _record(
        "supplier_stops",
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("why", sa.String(500), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_foreign_key(
        "fk_supplier_stops_supplier",
        "supplier_stops",
        "parties",
        ["tenant_id", "supplier"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    for statement in _CHANGEABLE:
        op.execute(statement)


def downgrade() -> None:
    for statement in _AS_RELEASED:
        op.execute(statement)
    op.drop_table("supplier_stops", schema=_S)
    for name in (
        "supplier_return_lines",
        "supplier_returns",
        "purchase_order_change_lines",
        "purchase_order_changes",
    ):
        op.drop_table(name, schema=_S)
    op.drop_constraint(
        "fk_purchase_orders_supplier_party",
        "purchase_orders",
        schema=_S,
        type_="foreignkey",
    )
    op.drop_column("purchase_orders", "supplier_party_id", schema=_S)
    op.drop_column("purchase_orders", "version", schema=_S)
    op.drop_table("goods_receipt_lines", schema=_S)
    op.drop_table("goods_receipts", schema=_S)
    op.drop_constraint(
        "ck_purchase_order_lines_quantity",
        "purchase_order_lines",
        schema=_S,
        type_="check",
    )
    op.create_check_constraint(
        "ck_purchase_order_lines_quantity",
        "purchase_order_lines",
        "quantity_ordered > 0",
        schema=_S,
    )
    op.drop_constraint(
        "ck_purchase_order_lines_received",
        "purchase_order_lines",
        schema=_S,
        type_="check",
    )
    op.create_check_constraint(
        "ck_purchase_order_lines_received",
        "purchase_order_lines",
        "quantity_received >= 0 AND quantity_received <= quantity_ordered",
        schema=_S,
    )
    op.create_check_constraint(
        "ck_purchase_orders_source_required",
        "purchase_orders",
        _SOURCE,
        schema=_S,
    )
    for table in ("purchase_requisition_lines", "purchase_order_lines"):
        op.drop_column(table, "item_id", schema=_S)
