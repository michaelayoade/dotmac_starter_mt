"""The contractor of a project is a party: the key its link declares.

Revision ID: pj_0013_contractor_key
Revises: pj_0012_contractor_view
"""

from __future__ import annotations

from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pj_0013_contractor_key"
down_revision = "pj_0012_contractor_view"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.create_foreign_key(
        "fk_projects_contractor_id",
        "projects",
        "parties",
        ["tenant_id", "contractor_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_projects_contractor_id",
        "projects",
        schema=_SCHEMA,
        type_="foreignkey",
    )
