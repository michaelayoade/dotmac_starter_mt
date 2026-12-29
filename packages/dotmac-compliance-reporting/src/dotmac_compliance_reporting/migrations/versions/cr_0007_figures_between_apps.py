"""Figures between applications: which may leave, what was said, what was sent.

Revision ID: cr_0007_figures_between_apps
Revises: cr_0006_proof_needed
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "cr_0007_figures_between_apps"
down_revision = "cr_0006_proof_needed"
branch_labels = None
depends_on = None

_S = "mod_compliance"


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _text(name: str, size: int, *, nullable: bool = True) -> Any:
    return sa.Column(name, sa.String(size), nullable=nullable)


def _table(name: str, *columns: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        schema=_S,
    )
    where = f"{_S}.{name}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def _said() -> tuple[Any, ...]:
    return (
        _text("label", 200),
        _text("meaning", 600),
        _text("value", 40),
        _text("earlier", 40),
        _text("currency", 3),
        sa.Column("first", sa.Date(), nullable=False),
        sa.Column("last", sa.Date(), nullable=False),
        _text("left_out", 300),
        _stamp("updated_at"),
    )


def upgrade() -> None:
    _table(
        "figures_shared",
        _text("figure", 120, nullable=False),
        sa.Column("shared", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("shared_by", sa.Uuid(), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_figures_shared_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "figure", name="uq_figures_shared_figure"),
    )
    _table(
        "figure_shares",
        _text("code", 120, nullable=False),
        *_said(),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_figure_shares_id"),
    )
    for statement in stamping_trigger_ddl("figure_shares", schema=_S):
        op.execute(statement)
    _table(
        "other_figures",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        _text("other_id", 80, nullable=False),
        _text("source", 80, nullable=False),
        _text("code", 120, nullable=False),
        *_said(),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        _stamp("created_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_other_figures_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_figures_sender",
        ),
    )


def downgrade() -> None:
    for name in ("other_figures", "figure_shares", "figures_shared"):
        op.drop_table(name, schema=_S)
