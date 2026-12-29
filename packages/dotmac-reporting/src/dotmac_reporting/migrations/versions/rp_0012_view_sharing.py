"""A saved report is shared with roles, sits on a dashboard and has a day on
which people are told to read it.

Revision ID: rp_0012_view_sharing
Revises: rp_0010_export_layouts
"""

from __future__ import annotations

from alembic import op

revision = "rp_0012_view_sharing"
down_revision = "rp_0010_export_layouts"
branch_labels = None
depends_on = None
VIEWS = "mod_reporting.saved_views"
TABLE = "mod_reporting.view_schedules"


def upgrade() -> None:
    op.execute(
        f"ALTER TABLE {VIEWS} "
        "ADD COLUMN shared_roles jsonb NOT NULL DEFAULT '[]', "
        "ADD COLUMN dashboard varchar(80)"
    )
    op.execute(f"""CREATE TABLE {TABLE} (
        id uuid PRIMARY KEY,
        tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        view_id uuid NOT NULL,
        cadence varchar(10) NOT NULL
            CHECK (cadence IN ('daily', 'weekly', 'monthly')),
        day integer NOT NULL CHECK (day BETWEEN 0 AND 28),
        people jsonb NOT NULL,
        roles jsonb NOT NULL,
        next_on date NOT NULL,
        active boolean NOT NULL,
        CONSTRAINT uq_view_schedules_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_view_schedules_view UNIQUE (tenant_id, view_id),
        FOREIGN KEY (tenant_id, view_id)
            REFERENCES {VIEWS} (tenant_id, id) ON DELETE CASCADE
    )""")
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY view_schedules_tenant_isolation ON {TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {TABLE} TO app_user, app_admin")


def downgrade() -> None:
    op.execute(f"DROP TABLE {TABLE}")
    op.execute(f"ALTER TABLE {VIEWS} DROP COLUMN shared_roles, DROP COLUMN dashboard")
