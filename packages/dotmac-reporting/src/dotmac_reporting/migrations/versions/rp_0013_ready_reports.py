"""An organisation's choices over ready-made reports.

Revision ID: rp_0013_ready_reports
Revises: rp_0012_view_sharing
"""

from __future__ import annotations

from alembic import op

revision = "rp_0013_ready_reports"
down_revision = "rp_0012_view_sharing"
branch_labels = None
depends_on = None

TABLE = "mod_reporting.ready_report_choices"


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {TABLE} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        code varchar(120) NOT NULL,
        hidden boolean NOT NULL,
        name varchar(120),
        shape jsonb,
        dashboard varchar(80),
        changed_by_id uuid NOT NULL,
        CONSTRAINT uq_ready_report_choices_code UNIQUE (tenant_id, code)
    )""")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY ready_report_choices_tenant_isolation ON {TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO app_user, app_admin")


def downgrade() -> None:
    op.execute(f"DROP TABLE {TABLE}")
