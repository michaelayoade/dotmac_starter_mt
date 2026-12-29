"""The agreed hourly rates of a project, by the day each holds from; which draft
line an hour was billed on, or why none will be.

Revision ID: pj_0008_billed_time
Revises: pj_0007_task_progress
"""

import sqlalchemy as sa

from alembic import op

revision = "pj_0008_billed_time"
down_revision = "pj_0007_task_progress"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"
_TABLE = f"{_SCHEMA}.project_billing_rates"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE mod_projects.project_billing_rates (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            project_id uuid NOT NULL,
            holds_from date NOT NULL,
            currency varchar(3) NOT NULL,
            rate numeric(20, 6) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_billing_rates_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_project_billing_rates_day
                UNIQUE (tenant_id, project_id, holds_from),
            CONSTRAINT ck_project_billing_rates_rate CHECK (rate > 0),
            CONSTRAINT fk_project_billing_rates_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_project_billing_rates_project
                FOREIGN KEY (tenant_id, project_id)
                REFERENCES mod_projects.projects (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY project_billing_rates_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user")
    op.add_column(
        "project_time_entries",
        sa.Column("billed_line_id", sa.Uuid()),
        schema=_SCHEMA,
    )
    op.add_column(
        "project_time_entries",
        sa.Column("closed_note", sa.String(200)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("project_time_entries", "closed_note", schema=_SCHEMA)
    op.drop_column("project_time_entries", "billed_line_id", schema=_SCHEMA)
    op.drop_table("project_billing_rates", schema=_SCHEMA)
