"""A customer device retired: the day, and its number on the OLT set free.

A retired record stays and its serial stays with it; the same serial coming back
takes the record up again. Going back is refused while any device record holds
a day.

Revision ID: pn_0011_retired_devices
Revises: pn_0010_said_and_charged
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0011_retired_devices"
down_revision = "pn_0010_said_and_charged"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"
_NUMBER = "uq_pon_ont_registration_ref"


def upgrade() -> None:
    op.add_column("onts", sa.Column("retired_on", sa.Date()), schema=_SCHEMA)
    op.drop_constraint(_NUMBER, "onts", schema=_SCHEMA, type_="unique")
    op.create_index(
        _NUMBER,
        "onts",
        ["tenant_id", "registration_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("state <> 'retired'"),
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_SCHEMA}.onts NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM {_SCHEMA}.onts WHERE retired_on IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'pn_0011 downgrade refuses while anything is retired';
            END IF;
        END $$;
        """  # noqa: S608
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.onts FORCE ROW LEVEL SECURITY;")
    op.drop_index(_NUMBER, "onts", schema=_SCHEMA)
    op.create_unique_constraint(
        _NUMBER, "onts", ["tenant_id", "registration_ref"], schema=_SCHEMA
    )
    op.drop_column("onts", "retired_on", schema=_SCHEMA)
