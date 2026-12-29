"""Whether a splitter port is free, reserved or used.

Revision ID: fp_0007_port_use
Revises: fp_0006_point_capacity
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0007_port_use"
down_revision = "fp_0006_point_capacity"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"
_TABLE = "splitter_ports"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("use", sa.String(8), nullable=False, server_default="free"),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("reserved_for", sa.String(200), nullable=True),
        schema=_SCHEMA,
    )
    # the organisation rule is off for this one step, by the tables' owner: with
    # it on, the cable ends are hidden and every port would read as free
    for name in (_TABLE, "terminations"):
        op.execute(f"ALTER TABLE {_SCHEMA}.{name} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"UPDATE {_SCHEMA}.{_TABLE} AS p SET use = 'used' WHERE EXISTS "
        f"(SELECT 1 FROM {_SCHEMA}.terminations AS t "
        "WHERE t.tenant_id = p.tenant_id AND t.port_ref = p.id::text)"
    )
    for name in (_TABLE, "terminations"):
        op.execute(f"ALTER TABLE {_SCHEMA}.{name} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_column(_TABLE, "reserved_for", schema=_SCHEMA)
    op.drop_column(_TABLE, "use", schema=_SCHEMA)
