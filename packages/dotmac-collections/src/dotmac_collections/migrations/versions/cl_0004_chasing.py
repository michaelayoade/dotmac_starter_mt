"""Chasing cases and invoice disputes. Organisations only.

Revision ID: cl_0004_chasing
Revises: cl_0003_settlement_reversals
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cl_0004_chasing"
down_revision = "cl_0003_settlement_reversals"
branch_labels = None
depends_on = None

_SCHEMA = "mod_coll"
_TABLES = ("chasing_cases", "invoice_disputes")


def _common() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
    ]


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    op.create_table(
        "chasing_cases",
        *_common(),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("account_label", sa.String(255), nullable=False),
        sa.Column("subject_ref", sa.String(255), nullable=False),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("closed_on", sa.Date()),
        sa.Column("oldest_due", sa.Date(), nullable=False),
        sa.Column("step", sa.String(16), nullable=False),
        sa.Column("handling", sa.String(16), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("warned", sa.JSON(), nullable=False),
        sa.Column("arrangement_broken", sa.String(3)),
        sa.Column("arrangement_note", sa.Text()),
        sa.Column("waited", sa.JSON(), nullable=False),
        sa.Column("needs_person", sa.String(24)),
        sa.CheckConstraint(
            "needs_person IN ('no_days_of_grace', 'never_by_itself', 'not_reached')",
            name="ck_chasing_cases_needs_person",
        ),
        sa.CheckConstraint(
            "step IN ('none', 'due_soon', 'due_today', 'overdue', 'warning', "
            "'stopped')",
            name="ck_chasing_cases_step",
        ),
        sa.CheckConstraint(
            "handling IN ('chasing', 'paused')", name="ck_chasing_cases_handling"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_chasing_cases_tenant_id_id",
        "chasing_cases",
        ["tenant_id", "id"],
        unique=True,
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_chasing_cases_open",
        "chasing_cases",
        ["tenant_id", "account_id"],
        unique=True,
        postgresql_where=sa.text("closed_on IS NULL"),
        schema=_SCHEMA,
    )
    op.create_table(
        "invoice_disputes",
        *_common(),
        sa.Column("invoice_id", sa.Uuid()),
        sa.Column("invoice_number", sa.String(255)),
        sa.Column("account_id", sa.Uuid()),
        sa.Column("grounds", sa.Text(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="open"),
        sa.CheckConstraint(
            "status IN ('open', 'upheld', 'rejected')",
            name="ck_invoice_disputes_status",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_invoice_disputes_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_invoice_disputes_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_invoice_disputes_open",
        "invoice_disputes",
        ["tenant_id", "invoice_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
        schema=_SCHEMA,
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_coll.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_coll.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_coll.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM platform_api;")
        # no DELETE: a case is closed and a dispute resolved, never removed
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON mod_coll.{table} TO app_user;")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
