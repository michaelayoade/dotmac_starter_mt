"""When an upgrade whose difference bounced goes back, and when the customer was
told.

Revision ID: su_0012_upgrade_taken_back
Revises: su_0011_buy_ahead

Tenant plane only. Both columns are new and start empty.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0012_upgrade_taken_back"
down_revision = "su_0011_buy_ahead"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_TABLE = "subscription_plan_changes"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if not _tenant_plane():
        return
    op.add_column(_TABLE, sa.Column("back_on", sa.Date()), schema=_SCHEMA)
    op.add_column(
        _TABLE,
        sa.Column("back_told_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.execute(
        f"GRANT UPDATE (back_on, back_told_at) ON {_SCHEMA}.{_TABLE} TO app_user;"
    )


def downgrade() -> None:
    if not _tenant_plane():
        return
    op.execute(f"LOCK TABLE {_SCHEMA}.{_TABLE} IN ACCESS EXCLUSIVE MODE;")
    found = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT count(*) FROM {_SCHEMA}.{_TABLE} WHERE back_on IS NOT NULL"  # noqa: S608
            )
        )
        .scalar_one()
    )
    if found:
        raise RuntimeError(f"{_TABLE} holds what was told; it is not thrown away")
    op.drop_column(_TABLE, "back_told_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "back_on", schema=_SCHEMA)
