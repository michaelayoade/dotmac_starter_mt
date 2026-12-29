"""Suppliers between applications: what one may read, and what one was sent.

Revision ID: pa_0018_supplier_flow
Revises: pa_0017_refunds
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pa_0018_supplier_flow"
down_revision = "pa_0017_refunds"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _common(table: str) -> tuple[Any, ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def _fence(table: str, rights: str = "SELECT, INSERT, UPDATE") -> None:
    where = f"{_S}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT {rights} ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "supplier_offers",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("phone", sa.String(80), nullable=True),
        sa.Column("standing", sa.String(8), nullable=False, server_default="waiting"),
        sa.Column("supplier", sa.Uuid(), nullable=True),
        _stamp("created_at"),
        *_common("supplier_offers"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_supplier_offers_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_supplier_offers_sender",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supplier"],
            ["public.parties.tenant_id", "public.parties.id"],
            name="fk_supplier_offers_supplier",
        ),
        sa.CheckConstraint(
            "standing IN ('waiting', 'accepted', 'changed')",
            name="ck_supplier_offers_standing",
        ),
        schema=_S,
    )
    _fence("supplier_offers")
    op.create_table(
        "supplier_shares",
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("phone", sa.String(80), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_common("supplier_shares"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_supplier_shares_id"),
        schema=_S,
    )
    # a supplier matched to a sender leaves the list
    _fence("supplier_shares", "SELECT, INSERT, UPDATE")
    for statement in stamping_trigger_ddl("supplier_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("supplier_shares", schema=_S)
    op.drop_table("supplier_offers", schema=_S)
