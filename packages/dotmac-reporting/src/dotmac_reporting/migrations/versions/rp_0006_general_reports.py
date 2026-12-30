"""Saved views, and the stored figures of closed periods.

Forced row security. A closed period's figures cannot be changed or removed,
except together with their tenant.

Revision ID: rp_0006_general_reports
Revises: rp_0005_export_audit
"""

from __future__ import annotations

from alembic import op

revision = "rp_0006_general_reports"
down_revision = "rp_0005_export_audit"
branch_labels = None
depends_on = None
S = "mod_reporting"
TABLES = ("saved_views", "period_closes")

_COMMON = """
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
"""


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {S}.saved_views ({_COMMON}
        owner_id uuid NOT NULL,
        name varchar(120) NOT NULL,
        shared boolean NOT NULL,
        shape jsonb NOT NULL,
        CONSTRAINT uq_saved_views_tenant_id_id UNIQUE (tenant_id, id)
    )""")
    op.execute(f"""CREATE TABLE {S}.period_closes ({_COMMON}
        report_ref varchar(160) NOT NULL,
        title varchar(200) NOT NULL,
        dataset_code varchar(120) NOT NULL,
        period_start date NOT NULL,
        period_end date NOT NULL,
        shape jsonb NOT NULL,
        figures jsonb NOT NULL,
        sha256 varchar(64) NOT NULL,
        closed_by uuid NOT NULL,
        closed_at timestamptz NOT NULL,
        CONSTRAINT uq_period_closes_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_period_closes_period
            UNIQUE (tenant_id, report_ref, period_start, period_end),
        CONSTRAINT ck_period_closes_period CHECK (period_end >= period_start)
    )""")
    op.execute(f"""
    CREATE FUNCTION {S}.rp_close_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE'
           AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id) THEN
            RETURN OLD;  -- removed together with its tenant
        END IF;
        RAISE EXCEPTION 'closed figures cannot be changed';
    END $$""")  # noqa: S608
    op.execute(
        f"CREATE TRIGGER rp_period_closes_frozen BEFORE UPDATE OR DELETE "
        f"ON {S}.period_closes FOR EACH ROW EXECUTE FUNCTION {S}.rp_close_guard()"
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {S}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id())"
        )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {S}.saved_views "
        "TO app_user, app_admin"
    )
    op.execute(f"GRANT SELECT, INSERT ON {S}.period_closes TO app_user, app_admin")


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    for table in TABLES:
        if bind.exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {S}.{table})").scalar():  # noqa: S608
            raise RuntimeError(f"refusing to downgrade: {S}.{table} still holds rows")
    for table in TABLES:
        op.execute(f"DROP TABLE {S}.{table}")
    op.execute(f"DROP FUNCTION {S}.rp_close_guard()")
