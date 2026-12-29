"""The warning that a prepaid service's paid time ends is kept on the period it
named, so that a stop can ask when its customer was told; with the day of that
end, so that a warning about another day is not taken for this one.

Revision ID: su_0016_end_told_key
Revises: su_0015_carried_in

Tenant plane only. No row is changed: none says a warning was given.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0016_end_told_key"
down_revision = "su_0015_carried_in"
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
            sa.Column("end_told_key", sa.String(200), nullable=True),
            schema=_SCHEMA,
        )
        op.add_column(
            _CHARGES,
            sa.Column("end_told_on", sa.Date(), nullable=True),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if _tenant_plane():
        op.drop_column(_CHARGES, "end_told_on", schema=_SCHEMA)
        op.drop_column(_CHARGES, "end_told_key", schema=_SCHEMA)
