"""A key for a connection may name the application it is for.

Rows are not touched: an existing key names none and gains nothing.

Revision ID: 0077_key_for_application
Revises: 0076_staff_outside_sign_in
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0077_key_for_application"
down_revision = "0076_staff_outside_sign_in"
branch_labels = None
depends_on = None

_TABLE = "machine_credentials"
_CHECK = "ck_machine_credentials_for_application"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("for_application", sa.String(64), nullable=True))
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "for_application IS NULL OR ("
        "source_application IS NOT NULL "
        "AND source_application = 'connection-key' "
        "AND length(for_application) > 1 "
        "AND trim(for_application) = for_application)",
    )


def downgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.drop_column(_TABLE, "for_application")
