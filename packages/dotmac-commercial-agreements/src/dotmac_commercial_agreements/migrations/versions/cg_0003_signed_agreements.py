"""Signed agreements, on the tenant plane only."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cg_0003_signed_agreements"
down_revision = "cg_0002_approval_withdrawals"
branch_labels = None
depends_on = None

_SCHEMA = "mod_agreements"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    require_prerequisites(
        op.get_bind(), ("tenant_scope_catalog.v1", "module_database_roles.v1")
    )
    op.execute("GRANT USAGE ON SCHEMA mod_agreements TO app_user;")
    op.create_table(
        "signed_agreements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_ref", sa.String(200), nullable=False),
        sa.Column("signed_in_as", sa.Uuid(), nullable=False),
        sa.Column("order_ref", sa.String(200), nullable=False),
        sa.Column("terms_ref", sa.String(200), nullable=False),
        sa.Column("text_shown", sa.Text(), nullable=False),
        sa.Column("text_sha256", sa.String(64), nullable=False),
        sa.Column("signer_name", sa.String(200), nullable=False),
        sa.Column("signer_email", sa.String(320), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="signed"),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("withdrawn_by", sa.Uuid(), nullable=True),
        sa.Column("withdraw_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_signed_agreements_tenant_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_signed_agreements_order",
        "signed_agreements",
        ["tenant_id", "order_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("withdrawn_at IS NULL"),
    )
    op.create_index(
        "ix_signed_agreements_signer",
        "signed_agreements",
        ["tenant_id", "signed_in_as"],
        schema=_SCHEMA,
    )
    op.create_table(
        "signed_agreement_evidence",
        sa.Column("agreement_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("internet_address", sa.String(80), nullable=False),
        sa.Column("browser", sa.String(500), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "agreement_id"],
            [
                "mod_agreements.signed_agreements.tenant_id",
                "mod_agreements.signed_agreements.id",
            ],
            ondelete="CASCADE",
            name="fk_signed_agreement_evidence",
        ),
        schema=_SCHEMA,
    )
    for table in ("signed_agreements", "signed_agreement_evidence"):
        op.execute(f"ALTER TABLE mod_agreements.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_agreements.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_agreements.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(f"REVOKE ALL ON TABLE mod_agreements.{table} FROM platform_api;")
        op.execute(f"GRANT SELECT, INSERT ON mod_agreements.{table} TO app_user;")
    # what was signed never changes; only the withdrawal is written later
    op.execute(
        "GRANT UPDATE (status, withdrawn_at, withdrawn_by, withdraw_reason) "
        "ON mod_agreements.signed_agreements TO app_user;"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    op.drop_table("signed_agreement_evidence", schema=_SCHEMA)
    op.drop_table("signed_agreements", schema=_SCHEMA)
