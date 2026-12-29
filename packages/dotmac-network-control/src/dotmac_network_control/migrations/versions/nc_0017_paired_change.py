"""A change that follows another, and since when a peer is not confirmed.

A change with ``after_change_id`` waits for that one and takes no place of its
own among the open changes of its device. Going back cancels the ones that
still wait.

Revision ID: nc_0017_paired_change
Revises: nc_0016_peers_profiles
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0017_paired_change"
down_revision = "nc_0016_peers_profiles"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netctrl"
_TABLE = "device_changes"
_INDEX = "uq_netctrl_one_open_change"
_OPEN = "state IN ('approval', 'approved', 'waiting', 'unknown')"


def _index(where: str) -> None:
    op.create_index(
        _INDEX,
        _TABLE,
        ["tenant_id", "access_id", "closes"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("after_change_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_netctrl_change_after",
        _TABLE,
        _TABLE,
        ["tenant_id", "after_change_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    _index(f"{_OPEN} AND after_change_id IS NULL")
    op.add_column(
        "wireguard_peers",
        sa.Column("unsettled_since", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("wireguard_peers", "unsettled_since", schema=_SCHEMA)
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    op.execute(
        "UPDATE mod_netctrl.device_changes SET state = 'cancelled' "
        "WHERE after_change_id IS NOT NULL AND state IN ('approval', 'approved')"
    )
    op.drop_constraint(
        "fk_netctrl_change_after", _TABLE, schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column(_TABLE, "after_change_id", schema=_SCHEMA)
    _index(_OPEN)
