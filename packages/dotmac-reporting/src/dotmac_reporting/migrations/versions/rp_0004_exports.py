"""Export records: who asked for which dataset, and where the file is.

Tenant only, forced row security. Settings (size and expiry) need the kernel's
tenant settings, so this revision orders on them.

Revision ID: rp_0004_exports
Revises: rp_0003_period_claims
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "rp_0004_exports"
down_revision = "rp_0003_period_claims"
branch_labels = None
REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)
S = "mod_reporting"
TABLE = f"{S}.export_records"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute(f"""CREATE TABLE {TABLE} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        dataset_code varchar(120) NOT NULL,
        file_format varchar(8) NOT NULL,
        columns jsonb NOT NULL,
        filters jsonb NOT NULL,
        requested_by uuid NOT NULL,
        requested_at timestamptz NOT NULL,
        state varchar(10) NOT NULL,
        row_count integer NOT NULL,
        file_ref uuid,
        expires_at timestamptz,
        period_start date,
        period_end date,
        CONSTRAINT uq_export_records_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT ck_export_records_format CHECK (file_format IN ('csv','xlsx')),
        CONSTRAINT ck_export_records_state CHECK (state IN ('waiting','ready','expired','failed'))
    )""")
    op.execute(
        f"CREATE INDEX ix_export_records_requester ON {TABLE} "
        "(tenant_id, requested_by, requested_at)"
    )
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY export_records_tenant_isolation ON {TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {TABLE} TO app_user, app_admin")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
    if op.get_bind().exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {TABLE})").scalar():  # noqa: S608
        raise RuntimeError(f"refusing to downgrade: {TABLE} still holds rows")
    op.execute(f"DROP TABLE {TABLE}")
