"""Work orders between applications: the list the other application reads, and
the read-only copy of the other application's work orders.

Revision ID: wo_0012_between_apps
Revises: wo_0011_review_follow_up
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "wo_0012_between_apps"
down_revision = "wo_0011_review_follow_up"
branch_labels = None
depends_on = None

_S = "mod_workorders"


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
        "visit_shares",
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("sort", sa.String(80)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("planned_on", sa.Date()),
        sa.Column("done_on", sa.Date()),
        sa.Column("project", sa.Uuid()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        *_common("visit_shares"),
        schema=_S,
    )
    _fence("visit_shares")
    for statement in stamping_trigger_ddl("visit_shares", schema=_S):
        op.execute(statement)
    op.create_table(
        "their_visits",
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("visit_kind", sa.String(80)),
        sa.Column("their_status", sa.String(40)),
        sa.Column("planned_on", sa.Date()),
        sa.Column("done_on", sa.Date()),
        sa.Column("their_project", sa.String(80)),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("project_number", sa.String(40)),
        sa.Column("project_name", sa.String(200)),
        sa.Column("removed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        *_common("their_visits"),
        sa.UniqueConstraint(
            "tenant_id",
            "source",
            "other_id",
            name="uq_their_visits_sender",
        ),
        schema=_S,
    )
    _fence("their_visits")


def downgrade() -> None:
    op.drop_table("their_visits", schema=_S)
    op.drop_table("visit_shares", schema=_S)
