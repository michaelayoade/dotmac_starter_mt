"""Which layout an issued document was drawn with, and what drew it.

Additive: the register stays add-only; older rows say neither.

Revision ID: dr_0004_layout
Revises: dr_0003_source
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "dr_0004_layout"
down_revision = "dr_0003_source"
branch_labels = None
depends_on = None

_SCHEMA = "mod_docrender"
_TABLE = "issued_documents"


def upgrade() -> None:
    for name, size in (("layout_ref", 200), ("renderer", 64)):
        op.add_column(
            _TABLE, sa.Column(name, sa.String(size), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM mod_docrender.issued_documents WHERE "
            "layout_ref IS NOT NULL OR renderer IS NOT NULL LIMIT 1"
        )
    )
    if held.first() is not None:
        raise RuntimeError("cannot downgrade: how documents were drawn is lost")
    op.drop_column(_TABLE, "renderer", schema=_SCHEMA)
    op.drop_column(_TABLE, "layout_ref", schema=_SCHEMA)
