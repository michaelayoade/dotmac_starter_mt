"""What a visit said of an old device, and the charge for one that stayed away.

Revision ID: pn_0010_said_and_charged
Revises: pn_0009_whose_and_due_back
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "pn_0010_said_and_charged"
down_revision = "pn_0009_whose_and_due_back"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"


def _columns() -> tuple[tuple[str, Any], ...]:
    return (
        ("old_device_said", sa.String(16)),
        ("charge_amount", sa.Numeric(18, 4)),
        ("charge_currency", sa.String(3)),
        ("charge_tax", sa.String(80)),
        ("charge_includes_tax", sa.Boolean()),
        ("charge_account", sa.Uuid()),
        ("charge_ref", sa.String(120)),
        ("charged_at", sa.DateTime(timezone=True)),
        ("charge_taken_back_at", sa.DateTime(timezone=True)),
    )


def upgrade() -> None:
    for name, kind in _columns():
        op.add_column("onts", sa.Column(name, kind), schema=_SCHEMA)


def downgrade() -> None:
    for name, _ in reversed(_columns()):
        op.drop_column("onts", name, schema=_SCHEMA)
