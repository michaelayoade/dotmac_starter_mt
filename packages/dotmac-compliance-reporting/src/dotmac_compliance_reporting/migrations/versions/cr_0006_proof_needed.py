"""A duty may need proof of filing before a period of it counts as done.

One column, off for every duty there is. Nothing is filled in.

Revision ID: cr_0006_proof_needed
Revises: cr_0006_sent_file_rights
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0006_proof_needed"
down_revision = "cr_0006_sent_file_rights"
branch_labels = None
depends_on = None

_S, _T = "mod_compliance", "reporting_obligations"


def upgrade() -> None:
    op.add_column(
        _T,
        sa.Column("proof_needed", sa.Boolean(), nullable=False, server_default="false"),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column(_T, "proof_needed", schema=_S)
