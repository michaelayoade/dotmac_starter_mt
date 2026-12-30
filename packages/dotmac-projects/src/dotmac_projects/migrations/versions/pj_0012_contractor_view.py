"""The contractor who delivers a project, and what they hand in.

Additive.

Revision ID: pj_0012_contractor_view
Revises: pj_0011_project_flow
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pj_0012_contractor_view"
down_revision = "pj_0011_project_flow"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"
_TABLE = f"{_SCHEMA}.project_job_papers"


def upgrade() -> None:
    op.add_column("projects", sa.Column("contractor_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column("projects", sa.Column("contractor_brief", sa.Text()), schema=_SCHEMA)
    op.execute(
        f"""
        CREATE TABLE {_TABLE} (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            project_id uuid NOT NULL,
            sequence integer NOT NULL,
            sort varchar(24) NOT NULL,
            note varchar(1000) NOT NULL,
            route_path text,
            status varchar(24) NOT NULL,
            sent_back_because varchar(400),
            of_former boolean NOT NULL DEFAULT false,
            handed_in_by uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_job_papers_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_project_job_papers_line
                UNIQUE (tenant_id, project_id, sequence),
            CONSTRAINT ck_project_job_papers_sort CHECK
                (sort IN ('route_revision', 'as_built', 'close_out')),
            CONSTRAINT ck_project_job_papers_status CHECK
                (status IN ('handed_in', 'accepted', 'sent_back')),
            CONSTRAINT fk_project_job_papers_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_project_job_papers_project_id
                FOREIGN KEY (tenant_id, project_id)
                REFERENCES {_SCHEMA}.projects (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY project_job_papers_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_table("project_job_papers", schema=_SCHEMA)
    op.drop_column("projects", "contractor_brief", schema=_SCHEMA)
    op.drop_column("projects", "contractor_id", schema=_SCHEMA)
