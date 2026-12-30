"""The port at each end of a link.

Four nullable columns. Going back drops which port each link used.

Revision ID: nt_0003_link_ports
Revises: nt_0002_suggested_feeder
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nt_0003_link_ports"
down_revision = "nt_0002_suggested_feeder"
branch_labels = None
depends_on = None

_SCHEMA = "mod_nettop"
_COLUMNS = (
    ("left_port_id", sa.Uuid()),
    ("left_port_name", sa.String(120)),
    ("right_port_id", sa.Uuid()),
    ("right_port_name", sa.String(120)),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("links", sa.Column(name, kind), schema=_SCHEMA)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("links", name, schema=_SCHEMA)
