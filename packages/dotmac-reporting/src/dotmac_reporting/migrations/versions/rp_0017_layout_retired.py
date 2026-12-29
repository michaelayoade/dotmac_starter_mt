"""A day from which a file layout is retired; it stays with its versions.

Revision ID: rp_0017_layout_retired
Revises: rp_0016_filed_layer_gone
"""

import sqlalchemy as sa

from alembic import op

revision = "rp_0017_layout_retired"
down_revision = "rp_0016_filed_layer_gone"
branch_labels = None
depends_on = None

_SCHEMA = "mod_reporting"


def upgrade() -> None:
    op.add_column(
        "file_layouts",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("file_layouts", "retired_on", schema=_SCHEMA)
