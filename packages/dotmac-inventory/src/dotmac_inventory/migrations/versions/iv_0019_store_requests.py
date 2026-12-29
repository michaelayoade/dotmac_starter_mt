"""Requests to another application's store.

Revision ID: iv_0019_store_requests
Revises: iv_0018_other_work
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0019_store_requests"
down_revision = "iv_0018_other_work"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"


def _text(name: str, size: int) -> Any:
    return sa.Column(name, sa.String(size), nullable=True)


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
        "store_requests",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("asks_for", sa.String(8), nullable=False, server_default="material"),
        sa.Column("visit_id", sa.Uuid(), nullable=True),
        _text("visit_name", 200),
        sa.Column("ticket_id", sa.Uuid(), nullable=True),
        _text("ticket_name", 200),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        _text("task_name", 200),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        _text("project_name", 200),
        _text("store_code", 64),
        sa.Column("needed_by", sa.Date(), nullable=True),
        sa.Column("priority", sa.String(6), nullable=False, server_default="normal"),
        sa.Column("what_for", sa.Text(), nullable=True),
        _text("application", 120),
        _text("asked_by_ref", 36),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(11), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "asks_for IN ('material', 'buy')", name="ck_store_requests_asks_for"
        ),
        sa.CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_store_requests_priority",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'waiting', 'sent', 'withdrawing', 'finished', "
            "'refused', 'withdrawn')",
            name="ck_store_requests_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_store_requests_number"),
    )
    _record(
        "store_request_lines",
        sa.Column("request", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("item_row", sa.Uuid(), nullable=True),
        _text("words", 200),
        _text("code", 80),
        _text("item_name", 200),
        _text("unit", 32),
        sa.Column("quantity", sa.Numeric(20, 6), nullable=False),
        _text("note", 500),
        sa.CheckConstraint("quantity >= 0", name="ck_store_request_lines_quantity"),
        sa.UniqueConstraint(
            "tenant_id", "request", "line", name="uq_store_request_lines_line"
        ),
    )
    _link("store_request_lines", "request", "store_requests")
    _link("store_request_lines", "item_row", "other_stock")


def downgrade() -> None:
    op.drop_table("store_request_lines", schema=_S)
    op.drop_table("store_requests", schema=_S)
