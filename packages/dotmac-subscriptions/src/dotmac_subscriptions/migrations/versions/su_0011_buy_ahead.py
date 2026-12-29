"""The next period a prepaid customer pays ahead for.

Revision ID: su_0011_buy_ahead
Revises: su_0011_agreed_last_day

Tenant plane only.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "su_0011_buy_ahead"
down_revision = "su_0011_agreed_last_day"
branch_labels = None
depends_on = resolve_depends_on((), module="subscriptions", tenant=())

_SCHEMA = "mod_subscriptions"
_TABLE = "subscription_next_periods"


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    if not _tenant_plane():
        return
    op.add_column(
        "subscription_line_charges",
        sa.Column("agreed_price", sa.Numeric(20, 6), nullable=True),
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("line_key", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        sa.Column("quantity", sa.Numeric(20, 6), nullable=False),
        sa.Column("unit_price", sa.Numeric(20, 6), nullable=False),
        sa.Column("price", sa.Numeric(20, 6), nullable=False),
        sa.Column("total", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("hold_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("why", sa.String(120), nullable=True),
        sa.Column(
            "asked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        _moment("held_at"),
        _moment("ended_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{_SCHEMA}.subscription_contracts.tenant_id",
                f"{_SCHEMA}.subscription_contracts.id",
            ],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_contract",
        ),
        sa.CheckConstraint(
            "state IN ('waiting', 'held', 'used', 'given_back')",
            name=f"ck_{_TABLE}_state",
        ),
        schema=_SCHEMA,
    )
    # never more than one period ahead: one live record a line
    op.create_index(
        f"uq_{_TABLE}_live",
        _TABLE,
        ["tenant_id", "line_key"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("state IN ('waiting', 'held')"),
    )
    op.create_index(
        f"ix_{_TABLE}_hold", _TABLE, ["tenant_id", "hold_id"], schema=_SCHEMA
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    # dated, ended and never deleted
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def downgrade() -> None:
    if not _tenant_plane():
        return
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.drop_column("subscription_line_charges", "agreed_price", schema=_SCHEMA)
