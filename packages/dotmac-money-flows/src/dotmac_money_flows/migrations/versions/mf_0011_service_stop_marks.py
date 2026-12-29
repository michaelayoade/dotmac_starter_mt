"""One mark for each service whose stop was sent, or whose notice stands.

Services that wait for money at this upgrade were told by the code before it:
they are marked as told, so nobody is given notice twice.

Revision ID: mf_0011_service_stop_marks
Revises: mf_0010_bank_receipts
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

revision = "mf_0011_service_stop_marks"
down_revision = "mf_0010_bank_receipts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"
_TABLE = "service_stop_marks"


def upgrade() -> None:
    # marking nobody would give notice to everybody who is already off
    require_every_organisation("mf_0011")
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_ref", sa.String(255), nullable=False),
        sa.Column("told", sa.Boolean(), nullable=False),
        sa.Column("stops_on", sa.Date(), nullable=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "service_ref", name=f"uq_{_TABLE}_service"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        f"""
        INSERT INTO {_SCHEMA}.{_TABLE} (id, tenant_id, service_ref, told)
        SELECT gen_random_uuid(), tenant_id, service_ref, true
        FROM {_SCHEMA}.funded_charge_instances
        WHERE state = 'pending' AND paid_from IS NULL AND service_ref IS NOT NULL
        GROUP BY tenant_id, service_ref;
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{_TABLE} TO app_user;
        """  # noqa: S608
    )  # nosec B608 -- closed identifiers; no input reaches this statement


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
