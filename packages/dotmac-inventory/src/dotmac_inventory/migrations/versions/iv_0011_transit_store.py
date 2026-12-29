"""One store may hold goods on the way.

Revision ID: iv_0011_transit_store
Revises: iv_0010_count_approval

No kept store is chosen: transfers stay in one step until somebody chooses.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0011_transit_store"
down_revision = "iv_0010_count_approval"
branch_labels = None
depends_on = None

_TABLE = "warehouses"
_SCHEMA = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "holds_transit",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_inventory_warehouses_transit",
        _TABLE,
        ["tenant_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("holds_transit"),
    )


def downgrade() -> None:
    op.drop_index("uq_inventory_warehouses_transit", _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "holds_transit", schema=_SCHEMA)
