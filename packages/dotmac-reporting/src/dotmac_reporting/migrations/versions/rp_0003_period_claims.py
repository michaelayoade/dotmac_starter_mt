"""One claim per report and period, and its append-only history.

Whoever delivers a period takes the claim first (a unique row), so two deliverers
can never both send the same period. Forced row security; the history cannot be
changed or removed except together with its tenant.

Revision ID: rp_0003_period_claims
Revises: rp_0002_filing_steps
"""

from __future__ import annotations

from alembic import op

revision = "rp_0003_period_claims"
down_revision = "rp_0002_filing_steps"
branch_labels = None
depends_on = None
S = "mod_reporting"
TABLES = ("period_claims", "period_claim_events")


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {S}.period_claims (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        report_id uuid NOT NULL,
        period_start date NOT NULL,
        side varchar(60) NOT NULL,
        state varchar(10) NOT NULL,
        claimed_at timestamptz NOT NULL,
        state_at timestamptz NOT NULL,
        file_sha256 varchar(64),
        CONSTRAINT uq_period_claims_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_period_claims_period UNIQUE (tenant_id, report_id, period_start),
        CONSTRAINT ck_period_claims_state CHECK (state IN ('claimed','sending','sent','released')),
        CONSTRAINT fk_period_claims_report FOREIGN KEY (tenant_id, report_id)
            REFERENCES {S}.reports (tenant_id, id) ON DELETE RESTRICT
    )""")
    op.execute(f"""CREATE TABLE {S}.period_claim_events (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        claim_id uuid NOT NULL,
        event varchar(20) NOT NULL,
        side varchar(60) NOT NULL,
        actor varchar(200),
        reason_code varchar(30),
        at timestamptz NOT NULL,
        CONSTRAINT uq_period_claim_events_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT fk_period_claim_events_claim FOREIGN KEY (tenant_id, claim_id)
            REFERENCES {S}.period_claims (tenant_id, id) ON DELETE CASCADE
    )""")
    op.execute(f"""
    CREATE FUNCTION {S}.rp_claim_history_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE'
           AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id) THEN
            RETURN OLD;  -- removed together with its tenant
        END IF;
        RAISE EXCEPTION 'this record is append-only';
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_claim_events_append_only BEFORE UPDATE OR DELETE ON {S}.period_claim_events "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_claim_history_guard()"
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {S}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id())"
        )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {S}.period_claims TO app_user, app_admin")
    op.execute(f"GRANT SELECT, INSERT ON {S}.period_claim_events TO app_user, app_admin")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()
    for table in TABLES:
        if bind.exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {S}.{table})").scalar():
            raise RuntimeError(
                f"refusing to downgrade: {S}.{table} still holds rows; export them first"
            )
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {S}.{table} CASCADE")
    op.execute(f"DROP FUNCTION IF EXISTS {S}.rp_claim_history_guard()")
