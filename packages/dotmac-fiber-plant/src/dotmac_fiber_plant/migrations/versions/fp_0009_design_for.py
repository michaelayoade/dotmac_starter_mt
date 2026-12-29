"""The record a design is drawn for, and the key from a plant change to the
design it was built to.

Revision ID: fp_0009_design_for
Revises: fp_0008_designs_tests
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0009_design_for"
down_revision = "fp_0008_designs_tests"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"


def upgrade() -> None:
    op.add_column("designs", sa.Column("request_ref", sa.String(80)), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_fiber_changes_design",
        "changes",
        "designs",
        ["tenant_id", "design_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_fiber_changes_design", "changes", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column("designs", "request_ref", schema=_SCHEMA)
