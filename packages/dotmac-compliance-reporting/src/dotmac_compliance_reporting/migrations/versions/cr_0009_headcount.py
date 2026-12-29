"""Staff numbers for a return: counted, confirmed, said, received.

Revision ID: cr_0009_headcount
Revises: cr_0008_figures_current_and_said
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "cr_0009_headcount"
down_revision = "cr_0008_figures_current_and_said"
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


def _table(
    name: str, *columns: Any, key: tuple[str, ...] = ("id",), remove: bool = False
) -> None:
    op.create_table(
        name,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(*key),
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


def _id() -> Any:
    return sa.Column("id", sa.Uuid(), nullable=False)


def _days() -> tuple[Any, Any]:
    return (
        sa.Column("first", sa.Date(), nullable=False),
        sa.Column("last", sa.Date(), nullable=False),
    )


def upgrade() -> None:
    _table(
        "headcount_statements",
        _id(),
        _text("title", 40, nullable=False),
        *_days(),
        sa.Column("numbers", sa.Text(), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default="false"),
        _stamp("counted_at"),
        sa.Column("counted_by", sa.Uuid(), nullable=True),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_headcount_statements_tenant_id_id"
        ),
    )
    _table(
        "headcount_counts",
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        _text("part", 120, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        key=("statement_id", "part"),
    )
    _table(
        "headcount_shares",
        _id(),
        _text("part", 120, nullable=False),
        _text("value", 12),
        _text("earlier", 12),
        sa.Column("total", sa.Integer()),
        *_days(),
        _text("left_out", 300),
        _text("said_value", 12),
        _text("said_earlier", 12),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        _stamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_headcount_shares_id"),
    )
    for statement in stamping_trigger_ddl("headcount_shares", schema=_S):
        op.execute(statement)
    _table(
        "other_headcounts",
        _id(),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        _text("other_id", 80, nullable=False),
        _text("source", 80, nullable=False),
        _text("part", 120, nullable=False),
        sa.Column("value", sa.Integer()),
        sa.Column("earlier", sa.Integer()),
        sa.Column("total", sa.Integer()),
        *_days(),
        _text("left_out", 300),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_known_on", sa.Date(), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_other_headcounts_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_headcounts_sender",
        ),
    )


def downgrade() -> None:
    for name in (
        "other_headcounts",
        "headcount_shares",
        "headcount_counts",
        "headcount_statements",
    ):
        op.drop_table(name, schema=_S)
