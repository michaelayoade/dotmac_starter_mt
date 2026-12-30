"""Agreed discounts, paid days moved by a pause, sold lines still to take.

Revision ID: su_0008_discounts_paid_days
Revises: su_0007_subscription_record

* contract lines on both planes get the discount per billing period and how
  many periods it holds (empty: always);
* a contract gets the day its pause began; a line charge says whether it took
  the discount and how many days pauses moved its paid time, the one column of
  it that is ever updated;
* ``subscription_sold_lines``, tenant plane only: sold plan lines, why one
  nobody took yet, and the ones sales cancelled;
* ``plan_regions``, tenant plane only: where a plan is sold;
* ``subscription_plan_changes``, tenant plane only: each change of plan and
  the difference still to book.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "su_0008_discounts_paid_days"
down_revision = "su_0007_subscription_record"
branch_labels = None
MODULE_CODE = "subscriptions"
#: The plan's regions point at the kernel's list.
_TENANT_REQUIRES = ("regions.v1",)
depends_on = resolve_depends_on((), module=MODULE_CODE, tenant=_TENANT_REQUIRES)
_SCHEMA = "mod_subscriptions"
_LINES = {
    ModulePlane.TENANT: (
        "subscription_contract_lines",
        "ck_contract_lines_discount",
    ),
    ModulePlane.PLATFORM: (
        "platform_subscription_contract_lines",
        "ck_platform_contract_lines_discount",
    ),
}
_OFFERS = {
    ModulePlane.TENANT: "offers",
    ModulePlane.PLATFORM: "platform_offers",
}
_CONTRACTS = "subscription_contracts"
_CHARGES = "subscription_line_charges"
_SOLD = "subscription_sold_lines"
_CHANGES = "subscription_plan_changes"
_FAMILIES = "plan_families"
_REGIONS = "plan_regions"
_ONLY_FOR = "plan_only_for"
_PRICES = "subscription_price_changes"
_END_REASONS = "subscription_end_reasons"


def _selected() -> tuple[ModulePlane, ...]:
    return tuple(selected_module_planes(MODULE_CODE))


_VERSIONS = {
    ModulePlane.TENANT: "offer_versions",
    ModulePlane.PLATFORM: "platform_offer_versions",
}
_SPEEDS = ("down_kbps", "up_kbps", "committed_down_kbps", "committed_up_kbps")


def _add_on_columns() -> list[sa.Column]:
    return [
        sa.Column("is_add_on", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("add_on_most", sa.Integer(), nullable=True),
    ]


def _line_columns() -> list[sa.Column]:
    return [
        sa.Column("discount_until", sa.Date(), nullable=True),
        sa.Column("discount_percent", sa.Numeric(7, 4), nullable=True),
        sa.Column("add_on", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]


def _ending_columns() -> list[sa.Column]:
    return [
        sa.Column("setup_price", sa.Numeric(20, 6), nullable=True),
        sa.Column("setup_due", sa.DateTime(timezone=True), nullable=True),
        sa.Column("setup_dated", sa.Boolean(), nullable=True),
        sa.Column("setup_back", sa.Boolean(), nullable=True),
        sa.Column("setup_asked_again", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("end_owed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "held_for_payment", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("count_rule", sa.String(8), nullable=True),
        sa.Column("counts_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notice_days", sa.Integer(), nullable=True),
        sa.Column("end_asked_on", sa.Date(), nullable=True),
        sa.Column("planned_step", sa.String(8), nullable=True),
        sa.Column("planned_on", sa.Date(), nullable=True),
        sa.Column("planned_reason", sa.String(255), nullable=True),
        sa.Column("planned_key", sa.String(300), nullable=True),
        sa.Column("event_version", sa.Integer(), nullable=False, server_default="0"),
    ]


def upgrade() -> None:
    planes = _selected()
    for plane in planes:
        op.add_column(
            _OFFERS[plane],
            sa.Column("notice_days", sa.Integer(), nullable=True),
            schema=_SCHEMA,
        )
        for speed in _SPEEDS:
            op.add_column(
                _VERSIONS[plane],
                sa.Column(speed, sa.Integer(), nullable=True),
                schema=_SCHEMA,
            )
        lines, check = _LINES[plane]
        for column in _add_on_columns():
            op.add_column(_OFFERS[plane], column, schema=_SCHEMA)
        for column in _line_columns():
            op.add_column(lines, column, schema=_SCHEMA)
        op.add_column(
            _VERSIONS[plane],
            sa.Column("setup_price", sa.Numeric(20, 6), nullable=True),
            schema=_SCHEMA,
        )
        op.add_column(
            _VERSIONS[plane],
            sa.Column("tax_category", sa.String(40), nullable=True),
            schema=_SCHEMA,
        )
        op.add_column(
            _OFFERS[plane],
            sa.Column(
                "downgrade_gives_back",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            _OFFERS[plane],
            sa.Column(
                "customers_may_choose",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            _OFFERS[plane],
            sa.Column(
                "never_stopped",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            lines,
            sa.Column(
                "discount_amount",
                sa.Numeric(20, 6),
                nullable=False,
                server_default="0",
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            lines,
            sa.Column("discount_periods", sa.Integer(), nullable=True),
            schema=_SCHEMA,
        )
        op.create_check_constraint(
            check,
            lines,
            "discount_amount >= 0 AND discount_amount <= unit_price * quantity"
            " AND (discount_periods IS NULL"
            " OR (discount_periods >= 1 AND discount_amount > 0))",
            schema=_SCHEMA,
        )
    if ModulePlane.TENANT not in planes:
        return
    op.create_table(
        _FAMILIES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("service_kind", sa.String(80), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_families_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "code", name="uq_plan_families_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_plan_families_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.plan_families ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.plan_families FORCE ROW LEVEL SECURITY;
        CREATE POLICY plan_families_tenant_isolation
          ON mod_subscriptions.plan_families
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.plan_families TO app_user;
        """
    )
    op.add_column(
        "offers", sa.Column("family_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        "offers",
        sa.Column("sold_to", sa.String(16), nullable=False, server_default="any"),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_offers_family",
        "offers",
        _FAMILIES,
        ["tenant_id", "family_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.add_column(
        _CONTRACTS, sa.Column("paused_on", sa.Date(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _CONTRACTS,
        sa.Column("never_stopped", sa.Boolean(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _CONTRACTS,
        sa.Column("never_stopped_reason", sa.String(255), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _CHARGES,
        sa.Column(
            "discounted", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        _CHARGES,
        sa.Column("free", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        _CHARGES,
        sa.Column("moved_days", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    for column in (
        sa.Column("again", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ask_again", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("void_again", sa.Boolean(), nullable=True),
        sa.Column("void_by", sa.Uuid(), nullable=True),
        sa.Column("void_why", sa.String(400), nullable=True),
        sa.Column("void_kept", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("void_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credit_by", sa.String(255), nullable=True),
        sa.Column("credit_why", sa.String(400), nullable=True),
        sa.Column("credit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "credit_left", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    ):
        op.add_column(_CHARGES, column, schema=_SCHEMA)
    op.create_table(
        _END_REASONS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_end_reasons_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "name", name="uq_end_reasons_name"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_end_reasons_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.subscription_end_reasons
          ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.subscription_end_reasons
          FORCE ROW LEVEL SECURITY;
        CREATE POLICY subscription_end_reasons_tenant_isolation
          ON mod_subscriptions.subscription_end_reasons
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.subscription_end_reasons TO app_user;
        """
    )
    op.add_column(
        _CONTRACTS,
        sa.Column("end_reason_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_contracts_end_reason",
        _CONTRACTS,
        _END_REASONS,
        ["tenant_id", "end_reason_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    require_prerequisites(op.get_bind(), _TENANT_REQUIRES)
    op.create_table(
        _REGIONS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        sa.Column("region_id", sa.Uuid(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_regions_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "offer_id"],
            [f"{_SCHEMA}.offers.tenant_id", f"{_SCHEMA}.offers.id"],
            ondelete="CASCADE",
            name="fk_plan_regions_offer_id",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "region_id"],
            ["public.regions.tenant_id", "public.regions.id"],
            ondelete="RESTRICT",
            name="fk_plan_regions_region_id",
        ),
        sa.UniqueConstraint(
            "tenant_id", "offer_id", "region_id", name="uq_plan_regions"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_plan_regions_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.plan_regions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.plan_regions FORCE ROW LEVEL SECURITY;
        CREATE POLICY plan_regions_tenant_isolation
          ON mod_subscriptions.plan_regions
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.plan_regions TO app_user;
        """
    )
    op.create_table(
        _ONLY_FOR,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("reseller", sa.String(200), nullable=True),
        sa.Column("reseller_id", sa.Uuid(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_only_for_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "offer_id"],
            [f"{_SCHEMA}.offers.tenant_id", f"{_SCHEMA}.offers.id"],
            ondelete="CASCADE",
            name="fk_plan_only_for_offer_id",
        ),
        sa.CheckConstraint(
            "(customer_id IS NULL) <> (reseller_id IS NULL)",
            name="ck_plan_only_for_one",
        ),
        sa.UniqueConstraint(
            "tenant_id", "offer_id", "customer_id", name="uq_plan_only_for_customer"
        ),
        sa.UniqueConstraint(
            "tenant_id", "offer_id", "reseller_id", name="uq_plan_only_for_reseller"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_plan_only_for_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.plan_only_for ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.plan_only_for FORCE ROW LEVEL SECURITY;
        CREATE POLICY plan_only_for_tenant_isolation
          ON mod_subscriptions.plan_only_for
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.plan_only_for TO app_user;
        """
    )
    op.create_table(
        _PRICES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("line_key", sa.Uuid(), nullable=False),
        sa.Column("old_version_id", sa.Uuid(), nullable=False),
        sa.Column("new_version_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("old_price", sa.Numeric(20, 6), nullable=False),
        sa.Column("new_price", sa.Numeric(20, 6), nullable=False),
        sa.Column("quantity", sa.Numeric(20, 6), nullable=False),
        sa.Column("discount_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("new_discount", sa.Numeric(20, 6), nullable=False),
        sa.Column("not_before", sa.Date(), nullable=False),
        sa.Column("said_day", sa.Date(), nullable=True),
        sa.Column("told_on", sa.Date(), nullable=True),
        sa.Column("told_how", sa.String(200), nullable=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("why", sa.String(200), nullable=True),
        sa.Column("applied_on", sa.Date(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_price_changes_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{_SCHEMA}.subscription_contracts.tenant_id",
                f"{_SCHEMA}.subscription_contracts.id",
            ],
            ondelete="CASCADE",
            name="fk_price_changes_contract_id",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "plan_id"],
            [f"{_SCHEMA}.offers.tenant_id", f"{_SCHEMA}.offers.id"],
            ondelete="CASCADE",
            name="fk_price_changes_plan_id",
        ),
        sa.CheckConstraint(
            "currency ~ '^[A-Z]{3}$'",
            name="ck_subscription_price_changes_currency",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_price_changes_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_price_changes_waiting",
        _PRICES,
        ["tenant_id", "contract_id", "line_key"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("state = 'planned'"),
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.subscription_price_changes
          ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.subscription_price_changes
          FORCE ROW LEVEL SECURITY;
        CREATE POLICY subscription_price_changes_tenant_isolation
          ON mod_subscriptions.subscription_price_changes
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.subscription_price_changes TO app_user;
        """
    )
    op.create_table(
        _SOLD,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("line_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("unpaid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("why", sa.String(255), nullable=True),
        sa.Column("cancelled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_sold_lines_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "line_id", name="uq_sold_lines_line"),
        schema=_SCHEMA,
    )
    op.create_table(
        _CHANGES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("contract_line_key", sa.Uuid(), nullable=False),
        sa.Column("request", sa.String(200), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("at_once", sa.Boolean(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("old_price", sa.Numeric(20, 6), nullable=False),
        sa.Column("new_price", sa.Numeric(20, 6), nullable=False),
        sa.Column("due_now", sa.Numeric(20, 6), nullable=False),
        sa.Column("period_starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("period_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_number", sa.Integer(), nullable=True),
        sa.Column("days_moved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(16), nullable=False, server_default="applied"),
        sa.Column("offer_version_id", sa.Uuid(), nullable=False),
        sa.Column("lapses_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("booked", sa.Boolean(), nullable=False),
        sa.Column("credited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("closed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("asked_again", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_changes_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{_SCHEMA}.{_CONTRACTS}.tenant_id",
                f"{_SCHEMA}.{_CONTRACTS}.id",
            ],
            ondelete="CASCADE",
            name="fk_plan_changes_contract",
        ),
        sa.UniqueConstraint("tenant_id", "request", name="uq_plan_changes_request"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.subscription_plan_changes
          ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.subscription_plan_changes
          FORCE ROW LEVEL SECURITY;
        CREATE POLICY subscription_plan_changes_tenant_isolation
          ON mod_subscriptions.subscription_plan_changes
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_subscriptions.subscription_plan_changes
          TO app_user;
        GRANT UPDATE (asked_again, booked, closed, credited, state, days_moved, starts_at) ON mod_subscriptions.subscription_plan_changes
          TO app_user;
        """
    )
    op.execute(
        """
        GRANT UPDATE (moved_days, again, ask_again, void_again, void_by, void_why,
          void_at, contract_version_id, free, starts_at, ends_at, credit_by,
          credit_why, credit_at, credit_left, void_kept)
          ON mod_subscriptions.subscription_line_charges TO app_user;
        ALTER TABLE mod_subscriptions.subscription_sold_lines
          ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.subscription_sold_lines
          FORCE ROW LEVEL SECURITY;
        CREATE POLICY subscription_sold_lines_tenant_isolation
          ON mod_subscriptions.subscription_sold_lines
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
          ON mod_subscriptions.subscription_sold_lines TO app_user;
        """
    )
    if ModulePlane.TENANT in planes:
        op.add_column(
            _CHARGES,
            sa.Column("discount_used", sa.Numeric(20, 6), nullable=True),
            schema=_SCHEMA,
        )
    if ModulePlane.TENANT in planes:
        for column in _ending_columns():
            op.add_column(_CONTRACTS, column, schema=_SCHEMA)


def downgrade() -> None:
    planes = _selected()
    bind = op.get_bind()
    for plane in planes:
        lines, _check = _LINES[plane]
        op.execute(f"LOCK TABLE {_SCHEMA}.{lines} IN ACCESS EXCLUSIVE MODE;")
        held = sa.table(lines, sa.column("discount_amount"), schema=_SCHEMA)
        used = bind.execute(
            sa.select(sa.func.count()).where(held.c.discount_amount > 0)
        ).scalar_one()
        if used:
            raise RuntimeError(f"{used} agreed discount(s) would be lost")
        versions = sa.table(_VERSIONS[plane], sa.column("down_kbps"), schema=_SCHEMA)
        held = bind.execute(
            sa.select(sa.func.count()).where(versions.c.down_kbps.is_not(None))
        ).scalar_one()
        if held:
            raise RuntimeError(f"{held} plan version(s) would lose their speeds")
        for table, what in (
            (lines, "add_on OR discount_until IS NOT NULL"),
            (_VERSIONS[plane], "setup_price IS NOT NULL OR tax_category IS NOT NULL"),
            (_OFFERS[plane], "is_add_on"),
        ):
            held = bind.execute(
                sa.text(f"SELECT count(*) FROM {_SCHEMA}.{table} WHERE {what}")  # noqa: S608
            ).scalar_one()
            if held:
                raise RuntimeError(f"{held} row(s) of {table} would lose what they say")
    if ModulePlane.TENANT in planes:
        used = bind.execute(
            sa.text(
                "SELECT (SELECT count(*) FROM mod_subscriptions.subscription_sold_lines)"
                " + (SELECT count(*) FROM mod_subscriptions.subscription_plan_changes)"
                " + (SELECT count(*) FROM mod_subscriptions.subscription_line_charges"
                " WHERE moved_days > 0 OR void_again IS NOT NULL"
                " OR credit_at IS NOT NULL)"
                " + (SELECT count(*) FROM mod_subscriptions.subscription_contracts"
                " WHERE paused_on IS NOT NULL OR never_stopped IS NOT NULL"
                " OR planned_on IS NOT NULL OR end_asked_on IS NOT NULL"
                " OR count_rule IS NOT NULL OR held_for_payment)"
                " + (SELECT count(*) FROM mod_subscriptions.offers"
                " WHERE never_stopped OR downgrade_gives_back OR sold_to <> 'any')"
                " + (SELECT count(*) FROM mod_subscriptions.plan_families)"
                " + (SELECT count(*) FROM mod_subscriptions.subscription_end_reasons)"
                " + (SELECT count(*) FROM mod_subscriptions.plan_regions)"
            )
        ).scalar_one()
        if used:
            raise RuntimeError(
                f"{used} sold line(s), change(s), pause(s) or mark(s) would be lost"
            )
        op.drop_constraint(
            "fk_offers_family", "offers", type_="foreignkey", schema=_SCHEMA
        )
        for name in ("sold_to", "family_id"):
            op.drop_column("offers", name, schema=_SCHEMA)
        op.drop_table(_FAMILIES, schema=_SCHEMA)
        op.drop_constraint(
            "fk_contracts_end_reason",
            _CONTRACTS,
            type_="foreignkey",
            schema=_SCHEMA,
        )
        op.drop_column(_CONTRACTS, "end_reason_id", schema=_SCHEMA)
        op.drop_table(_END_REASONS, schema=_SCHEMA)
        op.drop_table(_PRICES, schema=_SCHEMA)
        op.drop_table(_ONLY_FOR, schema=_SCHEMA)
        op.drop_table(_REGIONS, schema=_SCHEMA)
        op.drop_table(_CHANGES, schema=_SCHEMA)
        op.drop_table(_SOLD, schema=_SCHEMA)
        for name in ("moved_days", "free", "discounted", "discount_used"):
            op.drop_column(_CHARGES, name, schema=_SCHEMA)
        for name in ("never_stopped_reason", "never_stopped", "paused_on"):
            op.drop_column(_CONTRACTS, name, schema=_SCHEMA)
    for plane in planes:
        lines, check = _LINES[plane]
        for name in ("never_stopped", "downgrade_gives_back", "customers_may_choose"):
            op.drop_column(_OFFERS[plane], name, schema=_SCHEMA)
        op.drop_constraint(check, lines, type_="check", schema=_SCHEMA)
        for name in ("discount_periods", "discount_amount"):
            op.drop_column(lines, name, schema=_SCHEMA)
    for plane in planes:
        for speed in _SPEEDS:
            op.drop_column(_VERSIONS[plane], speed, schema=_SCHEMA)
    for plane in planes:
        op.drop_column(_OFFERS[plane], "notice_days", schema=_SCHEMA)
        op.drop_column(_VERSIONS[plane], "setup_price", schema=_SCHEMA)
        op.drop_column(_VERSIONS[plane], "tax_category", schema=_SCHEMA)
        for column in _line_columns():
            op.drop_column(_LINES[plane][0], column.name, schema=_SCHEMA)
        for column in _add_on_columns():
            op.drop_column(_OFFERS[plane], column.name, schema=_SCHEMA)
    if ModulePlane.TENANT in planes:
        for column in _ending_columns():
            op.drop_column(_CONTRACTS, column.name, schema=_SCHEMA)
