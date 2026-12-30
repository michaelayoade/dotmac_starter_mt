"""One licence line per installation (D-650).

A customer's two installations of one product shared a line: the second
licence replaced the first, and withdrawing one withdrew both.

Revision ID: li_0003_installation_line
Revises: li_0002_licence_requests
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "li_0003_installation_line"
down_revision = "li_0002_licence_requests"
branch_labels = None
depends_on = None

_SCHEMA = "mod_licensing"


def upgrade() -> None:
    op.add_column(
        "licences",
        sa.Column(
            "installation_ref", sa.String(200), nullable=False, server_default=""
        ),
        schema=_SCHEMA,
    )
    # a line made before this takes the installation of its newest version
    op.execute(
        "UPDATE mod_licensing.licences AS l SET installation_ref = COALESCE("
        "(SELECT i.deployment_ref FROM mod_licensing.licence_issuances AS i "
        "WHERE i.licence_id = l.id ORDER BY i.version DESC LIMIT 1), '')"
    )
    op.drop_constraint(
        "uq_licences_subject_product_generation", "licences", schema=_SCHEMA
    )
    op.create_unique_constraint(
        "uq_licences_subject_product_installation",
        "licences",
        ["subject_ref", "product_code", "installation_ref", "generation"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.execute("LOCK TABLE mod_licensing.licences IN ACCESS EXCLUSIVE MODE")
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM mod_licensing.licences "
            "WHERE installation_ref <> '')"
        )
        .scalar_one()
    ):
        raise RuntimeError("li_0003_installation_line refuses to merge installations")
    op.drop_constraint(
        "uq_licences_subject_product_installation", "licences", schema=_SCHEMA
    )
    op.create_unique_constraint(
        "uq_licences_subject_product_generation",
        "licences",
        ["subject_ref", "product_code", "generation"],
        schema=_SCHEMA,
    )
    op.drop_column("licences", "installation_ref", schema=_SCHEMA)
