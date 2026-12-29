"""A service loaded when the company moved in: its said day is marked.

Revision ID: su_0015_carried_in
Revises: su_0014_handovers

Tenant plane only. No row is changed: every one there is says no.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0015_carried_in"
down_revision = "su_0014_handovers"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_CHARGES = "subscription_line_charges"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if _tenant_plane():
        op.add_column(
            _CHARGES,
            sa.Column(
                "carried_in", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if _tenant_plane():
        op.drop_column(_CHARGES, "carried_in", schema=_SCHEMA)
