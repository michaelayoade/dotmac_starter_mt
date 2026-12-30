"""A day from which a document library is retired; it stays.

Revision ID: do_0002_library_retired
Revises: do_0001_documents
"""

import sqlalchemy as sa

from alembic import op

revision = "do_0002_library_retired"
down_revision = "do_0001_documents"
branch_labels = None
depends_on = None

_SCHEMA = "mod_documents"


def upgrade() -> None:
    op.add_column(
        "document_libraries",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("document_libraries", "retired_on", schema=_SCHEMA)
