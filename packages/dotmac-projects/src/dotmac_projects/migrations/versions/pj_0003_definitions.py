"""Tasks of their own, owners, template days, project members. Additive.

Revision ID: pj_0003_definitions
Revises: pj_0002_project_comments
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pj_0003_definitions"
down_revision = "pj_0002_project_comments"
branch_labels = None
REQUIRES: tuple[str, ...] = ("party_person_catalog.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_projects"
_PEOPLE = (
    ("projects", "owner_id"),
    ("project_templates", "owner_id"),
    ("project_template_tasks", "assignee_id"),
    ("project_tasks", "assignee_id"),
)


#: What hangs on a task, with the columns that name one.
_ON_A_TASK = (
    ("project_task_dependencies", ("task_id", "depends_on_task_id")),
    ("project_task_assignees", ("task_id",)),
    ("project_comments", ("task_id",)),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, column in _PEOPLE:
        op.add_column(table, sa.Column(column, sa.Uuid()), schema=_SCHEMA)
        op.create_foreign_key(
            f"fk_{table}_{column}",
            table,
            "parties",
            ["tenant_id", column],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema="public",
        )
    op.add_column("projects", sa.Column("template_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_projects_template",
        "projects",
        "project_templates",
        ["tenant_id", "template_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.add_column(
        "project_template_tasks",
        sa.Column("days", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    op.alter_column("project_tasks", "project_id", nullable=True, schema=_SCHEMA)
    for table, columns in _ON_A_TASK:
        op.alter_column(table, "project_id", nullable=True, schema=_SCHEMA)
        for column in columns:
            # the key with the project is not checked when there is none
            op.create_foreign_key(
                f"fk_{table}_{column}_own",
                table,
                "project_tasks",
                ["tenant_id", column],
                ["tenant_id", "id"],
                source_schema=_SCHEMA,
                referent_schema=_SCHEMA,
                ondelete="CASCADE",
            )
    op.execute(
        """
        CREATE TABLE mod_projects.project_members (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            project_id uuid NOT NULL,
            person_id uuid NOT NULL,
            role varchar(80),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_members_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_project_members_person
                UNIQUE (tenant_id, project_id, person_id),
            CONSTRAINT fk_project_members_project FOREIGN KEY (tenant_id, project_id)
                REFERENCES mod_projects.projects (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_project_members_person FOREIGN KEY (tenant_id, person_id)
                REFERENCES public.parties (tenant_id, id)
        );
        ALTER TABLE mod_projects.project_members ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_projects.project_members FORCE ROW LEVEL SECURITY;
        CREATE POLICY project_members_isolation ON mod_projects.project_members
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE ON mod_projects.project_members
            TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("project_members", schema=_SCHEMA)
    # a task of its own has nowhere to go back to
    for table, columns in _ON_A_TASK:
        for column in columns:
            op.drop_constraint(f"fk_{table}_{column}_own", table, schema=_SCHEMA)
        op.alter_column(table, "project_id", nullable=False, schema=_SCHEMA)
    op.alter_column("project_tasks", "project_id", nullable=False, schema=_SCHEMA)
    op.drop_column("project_template_tasks", "days", schema=_SCHEMA)
    op.drop_constraint("fk_projects_template", "projects", schema=_SCHEMA)
    op.drop_column("projects", "template_id", schema=_SCHEMA)
    for table, column in _PEOPLE:
        op.drop_constraint(f"fk_{table}_{column}", table, schema=_SCHEMA)
        op.drop_column(table, column, schema=_SCHEMA)
