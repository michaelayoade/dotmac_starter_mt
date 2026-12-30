"""A look keeps which files were looked at."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0007_looked_files"
down_revision = "cr_0009_headcount"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sent_files", sa.Column("looked_files", sa.Text()), schema="mod_compliance"
    )


def downgrade() -> None:
    op.drop_column("sent_files", "looked_files", schema="mod_compliance")
