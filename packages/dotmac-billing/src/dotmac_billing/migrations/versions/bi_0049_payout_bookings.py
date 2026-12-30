"""A provider's payout as booked (D-607).

Revision ID: bi_0049_payout_bookings
Revises: bi_0047_account_gifts

One new table; nothing that exists is changed.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0049_payout_bookings"
down_revision = "bi_0047_account_gifts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "payout_bookings"


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(20, 6), nullable=False)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("payout_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        _money("gross"),
        _money("net"),
        _money("fee"),
        _money("taken_off"),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), server_default="booked", nullable=False),
        sa.Column("unbooked_on", sa.Date(), nullable=True),
        sa.Column("booked_by", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.CheckConstraint(
            "status IN ('booked','unbooked')", name=f"ck_{_TABLE}_status"
        ),
        sa.CheckConstraint(
            "net > 0 AND fee >= 0 AND taken_off >= 0 AND gross = net + fee + taken_off",
            name=f"ck_{_TABLE}_money",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_payout_bookings_standing",
        _TABLE,
        ["tenant_id", "payout_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'booked'"),
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")
    op.execute(f"GRANT UPDATE (status, unbooked_on) ON {where} TO app_user")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.drop_table(_TABLE, schema=_SCHEMA)
