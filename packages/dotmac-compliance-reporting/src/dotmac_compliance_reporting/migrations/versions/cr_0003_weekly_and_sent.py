"""A duty may be weekly, and what was sent for a period is kept.

A sent file's record is never changed or removed, except with its tenant.
Downgrade is refused while one is kept.

Revision ID: cr_0003_weekly_and_sent
Revises: cr_0002_calendar
"""

from __future__ import annotations

from alembic import op

revision = "cr_0003_weekly_and_sent"
down_revision = "cr_0002_calendar"
branch_labels = None
depends_on = None
_SCHEMA = "mod_compliance"
_TABLE = f"{_SCHEMA}.sent_files"


def _rhythm(allowed: str) -> None:
    table = f"{_SCHEMA}.reporting_obligations"
    op.execute(
        f"ALTER TABLE {table} DROP CONSTRAINT reporting_obligations_rhythm_check"
    )
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT reporting_obligations_rhythm_check "
        f"CHECK (rhythm IN ({allowed}))"
    )


def upgrade() -> None:
    _rhythm("'weekly', 'monthly', 'quarterly', 'yearly', 'event'")
    op.execute(f"""CREATE TABLE {_TABLE} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        period_id uuid NOT NULL,
        number integer NOT NULL CHECK (number >= 1),
        replaces_id uuid,
        status varchar(10) NOT NULL
            CHECK (status IN ('preparing', 'looked_at', 'sent')),
        made_by uuid NOT NULL,
        looked_by uuid,
        looked_by_name varchar(200),
        looked_at timestamptz,
        sent_by uuid,
        sent_by_name varchar(200),
        sent_on date,
        sent_how varchar(500),
        CONSTRAINT uq_sent_files_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_sent_files_number UNIQUE (tenant_id, period_id, number),
        CONSTRAINT ck_sent_files_sent CHECK (status <> 'sent'
            OR (looked_by IS NOT NULL AND sent_by IS NOT NULL
                AND sent_on IS NOT NULL AND sent_how IS NOT NULL)),
        FOREIGN KEY (tenant_id, period_id)
            REFERENCES {_SCHEMA}.duty_periods (tenant_id, id) ON DELETE RESTRICT,
        FOREIGN KEY (tenant_id, replaces_id)
            REFERENCES {_TABLE} (tenant_id, id)
    )""")
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY sent_files_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_TABLE} TO app_user, app_admin")
    op.execute(f"""
    CREATE FUNCTION {_SCHEMA}.cr_sent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE'
           AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id) THEN
            RETURN OLD;  -- removed together with its tenant
        END IF;
        IF TG_OP = 'DELETE' OR OLD.status = 'sent' THEN
            RAISE EXCEPTION 'what was sent cannot be changed or removed';
        END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER cr_sent_frozen BEFORE UPDATE OR DELETE ON {_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.cr_sent_guard()"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM {_TABLE}) THEN
            RAISE EXCEPTION 'what was sent is still kept';
        END IF;
    END $$""")
    op.execute(f"DROP TABLE {_TABLE}")
    op.execute(f"DROP FUNCTION {_SCHEMA}.cr_sent_guard()")
    _rhythm("'monthly', 'quarterly', 'yearly', 'event'")
