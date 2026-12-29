"""A day on which a record stopped being there.

One nullable column for each table. Going back drops the day, so it is refused
while anything is retired.

Revision ID: ni_0003_retired
Revises: ni_0002_site_position
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ni_0003_retired"
down_revision = "ni_0002_site_position"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netinv"
_TABLES = (
    "sites",
    "ports",
    "vlans",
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
                    RAISE EXCEPTION 'ni_0003_retired downgrade refuses while anything is retired';
                END IF;
            END $$;
            """
        )
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.drop_column(table, "retired_on", schema=_SCHEMA)
