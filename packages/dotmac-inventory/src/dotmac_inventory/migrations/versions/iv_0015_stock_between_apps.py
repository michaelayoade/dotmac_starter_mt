"""Stock between applications: what one may read, and what one was sent.

Both tables are copies, so going back drops them.

Revision ID: iv_0015_stock_between_apps
Revises: iv_0016_group_accounts
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "iv_0015_stock_between_apps"
down_revision = "iv_0016_group_accounts"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _text(name: str, size: int, *, nullable: bool = True) -> Any:
    return sa.Column(name, sa.String(size), nullable=nullable)


def _flag(name: str, *, nullable: bool) -> Any:
    return sa.Column(name, sa.Boolean(), nullable=nullable)


def _shown() -> tuple[Any, ...]:
    """The columns both tables hold alike."""
    return (
        _text("sku", 80),
        _text("name", 200),
        _text("unit", 32),
        _text("category", 160),
        _text("place_code", 64),
        _text("place_name", 160),
        sa.Column("quantity", sa.Numeric(20, 6), nullable=True),
        _text("serial_number", 160),
        sa.Column("as_at", sa.DateTime(timezone=True), nullable=True),
        _stamp("updated_at"),
    )


def _common(table: str) -> tuple[Any, ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "stock_shares",
        _text("kind", 8, nullable=False),
        *_shown(),
        _flag("stocked", nullable=True),
        _flag("serial_tracked", nullable=True),
        _flag("free", nullable=True),
        _flag("active", nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_common("stock_shares"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_stock_shares_id"),
        sa.CheckConstraint(
            "kind IN ('item', 'level', 'serial', 'as_at')",
            name="ck_stock_shares_kind",
        ),
        schema=_S,
    )
    op.execute("ALTER TABLE mod_inventory.stock_shares ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_inventory.stock_shares FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY stock_shares_tenant_isolation ON mod_inventory.stock_shares "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_inventory.stock_shares TO app_user;"
    )
    for statement in stamping_trigger_ddl("stock_shares", schema=_S):
        op.execute(statement)

    op.create_table(
        "other_stock",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        _text("other_id", 80, nullable=False),
        _text("source", 80, nullable=False),
        sa.Column("what", sa.String(8), nullable=False, server_default="item"),
        *_shown(),
        _flag("stocked", nullable=False),
        _flag("serial_tracked", nullable=False),
        _flag("free", nullable=False),
        _flag("active", nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_known_on", sa.Date(), nullable=True),
        _stamp("created_at"),
        *_common("other_stock"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_other_stock_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_stock_sender",
        ),
        sa.CheckConstraint(
            "what IN ('item', 'level', 'serial', 'as_at')",
            name="ck_other_stock_what",
        ),
        schema=_S,
    )
    op.execute("ALTER TABLE mod_inventory.other_stock ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_inventory.other_stock FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY other_stock_tenant_isolation ON mod_inventory.other_stock "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_inventory.other_stock TO app_user;")


def downgrade() -> None:
    op.drop_table("other_stock", schema=_S)
    op.drop_table("stock_shares", schema=_S)
