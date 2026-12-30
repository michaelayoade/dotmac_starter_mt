"""An ended service keeps who said that nothing more is billed, when and why.
Additive, no new right. Empty: nobody has, which is every service there is.

Revision ID: su_0018_nothing_more
Revises: su_0017_coverage_check

Tenant plane only.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0018_nothing_more"
down_revision = "su_0017_coverage_check"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_COLUMNS = (
    ("nothing_more_at", sa.DateTime(timezone=True)),
    ("nothing_more_by", sa.Uuid()),
    ("nothing_more_why", sa.String(400)),
)


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if _tenant_plane():
        for name, kind in _COLUMNS:
            op.add_column(
                "subscription_contracts",
                sa.Column(name, kind, nullable=True),
                schema=_SCHEMA,
            )


def downgrade() -> None:
    if _tenant_plane():
        for name, _ in reversed(_COLUMNS):
            op.drop_column("subscription_contracts", name, schema=_SCHEMA)
