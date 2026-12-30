"""What a person put aside until a day (tenant plane).

Revision ID: ap_0009_put_aside
Revises: ap_0008_role_rights
"""

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "ap_0009_put_aside"
down_revision = "ap_0008_role_rights"
branch_labels = None
depends_on = None

MODULE_CODE = "approvals"
_SCHEMA = "mod_approvals"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    stamps = (
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        )
        for name in ("created_at", "updated_at")
    )
    op.create_table(
        "approval_put_aside",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("item", sa.String(120), nullable=False),
        sa.Column("until", sa.Date(), nullable=False),
        *stamps,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_approval_put_aside_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id", "person_id", "item", name="uq_approval_put_aside_item"
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_approvals.approval_put_aside ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_approvals.approval_put_aside FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY approval_put_aside_tenant_isolation "
        "ON mod_approvals.approval_put_aside "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON mod_approvals.approval_put_aside TO app_user, platform_api"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # a person's own reminders: nothing is decided by them
    op.drop_table("approval_put_aside", schema=_SCHEMA)
