"""Subscriptions' tables on each explicit persistence plane."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa

# declares the table that `fk_contracts_customer` below is a key into: without
# it these mappers can't be set up unless somebody else imported customers first
from dotmac_customers import module as _customers  # noqa: F401
from dotmac_kernel import table_words
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    amount,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    link,
    link_outside,
    moved_by_facts,
    none,
    reference,
    removed_only,
    text,
)
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.regions import Region as _Region  # noqa: F401 (the kind)
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_subscriptions.statuses import (
    CoverageCheck,
    NotCharged,
    SoldTo,
    SubscriptionStatus,
)

SCHEMA = module_schema("subscriptions")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _created_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


class _OfferColumns:
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    #: A service ended inside a paid period: are the unused days credited?
    unused_comes_back: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    #: A change to a cheaper plan inside a paid period: is the difference for
    #: the days left credited?
    downgrade_gives_back: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: Days of notice for ending; empty: the company's.
    notice_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: A service on this plan is never stopped by itself for money.
    never_stopped: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: A customer may pick it themselves.
    customers_may_choose: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: Sold on top of a service, never alone; at most this many on one.
    is_add_on: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    add_on_most: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = _created_at()


class _OfferVersionColumns:
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    charge_model_code: Mapped[str] = mapped_column(String(120), nullable=False)
    pricing_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[UUID] = reference(
        "Source",
        why="Where this came from, in whichever module or app made it.",
    )
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    withdrawal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    withdrawal_command_id: Mapped[UUID | None] = reference(
        "Withdrawal command",
        why="The id the asker gave its command; kept as history.",
    )
    #: What the network gives a service on this version, kbit/s.
    down_kbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    up_kbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The least a dedicated line is promised; empty on an ordinary plan.
    committed_down_kbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    committed_up_kbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Charged once when a service is sold on this version; empty: nothing.
    setup_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    #: VAT of its one-time price and, for an add-on, of its charges; empty: the
    #: service's.
    tax_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = _created_at()


class _PriceColumns:
    price_key: Mapped[str] = mapped_column(String(120), nullable=False)
    charge_model_code: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    scale: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class _ContractColumns:
    source_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[UUID] = reference(
        "Source",
        why="Where this came from, in whichever module or app made it.",
    )
    created_at: Mapped[datetime] = _created_at()


class _ContractVersionColumns:
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    source_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[UUID] = reference(
        "Source",
        why="Where this came from, in whichever module or app made it.",
    )
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    declared_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    rate_basis: Mapped[str] = mapped_column(String(40), nullable=False)
    rate_unit: Mapped[str] = mapped_column(String(12), nullable=False)
    rate_quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    service_interval_unit: Mapped[str] = mapped_column(String(12), nullable=False)
    service_interval_count: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_interval_unit: Mapped[str] = mapped_column(String(12), nullable=False)
    invoice_interval_count: Mapped[int] = mapped_column(Integer, nullable=False)
    collection_timing: Mapped[str] = mapped_column(String(16), nullable=False)
    alignment: Mapped[str] = mapped_column(String(32), nullable=False)
    anchor_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_of_month_rule: Mapped[str] = mapped_column(String(40), nullable=False)
    timezone_name: Mapped[str] = mapped_column(String(120), nullable=False)
    proration_policy: Mapped[str] = mapped_column(String(40), nullable=False)
    rating_policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    supersedes_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    terminal_actor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    terminal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    terminal_command_id: Mapped[UUID | None] = reference(
        "Terminal command",
        why="The id the asker gave its command; kept as history.",
    )
    actor: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    correlation_id: Mapped[UUID] = reference(
        "Correlation",
        why="Ties the facts of one piece of work together; no record of its own.",
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class _ContractLineColumns:
    contract_line_key: Mapped[UUID] = reference(
        "Contract line key",
        why="A contract line's lasting name across versions, not one row.",
    )
    charge_model_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[UUID] = reference(
        "Source",
        why="Where this came from, in whichever module or app made it.",
    )
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    product_link_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    scale: Mapped[int] = mapped_column(Integer, nullable=False)
    offer_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Names the published OfferVersionPrice a catalog_price line copies. NULL
    # only for a contract_price line (su_0004 enforces both directions).
    price_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Said by the action that made the terms, never worked out afterwards.
    price_source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="plan_version",
        server_default="plan_version",
    )
    #: Taken off the price of each billing period, and for how many periods
    #: (empty: always). The price itself is never lowered by it.
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(20, 6), nullable=False, default=Decimal(0), server_default="0"
    )
    discount_periods: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The last day a period may begin and still take the discount.
    discount_until: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: The discount as it was said, when in percent: the amount follows a new
    #: price from it.
    discount_percent: Mapped[Decimal | None] = mapped_column(
        Numeric(7, 4), nullable=True
    )
    #: A line on top of the service: its waiting never stops the service.
    add_on: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Without both, the line is listed and never charged.
    tax_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    price_includes_tax: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    entitlement_codes: Mapped[list[str]] = mapped_column(
        _JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime] = _created_at()


class _OccurrenceColumns:
    contract_line_key: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    charge_model_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_code: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[UUID] = reference(
        "Source",
        why="Where this came from, in whichever module or app made it.",
    )
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    pre_tax_amount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    amount_scale: Mapped[int] = mapped_column(Integer, nullable=False)
    rating_coverage_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rating_coverage_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rating_unit_price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    rating_quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    rating_rate_basis: Mapped[str] = mapped_column(String(40), nullable=False)
    rating_rate_unit: Mapped[str] = mapped_column(String(12), nullable=False)
    rating_rate_quantity: Mapped[Decimal] = mapped_column(
        Numeric(20, 6), nullable=False
    )
    rating_rate_units: Mapped[Decimal] = mapped_column(Numeric(38, 28), nullable=False)
    rating_proration_policy: Mapped[str] = mapped_column(String(40), nullable=False)
    rating_proration_factor: Mapped[Decimal] = mapped_column(
        Numeric(38, 28), nullable=False
    )
    rating_timezone_name: Mapped[str] = mapped_column(String(120), nullable=False)
    rating_policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    offer_version_ref: Mapped[str] = mapped_column(String(180), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    emitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    output_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    correlation_id: Mapped[UUID] = reference(
        "Correlation",
        why="Ties the facts of one piece of work together; no record of its own.",
    )
    # su_0006: why a capped/prepaid renewal is held at pending_validity, and the
    # owner's typed evidence that resolved it. The evidence columns are NULL
    # until resolution; there is no JSON.
    validity_hold_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    validity_owner_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    validity_evidence_ref: Mapped[UUID | None] = reference(
        "Validity evidence",
        why="The evidence that settled it, of whatever kind.",
    )
    validity_resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    validity_resolution_command_id: Mapped[UUID | None] = reference(
        "Validity resolution command",
        why="The id the asker gave its command; kept as history.",
    )
    validity_actor_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = _created_at()


class _ArrangementColumns:
    """Approval evidence for not collecting a POSITIVE contracted amount.

    Nothing here zeroes a price.  `maximum_recurring_amount` is the approved
    ceiling on what may later be granted, and the contract line keeps its own
    real, strictly positive `unit_price`.
    """

    contract_line_key: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    treatment: Mapped[str] = mapped_column(String(24), nullable=False)
    # An OPEN declared vocabulary (ADR-0008): a plain string with no CHECK, so
    # a product declaring an eighth reason needs no module migration.
    reason_code: Mapped[str] = mapped_column(String(120), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # NOT NULL is the mandatory-end invariant: a permanent exemption cannot be
    # expressed at all, so reapproval is structural rather than procedural.
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approval_policy_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    approval_policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    approval_policy_max_days: Mapped[int] = mapped_column(Integer, nullable=False)
    maximum_recurring_amount: Mapped[Decimal] = mapped_column(
        Numeric(20, 6), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    scale: Mapped[int] = mapped_column(Integer, nullable=False)
    service_interval_unit: Mapped[str] = mapped_column(String(12), nullable=False)
    service_interval_count: Mapped[int] = mapped_column(Integer, nullable=False)
    sponsor_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cost_center: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_by: Mapped[str] = mapped_column(String(160), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    correlation_id: Mapped[UUID] = reference(
        "Correlation",
        why="Ties the facts of one piece of work together; no record of its own.",
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    command_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    revoked_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    revocation_command_id: Mapped[UUID | None] = reference(
        "Revocation command",
        why="The id the asker gave its command; kept as history.",
    )
    revocation_correlation_id: Mapped[UUID | None] = reference(
        "Revocation correlation",
        why="Ties the facts of one piece of work together; no record of its own.",
    )
    revocation_idempotency_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


class _GrantColumns:
    """Append-only exact non-cash evidence for one approved service period.

    Three amounts, deliberately: `contracted_amount` is what the customer was
    really billed for (proof no price was hidden at zero), `foregone_amount` is
    the non-cash value actually granted, and `approved_maximum_amount` is the
    ceiling snapshotted at approval.  A single CHECK relates all three, so the
    cap cannot be exceeded and a concealed zero cannot be recorded.  There is
    no customer-money column at all: a grant never creates a receivable.
    """

    contract_line_key: Mapped[UUID] = reference(
        "Contract line key",
        why="A contract line's lasting name across versions, not one row.",
    )
    treatment: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(120), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    contracted_amount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    approved_maximum_amount: Mapped[Decimal] = mapped_column(
        Numeric(20, 6), nullable=False
    )
    foregone_amount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    scale: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    correlation_id: Mapped[UUID] = reference(
        "Correlation",
        why="Ties the facts of one piece of work together; no record of its own.",
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()


class PlanFamily(Record):
    """Plans that belong together: a change stays inside one, and it says whether
    a subscription to one of them needs a service."""

    __tablename__ = "plan_families"
    __kind__ = kind(
        "plan_family",
        "Plan family",
        plural="Plan families",
        read="subscriptions.plan_family.read",
        change="subscriptions.plan_family.write",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_plan_families_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = text(
        "Code", 40, uses=Use.LIST | Use.PAGE | Use.SEARCH | Use.CREATE, fixed=True
    )
    name: Mapped[str] = text(
        "Name", 200, uses=Use.LIST | Use.PAGE | Use.SEARCH | Use.CREATE | Use.CHANGE
    )
    service_kind: Mapped[str | None] = text(
        "Gives a service of kind",
        80,
        uses=Use.LIST | Use.PAGE | Use.FILTER | Use.CREATE | Use.CHANGE,
    )
    active: Mapped[bool] = flag(
        "Active", True, uses=Use.LIST | Use.PAGE | Use.FILTER, switches=True
    )


class EndReason(Record):
    """Why a customer leaves: the administrator's own list."""

    __tablename__ = "subscription_end_reasons"
    __kind__ = kind(
        "end_reason",
        "Reason for leaving",
        plural="Reasons for leaving",
        read="subscriptions.end_reason.read",
        change="subscriptions.end_reason.write",
        lifecycle=none("switched on and off"),
        ends="active",
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_end_reasons_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text(
        "Name", 120, uses=Use.LIST | Use.PAGE | Use.SEARCH | Use.CREATE | Use.CHANGE
    )
    active: Mapped[bool] = flag(
        "Active", True, uses=Use.LIST | Use.PAGE | Use.FILTER, switches=True
    )


class PlanRegion(Record):
    """One region a plan is sold in; a plan with none is sold everywhere."""

    __tablename__ = "plan_regions"
    __kind__ = kind(
        "plan_region",
        "Region sold in",
        plural="Sold in",
        read="subscriptions.plan.read",
        change="subscriptions.plan.write",
        lifecycle=none("sold there or not"),
        sees=THROUGH_PARENT,
        parent="offer_id",
        title="region_id",
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "offer_id", "region_id", name="uq_plan_regions"),
        {"schema": SCHEMA},
    )

    offer_id: Mapped[UUID] = link("plan", "Plan", uses=Use.LIST | Use.CREATE)
    region_id: Mapped[UUID] = link_outside(
        "kernel",
        "region",
        "Region",
        prerequisite="regions.v1",
        uses=Use.LIST | Use.PAGE | Use.CREATE,
    )
    active: Mapped[bool] = flag(
        "Sold there", True, uses=Use.LIST | Use.PAGE, switches=True
    )


class PlanOnlyFor(Record):
    """A customer or a reseller a plan is only for; a plan with none is for
    everybody."""

    __tablename__ = "plan_only_for"
    __kind__ = kind(
        "plan_only_for",
        "Named for a plan",
        plural="Only for",
        read="subscriptions.plan.read",
        change="subscriptions.plan.write",
        lifecycle=none("named or not"),
        sees=THROUGH_PARENT,
        parent="offer_id",
        title="offer_id",
        ends=removed_only("when the plan is opened to everybody again"),
    )
    __table_args__ = (
        CheckConstraint(
            "(customer_id IS NULL) <> (reseller_id IS NULL)",
            name="ck_plan_only_for_one",
        ),
        UniqueConstraint(
            "tenant_id", "offer_id", "customer_id", name="uq_plan_only_for_customer"
        ),
        UniqueConstraint(
            "tenant_id", "offer_id", "reseller_id", name="uq_plan_only_for_reseller"
        ),
        {"schema": SCHEMA},
    )

    offer_id: Mapped[UUID] = link("plan", "Plan", uses=Use.LIST)
    customer_id: Mapped[UUID | None] = link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=Use.LIST | Use.PAGE,
    )
    reseller: Mapped[str | None] = text("Reseller", 200, uses=Use.LIST | Use.PAGE)
    #: The reseller module's account; no link, it need not be composed.
    reseller_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    active: Mapped[bool] = flag("Named", True, uses=Use.LIST | Use.PAGE, switches=True)


class PriceChange(Record):
    """A new price waiting for one line of a running service."""

    __tablename__ = "subscription_price_changes"
    __kind__ = kind(
        "price_change",
        "Price change",
        read="subscriptions.subscription.read",
        change="subscriptions.price.apply_running",
        lifecycle=none("planned, applied or withdrawn"),
        sees=THROUGH_PARENT,
        parent="contract_id",
        title="contract_id",
        ends=kept("A price change a customer was to get."),
    )
    __table_args__ = (
        Index(
            "uq_price_changes_waiting",
            "tenant_id",
            "contract_id",
            "line_key",
            unique=True,
            postgresql_where=sa.text("state = 'planned'"),
            sqlite_where=sa.text("state = 'planned'"),
        ),
        {"schema": SCHEMA},
    )

    contract_id: Mapped[UUID] = link("subscription", "Service", uses=Use.LIST)
    plan_id: Mapped[UUID] = link("plan", "Plan", uses=Use.LIST | Use.FILTER)
    line_key: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    old_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    new_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency: Mapped[str] = currency("Currency", uses=Use.LIST)
    old_price: Mapped[Decimal] = amount("Price now", currency="currency", uses=Use.LIST)
    new_price: Mapped[Decimal] = amount("New price", currency="currency", uses=Use.LIST)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    new_discount: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    not_before: Mapped[date] = day("Not before", uses=Use.LIST | Use.SORT)
    #: The day the customer was given in the last message.
    said_day: Mapped[date | None] = day("Said from", uses=Use.LIST)
    told_on: Mapped[date | None] = day("Told on", uses=Use.LIST | Use.FILTER)
    told_how: Mapped[str | None] = text("Told how", 200, uses=Use.LIST)
    state: Mapped[str] = text("State", 12, uses=Use.LIST | Use.FILTER)
    why: Mapped[str | None] = text("Why withdrawn", 200, uses=Use.LIST)
    applied_on: Mapped[date | None] = day("Applied", uses=Use.LIST)


class SubscriptionNextPeriod(Base):
    """One next period a prepaid customer pays ahead for. It books nothing: the
    money is billing's hold, and the charge and its VAT stay at the renewal."""

    __tablename__ = "subscription_next_periods"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_subscription_next_periods_contract",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "state IN ('waiting', 'held', 'used', 'given_back')",
            name="ck_subscription_next_periods_state",
        ),
        Index(
            "uq_subscription_next_periods_live",
            "tenant_id",
            "line_key",
            unique=True,
            postgresql_where=sa.text("state IN ('waiting', 'held')"),
            sqlite_where=sa.text("state IN ('waiting', 'held')"),
        ),
        Index("ix_subscription_next_periods_hold", "tenant_id", "hold_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_key: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The number the charge of that period will have.
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The terms at the press: a change of them gives the money back.
    offer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    #: The agreed price as a charge says it, and the total with tax shown.
    price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    hold_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    why: Mapped[str | None] = mapped_column(String(120), nullable=True)
    asked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    held_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


existing(
    SubscriptionNextPeriod,
    kind(
        "next_period",
        "Period paid ahead",
        read="subscriptions.subscription.read",
        change="subscriptions.subscription.buy_ahead",
        #: waiting, held, used or given back: moved by this module's own code
        lifecycle=moved_by_facts(
            "state",
            "moved by what happens to the money and the period",
            start="waiting",
            moves={
                "waiting": ("held", "used", "given_back"),
                "held": ("used", "given_back"),
            },
            movers={
                "held": (
                    "dotmac_subscriptions.next_period:buy",
                    "dotmac_subscriptions.next_period:_Owner.held",
                ),
                "used": (
                    "dotmac_subscriptions.next_hold:release",
                    "dotmac_subscriptions.next_period:_Owner.used",
                ),
                "given_back": (
                    "dotmac_subscriptions.next_hold:release",
                    "dotmac_subscriptions.next_period:_Owner.not_held",
                    "dotmac_subscriptions.next_period:_Owner.let_go",
                ),
            },
        ),
        sees=THROUGH_PARENT,
        parent="contract_id",
        title="number",
        ends=kept("A period a customer's money was promised for."),
        made_by=("subscriptions.subscription.buy_next_period",),
    ),
    contract_id=link("subscription", "Service", uses=Use.LIST),
)


class Offer(Base, _OfferColumns):
    __tablename__ = "offers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_offers_tenant_code"),
        UniqueConstraint("tenant_id", "id", name="uq_offers_tenant_id_id"),
        CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_offers_status",
        ),
        Index("ix_offers_tenant_status", "tenant_id", "status"),
        ForeignKeyConstraint(
            ["tenant_id", "family_id"],
            [f"{SCHEMA}.plan_families.tenant_id", f"{SCHEMA}.plan_families.id"],
            name="fk_offers_family",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    family_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    sold_to: Mapped[SoldTo] = mapped_column(
        sa.Enum(
            SoldTo,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=16,
        ),
        nullable=False,
        default=SoldTo.any,
        server_default="any",
    )
    #: Asked before an order of it goes on; "company": by the company's setting.
    coverage_check: Mapped[CoverageCheck] = mapped_column(
        sa.Enum(
            CoverageCheck,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=16,
        ),
        nullable=False,
        default=CoverageCheck.company_rule,
        server_default="company_rule",
    )


class OfferVersion(Base, _OfferVersionColumns):
    __tablename__ = "offer_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "offer_id"],
            [f"{SCHEMA}.offers.tenant_id", f"{SCHEMA}.offers.id"],
            name="fk_offer_versions_offer",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "offer_id", "version", name="uq_offer_versions_identity"
        ),
        UniqueConstraint("tenant_id", "command_id", name="uq_offer_versions_command"),
        UniqueConstraint("tenant_id", "id", name="uq_offer_versions_tenant_id_id"),
        CheckConstraint("version > 0", name="ck_offer_versions_version"),
        CheckConstraint("source_version > 0", name="ck_offer_versions_source_version"),
        CheckConstraint(
            "state IN ('published', 'withdrawn')",
            name="ck_offer_versions_state",
        ),
        CheckConstraint(
            "pricing_mode IN ('catalog_price', 'contract_price')",
            name="ck_offer_versions_pricing_mode",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until > effective_from",
            name="ck_offer_versions_interval",
        ),
        Index("ix_offer_versions_effective", "tenant_id", "offer_id", "effective_from"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    offer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class OfferVersionPrice(Base, _PriceColumns):
    __tablename__ = "offer_version_prices"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "offer_version_id"],
            [f"{SCHEMA}.offer_versions.tenant_id", f"{SCHEMA}.offer_versions.id"],
            name="fk_offer_version_prices_version",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "offer_version_id",
            "price_key",
            name="uq_offer_version_prices_key",
        ),
        CheckConstraint(
            "amount > 0 AND quantity > 0", name="ck_offer_version_prices_amounts"
        ),
        CheckConstraint("scale >= 0 AND scale <= 6", name="ck_offer_prices_scale"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    offer_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


# The keys cascade: deleting through the ORM loads the children and records each.
Offer.versions = relationship(OfferVersion, cascade="all, delete-orphan")
OfferVersion.prices = relationship(OfferVersionPrice, cascade="all, delete-orphan")


class SubscriptionContract(Base, _ContractColumns):
    __tablename__ = "subscription_contracts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "source_code", "source_id", name="uq_contracts_source"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_contracts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "service_number", name="uq_contracts_service_number"
        ),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s.value}'" for s in SubscriptionStatus) + ")",
            name="ck_contracts_status",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "end_reason_id"],
            [
                f"{SCHEMA}.subscription_end_reasons.tenant_id",
                f"{SCHEMA}.subscription_end_reasons.id",
            ],
            name="fk_contracts_end_reason",
        ),
        # added by su_0007; the key is into customers, which this module needs
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_contracts_customer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Its order waits for money again and it hadn't begun: not started, not billed.
    held_for_payment: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Extra use and bought data before this day were charged elsewhere.
    usage_here_from: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    #: At a handover: the one-time price was not charged elsewhere, ask it here.
    one_time_here: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Charged by another system: nothing is asked, held or credited for it here.
    #: Set where it is made while nobody charges here, or by a handover.
    charged_elsewhere: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: The customer, by ``customer_catalog.v1``; the key is added by su_0007.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Why they leave, from the list; kept with the end of the service.
    end_reason_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The billing account charged. Without one the service is listed, not charged.
    billing_account_id: Mapped[UUID | None] = reference(
        "Billing account",
        why="Billing's account; subscriptions holds no key into billing.",
    )
    service_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Changes by the subscription's actions only.
    status: Mapped[SubscriptionStatus] = mapped_column(
        sa.Enum(
            SubscriptionStatus,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=12,
        ),
        nullable=False,
        default=SubscriptionStatus.waiting,
        server_default=SubscriptionStatus.waiting.value,
    )
    #: Why it is off: cause codes, space separated.
    causes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Set at sale where the plan starts when installed: "order" or "works".
    #: Empty: it starts by charging. Later settings change nothing here.
    count_rule: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: The one-time price agreed at the sale, when it was first asked, and
    #: whether that charge says its dates (billed after use) or not (prepaid).
    setup_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    setup_due: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    setup_dated: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    #: A paid one-time price of a service that never ran: given back to the
    #: account, or kept; empty: nobody has said.
    setup_back: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    #: Amounts of the one-time price asked once more because the money went
    #: back; the newest is the charge that stands.
    setup_asked_again: Mapped[list[str]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    #: A re-asked one-time price or plan difference that is not paid: True: not
    #: asked once ended; False: stays asked; empty: nobody has said.
    once_stop: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    #: A voided one-time price that is not asked again: nothing waits for it.
    setup_let_go: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Money went back from an invoice and the part of a one-time price or plan
    #: difference in it can't be known. ``bounce_told``: how much was shown to a
    #: person, so the same money is not shown twice.
    bounce_waits_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    bounce_told: Mapped[dict[str, str]] = mapped_column(
        _JSON, nullable=False, default=dict, server_default="{}"
    )
    bounce_words: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: It has ended and its last part may not all be asked yet.
    end_owed: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: A person said nothing more is billed for this ended service: when, who
    #: and why. The final bill and the run pass it from then on (D-1903).
    nothing_more_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    nothing_more_by: Mapped[UUID | None] = mapped_column(sa.Uuid, nullable=True)
    nothing_more_why: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: Where periods count from, when not from the terms' first day.
    counts_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The notice the terms ask for ending, copied at sale.
    notice_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The last day the customer asked for.
    end_asked_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: The planned last day an end was carried out for; empty: ended by hand
    #: on or before it, or with none planned.
    agreed_last_day: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: "end" or "suspend", done the day after ``planned_on``.
    planned_step: Mapped[str | None] = mapped_column(String(8), nullable=True)
    planned_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    planned_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Which call set the planned end, so that call alone can take it back.
    planned_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    #: Rises with each said change of status or causes.
    event_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    connection_kind: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: A pause ends by itself after this day; empty: by hand.
    paused_until: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: The day the pause in force began; emptied when its paid days are moved.
    paused_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: Never stopped by itself for money; empty: as its plan says.
    never_stopped: Mapped[bool | None] = mapped_column(sa.Boolean(), nullable=True)
    never_stopped_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: What the last run could not charge; empty: nothing was in the way.
    not_charged: Mapped[NotCharged | None] = mapped_column(
        sa.Enum(
            NotCharged,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=24,
        ),
        nullable=True,
    )
    ended_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: The service this one took over from.
    replaces_id: Mapped[UUID | None] = reference(
        "Replaces",
        why="The contract this one replaced; history, kept without a key.",
    )


#: Recorded rows: the ORM, not the database, would take them with a contract.
SubscriptionContract.next_periods = relationship(
    SubscriptionNextPeriod, cascade="all, delete-orphan"
)


class SubscriptionLineCharge(Base):
    """What the run asked for, so that it can ask for the next one. It holds no
    money: where a charge stands is money-flows' to say."""

    __tablename__ = "subscription_line_charges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_line_charges_contract",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "contract_line_key", "number", name="uq_line_charges_number"
        ),
        CheckConstraint("number > 0", name="ck_line_charges_number"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    contract_version_id: Mapped[UUID] = reference(
        "Contract version",
        why="The version the charge was made under; history, kept without a key.",
    )
    contract_line_key: Mapped[UUID] = reference(
        "Contract line key",
        why="A contract line's lasting name across versions, not one row.",
    )
    #: Paid ahead: the price agreed at the press; the charge takes no more.
    agreed_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    #: What the discount took off this charge.
    discount_used: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    #: The agreed discount is in this charge.
    discounted: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Its price was nothing (a discount of the whole): nothing was asked of
    #: money-flows, and the period is as good as paid.
    free: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Days the paid time of this charge was moved on by pauses.
    moved_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: How often it was asked again after a void; part of its charge's key.
    again: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    ask_again: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: The answer to "bill this period again?" when its invoice was voided.
    void_again: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    void_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    void_why: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: The message that told the customer this paid time ends (its key); a stop
    #: of the next period asks when it was handed over.
    end_told_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: The day of the end that warning named. Moved since, it was not about this.
    end_told_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: Money went back: the stop day the customer was told, and when the message
    #: was handed over.
    bounce_stop_on: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    bounce_told_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: When the customer was first to be told; and when a person said the stop
    #: goes on though the message never reached them.
    bounce_asked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    bounce_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: What the period would cost, VAT included, when the stop was last put off.
    bounce_needs: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    #: A person said at ending that this one stays asked.
    void_kept: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    void_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Credited in full: who, why and when, as billing says. ``credit_left``:
    #: the line does not go on by itself and a person chooses.
    credit_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    credit_why: Mapped[str | None] = mapped_column(String(400), nullable=True)
    credit_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    credit_left: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Postpaid only: which calendar period of the version, and its dates.
    period_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    #: Said at a handover: a period of no length, "charged elsewhere up to here".
    #: The number is the whole discount periods charged there; empty: no handover
    #: wrote this row.
    elsewhere_periods: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: A person said "ask" for the days nobody charged, as far as was due then.
    gap_asked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: A pause running at the handover is already in the day said: it moves the
    #: paid time only from here.
    pause_from: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    #: The said day of a service loaded when the company moved in: everything
    #: from it on is asked, also what lies before the day charging was
    #: switched on.
    carried_in: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )


class SubscriptionContractVersion(Base, _ContractVersionColumns):
    __tablename__ = "subscription_contract_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_contract_versions_contract",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supersedes_id"],
            [
                f"{SCHEMA}.subscription_contract_versions.tenant_id",
                f"{SCHEMA}.subscription_contract_versions.id",
            ],
            name="fk_contract_versions_supersedes",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "contract_id", "version", name="uq_contract_versions_number"
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_contract_versions_idempotency"
        ),
        UniqueConstraint(
            "tenant_id", "command_id", name="uq_contract_versions_command"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_contract_versions_tenant_id_id"),
        CheckConstraint("version > 0", name="ck_contract_versions_version"),
        CheckConstraint(
            "source_version > 0", name="ck_contract_versions_source_version"
        ),
        CheckConstraint(
            "ends_at IS NULL OR ends_at > starts_at",
            name="ck_contract_versions_interval",
        ),
        CheckConstraint(
            "declared_ends_at IS NULL OR declared_ends_at > starts_at",
            name="ck_contract_versions_declared_interval",
        ),
        CheckConstraint(
            "service_interval_count > 0 AND invoice_interval_count > 0",
            name="ck_contract_versions_interval_counts",
        ),
        CheckConstraint("rate_quantity > 0", name="ck_contract_versions_rate_quantity"),
        CheckConstraint(
            "anchor_day IS NULL OR (anchor_day >= 1 AND anchor_day <= 31)",
            name="ck_contract_versions_anchor_day",
        ),
        CheckConstraint(
            "state IN ('draft', 'effective', 'superseded', 'ended', 'cancelled')",
            name="ck_contract_versions_state",
        ),
        Index(
            "ix_contract_versions_effective", "tenant_id", "contract_id", "starts_at"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class SubscriptionContractLine(Base, _ContractLineColumns):
    __tablename__ = "subscription_contract_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_version_id"],
            [
                f"{SCHEMA}.subscription_contract_versions.tenant_id",
                f"{SCHEMA}.subscription_contract_versions.id",
            ],
            name="fk_contract_lines_version",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "offer_version_id"],
            [f"{SCHEMA}.offer_versions.tenant_id", f"{SCHEMA}.offer_versions.id"],
            name="fk_contract_lines_offer_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "offer_version_id", "price_key"],
            [
                f"{SCHEMA}.offer_version_prices.tenant_id",
                f"{SCHEMA}.offer_version_prices.offer_version_id",
                f"{SCHEMA}.offer_version_prices.price_key",
            ],
            name="fk_contract_lines_catalog_price",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "contract_version_id",
            "contract_line_key",
            name="uq_contract_lines_lineage",
        ),
        UniqueConstraint(
            "tenant_id",
            "contract_version_id",
            "charge_model_code",
            "product_link_ref",
            name="uq_contract_lines_component",
        ),
        CheckConstraint(
            "quantity > 0 AND unit_price > 0", name="ck_contract_lines_amounts"
        ),
        CheckConstraint("scale >= 0 AND scale <= 6", name="ck_contract_lines_scale"),
        CheckConstraint(
            "source_version > 0 AND offer_version > 0",
            name="ck_contract_lines_versions",
        ),
        Index("ix_contract_lines_version", "tenant_id", "contract_version_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    offer_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class RecurringChargeOccurrence(Base, _OccurrenceColumns):
    __tablename__ = "recurring_charge_occurrences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_version_id"],
            [
                f"{SCHEMA}.subscription_contract_versions.tenant_id",
                f"{SCHEMA}.subscription_contract_versions.id",
            ],
            name="fk_occurrences_contract_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "contract_version_id", "contract_line_key"],
            [
                f"{SCHEMA}.subscription_contract_lines.tenant_id",
                f"{SCHEMA}.subscription_contract_lines.contract_version_id",
                f"{SCHEMA}.subscription_contract_lines.contract_line_key",
            ],
            name="fk_occurrences_contract_line",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "corrects_occurrence_id"],
            [
                f"{SCHEMA}.recurring_charge_occurrences.tenant_id",
                f"{SCHEMA}.recurring_charge_occurrences.id",
            ],
            name="fk_occurrences_correction",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "contract_line_key",
            "contract_version_id",
            "charge_model_code",
            "source_code",
            "source_id",
            "source_version",
            "period_start",
            "period_end",
            "currency",
            name="uq_occurrences_natural_identity",
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_occurrences_idempotency"
        ),
        UniqueConstraint("tenant_id", "command_id", name="uq_occurrences_command"),
        UniqueConstraint("tenant_id", "id", name="uq_occurrences_tenant_id_id"),
        CheckConstraint("period_end > period_start", name="ck_occurrences_period"),
        CheckConstraint(
            "rating_coverage_end > rating_coverage_start "
            "AND rating_coverage_start >= period_start "
            "AND rating_coverage_end <= period_end",
            name="ck_occurrences_coverage",
        ),
        CheckConstraint(
            "pre_tax_amount >= 0 AND rating_unit_price >= 0 "
            "AND rating_quantity > 0 AND rating_rate_quantity > 0 "
            "AND rating_rate_units >= 0",
            name="ck_occurrences_rating_values",
        ),
        CheckConstraint(
            "rating_proration_factor >= 0 AND rating_proration_factor <= 1",
            name="ck_occurrences_proration",
        ),
        CheckConstraint("generation > 0", name="ck_occurrences_generation"),
        CheckConstraint(
            "state IN ('scheduled', 'due', 'emitted', 'cancelled', 'pending_validity')",
            name="ck_occurrences_state",
        ),
        CheckConstraint(
            "validity_hold_reason IS NULL OR "
            "validity_hold_reason IN ('capped', 'prepaid')",
            name="ck_occurrences_validity_hold",
        ),
        CheckConstraint(
            "(state = 'pending_validity' AND validity_hold_reason IS NOT NULL "
            "AND validity_owner_code IS NULL AND validity_evidence_ref IS NULL "
            "AND validity_resolved_at IS NULL "
            "AND validity_resolution_command_id IS NULL "
            "AND validity_actor_ref IS NULL) "
            "OR (state <> 'pending_validity' AND "
            "((validity_hold_reason IS NULL AND validity_owner_code IS NULL "
            "AND validity_evidence_ref IS NULL AND validity_resolved_at IS NULL "
            "AND validity_resolution_command_id IS NULL "
            "AND validity_actor_ref IS NULL) "
            "OR (validity_hold_reason IS NOT NULL "
            "AND validity_owner_code IS NOT NULL "
            "AND validity_evidence_ref IS NOT NULL "
            "AND validity_resolved_at IS NOT NULL "
            "AND validity_resolution_command_id IS NOT NULL "
            "AND validity_actor_ref IS NOT NULL)))",
            name="ck_occurrences_validity_evidence",
        ),
        UniqueConstraint(
            "tenant_id",
            "validity_resolution_command_id",
            name="uq_occurrences_validity_command",
        ),
        CheckConstraint(
            "amount_scale >= 0 AND amount_scale <= 6", name="ck_occurrences_scale"
        ),
        Index(
            "ix_occurrences_contract",
            "tenant_id",
            "contract_version_id",
            "period_start",
        ),
        Index("ix_occurrences_unacknowledged", "tenant_id", "output_acknowledged_at"),
        # At most one successor per occurrence, as Billing's obligation
        # correction. The coverage-overlap trigger itself is migration-owned.
        Index(
            "uq_occurrences_correction",
            "tenant_id",
            "corrects_occurrence_id",
            unique=True,
            postgresql_where=sa.text("state <> 'cancelled'"),
            sqlite_where=sa.text("state <> 'cancelled'"),
        ),
        Index(
            "ix_occurrences_line_coverage",
            "tenant_id",
            "contract_id",
            "contract_line_key",
            "rating_coverage_start",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_id: Mapped[UUID] = reference(
        "Contract",
        why="The contract the occurrence was made under; history, kept without a key.",
    )
    contract_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    corrects_occurrence_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class SubscriptionBillingArrangement(Base, _ArrangementColumns):
    __tablename__ = "subscription_billing_arrangements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_billing_arrangements_contract",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "authorized_contract_version_id", "contract_line_key"],
            [
                f"{SCHEMA}.subscription_contract_lines.tenant_id",
                f"{SCHEMA}.subscription_contract_lines.contract_version_id",
                f"{SCHEMA}.subscription_contract_lines.contract_line_key",
            ],
            name="fk_billing_arrangements_line",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "authorized_offer_version_id"],
            [f"{SCHEMA}.offer_versions.tenant_id", f"{SCHEMA}.offer_versions.id"],
            name="fk_billing_arrangements_offer_version",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "contract_id",
            "contract_line_key",
            "starts_at",
            name="uq_billing_arrangements_start",
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_billing_arrangements_idempotency"
        ),
        UniqueConstraint(
            "tenant_id", "command_id", name="uq_billing_arrangements_command"
        ),
        UniqueConstraint(
            "tenant_id",
            "revocation_idempotency_key",
            name="uq_billing_arrangements_revocation_idempotency",
        ),
        UniqueConstraint(
            "tenant_id",
            "revocation_command_id",
            name="uq_billing_arrangements_revocation_command",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_billing_arrangements_tenant_id_id"
        ),
        CheckConstraint(
            "treatment IN ('complimentary', 'sponsored')",
            name="ck_billing_arrangements_nonstandard",
        ),
        CheckConstraint(
            "status IN ('active', 'revoked')", name="ck_billing_arrangements_status"
        ),
        CheckConstraint("ends_at > starts_at", name="ck_billing_arrangements_period"),
        CheckConstraint(
            "maximum_recurring_amount > 0",
            name="ck_billing_arrangements_positive_value",
        ),
        CheckConstraint(
            "approval_policy_max_days > 0",
            name="ck_billing_arrangements_approval_policy",
        ),
        CheckConstraint(
            "scale >= 0 AND scale <= 6", name="ck_billing_arrangements_scale"
        ),
        CheckConstraint(
            "service_interval_count > 0",
            name="ck_billing_arrangements_interval_count",
        ),
        CheckConstraint(
            "treatment <> 'sponsored' OR sponsor_reference IS NOT NULL "
            "OR cost_center IS NOT NULL",
            name="ck_billing_arrangements_sponsor_evidence",
        ),
        CheckConstraint(
            "(status = 'active') = (revoked_at IS NULL)",
            name="ck_billing_arrangements_revocation_evidence",
        ),
        Index(
            "ix_billing_arrangements_effective",
            "tenant_id",
            "contract_id",
            "contract_line_key",
            "status",
            "starts_at",
            "ends_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    authorized_contract_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    authorized_offer_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class SubscriptionBillingGrant(Base, _GrantColumns):
    __tablename__ = "subscription_billing_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "arrangement_id"],
            [
                f"{SCHEMA}.subscription_billing_arrangements.tenant_id",
                f"{SCHEMA}.subscription_billing_arrangements.id",
            ],
            name="fk_billing_grants_arrangement",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "recurring_occurrence_id"],
            [
                f"{SCHEMA}.recurring_charge_occurrences.tenant_id",
                f"{SCHEMA}.recurring_charge_occurrences.id",
            ],
            name="fk_billing_grants_occurrence",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "arrangement_id",
            "starts_at",
            "ends_at",
            name="uq_billing_grants_period",
        ),
        UniqueConstraint(
            "tenant_id",
            "recurring_occurrence_id",
            name="uq_billing_grants_occurrence",
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_billing_grants_idempotency"
        ),
        UniqueConstraint("tenant_id", "command_id", name="uq_billing_grants_command"),
        CheckConstraint(
            "treatment IN ('complimentary', 'sponsored')",
            name="ck_billing_grants_nonstandard",
        ),
        CheckConstraint("ends_at > starts_at", name="ck_billing_grants_period"),
        CheckConstraint(
            "contracted_amount > 0 AND approved_maximum_amount > 0 "
            "AND foregone_amount > 0 "
            "AND foregone_amount <= contracted_amount "
            "AND foregone_amount <= approved_maximum_amount",
            name="ck_billing_grants_bounded_non_cash_value",
        ),
        CheckConstraint("scale >= 0 AND scale <= 6", name="ck_billing_grants_scale"),
        Index(
            "ix_billing_grants_line_period",
            "tenant_id",
            "contract_line_key",
            "starts_at",
            "ends_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    arrangement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    recurring_occurrence_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class PlatformOffer(Base, _OfferColumns):
    __tablename__ = "platform_offers"
    __table_args__ = (
        UniqueConstraint("code", name="uq_platform_offers_code"),
        CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_platform_offers_status",
        ),
        Index("ix_platform_offers_status", "status"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()


class PlatformOfferVersion(Base, _OfferVersionColumns):
    __tablename__ = "platform_offer_versions"
    __table_args__ = (
        UniqueConstraint(
            "offer_id", "version", name="uq_platform_offer_versions_identity"
        ),
        UniqueConstraint("command_id", name="uq_platform_offer_versions_command"),
        CheckConstraint("version > 0", name="ck_platform_offer_versions_version"),
        CheckConstraint(
            "source_version > 0", name="ck_platform_offer_versions_source_version"
        ),
        CheckConstraint(
            "state IN ('published', 'withdrawn')",
            name="ck_platform_offer_versions_state",
        ),
        CheckConstraint(
            "pricing_mode IN ('catalog_price', 'contract_price')",
            name="ck_platform_offer_versions_pricing_mode",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until > effective_from",
            name="ck_platform_offer_versions_interval",
        ),
        Index("ix_platform_offer_versions_effective", "offer_id", "effective_from"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    offer_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_offers.id", ondelete="CASCADE"),
        nullable=False,
    )


class PlatformOfferVersionPrice(Base, _PriceColumns):
    __tablename__ = "platform_offer_version_prices"
    __table_args__ = (
        UniqueConstraint(
            "offer_version_id", "price_key", name="uq_platform_offer_prices_key"
        ),
        CheckConstraint(
            "amount > 0 AND quantity > 0", name="ck_platform_offer_prices_amounts"
        ),
        CheckConstraint(
            "scale >= 0 AND scale <= 6", name="ck_platform_offer_prices_scale"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    offer_version_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_offer_versions.id", ondelete="CASCADE"),
        nullable=False,
    )


class PlatformSubscriptionContract(Base, _ContractColumns):
    __tablename__ = "platform_subscription_contracts"
    __table_args__ = (
        UniqueConstraint(
            "source_code", "source_id", name="uq_platform_contracts_source"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()


class PlatformSubscriptionContractVersion(Base, _ContractVersionColumns):
    __tablename__ = "platform_subscription_contract_versions"
    __table_args__ = (
        UniqueConstraint(
            "contract_id", "version", name="uq_platform_contract_versions_number"
        ),
        UniqueConstraint(
            "idempotency_key", name="uq_platform_contract_versions_idempotency"
        ),
        UniqueConstraint("command_id", name="uq_platform_contract_versions_command"),
        CheckConstraint("version > 0", name="ck_platform_contract_versions_version"),
        CheckConstraint(
            "source_version > 0", name="ck_platform_contract_versions_source_version"
        ),
        CheckConstraint(
            "ends_at IS NULL OR ends_at > starts_at",
            name="ck_platform_contract_versions_interval",
        ),
        CheckConstraint(
            "declared_ends_at IS NULL OR declared_ends_at > starts_at",
            name="ck_platform_contract_versions_declared_interval",
        ),
        CheckConstraint(
            "service_interval_count > 0 AND invoice_interval_count > 0",
            name="ck_platform_contract_versions_interval_counts",
        ),
        CheckConstraint(
            "rate_quantity > 0", name="ck_platform_contract_versions_rate_quantity"
        ),
        CheckConstraint(
            "anchor_day IS NULL OR (anchor_day >= 1 AND anchor_day <= 31)",
            name="ck_platform_contract_versions_anchor_day",
        ),
        CheckConstraint(
            "state IN ('draft', 'effective', 'superseded', 'ended', 'cancelled')",
            name="ck_platform_contract_versions_state",
        ),
        Index("ix_platform_contract_versions_effective", "contract_id", "starts_at"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    contract_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_subscription_contracts.id", ondelete="CASCADE"),
        nullable=False,
    )
    supersedes_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_subscription_contract_versions.id", ondelete="RESTRICT"
        ),
        nullable=True,
    )


class PlatformSubscriptionContractLine(Base, _ContractLineColumns):
    __tablename__ = "platform_subscription_contract_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["offer_version_id", "price_key"],
            [
                f"{SCHEMA}.platform_offer_version_prices.offer_version_id",
                f"{SCHEMA}.platform_offer_version_prices.price_key",
            ],
            name="fk_platform_contract_lines_catalog_price",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "contract_version_id",
            "contract_line_key",
            name="uq_platform_contract_lines_lineage",
        ),
        UniqueConstraint(
            "contract_version_id",
            "charge_model_code",
            "product_link_ref",
            name="uq_platform_contract_lines_component",
        ),
        CheckConstraint(
            "quantity > 0 AND unit_price > 0",
            name="ck_platform_contract_lines_amounts",
        ),
        CheckConstraint(
            "scale >= 0 AND scale <= 6", name="ck_platform_contract_lines_scale"
        ),
        CheckConstraint(
            "source_version > 0 AND offer_version > 0",
            name="ck_platform_contract_lines_versions",
        ),
        Index("ix_platform_contract_lines_version", "contract_version_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    contract_version_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_subscription_contract_versions.id", ondelete="CASCADE"
        ),
        nullable=False,
    )
    offer_version_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_offer_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )


class PlatformRecurringChargeOccurrence(Base, _OccurrenceColumns):
    __tablename__ = "platform_recurring_charge_occurrences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["contract_version_id", "contract_line_key"],
            [
                f"{SCHEMA}.platform_subscription_contract_lines.contract_version_id",
                f"{SCHEMA}.platform_subscription_contract_lines.contract_line_key",
            ],
            name="fk_platform_occurrences_contract_line",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "contract_line_key",
            "contract_version_id",
            "charge_model_code",
            "source_code",
            "source_id",
            "source_version",
            "period_start",
            "period_end",
            "currency",
            name="uq_platform_occurrences_natural_identity",
        ),
        UniqueConstraint("idempotency_key", name="uq_platform_occurrences_idempotency"),
        UniqueConstraint("command_id", name="uq_platform_occurrences_command"),
        CheckConstraint(
            "period_end > period_start", name="ck_platform_occurrences_period"
        ),
        CheckConstraint(
            "rating_coverage_end > rating_coverage_start "
            "AND rating_coverage_start >= period_start "
            "AND rating_coverage_end <= period_end",
            name="ck_platform_occurrences_coverage",
        ),
        CheckConstraint(
            "pre_tax_amount >= 0 AND rating_unit_price >= 0 "
            "AND rating_quantity > 0 AND rating_rate_quantity > 0 "
            "AND rating_rate_units >= 0",
            name="ck_platform_occurrences_rating_values",
        ),
        CheckConstraint(
            "rating_proration_factor >= 0 AND rating_proration_factor <= 1",
            name="ck_platform_occurrences_proration",
        ),
        CheckConstraint("generation > 0", name="ck_platform_occurrences_generation"),
        CheckConstraint(
            "state IN ('scheduled', 'due', 'emitted', 'cancelled', 'pending_validity')",
            name="ck_platform_occurrences_state",
        ),
        CheckConstraint(
            "validity_hold_reason IS NULL OR "
            "validity_hold_reason IN ('capped', 'prepaid')",
            name="ck_platform_occurrences_validity_hold",
        ),
        CheckConstraint(
            "(state = 'pending_validity' AND validity_hold_reason IS NOT NULL "
            "AND validity_owner_code IS NULL AND validity_evidence_ref IS NULL "
            "AND validity_resolved_at IS NULL "
            "AND validity_resolution_command_id IS NULL "
            "AND validity_actor_ref IS NULL) "
            "OR (state <> 'pending_validity' AND "
            "((validity_hold_reason IS NULL AND validity_owner_code IS NULL "
            "AND validity_evidence_ref IS NULL AND validity_resolved_at IS NULL "
            "AND validity_resolution_command_id IS NULL "
            "AND validity_actor_ref IS NULL) "
            "OR (validity_hold_reason IS NOT NULL "
            "AND validity_owner_code IS NOT NULL "
            "AND validity_evidence_ref IS NOT NULL "
            "AND validity_resolved_at IS NOT NULL "
            "AND validity_resolution_command_id IS NOT NULL "
            "AND validity_actor_ref IS NOT NULL)))",
            name="ck_platform_occurrences_validity_evidence",
        ),
        UniqueConstraint(
            "validity_resolution_command_id",
            name="uq_platform_occurrences_validity_command",
        ),
        CheckConstraint(
            "amount_scale >= 0 AND amount_scale <= 6",
            name="ck_platform_occurrences_scale",
        ),
        Index(
            "ix_platform_occurrences_contract", "contract_version_id", "period_start"
        ),
        Index("ix_platform_occurrences_unacknowledged", "output_acknowledged_at"),
        Index(
            "uq_platform_occurrences_correction",
            "corrects_occurrence_id",
            unique=True,
            postgresql_where=sa.text("state <> 'cancelled'"),
            sqlite_where=sa.text("state <> 'cancelled'"),
        ),
        Index(
            "ix_platform_occurrences_line_coverage",
            "contract_id",
            "contract_line_key",
            "rating_coverage_start",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    contract_id: Mapped[UUID] = reference(
        "Contract",
        why="The contract the occurrence was made under; history, kept without a key.",
    )
    contract_version_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_subscription_contract_versions.id", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    corrects_occurrence_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_recurring_charge_occurrences.id", ondelete="RESTRICT"
        ),
        nullable=True,
    )


class PlatformSubscriptionBillingArrangement(Base, _ArrangementColumns):
    __tablename__ = "platform_subscription_billing_arrangements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["authorized_contract_version_id", "contract_line_key"],
            [
                f"{SCHEMA}.platform_subscription_contract_lines.contract_version_id",
                f"{SCHEMA}.platform_subscription_contract_lines.contract_line_key",
            ],
            name="fk_platform_billing_arrangements_line",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "contract_id",
            "contract_line_key",
            "starts_at",
            name="uq_platform_billing_arrangements_start",
        ),
        UniqueConstraint(
            "idempotency_key", name="uq_platform_billing_arrangements_idempotency"
        ),
        UniqueConstraint("command_id", name="uq_platform_billing_arrangements_command"),
        UniqueConstraint(
            "revocation_idempotency_key",
            name="uq_platform_billing_arrangements_revocation_idempotency",
        ),
        UniqueConstraint(
            "revocation_command_id",
            name="uq_platform_billing_arrangements_revocation_command",
        ),
        CheckConstraint(
            "treatment IN ('complimentary', 'sponsored')",
            name="ck_platform_billing_arrangements_nonstandard",
        ),
        CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_platform_billing_arrangements_status",
        ),
        CheckConstraint(
            "ends_at > starts_at", name="ck_platform_billing_arrangements_period"
        ),
        CheckConstraint(
            "maximum_recurring_amount > 0",
            name="ck_platform_billing_arrangements_positive_value",
        ),
        CheckConstraint(
            "approval_policy_max_days > 0",
            name="ck_platform_billing_arrangements_approval_policy",
        ),
        CheckConstraint(
            "scale >= 0 AND scale <= 6", name="ck_platform_billing_arrangements_scale"
        ),
        CheckConstraint(
            "service_interval_count > 0",
            name="ck_platform_billing_arrangements_interval_count",
        ),
        CheckConstraint(
            "treatment <> 'sponsored' OR sponsor_reference IS NOT NULL "
            "OR cost_center IS NOT NULL",
            name="ck_platform_billing_arrangements_sponsor_evidence",
        ),
        CheckConstraint(
            "(status = 'active') = (revoked_at IS NULL)",
            name="ck_platform_billing_arrangements_revocation_evidence",
        ),
        Index(
            "ix_platform_billing_arrangements_effective",
            "contract_id",
            "contract_line_key",
            "status",
            "starts_at",
            "ends_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    contract_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_subscription_contracts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    authorized_contract_version_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    authorized_offer_version_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_offer_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )


class PlatformSubscriptionBillingGrant(Base, _GrantColumns):
    __tablename__ = "platform_subscription_billing_grants"
    __table_args__ = (
        UniqueConstraint(
            "arrangement_id",
            "starts_at",
            "ends_at",
            name="uq_platform_billing_grants_period",
        ),
        UniqueConstraint(
            "recurring_occurrence_id", name="uq_platform_billing_grants_occurrence"
        ),
        UniqueConstraint(
            "idempotency_key", name="uq_platform_billing_grants_idempotency"
        ),
        UniqueConstraint("command_id", name="uq_platform_billing_grants_command"),
        CheckConstraint(
            "treatment IN ('complimentary', 'sponsored')",
            name="ck_platform_billing_grants_nonstandard",
        ),
        CheckConstraint(
            "ends_at > starts_at", name="ck_platform_billing_grants_period"
        ),
        CheckConstraint(
            "contracted_amount > 0 AND approved_maximum_amount > 0 "
            "AND foregone_amount > 0 "
            "AND foregone_amount <= contracted_amount "
            "AND foregone_amount <= approved_maximum_amount",
            name="ck_platform_billing_grants_bounded_non_cash_value",
        ),
        CheckConstraint(
            "scale >= 0 AND scale <= 6", name="ck_platform_billing_grants_scale"
        ),
        Index(
            "ix_platform_billing_grants_line_period",
            "contract_line_key",
            "starts_at",
            "ends_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    arrangement_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_subscription_billing_arrangements.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    recurring_occurrence_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.platform_recurring_charge_occurrences.id", ondelete="RESTRICT"
        ),
        nullable=False,
    )


class SubscriptionSoldLine(Base):
    """A sold plan line as sales said it: what became of it. One not taken
    says why and is tried again; a cancelled one waits to be let go."""

    __tablename__ = "subscription_sold_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "line_id", name="uq_sold_lines_line"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    line_id: Mapped[UUID] = reference(
        "Order line",
        why="Sales' line, known from its event; sales is never imported here.",
    )
    #: Unknown where the line was held before its sale was heard.
    order_id: Mapped[UUID | None] = reference(
        "Order", why="Sales' order, known from its event."
    )
    #: Its order waits for money again; a service made for it starts held.
    unpaid: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    payload: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    #: Why nobody took it; empty once a subscription is started for it.
    why: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cancelled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    created_at: Mapped[datetime] = _created_at()


class SubscriptionPlanChange(Base):
    """One change of plan: what was agreed, and the difference for time already
    paid, until the run has booked it."""

    __tablename__ = "subscription_plan_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_plan_changes_contract",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "request", name="uq_plan_changes_request"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    contract_line_key: Mapped[UUID] = reference(
        "Contract line key",
        why="A contract line's lasting name across versions, not one row.",
    )
    #: The asker's own name for the request: the same one changes once.
    request: Mapped[str] = mapped_column(String(200), nullable=False)
    plan_id: Mapped[UUID] = reference(
        "Plan", why="The plan changed to; history, kept without a key."
    )
    at_once: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    #: A period's price before VAT, before and after.
    old_price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    new_price: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    #: For the days left of the paid period: more is charged, less credited.
    due_now: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    #: The paid period the difference is for, and the charge that paid it.
    period_starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    period_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paid_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The paid days a pause had moved on when the change was made; they are in
    #: the difference.
    days_moved: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: ``waiting`` for the difference to be paid, ``applied``, or ``lapsed``.
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="applied", server_default="applied"
    )
    offer_version_id: Mapped[UUID] = reference(
        "Plan version", why="The terms agreed; history, kept without a key."
    )
    #: When an unpaid upgrade stops waiting.
    lapses_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    booked: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    #: A change to a smaller price whose difference was given back.
    credited: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Amounts of the difference asked once more because the money went back.
    asked_again: Mapped[list[str]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    #: Per amount asked again: (price of a whole period it stands for, from,
    #: until), so a later downgrade credits the right days.
    asked_spans: Mapped[list[list[str]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    #: A stopped upgrade whose charge billing has closed: no money can come.
    #: A difference that bounced, unpaid: the day the old terms are written
    #: again, and when the customer was told.
    back_on: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    back_told_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    created_at: Mapped[datetime] = _created_at()


class SubscriptionHandover(Base):
    """One time somebody said who charges a service, never changed afterwards;
    only the other side's acknowledgement is written later."""

    __tablename__ = "subscription_handovers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                f"{SCHEMA}.subscription_contracts.tenant_id",
                f"{SCHEMA}.subscription_contracts.id",
            ],
            name="fk_subscription_handovers_contract",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_subscription_handovers_id"),
        UniqueConstraint(
            "tenant_id", "reference", name="uq_subscription_handovers_reference"
        ),
        CheckConstraint(
            "direction IN ('from_elsewhere', 'to_elsewhere', 'nothing_charged')",
            name="ck_subscription_handovers_direction",
        ),
        Index(
            "ix_subscription_handovers_contract",
            "tenant_id",
            "contract_id",
            "number",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    contract_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: 1, 2, ... of its service: which was said last.
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Ours for a press, the other system's for a file or the integrator.
    #: (`reference` is the field word, so the column is named apart.)
    said_as: Mapped[str] = mapped_column("reference", String(120), nullable=False)
    #: What was said, so the same reference with other content is refused.
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_id: Mapped[UUID | None] = reference(
        "Said by", why="Who said it; history, kept without a key."
    )
    why: Mapped[str] = mapped_column(String(400), nullable=False)
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: For a correction: the reference it replaces.
    replaces: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: A running pause was already in the day said; empty: none was running.
    pause_included: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_with: Mapped[str | None] = mapped_column(String(200), nullable=True)


class SubscriptionHandoverLine(Base):
    """One part of the service in a handover: a recurring line, the one-time
    price or usage."""

    __tablename__ = "subscription_handover_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "handover_id"],
            [
                f"{SCHEMA}.subscription_handovers.tenant_id",
                f"{SCHEMA}.subscription_handovers.id",
            ],
            name="fk_subscription_handover_lines_handover",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "part IN ('line', 'one_time', 'usage')",
            name="ck_subscription_handover_lines_part",
        ),
        Index("ix_subscription_handover_lines_of", "tenant_id", "handover_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    handover_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    part: Mapped[str] = mapped_column(String(12), nullable=False)
    line_key: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Last day charged elsewhere, that day included. Handed TO another system:
    #: the last day billed here, empty where never billed.
    last_day: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    periods_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: One-time price: charged elsewhere, or to be asked here; empty: not said.
    #: Usage taken here: False where the extra use of the month charging moved
    #: in was said to be nobody's to charge.
    charged_elsewhere: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)


never_deleted("subscription_handovers", "who was said to charge a service, and when")
never_deleted("subscription_handover_lines", "what was said for each part")


TENANT_TABLES = (
    "subscription_handovers",
    "subscription_handover_lines",
    "subscription_end_reasons",
    "plan_families",
    "plan_only_for",
    "plan_regions",
    "subscription_plan_changes",
    "subscription_price_changes",
    "subscription_sold_lines",
    "subscription_movements",
    "subscription_next_periods",
    "offers",
    "offer_versions",
    "offer_version_prices",
    "subscription_contracts",
    "subscription_contract_versions",
    "subscription_contract_lines",
    "recurring_charge_occurrences",
    "subscription_billing_arrangements",
    "subscription_billing_grants",
    "subscription_line_charges",
)
PLATFORM_TABLES = (
    "platform_offers",
    "platform_offer_versions",
    "platform_offer_version_prices",
    "platform_subscription_contracts",
    "platform_subscription_contract_versions",
    "platform_subscription_contract_lines",
    "platform_recurring_charge_occurrences",
    "platform_subscription_billing_arrangements",
    "platform_subscription_billing_grants",
)

# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md).
_SERVICE = "dotmac_subscriptions.service:"
#: A version of the terms and its lines: a sale and its cancellation, a change
#: taking effect at the run, an ending, and the pages' own changes.
_TERMS = (
    f"{_SERVICE}record_contract_version",
    f"{_SERVICE}end_contract_version",
    "subscriptions.line_sold",
    "subscriptions.line_cancelled",
    "subscriptions.order_cancelled",
    "subscriptions.charge_run",
    "subscriptions.settle_upgrades",
    "subscriptions.subscription.end",
    "subscriptions.subscription.expire",
)

# The service's page and list (the region warning).
for _model in (SubscriptionContractVersion, SubscriptionContractLine):
    table_words.say(
        _model,
        read=("subscriptions.subscription.read",),
        written_by=_TERMS,
        sees=table_words.STAFF,
    )
# Who was said to charge a service: the module asks it before it charges.
for _said_of in (SubscriptionHandover, SubscriptionHandoverLine):
    table_words.say(
        _said_of,
        written_by=("dotmac_subscriptions.handover:say",),
        shown=False,
    )
# The list's "Voided and credited periods", the month's open items, and the
# work list of what was credited and not decided.
table_words.say(
    SubscriptionLineCharge,
    read=("subscriptions.subscription.read", "subscriptions.subscription.bill_on"),
    written_by=(
        "subscriptions.charge_run",
        "subscriptions.charge_one_account",
        "subscriptions.settle_upgrades",
        # activating and resuming move the days paid before it worked
        "dotmac_subscriptions.charges:begin_paid_days",
        "dotmac_subscriptions.bill_on:bill_on",
        "dotmac_subscriptions.final_bill:_FinalBill.bill",
        "dotmac_subscriptions.charges:answer_voided",
        "dotmac_subscriptions.charges:answer_unpaid",
    ),
    sees=table_words.STAFF,
)
# The work list of an upgrade paid after it had stopped waiting.
table_words.say(
    SubscriptionPlanChange,
    read=("subscriptions.subscription.bill_on",),
    written_by=(
        "dotmac_subscriptions.plan_change:change_plan",
        "dotmac_subscriptions.plan_change:take_back",
        "dotmac_subscriptions.charges:begin_paid_days",
        "subscriptions.charge_run",
        "subscriptions.settle_upgrades",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    RecurringChargeOccurrence,
    written_by=(
        f"{_SERVICE}generate_recurring_charge",
        f"{_SERVICE}resolve_occurrence_validity",
    ),
    shown=False,
)
table_words.say(
    SubscriptionBillingArrangement,
    written_by=(
        "dotmac_subscriptions.treatments:approve_billing_arrangement",
        "dotmac_subscriptions.treatments:revoke_billing_arrangement",
    ),
    shown=False,
)
table_words.say(
    SubscriptionBillingGrant,
    written_by=("dotmac_subscriptions.treatments:record_non_cash_grant",),
    shown=False,
)

__all__ = [
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "EndReason",
    "Offer",
    "OfferVersion",
    "OfferVersionPrice",
    "PlatformOffer",
    "PlatformOfferVersion",
    "PlatformOfferVersionPrice",
    "PlatformRecurringChargeOccurrence",
    "PlatformSubscriptionBillingArrangement",
    "PlatformSubscriptionBillingGrant",
    "PlatformSubscriptionContract",
    "PlatformSubscriptionContractLine",
    "PlatformSubscriptionContractVersion",
    "RecurringChargeOccurrence",
    "SubscriptionBillingArrangement",
    "SubscriptionBillingGrant",
    "SubscriptionContract",
    "SubscriptionContractLine",
    "SubscriptionContractVersion",
    "SubscriptionLineCharge",
    "SubscriptionPlanChange",
    "SubscriptionSoldLine",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        SubscriptionHandoverLine,
        "line_key",
        reference(
            "Line", why="A contract line's lasting name across versions, not one row."
        ),
    ),
    (
        SubscriptionNextPeriod,
        "line_key",
        reference(
            "Line", why="A contract line's lasting name across versions, not one row."
        ),
    ),
    (
        SubscriptionNextPeriod,
        "billing_account_id",
        reference(
            "Billing account",
            why=(
                "The billing account that pays ahead; the money is given back if the "
                "service moves to another."
            ),
        ),
    ),
    (
        SubscriptionNextPeriod,
        "offer_id",
        reference(
            "Plan",
            why=(
                "The plan the money was paid ahead on; if the line is on another "
                "plan, the money is given back."
            ),
        ),
    ),
    (
        SubscriptionNextPeriod,
        "hold_id",
        reference(
            "Hold", why="Billing's hold on the money paid ahead; no key into billing."
        ),
    ),
    (
        PriceChange,
        "line_key",
        reference(
            "Line", why="A contract line's lasting name across versions, not one row."
        ),
    ),
    (
        PriceChange,
        "old_version_id",
        reference(
            "Old price",
            why=(
                "The plan version the line was on when the change was planned; the "
                "change no longer stands once the line has left it."
            ),
        ),
    ),
    (
        PriceChange,
        "new_version_id",
        reference(
            "New price", why="The plan version the line moves to; no database key."
        ),
    ),
    (
        PlanOnlyFor,
        "reseller_id",
        reference(
            "Reseller",
            why=(
                "The reseller whose customers may take the plan, where the reseller "
                "module is on; no database key."
            ),
        ),
    ),
    (
        SubscriptionLineCharge,
        "void_by",
        reference(
            "Voided by",
            why="Who voided the charge, named in the list of voided periods.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
