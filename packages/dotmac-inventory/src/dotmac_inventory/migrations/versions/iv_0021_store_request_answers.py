"""Answers to a request to another application's store: what the asked side
says, and what the asking side last heard.

Revision ID: iv_0021_store_request_answers
Revises: iv_0020_store_requests_between
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "iv_0021_store_request_answers"
down_revision = "iv_0020_store_requests_between"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_NAME = "store_request_answer_shares"
_QUANTITY = sa.Numeric(20, 6)

_HEARD = (
    ("answer_state", sa.String(12)),
    ("answer_number", sa.String(80)),
    ("answer_reason", sa.String(300)),
    ("answer_expected_on", sa.Date()),
    ("answer_heard_at", sa.DateTime(timezone=True)),
)
_LINE_HEARD = (("issued", _QUANTITY), ("to_come", _QUANTITY), ("serials", sa.Text()))


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, columns in (
        ("store_requests", _HEARD),
        ("store_request_lines", _LINE_HEARD),
    ):
        for name, kind in columns:
            op.add_column(table, sa.Column(name, kind, nullable=True), schema=_S)
    op.create_table(
        _NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("request", sa.String(80), nullable=False),
        sa.Column("number", sa.String(80), nullable=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("reason", sa.String(300), nullable=True),
        sa.Column("expected_on", sa.Date(), nullable=True),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_NAME}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_NAME}_id"),
        schema=_S,
    )
    where = f"{_S}.{_NAME}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_NAME}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")
    for statement in stamping_trigger_ddl(_NAME, schema=_S):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table(_NAME, schema=_S)
    for table, columns in (
        ("store_requests", _HEARD),
        ("store_request_lines", _LINE_HEARD),
    ):
        for name, _ in columns:
            op.drop_column(table, name, schema=_S)
