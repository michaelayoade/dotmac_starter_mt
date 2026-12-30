"""Whether what a plan sells needs a yes from coverage before an order goes on:
by the company's rule, needed, or not needed.

Revision ID: su_0017_coverage_check
Revises: su_0016_end_told_key

Tenant plane only. Every plan there is keeps the company's rule.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0017_coverage_check"
down_revision = "su_0016_end_told_key"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if _tenant_plane():
        op.add_column(
            "offers",
            sa.Column(
                "coverage_check",
                sa.String(16),
                nullable=False,
                server_default="company_rule",
            ),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if _tenant_plane():
        op.drop_column("offers", "coverage_check", schema=_SCHEMA)
