"""The calendar of duties: when each is due, and who did it with what proof.

Downgrade is refused while a period is kept.

Revision ID: cr_0002_calendar
Revises: cr_0001_compliance_reporting
"""

from __future__ import annotations

from alembic import op

revision = "cr_0002_calendar"
down_revision = "cr_0001_compliance_reporting"
branch_labels = None
depends_on = None
_SCHEMA = "mod_compliance"


def _table(name: str, columns: str) -> None:
    table = f"{_SCHEMA}.{name}"
    op.execute(f"""CREATE TABLE {table} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        obligation_id uuid NOT NULL,
        {columns},
        CONSTRAINT uq_{name}_tenant_id_id UNIQUE (tenant_id, id),
        FOREIGN KEY (tenant_id, obligation_id)
            REFERENCES {_SCHEMA}.reporting_obligations (tenant_id, id)
            ON DELETE RESTRICT
    )""")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO app_user, app_admin")


def upgrade() -> None:
    op.execute(f"""ALTER TABLE {_SCHEMA}.reporting_obligations
        ADD COLUMN rhythm varchar(10)
            CHECK (rhythm IN ('monthly', 'quarterly', 'yearly', 'event')),
        ADD COLUMN starts_on date,
        ADD COLUMN responsible_party_id uuid,
        ADD COLUMN responsible_role varchar(80),
        ADD COLUMN event_word varchar(60),
        ADD COLUMN proof_code varchar(60)""")
    _table(
        "duty_terms",
        """applies_from date NOT NULL,
        due_day integer CHECK (due_day BETWEEN 1 AND 31),
        months_after integer CHECK (months_after BETWEEN 0 AND 12),
        event_days integer CHECK (event_days BETWEEN 0 AND 366),
        working_days boolean NOT NULL DEFAULT false,
        day_off varchar(10) NOT NULL DEFAULT 'before'
            CHECK (day_off IN ('unchanged', 'before', 'after')),
        CONSTRAINT ck_duty_terms_rule CHECK (event_days IS NOT NULL
            OR (due_day IS NOT NULL AND months_after IS NOT NULL)),
        rate_basis_points integer CHECK (rate_basis_points >= 0),
        CONSTRAINT uq_duty_terms_from UNIQUE (tenant_id, obligation_id, applies_from)""",
    )
    _table(
        "duty_periods",
        """created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        period_start date NOT NULL,
        period_end date NOT NULL,
        due_on date NOT NULL,
        rate_basis_points integer,
        status varchar(24) NOT NULL
            CHECK (status IN ('open', 'done', 'not_applicable')),
        closed_by_id uuid,
        closed_at timestamptz,
        proof varchar(500),
        proof_source varchar(60),
        subject varchar(80) NOT NULL DEFAULT '',
        CONSTRAINT ck_duty_periods_closed CHECK (status = 'open' OR
            ((closed_by_id IS NOT NULL OR proof_source IS NOT NULL)
             AND closed_at IS NOT NULL AND length(btrim(proof)) > 0)),
        CONSTRAINT uq_duty_periods_one
            UNIQUE (tenant_id, obligation_id, period_start, subject)""",
    )


def downgrade() -> None:
    table = f"{_SCHEMA}.duty_periods"
    op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    if op.get_bind().exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {table})").scalar():  # noqa: S608
        raise RuntimeError(f"refusing to downgrade: {table} still holds rows")
    op.execute(f"DROP TABLE {table}")
    op.execute(f"DROP TABLE {_SCHEMA}.duty_terms")
    op.execute(f"""ALTER TABLE {_SCHEMA}.reporting_obligations
        DROP COLUMN rhythm, DROP COLUMN starts_on,
        DROP COLUMN responsible_party_id, DROP COLUMN responsible_role,
        DROP COLUMN event_word, DROP COLUMN proof_code""")
