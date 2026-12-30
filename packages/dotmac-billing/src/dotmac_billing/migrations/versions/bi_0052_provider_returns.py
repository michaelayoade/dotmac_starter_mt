"""Money a payment provider gave back, in billing's books (job P: MF02, MF03).

Revision ID: bi_0052_provider_returns
Revises: bi_0051_invoice_replaces

A payout may hold what was paid back for refunds that failed; a payment that
did not come in names the entry that took it; our own loss at a provider has a
table of its own; what was taken although it had been paid back already is a
step of paying back, owed or our loss. Nothing is booked for what is there
already: amounts brought back are 0 and old rows name no entry, so they count as
before.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0052_provider_returns"
down_revision = "bi_0051_invoice_replaces"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_PAYOUTS = "payout_bookings"
_RULE = "ck_payout_bookings_money"
_LOSSES = "provider_losses"
_STEPS = "pay_back_postings"
_STEP_RULE = "ck_pay_back_postings_step"
#: As bi_0035 wrote it.
_OLD_STEPS = (
    "(what = 'asked' AND cash_ref IS NULL AND asked_group_id IS NULL) OR "
    "(what = 'paid' AND cash_ref IS NOT NULL AND asked_group_id IS NOT NULL)"
)
_NEW_STEPS = (
    "(what = 'asked' AND cash_ref IS NULL AND asked_group_id IS NULL "
    "AND return_group_id IS NULL) OR "
    "(what = 'paid' AND cash_ref IS NOT NULL AND asked_group_id IS NOT NULL "
    "AND return_group_id IS NULL) OR "
    "(what = 'owed' AND cash_ref IS NULL AND asked_group_id IS NOT NULL "
    "AND return_group_id IS NOT NULL) OR "
    "(what = 'loss' AND cash_ref IS NULL AND return_group_id IS NOT NULL)"
)


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(20, 6), nullable=False)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(
        _PAYOUTS,
        sa.Column(
            "brought_back", sa.Numeric(20, 6), server_default="0", nullable=False
        ),
        schema=_SCHEMA,
    )
    op.drop_constraint(_RULE, _PAYOUTS, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _RULE,
        _PAYOUTS,
        "net > 0 AND fee >= 0 AND taken_off >= 0 AND brought_back >= 0 "
        "AND gross + brought_back = net + fee + taken_off",
        schema=_SCHEMA,
    )
    op.add_column(
        "bounced_money", sa.Column("posting_group_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(_STEPS, sa.Column("return_group_id", sa.Uuid()), schema=_SCHEMA)
    op.drop_constraint(_STEP_RULE, _STEPS, schema=_SCHEMA, type_="check")
    op.create_check_constraint(_STEP_RULE, _STEPS, _NEW_STEPS, schema=_SCHEMA)
    op.create_table(
        _LOSSES,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("return_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        _money("amount"),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), server_default="booked", nullable=False),
        sa.Column("unbooked_on", sa.Date(), nullable=True),
        sa.Column("booked_by", sa.String(255), nullable=False),
        # booked with a return's own entry: that entry, which carries the money
        sa.Column("posting_group_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_LOSSES}_id"),
        sa.CheckConstraint(
            "status IN ('booked','unbooked')", name=f"ck_{_LOSSES}_status"
        ),
        sa.CheckConstraint("amount > 0", name=f"ck_{_LOSSES}_money"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_LOSSES}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_provider_losses_standing",
        _LOSSES,
        ["tenant_id", "return_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'booked'"),
    )
    where = f"{_SCHEMA}.{_LOSSES}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_LOSSES}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")
    op.execute(f"GRANT UPDATE (status, unbooked_on) ON {where} TO app_user")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    bind = op.get_bind()
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    held = sa.text(
        "SELECT EXISTS (SELECT 1 FROM mod_billing.provider_losses "
        "WHERE tenant_id = :t) OR EXISTS (SELECT 1 FROM "
        "mod_billing.payout_bookings WHERE tenant_id = :t AND brought_back <> 0) "
        # without the column a reversed bounce would count again
        "OR EXISTS (SELECT 1 FROM mod_billing.bounced_money b "
        "JOIN mod_billing.posting_groups g ON g.tenant_id = b.tenant_id "
        "AND g.reverses_group_id = b.posting_group_id WHERE b.tenant_id = :t) "
        "OR EXISTS (SELECT 1 FROM mod_billing.pay_back_postings "
        "WHERE tenant_id = :t AND what IN ('owed','loss'))"
    )
    # Row security hides every row unless a company is named.
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        if bind.scalar(held, {"t": tenant}):
            raise RuntimeError(
                "money given back by a provider is booked here; the way down "
                "would drop it"
            )
    bind.execute(company, {"t": ""})
    op.drop_table(_LOSSES, schema=_SCHEMA)
    op.drop_constraint(_STEP_RULE, _STEPS, schema=_SCHEMA, type_="check")
    op.create_check_constraint(_STEP_RULE, _STEPS, _OLD_STEPS, schema=_SCHEMA)
    op.drop_column(_STEPS, "return_group_id", schema=_SCHEMA)
    op.drop_column("bounced_money", "posting_group_id", schema=_SCHEMA)
    op.drop_constraint(_RULE, _PAYOUTS, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _RULE,
        _PAYOUTS,
        "net > 0 AND fee >= 0 AND taken_off >= 0 AND gross = net + fee + taken_off",
        schema=_SCHEMA,
    )
    op.drop_column(_PAYOUTS, "brought_back", schema=_SCHEMA)
