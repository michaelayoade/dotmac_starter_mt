"""Stock levels, material requests and their lines.

Revision ID: iv_0005_levels_requests
Revises: iv_0004_stock_movements
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0005_levels_requests"
down_revision = "iv_0004_stock_movements"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_QTY = sa.Numeric(20, 6)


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
    _record(
        "stock_levels",
        sa.Column("item", sa.Uuid(), nullable=False),
        sa.Column("warehouse", sa.Uuid(), nullable=True),
        sa.Column("reorder_at", _QTY, nullable=False),
        sa.Column("low", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("low_since", sa.Date(), nullable=True),
    )
    _link("stock_levels", "item", "items")
    _link("stock_levels", "warehouse", "warehouses")
    op.create_index(
        "uq_stock_levels_warehouse",
        "stock_levels",
        ["tenant_id", "item", "warehouse"],
        unique=True,
        postgresql_where=sa.text("warehouse IS NOT NULL"),
        schema=_S,
    )
    op.create_index(
        "uq_stock_levels_all",
        "stock_levels",
        ["tenant_id", "item"],
        unique=True,
        postgresql_where=sa.text("warehouse IS NULL"),
        schema=_S,
    )
    _record(
        "material_requests",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("warehouse", sa.Uuid(), nullable=False),
        sa.Column("to_warehouse", sa.Uuid(), nullable=True),
        sa.Column("needed_by", sa.Date(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("visit_id", sa.Uuid(), nullable=True),
        sa.Column("visit_name", sa.String(200), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("project_name", sa.String(200), nullable=True),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "status IN ('draft', 'submitted', 'approved', 'issued', 'cancelled')",
            name="ck_material_requests_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_material_requests_number"),
    )
    _link("material_requests", "warehouse", "warehouses")
    _link("material_requests", "to_warehouse", "warehouses")
    op.add_column(
        "warehouses",
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        schema=_S,
    )
    op.create_index(
        "uq_inventory_warehouses_default",
        "warehouses",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
        schema=_S,
    )
    op.add_column(
        "stock_documents",
        sa.Column("project_id", sa.Uuid(), nullable=True),
        schema=_S,
    )
    op.create_index(
        "ix_stock_documents_project",
        "stock_documents",
        ["tenant_id", "project_id"],
        schema=_S,
    )
    _record(
        "material_request_lines",
        sa.Column("request", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("item", sa.Uuid(), nullable=False),
        sa.Column("quantity", _QTY, nullable=False),
        sa.CheckConstraint("quantity >= 0", name="ck_material_request_lines_quantity"),
        sa.UniqueConstraint(
            "tenant_id", "request", "line", name="uq_material_request_lines_line"
        ),
    )
    _link("material_request_lines", "request", "material_requests")
    _link("material_request_lines", "item", "items")

    _record(
        "stock_demands",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("line_id", sa.Uuid(), nullable=False),
        sa.Column("item", sa.Uuid(), nullable=False),
        sa.Column("quantity", _QTY, nullable=False),
        sa.Column("cancelled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("quantity >= 0", name="ck_stock_demands_quantity"),
        sa.UniqueConstraint("tenant_id", "line_id", name="uq_stock_demands_line"),
    )
    _link("stock_demands", "item", "items")
    _record(
        "sale_cancellations",
        sa.Column("ref_id", sa.Uuid(), nullable=False),
        sa.UniqueConstraint("tenant_id", "ref_id", name="uq_sale_cancellations_ref"),
    )
    # a hold a count left short is still the line's one hold
    _live("'reserved', 'partially_fulfilled', 'fulfilled', 'short'")


def _live(states: str) -> None:
    where = sa.text(f"status IN ({states})")
    op.drop_index("uq_inventory_reservation_live", "stock_reservations", schema=_S)
    op.create_index(
        "uq_inventory_reservation_live",
        "stock_reservations",
        ["tenant_id", "demand_source", "reservation_ref"],
        unique=True,
        schema=_S,
        postgresql_where=where,
        sqlite_where=where,
    )


def downgrade() -> None:
    _live("'reserved', 'partially_fulfilled', 'fulfilled'")
    op.drop_index("uq_inventory_warehouses_default", "warehouses", schema=_S)
    op.drop_column("warehouses", "is_default", schema=_S)
    for table in (
        "sale_cancellations",
        "stock_demands",
        "material_request_lines",
        "material_requests",
        "stock_levels",
    ):
        op.drop_table(table, schema=_S)
    op.drop_index("ix_stock_documents_project", "stock_documents", schema=_S)
    op.drop_column("stock_documents", "project_id", schema=_S)
