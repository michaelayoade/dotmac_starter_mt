"""A corrected document is a new one that points to the old.

Additive: the register stays add-only, so the old row is not touched.

Revision ID: dr_0002_corrections
Revises: dr_0001_issued_documents
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "dr_0002_corrections"
down_revision = "dr_0001_issued_documents"
branch_labels = None
depends_on = None

_SCHEMA = "mod_docrender"
_TABLE = "issued_documents"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("replaces", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_unique_constraint(
        "uq_issued_documents_replaces",
        _TABLE,
        ["tenant_id", "replaces"],
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_issued_documents_replaces",
        _TABLE,
        _TABLE,
        ["tenant_id", "replaces"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM mod_docrender.issued_documents "
            "WHERE replaces IS NOT NULL LIMIT 1"
        )
    )
    if held.first() is not None:
        raise RuntimeError("cannot downgrade: which document was corrected is lost")
    op.drop_constraint(
        "fk_issued_documents_replaces", _TABLE, schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_constraint(
        "uq_issued_documents_replaces", _TABLE, schema=_SCHEMA, type_="unique"
    )
    op.drop_column(_TABLE, "replaces", schema=_SCHEMA)
