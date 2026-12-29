"""Project types, milestones, hours; what a project is for and its budget.

Additive.

Revision ID: pj_0004_types_time_milestones
Revises: pj_0003_definitions
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pj_0004_types_time_milestones"
down_revision = "pj_0003_definitions"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"
_NEW = ("project_time_entries", "project_milestones", "project_types")
_ON_PROJECT = (
    ("project_type_id", sa.Uuid()),
    ("customer_id", sa.Uuid()),
    ("ticket_id", sa.Uuid()),
    ("ticket_name", sa.String(240)),
    ("order_id", sa.Uuid()),
    ("order_name", sa.String(240)),
    ("quote_id", sa.Uuid()),
    ("quote_name", sa.String(240)),
    ("budget_amount", sa.Numeric(20, 6)),
    ("budget_currency", sa.String(3)),
    ("order_line_id", sa.Uuid()),
    ("order_cancelled_at", sa.DateTime(timezone=True)),
)


def _isolate(table: str) -> None:
    name = f"{_SCHEMA}.{table}"
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO app_user")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE mod_projects.project_types (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            name varchar(120) NOT NULL,
            active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_types_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_project_types_name UNIQUE (tenant_id, name),
            CONSTRAINT fk_project_types_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE
        );
        CREATE TABLE mod_projects.project_milestones (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            project_id uuid NOT NULL,
            name varchar(200) NOT NULL,
            due_on date NOT NULL,
            task_id uuid,
            status varchar(24) NOT NULL,
            reached_on date,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_milestones_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT ck_project_milestones_status CHECK
                (status IN ('open', 'achieved', 'missed', 'canceled')),
            CONSTRAINT fk_project_milestones_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_project_milestones_project_id
                FOREIGN KEY (tenant_id, project_id)
                REFERENCES mod_projects.projects (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_project_milestones_task_id
                FOREIGN KEY (tenant_id, task_id)
                REFERENCES mod_projects.project_tasks (tenant_id, id)
                ON DELETE RESTRICT
        );
        CREATE TABLE mod_projects.project_time_entries (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            project_id uuid NOT NULL,
            task_id uuid,
            person_id uuid NOT NULL,
            worked_on date NOT NULL,
            hours numeric(20, 6) NOT NULL,
            note varchar(500),
            status varchar(24) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_project_time_entries_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT ck_project_time_entries_hours CHECK (hours >= 0),
            CONSTRAINT ck_project_time_entries_status CHECK
                (status IN ('recorded', 'approved', 'returned')),
            CONSTRAINT fk_project_time_entries_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_project_time_entries_project_id
                FOREIGN KEY (tenant_id, project_id)
                REFERENCES mod_projects.projects (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_project_time_entries_task_id
                FOREIGN KEY (tenant_id, task_id)
                REFERENCES mod_projects.project_tasks (tenant_id, id)
                ON DELETE RESTRICT,
            CONSTRAINT fk_project_time_entries_person_id
                FOREIGN KEY (tenant_id, person_id)
                REFERENCES public.parties (tenant_id, id)
        );
        """
    )
    for table in _NEW:
        _isolate(table)
    for column, held in _ON_PROJECT:
        op.add_column("projects", sa.Column(column, held), schema=_SCHEMA)
    op.add_column(
        "project_templates", sa.Column("project_type_id", sa.Uuid()), schema=_SCHEMA
    )
    for table in ("projects", "project_templates"):
        op.create_foreign_key(
            f"fk_{table}_project_type_id",
            table,
            "project_types",
            ["tenant_id", "project_type_id"],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
        )
    op.create_foreign_key(
        "fk_projects_customer_id",
        "projects",
        "parties",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
    )
    op.create_check_constraint(
        "ck_projects_budget_amount",
        "projects",
        "budget_amount IS NULL OR budget_currency IS NOT NULL",
        schema=_SCHEMA,
    )
    op.add_column(
        "project_templates", sa.Column("sold_ref", sa.String(240)), schema=_SCHEMA
    )
    op.create_unique_constraint(
        "uq_project_templates_tenant_sold_ref",
        "project_templates",
        ["tenant_id", "sold_ref"],
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_projects_tenant_order_line",
        "projects",
        ["tenant_id", "order_line_id"],
        schema=_SCHEMA,
    )
    op.add_column(
        "project_template_tasks",
        sa.Column("opens_visit", sa.Boolean(), nullable=False, server_default="false"),
        schema=_SCHEMA,
    )
    for table in ("project_template_tasks", "project_tasks"):
        op.add_column(
            table,
            sa.Column(
                "starts_service", sa.Boolean(), nullable=False, server_default="false"
            ),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    for table in _NEW:
        held = op.get_bind().exec_driver_sql(
            f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.{table})"  # noqa: S608
        )
        if held.scalar():
            raise RuntimeError(f"refusing to downgrade: {table} still holds rows")
    for table in ("project_tasks", "project_template_tasks"):
        op.drop_column(table, "starts_service", schema=_SCHEMA)
    op.drop_column("project_template_tasks", "opens_visit", schema=_SCHEMA)
    op.drop_constraint("uq_projects_tenant_order_line", "projects", schema=_SCHEMA)
    op.drop_constraint(
        "uq_project_templates_tenant_sold_ref", "project_templates", schema=_SCHEMA
    )
    op.drop_column("project_templates", "sold_ref", schema=_SCHEMA)
    op.drop_constraint("ck_projects_budget_amount", "projects", schema=_SCHEMA)
    op.drop_constraint("fk_projects_customer_id", "projects", schema=_SCHEMA)
    for table in ("projects", "project_templates"):
        op.drop_constraint(f"fk_{table}_project_type_id", table, schema=_SCHEMA)
    op.drop_column("project_templates", "project_type_id", schema=_SCHEMA)
    for column, _ in reversed(_ON_PROJECT):
        op.drop_column("projects", column, schema=_SCHEMA)
    for table in _NEW:
        op.drop_table(table, schema=_SCHEMA)
