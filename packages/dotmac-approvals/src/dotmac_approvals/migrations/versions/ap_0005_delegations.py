"""Recorded delegations, protected votes and the own-approval mark.

- `approval_delegations` (tenant plane): a delegated vote is refused unless a
  row here says the delegator allowed it.
- Votes become append-only for the online roles: UPDATE and DELETE are revoked
  on the decision table of each selected plane, and DELETE on the request table
  too, because a deleted request cascades to its votes as the table owner.
  Cascades from a deleted tenant are unaffected.

Downgrade refuses while any delegation or own-approval vote exists.
- `approval_decisions.own_approval` marks a vote by one of the item's own people.

The tenant plane now also writes the tenant audit trail, so it additionally
needs `tenant_audit_log.v1`.

Revision ID: ap_0005_delegations
Revises: ap_0004_definer_pg_temp
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ap_0005_delegations"
down_revision = "ap_0004_definer_pg_temp"
branch_labels = None

MODULE_CODE = "approvals"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES = ("tenant_audit_log.v1", "tenant_settings.v1")
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

depends_on = resolve_depends_on(
    COMMON_REQUIRES,
    module=MODULE_CODE,
    tenant=TENANT_REQUIRES,
    platform=PLATFORM_REQUIRES,
)

_SCHEMA = "mod_approvals"


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    if ModulePlane.TENANT in planes:
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)
        _upgrade_tenant_plane()
    if ModulePlane.PLATFORM in planes:
        op.execute(
            "REVOKE UPDATE, DELETE ON mod_approvals.platform_approval_decisions "
            "FROM platform_api;"
        )
        op.execute(
            "REVOKE DELETE ON mod_approvals.platform_approval_requests "
            "FROM platform_api;"
        )


def _upgrade_tenant_plane() -> None:
    op.execute(
        "REVOKE UPDATE, DELETE ON mod_approvals.approval_decisions "
        "FROM app_user, platform_api;"
    )
    op.execute(
        "REVOKE DELETE ON mod_approvals.approval_requests "
        "FROM app_user, platform_api;"
    )
    op.add_column(
        "approval_decisions",
        sa.Column(
            "own_approval", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "approval_delegations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("from_person", sa.Uuid(), nullable=False),
        sa.Column("to_person", sa.Uuid(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
            name="fk_approval_delegations_tenant",
        ),
        sa.CheckConstraint(
            "ends_on >= starts_on", name="ck_approval_delegations_dates"
        ),
        sa.CheckConstraint(
            "from_person <> to_person", name="ck_approval_delegations_two_people"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_approval_delegations_tenant_to",
        "approval_delegations",
        ["tenant_id", "to_person"],
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_approvals.approval_delegations ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_approvals.approval_delegations FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY approval_delegations_tenant_isolation "
        "ON mod_approvals.approval_delegations "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE "
        "ON mod_approvals.approval_delegations TO app_user, platform_api;"
    )


def _refuse_to_destroy_evidence() -> None:
    # app_admin bypasses RLS, so this sees every tenant's rows. Locked before
    # the check so none can arrive between it and the DDL.
    op.execute(
        "LOCK TABLE mod_approvals.approval_delegations, "
        "mod_approvals.approval_decisions IN ACCESS EXCLUSIVE MODE;"
    )
    held = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM mod_approvals.approval_delegations) "
                "OR EXISTS (SELECT 1 FROM mod_approvals.approval_decisions "
                "WHERE own_approval)"
            )
        )
        .scalar_one()
    )
    if held:
        raise RuntimeError(
            "cannot downgrade ap_0005: delegations or own-approval votes exist"
        )


def downgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    if ModulePlane.TENANT in planes:
        _refuse_to_destroy_evidence()
    if ModulePlane.PLATFORM in planes:
        op.execute(
            "GRANT DELETE ON mod_approvals.platform_approval_requests "
            "TO platform_api;"
        )
        op.execute(
            "GRANT UPDATE, DELETE ON mod_approvals.platform_approval_decisions "
            "TO platform_api;"
        )
    if ModulePlane.TENANT in planes:
        op.drop_table("approval_delegations", schema=_SCHEMA)
        op.drop_column("approval_decisions", "own_approval", schema=_SCHEMA)
        op.execute(
            "GRANT DELETE ON mod_approvals.approval_requests "
            "TO app_user, platform_api;"
        )
        op.execute(
            "GRANT UPDATE, DELETE ON mod_approvals.approval_decisions "
            "TO app_user, platform_api;"
        )
