"""Purchasing between applications: the orders another application reads about
its projects, and the read-only copy of the other application's purchases.

Revision ID: pc_0015_between_apps
Revises: pc_0014_receipt_intake
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pc_0015_between_apps"
down_revision = "pc_0014_receipt_intake"
branch_labels = None
depends_on = None

_S = "mod_procurement"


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
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_id"),
    )


def _fence(table: str) -> None:
    where = f"{_S}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    op.create_table(
        "order_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("ordered_on", sa.Date(), nullable=False),
        sa.Column("expected_on", sa.Date()),
        sa.Column("project", sa.String(80), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        *_common("order_shares"),
        schema=_S,
    )
    _fence("order_shares")
    for statement in stamping_trigger_ddl("order_shares", schema=_S):
        op.execute(statement)
    op.create_table(
        "their_orders",
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("their_status", sa.String(40)),
        sa.Column("ordered_on", sa.Date()),
        sa.Column("expected_on", sa.Date()),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("project_number", sa.String(40)),
        sa.Column("project_name", sa.String(200)),
        sa.Column("removed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        *_common("their_orders"),
        sa.UniqueConstraint(
            "tenant_id",
            "source",
            "other_id",
            name="uq_their_orders_sender",
        ),
        schema=_S,
    )
    _fence("their_orders")


def downgrade() -> None:
    op.drop_table("their_orders", schema=_S)
    op.drop_table("order_shares", schema=_S)
