"""Until when an address or a delegated range is held for a move.

Revision ID: ip_0005_held_until
Revises: ip_0004_import_idempotency
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ip_0005_held_until"
down_revision = "ip_0004_import_idempotency"
branch_labels = None
depends_on = None

_SCHEMA = "mod_ipam"
_TABLES = ("ipv4_addresses", "ipv6_delegated_prefixes")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("held_until", sa.DateTime(timezone=True)),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_column(table, "held_until", schema=_SCHEMA)
