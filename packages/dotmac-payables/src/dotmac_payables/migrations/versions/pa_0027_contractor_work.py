"""A contractor's work paid by another application: where supplier money leaves
from, one line for each thing to be paid, and the list that application reads.

Revision ID: pa_0027_contractor_work
Revises: pa_0026_numbers_by_year
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pa_0027_contractor_work"
down_revision = "pa_0026_numbers_by_year"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _moment(name: str) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True))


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
    op.create_table(
        "contractor_money",
        sa.Column("application", sa.String(120)),
        _moment("switched_at"),
        sa.Column("switched_by", sa.Uuid()),
        _moment("returning_since"),
        _moment("back_at"),
        _stamp("created_at"),
        *_common("contractor_money"),
        sa.UniqueConstraint("tenant_id", name="uq_contractor_money_one"),
        schema=_S,
    )
    _fence("contractor_money")
    op.create_table(
        "contractor_work",
        sa.Column("visit_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("supplier", sa.Uuid()),
        sa.Column("terms_id", sa.Uuid(), nullable=False),
        sa.Column("visit_day", sa.Date(), nullable=False),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(12), nullable=False, server_default="approved"),
        sa.Column("tick_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("asked", sa.Integer(), nullable=False, server_default="0"),
        _moment("asked_at"),
        sa.Column("asked_by", sa.Uuid()),
        sa.Column("why", sa.String(500)),
        sa.Column("press", sa.String(40)),
        sa.Column("answer", sa.String(20)),
        sa.Column("booked_on", sa.String(60)),
        _stamp("created_at"),
        *_common("contractor_work"),
        sa.UniqueConstraint("tenant_id", "visit_id", name="uq_contractor_work_visit"),
        sa.CheckConstraint(
            "state IN ('approved', 'asked_back', 'ended')",
            name="ck_contractor_work_state",
        ),
        schema=_S,
    )
    _fence("contractor_work")
    op.create_table(
        "contractor_work_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("contractor", sa.Uuid(), nullable=False),
        sa.Column("project", sa.Uuid()),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("request", sa.Integer(), nullable=False),
        sa.Column("tick_only", sa.Boolean(), nullable=False),
        sa.Column("booked_on", sa.String(60)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_common("contractor_work_shares"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_contractor_work_shares_id"),
        schema=_S,
    )
    _fence("contractor_work_shares")
    for statement in stamping_trigger_ddl("contractor_work_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("contractor_work_shares", schema=_S)
    op.drop_table("contractor_work", schema=_S)
    op.drop_table("contractor_money", schema=_S)
