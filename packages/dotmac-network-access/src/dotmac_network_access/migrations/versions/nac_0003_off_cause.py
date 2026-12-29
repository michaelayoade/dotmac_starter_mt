"""Who switched a login off and why: what the system switched off it switches on
again when the reason is gone; what staff switched off stays off.

Revision ID: nac_0003_off_cause
Revises: nac_0002_logins
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0003_off_cause"
down_revision = "nac_0002_logins"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netaccess"
_COLUMNS = (
    ("off_cause", sa.String(20)),
    ("off_why", sa.String(255)),
    ("off_by", sa.Uuid()),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column(
            "access_logins", sa.Column(name, kind, nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("access_logins", name, schema=_SCHEMA)
