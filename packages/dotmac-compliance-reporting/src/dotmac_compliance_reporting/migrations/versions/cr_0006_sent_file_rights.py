"""A sending says which rights its file asks. Files from before say nothing (NULL):
they are read only by who reads all of this module."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0006_sent_file_rights"
down_revision = "cr_0005_filing_layer_gone"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sent_files", sa.Column("data_rights", sa.Text()), schema="mod_compliance"
    )


def downgrade() -> None:
    op.drop_column("sent_files", "data_rights", schema="mod_compliance")
