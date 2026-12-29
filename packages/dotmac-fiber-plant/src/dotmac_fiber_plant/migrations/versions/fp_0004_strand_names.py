"""A strand has a name a person can pick it by.

Cable, number and colour; filled for the strands already there. Going back only
drops the name, which the other columns say again.

Revision ID: fp_0004_strand_names
Revises: fp_0003_retired
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0004_strand_names"
down_revision = "fp_0003_retired"
branch_labels = None
depends_on = None

_SCHEMA = "mod_fiber"


def upgrade() -> None:
    op.add_column(
        "strands",
        sa.Column("label", sa.String(140), nullable=False, server_default=""),
        schema=_SCHEMA,
    )
    for table in ("strands", "cables"):
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        UPDATE {_SCHEMA}.strands AS s
        SET label = left(c.code || ' / ' || s.ordinal || ' ' || s.colour_code, 140)
        FROM {_SCHEMA}.cables AS c
        WHERE c.tenant_id = s.tenant_id AND c.id = s.cable_id
        """
    )
    for table in ("strands", "cables"):
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.drop_column("strands", "label", schema=_SCHEMA)
