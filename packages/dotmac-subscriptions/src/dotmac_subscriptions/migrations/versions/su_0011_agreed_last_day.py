"""The agreed last day of an ended subscription, apart from what was asked.

Revision ID: su_0011_agreed_last_day
Revises: su_0010_bounce_and_asked_again

Tenant plane only.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0011_agreed_last_day"
down_revision = "su_0010_bounce_and_asked_again"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("subscriptions"):
        return
    op.add_column(
        "subscription_contracts",
        sa.Column("agreed_last_day", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("subscriptions"):
        return
    op.drop_column("subscription_contracts", "agreed_last_day", schema=_SCHEMA)
