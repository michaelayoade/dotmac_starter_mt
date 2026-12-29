"""A day on which a record stopped being there.

One nullable column for each table. Going back drops the day, so it is refused
while anything is retired.

Revision ID: pn_0005_retired
Revises: pn_0004_found_onts
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0005_retired"
down_revision = "pn_0004_found_onts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_pon"
_TABLES = (
    "olts",
    "pon_ports",
)


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("retired_on", sa.Date()), schema=_SCHEMA)


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM {_SCHEMA}.{table} WHERE retired_on IS NOT NULL
                ) THEN
                    RAISE EXCEPTION 'pn_0005_retired downgrade refuses while anything is retired';
                END IF;
            END $$;
            """
        )
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.drop_column(table, "retired_on", schema=_SCHEMA)
