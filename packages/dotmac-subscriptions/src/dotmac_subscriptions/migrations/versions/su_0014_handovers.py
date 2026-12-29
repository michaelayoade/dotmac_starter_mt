"""Handing a service over to charging here: the day said, and its record.

Revision ID: su_0014_handovers
Revises: su_0013_charged_elsewhere

Tenant plane only. Every new column is empty or says no for what there is.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "su_0014_handovers"
down_revision = "su_0013_charged_elsewhere"
branch_labels = None
depends_on = None

_SCHEMA = "mod_subscriptions"
_HANDOVERS = "subscription_handovers"
_LINES = "subscription_handover_lines"
_CHARGES = "subscription_line_charges"
_CONTRACTS = "subscription_contracts"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True))


def _guard(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    # a record of what was said: never changed, never deleted
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user;")


def upgrade() -> None:
    if not _tenant_plane():
        return
    for column in (
        sa.Column("elsewhere_periods", sa.Integer(), nullable=True),
        _moment("gap_asked_until"),
        sa.Column("pause_from", sa.Date(), nullable=True),
    ):
        op.add_column(_CHARGES, column, schema=_SCHEMA)
    op.add_column(
        _CONTRACTS,
        sa.Column("usage_here_from", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _CONTRACTS,
        sa.Column(
            "one_time_here", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _HANDOVERS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("reference", sa.String(120), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("direction", sa.String(20), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("why", sa.String(400), nullable=False),
        sa.Column("said_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("replaces", sa.String(120), nullable=True),
        sa.Column("pause_included", sa.Boolean(), nullable=True),
        _moment("acknowledged_at"),
        sa.Column("acknowledged_with", sa.String(200), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [f"{_SCHEMA}.{_CONTRACTS}.tenant_id", f"{_SCHEMA}.{_CONTRACTS}.id"],
            ondelete="CASCADE",
            name="fk_subscription_handovers_contract",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_subscription_handovers_id"),
        sa.UniqueConstraint(
            "tenant_id", "reference", name="uq_subscription_handovers_reference"
        ),
        sa.CheckConstraint(
            "direction IN ('from_elsewhere', 'to_elsewhere', 'nothing_charged')",
            name="ck_subscription_handovers_direction",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_subscription_handovers_contract",
        _HANDOVERS,
        ["tenant_id", "contract_id", "number"],
        schema=_SCHEMA,
    )
    op.create_table(
        _LINES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("handover_id", sa.Uuid(), nullable=False),
        sa.Column("part", sa.String(12), nullable=False),
        sa.Column("line_key", sa.Uuid(), nullable=True),
        sa.Column("last_day", sa.Date(), nullable=True),
        sa.Column("periods_used", sa.Integer(), nullable=True),
        sa.Column("charged_elsewhere", sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "handover_id"],
            [f"{_SCHEMA}.{_HANDOVERS}.tenant_id", f"{_SCHEMA}.{_HANDOVERS}.id"],
            ondelete="CASCADE",
            name="fk_subscription_handover_lines_handover",
        ),
        sa.CheckConstraint(
            "part IN ('line', 'one_time', 'usage')",
            name="ck_subscription_handover_lines_part",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_subscription_handover_lines_of",
        _LINES,
        ["tenant_id", "handover_id"],
        schema=_SCHEMA,
    )
    _guard(_HANDOVERS)
    _guard(_LINES)
    op.execute(
        f"GRANT UPDATE (acknowledged_at, acknowledged_with) "
        f"ON {_SCHEMA}.{_HANDOVERS} TO app_user;"
    )


def downgrade() -> None:
    if not _tenant_plane():
        return
    bind = op.get_bind()
    for table in (_CONTRACTS, _CHARGES, _HANDOVERS):
        op.execute(f"LOCK TABLE {_SCHEMA}.{table} IN ACCESS EXCLUSIVE MODE;")
    for table, said in (
        (_HANDOVERS, "true"),
        (_CHARGES, "elsewhere_periods IS NOT NULL"),
        (_CONTRACTS, "usage_here_from IS NOT NULL OR one_time_here"),
    ):
        found = bind.execute(
            sa.text(f"SELECT count(*) FROM {_SCHEMA}.{table} WHERE {said}")  # noqa: S608
        ).scalar_one()
        if found:
            raise RuntimeError(f"{table} says what was handed over; it is kept")
    op.drop_table(_LINES, schema=_SCHEMA)
    op.drop_table(_HANDOVERS, schema=_SCHEMA)
    op.drop_column(_CONTRACTS, "one_time_here", schema=_SCHEMA)
    op.drop_column(_CONTRACTS, "usage_here_from", schema=_SCHEMA)
    for name in ("pause_from", "gap_asked_until", "elsewhere_periods"):
        op.drop_column(_CHARGES, name, schema=_SCHEMA)
