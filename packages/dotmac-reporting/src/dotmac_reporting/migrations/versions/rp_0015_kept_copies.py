"""A kept copy says its number, the declaration and the zone; it is signed off
once, in a table of its own because a copy is never changed.

Revision ID: rp_0015_kept_copies
Revises: rp_0013_ready_reports
"""

from __future__ import annotations

from alembic import op

revision = "rp_0015_kept_copies"
down_revision = "rp_0013_ready_reports"
branch_labels = None
depends_on = None

S = "mod_reporting"
SIGNS = f"{S}.period_close_signatures"


def upgrade() -> None:
    op.execute(f"""ALTER TABLE {S}.period_closes
        ADD COLUMN number integer NOT NULL DEFAULT 1,
        ADD COLUMN declared_as varchar(64) NOT NULL DEFAULT '',
        ADD COLUMN zone varchar(64) NOT NULL DEFAULT '',
        DROP CONSTRAINT uq_period_closes_period,
        ADD CONSTRAINT uq_period_closes_period UNIQUE
            (tenant_id, report_ref, period_start, period_end, number)""")
    op.execute(f"""CREATE TABLE {SIGNS} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants (id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        close_id uuid NOT NULL,
        signed_by uuid NOT NULL,
        signed_at timestamptz NOT NULL,
        CONSTRAINT uq_period_close_signatures_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_period_close_signatures_close UNIQUE (tenant_id, close_id),
        CONSTRAINT fk_period_close_signatures_close
            FOREIGN KEY (tenant_id, close_id)
            REFERENCES {S}.period_closes (tenant_id, id) ON DELETE CASCADE
    )""")
    op.execute(
        f"CREATE TRIGGER rp_period_close_signatures_frozen BEFORE UPDATE OR DELETE "
        f"ON {SIGNS} FOR EACH ROW EXECUTE FUNCTION {S}.rp_close_guard()"
    )
    op.execute(f"ALTER TABLE {SIGNS} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {SIGNS} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY period_close_signatures_tenant_isolation ON {SIGNS} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {SIGNS} TO app_user, app_admin")


def downgrade() -> None:
    op.execute(f"DROP TABLE {SIGNS}")
    op.execute(f"""ALTER TABLE {S}.period_closes
        DROP CONSTRAINT uq_period_closes_period,
        DROP COLUMN number, DROP COLUMN declared_as, DROP COLUMN zone,
        ADD CONSTRAINT uq_period_closes_period UNIQUE
            (tenant_id, report_ref, period_start, period_end)""")
