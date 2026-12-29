"""The cable end a PON port runs to, by id. Text typed before stays.

Revision ID: pn_0008_fibre_end
Revises: pn_0007_service_kept
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0008_fibre_end"
down_revision = "pn_0007_service_kept"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"


def upgrade() -> None:
    op.add_column("pon_ports", sa.Column("fibre_end_id", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("pon_ports", "fibre_end_id", schema=_SCHEMA)
