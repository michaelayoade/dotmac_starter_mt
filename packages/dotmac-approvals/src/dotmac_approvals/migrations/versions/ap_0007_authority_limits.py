"""Authority limits: how much a person or role may approve (tenant plane).

One row per process, holder, period and currency, plus three process settings
(`require_approver_limit`, `fallback_approver`, `above_approved`, `skip_within_approved`) and a run's
`title`. Additive; no new kernel
prerequisite. Downgrade refuses while any limit or requirement exists, because dropping one would let people
approve more than the organisation allows.

Revision ID: ap_0007_authority_limits
Revises: ap_0006_processes
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "ap_0007_authority_limits"
down_revision = "ap_0006_processes"
branch_labels = None
depends_on = None

MODULE_CODE = "approvals"

_SCHEMA = "mod_approvals"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.create_table(
        "authority_limits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("process_code", sa.String(120), nullable=False),
        sa.Column("holder_kind", sa.String(16), nullable=False),
        sa.Column("holder_ref", sa.String(200), nullable=False),
        sa.Column("period", sa.String(16), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("limit_value", sa.JSON(), nullable=False),
        sa.Column("set_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_authority_limits_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "process_code",
            "holder_kind",
            "holder_ref",
            "period",
            "currency_code",
            name="uq_authority_limits_holder_period",
        ),
        sa.CheckConstraint(
            "holder_kind IN ('person', 'role')", name="ck_authority_limits_holder"
        ),
        sa.CheckConstraint(
            "period IN ('item', 'day', 'week', 'month', 'quarter', 'year')",
            name="ck_authority_limits_period",
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "process_settings",
        sa.Column(
            "require_approver_limit",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "process_settings",
        sa.Column("fallback_approver", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "process_settings",
        sa.Column(
            "above_approved",
            sa.String(16),
            nullable=False,
            server_default="approve_again",
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "process_settings",
        sa.Column(
            "skip_within_approved",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "process_runs",
        sa.Column("title", sa.String(200), nullable=True),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_approvals.authority_limits ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_approvals.authority_limits FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY authority_limits_tenant_isolation "
        "ON mod_approvals.authority_limits "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON mod_approvals.authority_limits TO app_user, platform_api;"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # app_admin bypasses RLS, so this sees every tenant's rows.
    op.execute("LOCK TABLE mod_approvals.authority_limits IN ACCESS EXCLUSIVE MODE;")
    held = (
        op.get_bind()
        .execute(
            sa.text("SELECT EXISTS (SELECT 1 FROM mod_approvals.authority_limits)")
        )
        .scalar_one()
    )
    if held:
        raise RuntimeError("cannot downgrade ap_0007: authority limits exist")
    required = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM mod_approvals.process_settings "
                "WHERE require_approver_limit OR above_approved = 'refuse')"
            )
        )
        .scalar_one()
    )
    if required:
        raise RuntimeError(
            "cannot downgrade ap_0007: a process is set stricter than before"
        )
    op.drop_column("process_runs", "title", schema=_SCHEMA)
    op.drop_column("process_settings", "skip_within_approved", schema=_SCHEMA)
    op.drop_column("process_settings", "above_approved", schema=_SCHEMA)
    op.drop_column("process_settings", "fallback_approver", schema=_SCHEMA)
    op.drop_column("process_settings", "require_approver_limit", schema=_SCHEMA)
    op.drop_table("authority_limits", schema=_SCHEMA)
