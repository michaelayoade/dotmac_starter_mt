"""Money that went back: what is asked again, what a person decides, and when
the customer was told.

Revision ID: su_0010_bounce_and_asked_again
Revises: su_0009_movements

Tenant plane only. Every column is new and starts empty, so nothing that stands
is changed.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0010_bounce_and_asked_again"
down_revision = "su_0009_movements"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_CONTRACTS = "subscription_contracts"
_CHARGES = "subscription_line_charges"
_CHANGES = "subscription_plan_changes"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _columns() -> dict[str, list[sa.Column[object]]]:
    return {
        _CONTRACTS: [
            sa.Column("once_stop", sa.Boolean(), nullable=True),
            sa.Column(
                "setup_let_go", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
            _moment("bounce_waits_since"),
            sa.Column("bounce_told", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("bounce_words", sa.String(400), nullable=True),
        ],
        _CHARGES: [
            sa.Column("bounce_stop_on", sa.Date(), nullable=True),
            _moment("bounce_told_at"),
            _moment("bounce_asked_at"),
            _moment("bounce_decided_at"),
            sa.Column("bounce_needs", sa.Numeric(20, 6), nullable=True),
        ],
        _CHANGES: [
            sa.Column("asked_spans", sa.JSON(), nullable=False, server_default="[]"),
        ],
    }


def upgrade() -> None:
    if not _tenant_plane():
        return
    for table, columns in _columns().items():
        for column in columns:
            op.add_column(table, column, schema=_SCHEMA)
    # these two tables are updated by named columns only
    for table in (_CHARGES, _CHANGES):
        named = ", ".join(column.name for column in _columns()[table])
        op.execute(f"GRANT UPDATE ({named}) ON {_SCHEMA}.{table} TO app_user;")


def downgrade() -> None:
    if not _tenant_plane():
        return
    bind = op.get_bind()
    held = {
        _CONTRACTS: "once_stop IS NOT NULL OR setup_let_go "
        "OR bounce_waits_since IS NOT NULL OR bounce_words IS NOT NULL",
        _CHARGES: "bounce_stop_on IS NOT NULL OR bounce_asked_at IS NOT NULL",
        _CHANGES: "json_array_length(asked_spans) > 0",
    }
    for table, where in held.items():
        op.execute(f"LOCK TABLE {_SCHEMA}.{table} IN ACCESS EXCLUSIVE MODE;")
        found = bind.execute(
            sa.text(f"SELECT count(*) FROM {_SCHEMA}.{table} WHERE {where}")  # noqa: S608
        ).scalar_one()
        if found:
            raise RuntimeError(
                f"{table} holds what was asked or decided; it is not thrown away"
            )
    for table, columns in _columns().items():
        for column in columns:
            op.drop_column(table, column.name, schema=_SCHEMA)
