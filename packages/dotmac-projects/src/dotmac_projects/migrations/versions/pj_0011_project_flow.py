"""Projects between applications: what one may read, and what one was sent.

Revision ID: pj_0011_project_flow
Revises: pj_0010_member_left
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pj_0011_project_flow"
down_revision = "pj_0010_member_left"
branch_labels = None
depends_on = None

_S = "mod_projects"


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


def _days() -> tuple[Any, ...]:
    return tuple(
        sa.Column(name, sa.Date(), nullable=True)
        for name in ("starts_on", "due_on", "completed_on")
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
    op.create_table(
        "project_offers",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("number", sa.String(40), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(24), nullable=True),
        *_days(),
        sa.Column("standing", sa.String(8), nullable=False, server_default="waiting"),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        _stamp("created_at"),
        *_common("project_offers"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_project_offers_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_project_offers_sender",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            [f"{_S}.projects.tenant_id", f"{_S}.projects.id"],
            name="fk_project_offers_project",
        ),
        sa.CheckConstraint(
            "standing IN ('waiting', 'accepted', 'changed')",
            name="ck_project_offers_standing",
        ),
        schema=_S,
    )
    _fence("project_offers")
    op.create_table(
        "project_shares",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        *_days(),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_common("project_shares"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_project_shares_id"),
        schema=_S,
    )
    # a project matched to a sender leaves the list
    _fence("project_shares", "SELECT, INSERT, UPDATE, DELETE")
    for statement in stamping_trigger_ddl("project_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("project_shares", schema=_S)
    op.drop_table("project_offers", schema=_S)
