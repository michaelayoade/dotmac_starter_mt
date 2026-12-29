"""Whether another system charges a service.

Revision ID: su_0013_charged_elsewhere
Revises: su_0012_upgrade_taken_back

Tenant plane only. The column is new and says no for every service there is.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0013_charged_elsewhere"
down_revision = "su_0012_upgrade_taken_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_TABLE = "subscription_contracts"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if not _tenant_plane():
        return
    op.add_column(
        _TABLE,
        sa.Column(
            "charged_elsewhere", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if not _tenant_plane():
        return
    op.execute(f"LOCK TABLE {_SCHEMA}.{_TABLE} IN ACCESS EXCLUSIVE MODE;")
    found = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT count(*) FROM {_SCHEMA}.{_TABLE} WHERE charged_elsewhere"  # noqa: S608
            )
        )
        .scalar_one()
    )
    if found:
        raise RuntimeError(f"{_TABLE} says who is charged elsewhere; it is kept")
    op.drop_column(_TABLE, "charged_elsewhere", schema=_SCHEMA)
