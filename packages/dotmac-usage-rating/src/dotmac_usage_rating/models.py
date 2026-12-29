"""Usage-rating persistence contract."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("usage_rate")

#: The keys to customers' tables below are by this prerequisite.
CUSTOMER_CATALOG = "customer_catalog.v1"


class AllowanceState(enum.StrEnum):
    active = "active"


class AllowanceOrigin(enum.StrEnum):
    plan = "plan"
    #: This one service differs, for a stated reason.
    service = "service"


class TopUpState(enum.StrEnum):
    ordered = "ordered"
    usable = "usable"
    #: Its month ended before it could be used: never charged.
    lapsed = "lapsed"


class CreditState(enum.StrEnum):
    #: A person has not said yes yet.
    waiting = "waiting"
    credited = "credited"
    #: Never charged, so only the charge is lowered.
    not_charged = "not_charged"
    #: The use rose again before anyone said yes.
    withdrawn = "withdrawn"
    #: A person said no, with a reason.
    refused = "refused"


def _states(said: type[enum.StrEnum]) -> sa.Enum:
    return sa.Enum(
        said,
        native_enum=False,
        create_constraint=False,
        length=16,
        values_callable=lambda found: [item.value for item in found],
    )


class RatingRule(Base, TimestampMixin):
    __tablename__ = "rating_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_rating_rules_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "code", "effective_from", name="uq_rating_rules_code_from"
        ),
        Index(
            "ix_rating_rules_tenant_meter_effective",
            "tenant_id",
            "meter_code",
            "effective_from",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    meter_code: Mapped[str] = mapped_column(String(80), nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RatedUsageObligation(Base, TimestampMixin):
    __tablename__ = "rated_usage_obligations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_rated_usage_obligations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "usage_reference",
            "rule_id",
            name="uq_rated_usage_obligations_tenant_usage_rule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.rating_rules.tenant_id", f"{SCHEMA}.rating_rules.id"],
            name="fk_rated_usage_obligations_tenant_rule",
        ),
        Index(
            "ix_rated_usage_obligations_tenant_service_time",
            "tenant_id",
            "service_reference",
            "usage_occurred_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    usage_reference: Mapped[str] = mapped_column(String(180), nullable=False)
    service_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    usage_occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: A person said this use is not to be charged (``unreadable``).
    set_aside_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    set_aside_why: Mapped[str | None] = mapped_column(String(400))
    set_aside_by: Mapped[UUID | None] = reference(
        "Set aside by", why="who did it, kept as history"
    )


class UsageAllowance(Base, TimestampMixin):
    """What one service may use in a month, and the price beyond it."""

    __tablename__ = "usage_allowances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_allowances_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "service_id",
            "effective_from",
            name="uq_usage_allowances_from",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.rating_rules.tenant_id", f"{SCHEMA}.rating_rules.id"],
            name="fk_usage_allowances_rule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_allowances_customer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    included_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    most_extra_bytes: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date(), nullable=False)
    #: The rule's price when the allowance was made: what the customer reads.
    state: Mapped[AllowanceState] = mapped_column(
        _states(AllowanceState), nullable=False, default=AllowanceState.active
    )
    origin: Mapped[AllowanceOrigin] = mapped_column(
        _states(AllowanceOrigin), nullable=False, default=AllowanceOrigin.plan
    )
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: The first month it no longer applies.
    ends_from: Mapped[date | None] = mapped_column(Date(), nullable=True)
    price_per_gigabyte: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)


class PlanAllowance(Base, TimestampMixin):
    """What a plan includes from a day on. Services get theirs from it."""

    __tablename__ = "plan_allowances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_plan_allowances_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "plan_id", "effective_from", name="uq_plan_allowances_from"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    plan_code: Mapped[str] = mapped_column(String(80), nullable=False)
    included_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    most_extra_bytes: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    price_code: Mapped[str] = mapped_column(String(80), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date(), nullable=False)


class UsageTopUp(Base, TimestampMixin):
    __tablename__ = "usage_top_ups"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_top_ups_tenant_id_id"),
        UniqueConstraint("tenant_id", "source_ref", name="uq_usage_top_ups_once"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_top_ups_customer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    period_start: Mapped[date] = mapped_column(Date(), nullable=False)
    bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    #: Counted only when usable: a prepaid account has paid for it.
    state: Mapped[TopUpState] = mapped_column(
        _states(TopUpState), nullable=False, default=TopUpState.ordered
    )
    price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    ordered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class UsageCredit(Base, TimestampMixin):
    """What a lower recount gives back: gigabytes of one rated amount."""

    __tablename__ = "usage_credits"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_credits_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.rated_usage_obligations.tenant_id",
                f"{SCHEMA}.rated_usage_obligations.id",
            ],
            name="fk_usage_credits_obligation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_credits_customer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    period_start: Mapped[date] = mapped_column(Date(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    gigabytes: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    state: Mapped[CreditState] = mapped_column(
        _states(CreditState), nullable=False, default=CreditState.waiting
    )
    raised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refused_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class MonthState(enum.StrEnum):
    #: Settled: asked for, or nothing above the allowance.
    charged = "charged"
    nothing = "nothing"
    #: Older than the run charges by itself: a person presses.
    waits_for_press = "waits_for_press"
    #: Not charged, and why.
    not_read = "not_read"
    before_upgrade = "before_upgrade"
    two_customers = "two_customers"
    no_price = "no_price"
    no_payer = "no_payer"
    prepaid_left_out = "prepaid_left_out"
    #: Charging moved here in the middle of it and two figures stand: a person's.
    part_month = "part_month"
    charging_off = "charging_off"
    not_asked = "not_asked"
    failed = "failed"


class UsageMonth(Base, TimestampMixin):
    """What came of one month of one service's use."""

    __tablename__ = "usage_months"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_months_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "service_id", "period_start", name="uq_usage_months_month"
        ),
        Index("ix_usage_months_uncharged", "tenant_id", "uncharged", "period_start"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Always set; empty is allowed only as a link to an optional module must be.
    service_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    period_start: Mapped[date] = mapped_column(Date(), nullable=False)
    state: Mapped[MonthState] = mapped_column(_states(MonthState), nullable=False)
    uncharged: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    #: Worked out and not asked for, where that is so.
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    #: The code of what went wrong, where working it out failed.
    detail: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: That the month was settled, when and how (charged or nothing). A later
    #: calculation says its own result beside it and never takes this away.
    settled_on: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settled_as: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: What a person chose for a month split by a handover; the run keeps it.
    part_month_choice: Mapped[str | None] = mapped_column(String(16), nullable=True)


TENANT_TABLES = (
    "rating_rules",
    "rated_usage_obligations",
    "usage_allowances",
    "usage_top_ups",
    "usage_credits",
    "plan_allowances",
    "usage_months",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        RatingRule,
        RatedUsageObligation,
        UsageAllowance,
        UsageTopUp,
        UsageCredit,
        PlanAllowance,
        UsageMonth,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "AllowanceOrigin",
    "AllowanceState",
    "CreditState",
    "MonthState",
    "PlanAllowance",
    "RatedUsageObligation",
    "RatingRule",
    "TopUpState",
    "UsageAllowance",
    "UsageCredit",
    "UsageMonth",
    "UsageTopUp",
    "metadata_table",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PlanAllowance,
        "plan_id",
        reference(
            "Plan",
            why=(
                "The plan the allowance is for, where plans are on; no database " "key."
            ),
        ),
    ),
    (
        UsageAllowance,
        "service_id",
        reference(
            "Service",
            why=(
                "The service used, where a services module is on; no database " "key."
            ),
        ),
    ),
    (
        UsageCredit,
        "service_id",
        reference(
            "Service",
            why=(
                "The service used, where a services module is on; no database " "key."
            ),
        ),
    ),
    (
        UsageTopUp,
        "service_id",
        reference(
            "Service",
            why=(
                "The service used, where a services module is on; no database " "key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
