"""Who does a template step, documents to collect, whom a project is about.

Revision ID: pj_0004_steps
Revises: pj_0004_types_time_milestones
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pj_0004_steps"
down_revision = "pj_0004_types_time_milestones"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def _document_columns(table: str) -> None:
    op.add_column(table, sa.Column("document", sa.String(200)), schema=_SCHEMA)
    op.add_column(
        table,
        sa.Column(
            "document_optional",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )


def upgrade() -> None:
    op.add_column(
        "project_template_tasks",
        sa.Column("doer", sa.String(8), nullable=False, server_default="named"),
        schema=_SCHEMA,
    )
    op.add_column(
        "project_template_tasks",
        sa.Column("doer_role", sa.String(120)),
        schema=_SCHEMA,
    )
    _document_columns("project_template_tasks")
    _document_columns("project_tasks")
    op.add_column(
        "project_tasks", sa.Column("given_because", sa.Text()), schema=_SCHEMA
    )
    op.add_column("projects", sa.Column("about_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_projects_about_id",
        "projects",
        "parties",
        ["tenant_id", "about_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
    )


def downgrade() -> None:
    op.drop_constraint("fk_projects_about_id", "projects", schema=_SCHEMA)
    op.drop_column("projects", "about_id", schema=_SCHEMA)
    op.drop_column("project_tasks", "given_because", schema=_SCHEMA)
    for table in ("project_tasks", "project_template_tasks"):
        op.drop_column(table, "document_optional", schema=_SCHEMA)
        op.drop_column(table, "document", schema=_SCHEMA)
    op.drop_column("project_template_tasks", "doer_role", schema=_SCHEMA)
    op.drop_column("project_template_tasks", "doer", schema=_SCHEMA)
