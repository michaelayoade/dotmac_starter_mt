"""The finance side of contractors paid by another application: the lines it
sends, what is answered per line, what only one side has, and the mark under
which paying waits for a person after a restore.

Revision ID: pa_0028_contractor_received
Revises: pa_0027_contractor_work
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pa_0028_contractor_received"
down_revision = "pa_0027_contractor_work"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)
_TABLES = ("contractor_received", "contractor_unknown", "contractor_answer_shares")


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _moment(name: str, *, nullable: bool = True) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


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
    for column in (
        sa.Column("answer_why", sa.String(40)),
        sa.Column(
            "press_again", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("answer_mark", sa.String(128)),
    ):
        op.add_column("contractor_work", column, schema=_S)
    for column in (
        sa.Column("bank_mark", sa.String(128)),
        _moment("bank_compared_at"),
        sa.Column("bank_compared_by", sa.Uuid()),
    ):
        op.add_column("contractor_money", column, schema=_S)
    op.create_table(
        "contractor_received",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("visit_day", sa.Date(), nullable=False),
        sa.Column("contractor", sa.String(80), nullable=False),
        sa.Column("project", sa.String(80)),
        sa.Column("supplier", sa.Uuid()),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        _moment("approved_at", nullable=False),
        _moment("known_at", nullable=False),
        sa.Column("state", sa.String(12), nullable=False, server_default="approved"),
        sa.Column("request", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tick_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("booked_on", sa.String(60)),
        sa.Column("mark", sa.String(128), nullable=False, server_default=""),
        sa.Column("unbooked", sa.String(60)),
        sa.Column("waits", sa.String(40)),
        sa.Column("gone", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("conflict", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("todo", sa.String(300)),
        _moment("settled_at"),
        sa.Column("settled_by", sa.Uuid()),
        sa.Column("settled_why", sa.String(300)),
        _stamp("created_at"),
        *_common("contractor_received"),
        sa.UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_contractor_received_sender",
        ),
        sa.CheckConstraint(
            "state IN ('approved', 'asked_back', 'ended')",
            name="ck_contractor_received_state",
        ),
        schema=_S,
    )
    op.create_table(
        "contractor_unknown",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("work", sa.String(80), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("answer", sa.String(20), nullable=False),
        sa.Column("bill", sa.String(60)),
        _stamp("created_at"),
        *_common("contractor_unknown"),
        sa.UniqueConstraint(
            "tenant_id", "application", "work", name="uq_contractor_unknown_work"
        ),
        schema=_S,
    )
    op.create_table(
        "contractor_answer_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("work", sa.String(80), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        _moment("approved_at", nullable=False),
        sa.Column("request", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("why", sa.String(40)),
        sa.Column("bill", sa.String(60)),
        sa.Column("reversed_bill", sa.String(60)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_common("contractor_answer_shares"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_contractor_answer_shares_id"),
        schema=_S,
    )
    for table in _TABLES:
        _fence(table)
    for statement in stamping_trigger_ddl("contractor_answer_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_S)
    for column in ("bank_compared_by", "bank_compared_at", "bank_mark"):
        op.drop_column("contractor_money", column, schema=_S)
    for column in ("answer_mark", "press_again", "answer_why"):
        op.drop_column("contractor_work", column, schema=_S)
