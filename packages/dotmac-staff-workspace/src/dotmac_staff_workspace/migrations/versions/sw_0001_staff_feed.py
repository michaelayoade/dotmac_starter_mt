"""Staff another application tells of, and the switch for closing access.

Revision ID: sw_0001_staff_feed
Revises:
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sw_0001_staff_feed"
down_revision = None
branch_labels = ("staff_workspace",)
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_staffws"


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
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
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
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {_S}")
    op.execute(f"GRANT USAGE ON SCHEMA {_S} TO app_user")
    op.create_table(
        "staff_offers",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("standing", sa.String(12), nullable=False),
        sa.Column("period", sa.Date(), nullable=True),
        sa.Column("last_day", sa.Date(), nullable=True),
        sa.Column("sent_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("user_party_id", sa.Uuid(), nullable=True),
        sa.Column("linked_by", sa.Uuid(), nullable=True),
        sa.Column("acted_for", sa.String(40), nullable=True),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("held_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hold_id", sa.Uuid(), nullable=True),
        sa.Column("pause_id", sa.Uuid(), nullable=True),
        sa.Column("ended_roles", sa.String(2000), nullable=True),
        *_common("staff_offers"),
        sa.UniqueConstraint(
            "tenant_id", "installation_id", "other_id", name="uq_staff_offers_sender"
        ),
        schema=_S,
    )
    _fence("staff_offers")
    op.create_table(
        "staff_closings",
        sa.Column(
            "name", sa.String(80), nullable=False, server_default="Automatic closing"
        ),
        sa.Column("automatic", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        *_common("staff_closings"),
        sa.UniqueConstraint("tenant_id", name="uq_staff_closings_tenant"),
        schema=_S,
    )
    _fence("staff_closings")


def downgrade() -> None:
    op.drop_table("staff_closings", schema=_S)
    op.drop_table("staff_offers", schema=_S)
