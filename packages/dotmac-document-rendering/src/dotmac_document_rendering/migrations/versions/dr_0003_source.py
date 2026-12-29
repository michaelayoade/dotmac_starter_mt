"""What an issued document was made from: the record's version and the approval.

Additive: the register stays add-only; older rows say neither.

Revision ID: dr_0003_source
Revises: dr_0002_corrections
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "dr_0003_source"
down_revision = "dr_0002_corrections"
branch_labels = None
depends_on = None

_SCHEMA = "mod_docrender"
_TABLE = "issued_documents"


def upgrade() -> None:
    for name, size in (("source_version", 64), ("approval_ref", 200)):
        op.add_column(
            _TABLE, sa.Column(name, sa.String(size), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM mod_docrender.issued_documents WHERE "
            "source_version IS NOT NULL OR approval_ref IS NOT NULL LIMIT 1"
        )
    )
    if held.first() is not None:
        raise RuntimeError("cannot downgrade: what documents were made from is lost")
    op.drop_column(_TABLE, "approval_ref", schema=_SCHEMA)
    op.drop_column(_TABLE, "source_version", schema=_SCHEMA)
