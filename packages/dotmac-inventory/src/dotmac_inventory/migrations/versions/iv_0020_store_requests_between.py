"""Requests to a store between applications: what one may read, and what one
was sent.

Revision ID: iv_0020_store_requests_between
Revises: iv_0019_store_requests
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "iv_0020_store_requests_between"
down_revision = "iv_0019_store_requests"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"


def _text(name: str, size: int, *, nullable: bool = True) -> Any:
    return sa.Column(name, sa.String(size), nullable=nullable)


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _table(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        *parts,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _table(
        "store_request_shares",
        _text("application", 120, nullable=False),
        _text("number", 40, nullable=False),
        _text("asks_for", 8, nullable=False),
        _text("job_kind", 8),
        _text("job_id", 36),
        _text("job_number", 60),
        _text("project", 36),
        _text("store_code", 64),
        sa.Column("needed_by", sa.Date(), nullable=True),
        _text("priority", 6, nullable=False),
        sa.Column("what_for", sa.Text(), nullable=True),
        _text("asker", 80),
        sa.Column("lines", sa.JSON(), nullable=False),
        _text("answered", 12),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        _stamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_store_request_shares_id"),
    )
    for statement in stamping_trigger_ddl("store_request_shares", schema=_S):
        op.execute(statement)
    _table(
        "store_requests_taken",
        _text("application", 120, nullable=False),
        _text("other_id", 80, nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        _text("number", 40, nullable=False),
        sa.Column("sent", sa.JSON(), nullable=False),
        _text("answered", 12),
        sa.Column("held", sa.Boolean(), nullable=False, server_default=sa.false()),
        _text("made_kind", 8),
        sa.Column("made_id", sa.Uuid(), nullable=True),
        _text("made_number", 80),
        _text("refused_why", 300),
        _text("note", 300),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_store_requests_taken_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_store_requests_taken_sender",
        ),
    )


def downgrade() -> None:
    op.drop_table("store_requests_taken", schema=_S)
    op.drop_table("store_request_shares", schema=_S)
