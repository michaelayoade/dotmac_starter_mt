"""Tenant-scoped persistence for individual durable assets."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import dotmac_kernel.places  # noqa: F401  (the kind "place", linked to below)
import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    STAFF,
    THROUGH_PARENT,
    TODAY,
    Action,
    Record,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    none,
    percentage,
    quantity,
    reference,
    reverse,
    shown_to,
    steps,
    whole,
)
from dotmac_kernel.doctype import link as linked
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.doctype import text as words
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, says
from dotmac_kernel.record_numbers import numbered
from sqlalchemy import (
    CheckConstraint,
    Date,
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
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from dotmac_assets.contracts import (
    AnotherPrice,
    AssetCondition,
    AssetState,
    DisposalMethod,
    DisposalStatus,
    MaintenanceKind,
    MaintenanceStatus,
)
from dotmac_assets.writeoff import Method, Period, YearlyOf

SCHEMA = module_schema("assets")
MONEY = Numeric(20, 6)
_SHOWN = Use.LIST | Use.PAGE | Use.CREATE | Use.CHANGE | Use.FILE
#: Written by the server only.
_READ = Use.LIST | Use.PAGE | Use.FILE
_SET_ONCE = Use.LIST | Use.PAGE | Use.CREATE | Use.FILE
_NUMBERED = Use.LIST | Use.PAGE | Use.SEARCH | Use.FILE


def _words(values: type[enum.Enum]) -> sa.Enum:
    """The values as text in a ``varchar(24)``; what the column already is."""
    return sa.Enum(
        values,
        native_enum=False,
        values_callable=lambda cls: [item.value for item in cls],
        length=24,
    )


class RunStatus(enum.StrEnum):
    DRAFT = "draft"
    BOOKED = "booked"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class BookState(enum.StrEnum):
    ACTIVE = "active"
    DERECOGNIZED = "derecognized"


class VehicleStatus(enum.StrEnum):
    ACTIVE = "active"
    MAINTENANCE = "maintenance"
    OUT_OF_SERVICE = "out_of_service"
    DISPOSED = "disposed"


class Ownership(enum.StrEnum):
    OWNED = "owned"
    LEASED = "leased"
    HIRED = "hired"


class Asset(Base, TimestampMixin):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assets_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_assets_tenant_code"),
        UniqueConstraint("tenant_id", "serial_number", name="uq_assets_tenant_serial"),
        UniqueConstraint("tenant_id", "tag", name="uq_assets_tenant_tag"),
        CheckConstraint(
            "state IN ('registered', 'in_service', 'in_store', 'faulty', "
            "'under_repair', 'out_of_service', 'retired', "
            "'disposed')",
            name="ck_assets_state",
        ),
        CheckConstraint(
            "condition IN ('new', 'good', 'fair', 'poor', 'damaged')",
            name="ck_assets_condition",
        ),
        Index("ix_assets_tenant_state", "tenant_id", "state"),
        Index("ix_assets_tenant_kind", "tenant_id", "kind"),
        Index(
            "uq_assets_bought_ref",
            "tenant_id",
            "bought_ref",
            unique=True,
            postgresql_where=text("bought_ref IS NOT NULL"),
            sqlite_where=text("bought_ref IS NOT NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    serial_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    tag: Mapped[str | None] = mapped_column(String(120), nullable=True)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    acquired_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # An enum held as text, so that the definition can name its actions.
    state: Mapped[str] = mapped_column(_words(AssetState), nullable=False)
    condition: Mapped[str] = mapped_column(String(24), nullable=False)
    location_id: Mapped[UUID | None] = unguarded(
        "Location", why="a place, kept as it was"
    )
    source_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    created_by_id: Mapped[UUID | None] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    category_id: Mapped[UUID | None] = unguarded(
        "Category", why="kept as history; names no one record kind"
    )
    #: Who holds it now; the hand-outs are its history.
    custodian_id: Mapped[UUID | None] = unguarded(
        "Custodian", why="a person, kept as it was"
    )
    #: The receipt or bill line that bought it (``contracts.BoughtAsset``).
    bought_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)

    #: Loaded and deleted by the ORM, so that each change is recorded.
    disposals: Mapped[list[AssetDisposal]] = relationship(cascade="all, delete")
    maintenance_records: Mapped[list[AssetMaintenance]] = relationship(
        cascade="all, delete"
    )
    events: Mapped[list[AssetLifecycleEvent]] = relationship(cascade="all, delete")


class AssetAssignment(Base, TimestampMixin):
    __tablename__ = "asset_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_assignments_asset",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "preceding_assignment_id"],
            [
                f"{SCHEMA}.asset_assignments.tenant_id",
                f"{SCHEMA}.asset_assignments.id",
            ],
            name="fk_asset_assignments_preceding",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_asset_assignments_tenant_id_id"),
        Index(
            "uq_asset_assignments_one_active",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index(
            "ix_asset_assignments_custodian",
            "tenant_id",
            "custodian_id",
            "status",
        ),
        CheckConstraint(
            "preceding_assignment_id IS NULL OR preceding_assignment_id <> id",
            name="ck_asset_assignments_no_self_predecessor",
        ),
        CheckConstraint(
            "status IN ('active', 'returned', 'transferred', 'lost')",
            name="ck_asset_assignments_status",
        ),
        CheckConstraint(
            "condition_on_issue IS NULL OR condition_on_issue IN "
            "('new', 'good', 'fair', 'poor', 'damaged')",
            name="ck_asset_assignments_issue_condition",
        ),
        CheckConstraint(
            "condition_on_return IS NULL OR condition_on_return IN "
            "('new', 'good', 'fair', 'poor', 'damaged')",
            name="ck_asset_assignments_return_condition",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[UUID] = linked("asset", "Asset")
    custodian_id: Mapped[UUID] = unguarded("Custodian", why="a person, kept as it was")
    preceding_assignment_id: Mapped[UUID | None] = unguarded(
        "Preceding assignment",
        why="guarded by the database key to asset_assignments, which is no record kind",
    )
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    expected_return_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    condition_on_issue: Mapped[str | None] = mapped_column(String(24), nullable=True)
    condition_on_return: Mapped[str | None] = mapped_column(String(24), nullable=True)
    location_id: Mapped[UUID | None] = unguarded(
        "Location", why="a place, kept as it was"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_id: Mapped[UUID | None] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    ended_by_id: Mapped[UUID | None] = unguarded(
        "Ended by", why="a person, kept as it was"
    )


class AssetMaintenance(Base, TimestampMixin):
    __tablename__ = "asset_maintenance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_maintenance_asset",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_asset_maintenance_tenant_id_id"),
        Index(
            "uq_asset_maintenance_one_in_progress",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where=text("status = 'in_progress'"),
            sqlite_where=text("status = 'in_progress'"),
        ),
        Index("ix_asset_maintenance_due", "tenant_id", "status", "scheduled_for"),
        CheckConstraint(
            "kind IN ('preventive', 'corrective', 'inspection', 'other')",
            name="ck_asset_maintenance_kind",
        ),
        CheckConstraint(
            "status IN ('scheduled', 'in_progress', 'completed', 'cancelled')",
            name="ck_asset_maintenance_status",
        ),
        CheckConstraint(
            "asset_state_before IS NULL OR asset_state_before IN "
            "('registered', 'in_service', 'out_of_service', 'retired', 'disposed')",
            name="ck_asset_maintenance_prior_state",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[UUID] = unguarded(
        "Asset", why="guarded by the database key to assets, which is no record kind"
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    summary: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(_words(MaintenanceStatus), nullable=False)
    scheduled_for: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    asset_state_before: Mapped[str | None] = mapped_column(String(24), nullable=True)
    work_performed: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    provider_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_id: Mapped[UUID | None] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    completed_by_id: Mapped[UUID | None] = unguarded(
        "Completed by", why="a person, kept as it was"
    )


class AssetDisposal(Base, TimestampMixin):
    __tablename__ = "asset_disposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_disposals_asset",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_asset_disposals_tenant_id_id"),
        Index(
            "uq_asset_disposals_one_open",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where=text("status IN ('requested', 'approved')"),
            sqlite_where=text("status IN ('requested', 'approved')"),
        ),
        Index("ix_asset_disposals_status", "tenant_id", "status"),
        CheckConstraint(
            "method IN ('sale', 'scrap', 'donation', 'theft', 'insurance', "
            "'trade_in', 'transfer')",
            name="ck_asset_disposals_method",
        ),
        CheckConstraint(
            "status IN ('requested', 'approved', 'completed', 'cancelled', "
            "'booked', 'reversed')",
            name="ck_asset_disposals_status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[UUID] = unguarded(
        "Asset", why="guarded by the database key to assets, which is no record kind"
    )
    method: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(_words(DisposalStatus), nullable=False)
    requested_on: Mapped[date] = mapped_column(Date, nullable=False)
    requested_by_id: Mapped[UUID] = unguarded(
        "Requested by", why="a person, kept as it was"
    )
    approved_by_id: Mapped[UUID | None] = unguarded(
        "Approved by", why="a person, kept as it was"
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    disposed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_by_id: Mapped[UUID | None] = unguarded(
        "Completed by", why="a person, kept as it was"
    )
    disposal_reason: Mapped[str] = mapped_column(Text, nullable=False)
    recipient_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    external_authorization_ref: Mapped[str | None] = mapped_column(
        String(240), nullable=True
    )
    external_finance_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    proceeds: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=0, server_default="0"
    )
    selling_costs: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=0, server_default="0"
    )
    money_account_id: Mapped[UUID | None] = unguarded(
        "Money account", why="a ledger account, of accounting"
    )
    invoice_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    #: The draft of the sale's invoice, made from here.
    invoice_draft_id: Mapped[UUID | None] = unguarded(
        "Invoice draft", why="of billing, which may not be here"
    )
    #: Worked out when it is booked.
    value_at_disposal: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    gain_or_loss: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    #: The asset's status before, which a reversal gives back.
    prior_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    #: Per book: the write-off the disposal itself took, and its months.
    caught_up: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True))


@audited()
class AssetLifecycleEvent(Base):
    __tablename__ = "asset_lifecycle_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_lifecycle_events_asset",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_asset_lifecycle_events_tenant_id_id"
        ),
        Index(
            "ix_asset_lifecycle_events_order",
            "tenant_id",
            "asset_id",
            "occurred_at",
            "id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[UUID] = linked("asset", "Asset")
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    actor_id: Mapped[UUID | None] = unguarded("Actor", why="a person, kept as it was")
    source_id: Mapped[UUID | None] = unguarded(
        "Source", why="kept as history; names no one record kind"
    )
    previous_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    new_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    previous_custodian_id: Mapped[UUID | None] = unguarded(
        "Previous custodian", why="a person, kept as it was"
    )
    new_custodian_id: Mapped[UUID | None] = unguarded(
        "New custodian", why="a person, kept as it was"
    )
    previous_location_id: Mapped[UUID | None] = unguarded(
        "Previous location", why="a place, kept as it was"
    )
    new_location_id: Mapped[UUID | None] = unguarded(
        "New location", why="a place, kept as it was"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AssetCategory(Record):
    """How assets of one sort are written off, and where that is booked."""

    __tablename__ = "asset_categories"
    __kind__ = kind(
        "asset_category",
        "Asset category",
        plural="Asset categories",
        read="assets.category.read",
        change="assets.category.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_asset_categories_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = words("Code", 40, uses=_SHOWN | Use.SEARCH, fixed=True)
    name: Mapped[str] = words("Name", 200, uses=_SHOWN | Use.SEARCH)
    method: Mapped[Method] = choice(
        "Writing off", Method, default=Method.STRAIGHT_LINE, uses=_SHOWN | Use.FILTER
    )
    months: Mapped[int] = whole("Months", minimum=1, uses=_SHOWN)
    residual_percent: Mapped[Decimal] = percentage("Rest value %", uses=_SHOWN)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)
    #: A later bill's difference on one already in use.
    another_price: Mapped[AnotherPrice] = choice(
        "Another price once in use",
        AnotherPrice,
        default=AnotherPrice.COST,
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    #: Ids of accounts of the ledger, chosen on the category where accounting is.
    asset_account_id: Mapped[UUID | None] = unguarded(
        "Asset account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    written_off_account_id: Mapped[UUID | None] = unguarded(
        "Written off account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    expense_account_id: Mapped[UUID | None] = unguarded(
        "Expense account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    gain_loss_account_id: Mapped[UUID | None] = unguarded(
        "Gain loss account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    value_loss_account_id: Mapped[UUID | None] = unguarded(
        "Value loss account",
        why="a ledger account",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    reserve_account_id: Mapped[UUID | None] = unguarded(
        "Revaluation reserve account",
        why="a ledger account",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    impairment_account_id: Mapped[UUID | None] = unguarded(
        "Impairment account",
        why="a ledger account",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )


class BookKind(Record):
    """A further way of keeping an asset's value beside the ledger's book.

    The ledger's own book has no kind (``book_kind_id`` empty), so it can't be
    retired, renamed or swapped. Only that book posts."""

    __tablename__ = "asset_book_kinds"
    __kind__ = kind(
        "book_kind",
        "Book kind",
        read="assets.book_kind.read",
        change="assets.book_kind.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_asset_book_kinds_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = words("Code", 40, uses=_SHOWN | Use.SEARCH, fixed=True)
    name: Mapped[str] = words("Name", 200, uses=_SHOWN | Use.SEARCH)
    assessed: Mapped[bool] = flag("Value may be assessed", True, uses=_SHOWN)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)
    #: Both fixed once saved (``yearly.check_kind``): books copy them.
    period: Mapped[Period] = choice(
        "Written off every", Period, default=Period.MONTH, uses=_SHOWN
    )
    year_start_month: Mapped[int | None] = whole(
        "Month the year starts in", minimum=1, maximum=12, uses=_SHOWN
    )
    #: Who confirmed the yearly figures and when, said by the action "Confirm
    #: the figures"; a later change of a term takes it away (``yearly``).
    confirmed_by: Mapped[str | None] = words(
        "Yearly figures confirmed by", 200, uses=_READ
    )
    confirmed_on: Mapped[date | None] = day("Confirmed on", uses=_READ)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookTerm(Record):
    """How one kind of book writes off the assets of one category. An asset
    of a category without terms has no book of that kind."""

    __tablename__ = "asset_book_terms"
    __kind__ = kind(
        "book_term",
        "Book term",
        plural="Book terms",
        read="assets.book_term.read",
        change="assets.book_term.change",
        title="method",
        lifecycle=none("changed, retired or brought back"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="retired_on",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "book_kind_id", "category_id", name="uq_asset_book_terms"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_asset_book_terms_kind",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.asset_categories.tenant_id", f"{SCHEMA}.asset_categories.id"],
            name="fk_asset_book_terms_category",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )

    book_kind_id: Mapped[UUID] = link("book_kind", "Book kind", uses=_SET_ONCE)
    category_id: Mapped[UUID] = link("asset_category", "Category", uses=_SET_ONCE)
    method: Mapped[Method] = choice(
        "Writing off", Method, default=Method.STRAIGHT_LINE, uses=_SHOWN
    )
    #: A kind written off every month says months and rest value; one written
    #: off every year says the shares below (``yearly.check_term``).
    months: Mapped[int | None] = whole("Months", minimum=1, uses=_SHOWN)
    residual_percent: Mapped[Decimal | None] = percentage("Rest value %", uses=_SHOWN)
    first_percent: Mapped[Decimal | None] = percentage(
        "First year share %", uses=_SHOWN
    )
    yearly_percent: Mapped[Decimal | None] = percentage("Yearly share %", uses=_SHOWN)
    yearly_of: Mapped[YearlyOf] = choice(
        "Yearly share of", YearlyOf, default=YearlyOf.COST, uses=_SHOWN
    )
    first_year_yearly: Mapped[bool] = flag(
        "Yearly share counts in the first year", True, uses=_SHOWN
    )
    first_year_by_months: Mapped[bool] = flag(
        "First year by months", False, uses=_SHOWN
    )
    disposal_year: Mapped[bool] = flag(
        "The year of disposal counts", False, uses=_SHOWN
    )
    stays_amount: Mapped[Decimal | None] = amount(
        "Sum that stays", currency="stays_currency", uses=_SHOWN
    )
    stays_currency: Mapped[str | None] = currency(
        "Currency of the sum that stays", uses=_SHOWN
    )
    #: Retired terms open no book; the books they opened keep them.
    retired_on: Mapped[date | None] = day("Retired on", uses=Use.LIST | Use.FILTER)


class OpeningStatus(enum.StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class BookOpening(Record):
    """A further book of an asset already in use, opened with what it stands at.
    Nothing is posted; only a confirmed one makes the book."""

    __tablename__ = "asset_book_openings"
    __kind__ = kind(
        "book_opening",
        "Book opening",
        read="assets.book_opening.read",
        change="assets.book_opening.change",
        title="opened_on",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "confirm",
                    "Confirm",
                    right="assets.book_opening.confirm",
                    from_states=("draft",),
                    to="confirmed",
                    sets=("proof",),
                    optional=("proof",),
                    undone_by="reverse",
                ),
                action(
                    "cancel",
                    "Cancel",
                    right="assets.book_opening.change_status",
                    from_states=("draft",),
                    to="cancelled",
                    undone_by="can't be undone: no book was opened; make a new one",
                ),
                reverse(
                    right="assets.book_opening.reverse",
                    from_states=("confirmed",),
                    to="reversed",
                    opens_again=("asset",),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("An opening is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_book_openings_asset",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_asset_book_openings_kind",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.asset_categories.tenant_id", f"{SCHEMA}.asset_categories.id"],
            name="fk_asset_book_openings_category",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_asset_book_openings_ledger",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where=text("status = 'confirmed' AND book_kind_id IS NULL"),
            sqlite_where=text("status = 'confirmed' AND book_kind_id IS NULL"),
        ),
        Index(
            "uq_asset_book_openings_confirmed",
            "tenant_id",
            "asset_id",
            "book_kind_id",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
            sqlite_where=text("status = 'confirmed'"),
        ),
        {"schema": SCHEMA},
    )

    asset_id: Mapped[UUID] = link("asset", "Asset", uses=_SET_ONCE | Use.FILTER)
    #: Empty: the ledger's own book, of an asset that was running before.
    book_kind_id: Mapped[UUID | None] = link(
        "book_kind", "Book kind", uses=_SET_ONCE | Use.FILTER
    )
    #: For the ledger's book only: how the asset is written off from here.
    category_id: Mapped[UUID | None] = link(
        "asset_category", "Category (ledger's book)", uses=_SET_ONCE
    )
    opened_on: Mapped[date] = day(
        "First month to be written off", uses=_SET_ONCE | Use.SORT
    )
    cost: Mapped[Decimal] = amount("Cost", currency="currency_code", uses=_SET_ONCE)
    written_off: Mapped[Decimal] = amount(
        "Written off so far", currency="currency_code", uses=_SET_ONCE
    )
    months_taken: Mapped[int] = whole(
        "Months so far (yearly book: years)", minimum=0, uses=_SET_ONCE
    )
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST | Use.PAGE)
    basis: Mapped[str] = words("Reason", 500, uses=_SET_ONCE)
    status: Mapped[OpeningStatus] = choice(
        "Status",
        OpeningStatus,
        default=OpeningStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )
    created_by_id: Mapped[UUID] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The file or document it rests on, asked at confirming.
    proof: Mapped[str | None] = words("File or reference", 200, uses=_READ)


@audited()
class AssetDisposalBook(Base):
    """What a further book said when the asset was disposed of. The ledger's
    figures stay on the disposal. Added only."""

    __tablename__ = "asset_disposal_books"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_asset_disposal_books_id"),
        UniqueConstraint(
            "tenant_id",
            "disposal_id",
            "book_kind_id",
            name="uq_asset_disposal_books_book",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "disposal_id"],
            [f"{SCHEMA}.asset_disposals.tenant_id", f"{SCHEMA}.asset_disposals.id"],
            name="fk_asset_disposal_books_disposal",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_asset_disposal_books_kind",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_asset_disposal_books_tenant",
        ),
        nullable=False,
    )
    disposal_id: Mapped[UUID] = linked("disposal", "Disposal")
    book_kind_id: Mapped[UUID] = linked("book_kind", "Book kind")
    cost: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    written_off: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    value: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    gain_or_loss: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


@audited()
class AssetBook(Base, TimestampMixin):
    """An asset's money: what it cost and what is written off. One per asset
    for the ledger (no kind), and one per further kind of book."""

    __tablename__ = "asset_books"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_asset_books_tenant_id_id"),
        Index(
            "uq_asset_books_asset",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where=text("book_kind_id IS NULL"),
            sqlite_where=text("book_kind_id IS NULL"),
        ),
        UniqueConstraint(
            "tenant_id", "asset_id", "book_kind_id", name="uq_asset_books_asset_kind"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_asset_books_kind",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_books_asset",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "cost >= 0 AND residual_value >= 0 AND written_off >= 0 AND "
            "written_off <= cost AND residual_value <= cost",
            name="ck_asset_books_values",
        ),
        CheckConstraint(
            "months_taken >= 0 AND ((yearly IS NULL AND months IS NOT NULL "
            "AND months > 0 AND months_taken <= months) OR "
            "(yearly IS NOT NULL AND months IS NULL AND book_kind_id IS NOT NULL))",
            name="ck_asset_books_months",
        ),
        CheckConstraint(
            "status IN ('active', 'derecognized')", name="ck_asset_books_status"
        ),
        # only the ledger's book posts, so only it names accounts
        CheckConstraint(
            "book_kind_id IS NULL OR (asset_account_id IS NULL AND "
            "written_off_account_id IS NULL AND expense_account_id IS NULL AND "
            "gain_loss_account_id IS NULL AND impairment_account_id IS NULL)",
            name="ck_asset_books_further_posts_nothing",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id, ondelete="CASCADE", name="fk_asset_books_tenant"
        ),
        nullable=False,
    )
    asset_id: Mapped[UUID] = linked("asset", "Asset")
    #: Empty: the ledger's book.
    book_kind_id: Mapped[UUID | None] = linked("book_kind", "Book kind")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    #: What a cost typed by hand rests on; a purchase has its bill.
    cost_proof: Mapped[str | None] = mapped_column(String(200))
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Empty on a book written off by the year.
    months: Mapped[int | None] = mapped_column(Integer)
    #: Periods accounted for: months, or years on a yearly book.
    months_taken: Mapped[int] = mapped_column(Integer, nullable=False)
    #: A yearly book's own copy of its terms (``writeoff.YearRule.held``).
    yearly: Mapped[dict | None] = mapped_column(sa.JSON(none_as_null=True))
    #: Why a further book counts less cost than was paid (``lower_cost``).
    lower_reason: Mapped[str | None] = mapped_column(String(500))
    #: The amount a person said the book counts, at most what was paid.
    told_cost: Mapped[Decimal | None] = mapped_column(MONEY)
    cost: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: What was paid for it: the cost recorded and later price corrections.
    #: A revaluation leaves it, so a new bill is compared with this.
    booked_cost: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    residual_value: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: A further book's rest value %; empty on the ledger's.
    residual_percent: Mapped[Decimal | None] = mapped_column(Numeric(9, 4))
    written_off: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: First day it is in use; empty until it is put in use.
    start_on: Mapped[date | None] = mapped_column(Date)
    #: First day of the last month accounted for, written off or not in use.
    written_through: Mapped[date | None] = mapped_column(Date)
    asset_account_id: Mapped[UUID | None] = unguarded(
        "Asset account", why="a ledger account, of accounting"
    )
    written_off_account_id: Mapped[UUID | None] = unguarded(
        "Written off account", why="a ledger account, of accounting"
    )
    expense_account_id: Mapped[UUID | None] = unguarded(
        "Expense account", why="a ledger account, of accounting"
    )
    gain_loss_account_id: Mapped[UUID | None] = unguarded(
        "Gain loss account", why="a ledger account, of accounting"
    )
    #: Where the impairment so far is credited: the category's, or written off.
    impairment_account_id: Mapped[UUID | None] = unguarded(
        "Impairment account", why="a ledger account, of accounting"
    )
    #: What the assessments so far left standing (``valuation``).
    reserve: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    prior_loss: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    impaired: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    reserve_used: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    #: The value without impairment, and after how many months it was that.
    ceiling: Mapped[Decimal | None] = mapped_column(MONEY)
    ceiling_taken: Mapped[int | None] = mapped_column(Integer)


class Way(enum.StrEnum):
    IMPAIRMENT = "impairment"
    REVALUATION = "revaluation"


class ValuationStatus(enum.StrEnum):
    DRAFT = "draft"
    BOOKED = "booked"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class AssetValuation(Record):
    """An asset's value assessed: impairment or revaluation, booked once."""

    __tablename__ = "asset_valuations"
    __kind__ = kind(
        "asset_valuation",
        "Value assessment",
        read="assets.valuation.read",
        change="assets.valuation.change",
        title="day",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "book",
                    "Book",
                    right="assets.valuation.book",
                    from_states=("draft",),
                    to="booked",
                    sets=("proof",),
                    optional=("proof",),
                    undone_by="reverse",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="assets.valuation.change_status",
                        from_states=("draft",),
                        to="cancelled",
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                reverse(
                    right="assets.valuation.reverse",
                    from_states=("booked",),
                    to="reversed",
                    opens_again=("asset",),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("A valuation is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_valuations_asset",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_asset_valuations_kind",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )

    asset_id: Mapped[UUID] = link("asset", "Asset", uses=_SET_ONCE | Use.FILTER)
    #: Empty: the ledger's book.
    book_kind_id: Mapped[UUID | None] = link(
        "book_kind", "Book kind", uses=_SET_ONCE | Use.FILTER
    )
    way: Mapped[Way] = choice("Kind", Way, uses=_SET_ONCE | Use.FILTER)
    day: Mapped[date] = day("Date", uses=_SET_ONCE | Use.SORT)
    #: The fair value; for a loss, less what selling would cost.
    assessed: Mapped[Decimal] = amount(
        "Assessed value", currency="currency_code", uses=_SHOWN
    )
    #: For a loss only: the higher of this and the assessed value counts.
    value_in_use: Mapped[Decimal | None] = amount(
        "Value in use", currency="currency_code", uses=_SHOWN
    )
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST | Use.PAGE)
    basis: Mapped[str] = words("Basis", 500, uses=_SHOWN)
    status: Mapped[ValuationStatus] = choice(
        "Status",
        ValuationStatus,
        default=ValuationStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )
    created_by_id: Mapped[UUID] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    #: Set by booking: what changed, and what the book said before.
    to_result: Mapped[Decimal | None] = mapped_column(MONEY)
    to_reserve: Mapped[Decimal | None] = mapped_column(MONEY)
    months_taken_at: Mapped[int | None] = mapped_column(Integer)
    before: Mapped[dict | None] = mapped_column(sa.JSON)
    #: When and by whom it was booked, and its place among the value changes.
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    booked_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    seq: Mapped[int | None] = mapped_column(Integer)
    #: The file or document it rests on, asked at booking.
    proof: Mapped[str | None] = words("File or reference", 200, uses=_READ)


class WriteOffRun(Record):
    """One month's write-off, booked once, as a whole."""

    __tablename__ = "write_off_runs"
    __kind__ = kind(
        "write_off_run",
        "Write-off run",
        read="assets.write_off.read",
        change="assets.write_off.change",
        title="month",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "book",
                    "Book",
                    right="assets.write_off.book",
                    from_states=("draft",),
                    to="booked",
                    undone_by="reverse",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="assets.write_off.change_status",
                        from_states=("draft",),
                        to="cancelled",
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                reverse(
                    right="assets.write_off.reverse",
                    from_states=("booked",),
                    to="reversed",
                    opens_again=("asset",),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("A run is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        Index(
            "uq_write_off_runs_month",
            "tenant_id",
            "month",
            "currency_code",
            unique=True,
            postgresql_where=text(
                "status IN ('draft', 'booked') AND book_kind_id IS NULL"
            ),
            sqlite_where=text("status IN ('draft', 'booked') AND book_kind_id IS NULL"),
        ),
        Index(
            "uq_write_off_runs_kind_month",
            "tenant_id",
            "month",
            "currency_code",
            "book_kind_id",
            unique=True,
            postgresql_where=text("status IN ('draft', 'booked')"),
            sqlite_where=text("status IN ('draft', 'booked')"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_kind_id"],
            [f"{SCHEMA}.asset_book_kinds.tenant_id", f"{SCHEMA}.asset_book_kinds.id"],
            name="fk_write_off_runs_kind",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )

    #: Empty: the ledger's book, the only one whose run posts.
    book_kind_id: Mapped[UUID | None] = link(
        "book_kind", "Book kind", uses=_SET_ONCE | Use.FILTER
    )
    month: Mapped[date] = day("Month", uses=_SHOWN | Use.SORT)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    total: Mapped[Decimal] = amount(
        "Total", currency="currency_code", uses=Use.LIST | Use.PAGE | Use.FILE
    )
    status: Mapped[RunStatus] = choice(
        "Status", RunStatus, default=RunStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )
    created_by_id: Mapped[UUID] = unguarded(
        "Created by", why="a person, kept as it was"
    )
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    booked_by_id: Mapped[UUID | None] = mapped_column(Uuid())


class WriteOffLine(Base):
    __tablename__ = "write_off_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_write_off_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "run_id", "book_id", name="uq_write_off_lines_book"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.write_off_runs.tenant_id", f"{SCHEMA}.write_off_runs.id"],
            name="fk_write_off_lines_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "book_id"],
            [f"{SCHEMA}.asset_books.tenant_id", f"{SCHEMA}.asset_books.id"],
            name="fk_write_off_lines_book",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id, ondelete="CASCADE", name="fk_write_off_lines_tenant"
        ),
        nullable=False,
    )
    run_id: Mapped[UUID] = linked("write_off_run", "Run")
    book_id: Mapped[UUID] = unguarded(
        "Book",
        why="guarded by the database key to asset_books, which is no record kind",
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    months: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The book's value after this line, kept as it was then.
    value_after: Mapped[Decimal | None] = mapped_column(MONEY)
    #: A yearly book's line, year by year (``books.year_lines``).
    years: Mapped[list | None] = mapped_column(sa.JSON(none_as_null=True))
    #: What the book said before, to refuse a changed one and to take back.
    months_taken_before: Mapped[int] = mapped_column(Integer, nullable=False)
    through_before: Mapped[date | None] = mapped_column(Date)
    #: Empty only where the application keeps no books.
    expense_account_id: Mapped[UUID | None] = unguarded(
        "Expense account", why="a ledger account, of accounting"
    )
    written_off_account_id: Mapped[UUID | None] = unguarded(
        "Written off account", why="a ledger account, of accounting"
    )


class Vehicle(Record):
    __tablename__ = "vehicles"
    __kind__ = kind(
        "vehicle",
        "Vehicle",
        read="assets.vehicle.read",
        change="assets.vehicle.change",
        title="plate",
        lifecycle=steps(
            "status",
            start="active",
            open={"driver_id": ("maintenance", "out_of_service")},
            actions=(
                action(
                    "record_mileage",
                    "Record mileage",
                    right="assets.vehicle.mileage",
                    from_states=("active", "maintenance", "out_of_service"),
                    sets=("odometer_km", "odometer_read_on"),
                    optional=("odometer_read_on",),
                    undone_by=(
                        "can't be undone, because kilometres only go up: a "
                        "later reading is recorded instead"
                    ),
                ),
                action(
                    "start_maintenance",
                    "Start maintenance",
                    right="assets.vehicle.status",
                    from_states=("active",),
                    to="maintenance",
                    undone_by="finish_maintenance",
                ),
                action(
                    "finish_maintenance",
                    "Finish maintenance",
                    right="assets.vehicle.status",
                    from_states=("maintenance",),
                    to="active",
                    undone_by="start_maintenance",
                ),
                lets_go(
                    action(
                        "take_out_of_service",
                        "Take out of service",
                        right="assets.vehicle.status",
                        from_states=("active", "maintenance"),
                        to="out_of_service",
                        undone_by="return_to_service",
                    )
                ),
                action(
                    "return_to_service",
                    "Return to service",
                    right="assets.vehicle.status",
                    from_states=("out_of_service",),
                    to="active",
                    undone_by="take_out_of_service",
                ),
                action(
                    "change_registration",
                    "Change registration",
                    right="assets.vehicle.change",
                    from_states=("active", "maintenance", "out_of_service"),
                    sets=("plate",),
                    reason=True,
                    undone_by=(
                        "can't be undone, because the right registration is "
                        "entered the same way"
                    ),
                ),
                action(
                    "set_tracker",
                    "Tracker",
                    right="assets.vehicle.tracker",
                    from_states=("active", "maintenance", "out_of_service"),
                    sets=("tracker_ref",),
                    optional=("tracker_ref",),
                    undone_by=(
                        "can't be undone, because the right tracker is set the same way"
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        same_record=("code",),
        ends=kept("A vehicle is taken out of service; its history stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "plate", name="uq_vehicles_plate"),
        UniqueConstraint("tenant_id", "code", name="uq_vehicles_code"),
        CheckConstraint(
            "ownership <> 'owned' OR asset_id IS NOT NULL",
            name="ck_vehicles_owned_asset",
        ),
        {"schema": SCHEMA},
    )

    #: Registration: changed by its own action, never by the change form.
    plate: Mapped[str] = words("Plate", 40, uses=_SET_ONCE | Use.SEARCH)
    code: Mapped[str] = words("Code", 40, uses=_SHOWN | Use.SEARCH, fixed=True)
    make: Mapped[str] = words("Make", 120, uses=_SHOWN)
    model: Mapped[str] = words("Model", 120, uses=_SHOWN)
    year: Mapped[int] = whole("Year", minimum=1900, uses=_SHOWN)
    ownership: Mapped[Ownership] = choice(
        "Owned, leased or hired",
        Ownership,
        default=Ownership.OWNED,
        uses=_SHOWN | Use.FILTER,
    )
    #: Cost, date and disposal live on the asset.
    asset_id: Mapped[UUID | None] = link("asset", "Asset", uses=Use.FORM)
    status: Mapped[VehicleStatus] = choice(
        "Status",
        VehicleStatus,
        default=VehicleStatus.ACTIVE,
        uses=_SHOWN | Use.FILTER,
    )
    #: Who drives it now; the change history keeps who did before.
    driver_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Driver",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    #: Only upwards, by Record mileage.
    odometer_km: Mapped[int] = whole("Kilometres", minimum=0, uses=_SET_ONCE)
    odometer_read_on: Mapped[date | None] = day("Read on", uses=_SET_ONCE)
    #: The tracker's own number as the tracking system knows it.
    tracker_ref: Mapped[str | None] = words("Tracker", 160, uses=_READ)
    #: When positions were last read, and why the last try was not.
    positions_read_at: Mapped[datetime | None] = moment("Positions read", uses=_READ)
    positions_note: Mapped[str | None] = words("Positions not read", 120, uses=_READ)
    #: When reading this tracker began, this time: nothing older is ever asked.
    positions_from: Mapped[datetime | None] = moment("Reading since", uses=Use.PAGE)

    @validates("tracker_ref")
    def _another_tracker(self, key: str, value: str | None) -> str | None:
        """Another tracker, or none: its first read starts from then."""
        if value != self.tracker_ref:
            self.positions_read_at = None
            self.positions_from = None
        return value


class VehiclePaper(Record):
    """Insurance, licence, road worthiness: a paper with an end date."""

    __tablename__ = "vehicle_papers"
    __kind__ = kind(
        "vehicle_paper",
        "Vehicle paper",
        read="assets.vehicle_paper.read",
        change="assets.vehicle_paper.change",
        title="number",
        lifecycle=none("valid until its end date"),
        sees=THROUGH_PARENT,
        parent="vehicle_id",
        ends=kept("The vehicle's history."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    vehicle_id: Mapped[UUID] = link("vehicle", "Vehicle", uses=_SHOWN)
    paper: Mapped[str] = words("Kind", 80, uses=_SHOWN | Use.SEARCH)
    number: Mapped[str] = words("Number", 120, uses=_SHOWN | Use.SEARCH)
    issued_on: Mapped[date | None] = day("Issued", uses=_SHOWN)
    valid_until: Mapped[date] = day("Valid until", uses=_SHOWN | Use.SORT)


class VehicleService(Record):
    __tablename__ = "vehicle_services"
    __kind__ = kind(
        "vehicle_service",
        "Vehicle service",
        read="assets.vehicle_service.read",
        change="assets.vehicle_service.change",
        title="summary",
        lifecycle=none("what was done"),
        sees=THROUGH_PARENT,
        parent="vehicle_id",
        ends=kept("The vehicle's history."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    vehicle_id: Mapped[UUID] = link("vehicle", "Vehicle", uses=_SHOWN)
    summary: Mapped[str] = words("Work", 200, uses=_SHOWN | Use.SEARCH)
    done_on: Mapped[date] = day("Done on", uses=_SHOWN | Use.SORT)
    odometer_km: Mapped[int | None] = whole("Kilometres", minimum=0, uses=_SHOWN)
    next_on: Mapped[date | None] = day("Next on", uses=_SHOWN)
    next_at_km: Mapped[int | None] = whole("Next at kilometres", uses=Use.FORM)


class VehicleFuel(Record):
    """A tank filled. What it cost stands on the claim or the bill that names
    the vehicle, so that money is counted once."""

    __tablename__ = "vehicle_fuel"
    __kind__ = kind(
        "vehicle_fuel",
        "Fuel",
        plural="Fuel records",
        read="assets.vehicle_fuel.read",
        change="assets.vehicle_fuel.change",
        title="filled_on",
        lifecycle=none("what was filled"),
        sees=THROUGH_PARENT,
        parent="vehicle_id",
        ends=kept("The vehicle's history."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    vehicle_id: Mapped[UUID] = link("vehicle", "Vehicle", uses=_SHOWN)
    filled_on: Mapped[date] = day("Filled on", uses=_SHOWN | Use.SORT)
    litres: Mapped[Decimal] = quantity("Litres", uses=_SHOWN)
    odometer_km: Mapped[int | None] = whole("Kilometres", minimum=0, uses=_SHOWN)
    station: Mapped[str | None] = words("Where", 200, uses=_SHOWN)


class IncidentKind(enum.StrEnum):
    ACCIDENT = "accident"
    THEFT = "theft"
    VANDALISM = "vandalism"
    BREAKDOWN = "breakdown"
    TRAFFIC_VIOLATION = "traffic_violation"
    OTHER = "other"


class Severity(enum.StrEnum):
    MINOR = "minor"
    MODERATE = "moderate"
    MAJOR = "major"
    TOTAL_LOSS = "total_loss"


class IncidentStatus(enum.StrEnum):
    REPORTED = "reported"
    INVESTIGATING = "investigating"
    INSURANCE_FILED = "insurance_filed"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ClaimState(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SETTLED = "settled"


_INCIDENT = "assets.vehicle_incident.change"
_UNSETTLED = ("reported", "investigating", "insurance_filed")
_NOT_CLOSED = (*_UNSETTLED, "resolved")
_AFTER = ("investigating", "insurance_filed", "resolved")


class VehicleIncident(Record):
    """An accident, a theft, a fine. What was spent stands on the claim or the
    bill that names the vehicle; the amounts here are information."""

    __tablename__ = "vehicle_incidents"
    __kind__ = kind(
        "vehicle_incident",
        "Vehicle incident",
        read="assets.vehicle_incident.read",
        change=_INCIDENT,
        title="happened_on",
        lifecycle=steps(
            "status",
            start="reported",
            open=dict.fromkeys(
                (
                    "police_report_number",
                    "police_report_on",
                    "third_party",
                    "third_party_details",
                    "claim_state",
                    "notes",
                ),
                _AFTER,
            ),
            actions=(
                action(
                    "investigate",
                    "Investigate",
                    right=_INCIDENT,
                    from_states=("reported",),
                    to="investigating",
                    undone_by="can't be undone: it is closed, never deleted",
                ),
                action(
                    "file_claim",
                    "File insurance claim",
                    right=_INCIDENT,
                    from_states=("reported", "investigating"),
                    to="insurance_filed",
                    sets=("claim_number", "claimed_on"),
                    optional=("claimed_on",),
                    undone_by="can't be undone: it is closed, never deleted",
                ),
                action(
                    "record_costs",
                    "Record costs",
                    right=_INCIDENT,
                    from_states=_NOT_CLOSED,
                    sets=(
                        "currency_code",
                        "estimated_repair",
                        "actual_repair",
                        "other_costs",
                        "payout",
                    ),
                    optional=(
                        "currency_code",
                        "estimated_repair",
                        "actual_repair",
                        "other_costs",
                        "payout",
                    ),
                    reason=True,
                    undone_by=(
                        "can't be undone, because the right costs are "
                        "recorded over them while the incident is open"
                    ),
                ),
                action(
                    "resolve",
                    "Resolve",
                    right=_INCIDENT,
                    from_states=_UNSETTLED,
                    to="resolved",
                    sets=("resolved_on", "resolution"),
                    optional=("resolved_on",),
                    undone_by="can't be undone: it is closed, never deleted",
                ),
                action(
                    "close",
                    "Close",
                    right=_INCIDENT,
                    from_states=_NOT_CLOSED,
                    to="closed",
                    undone_by="can't be undone: it is closed, never deleted",
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="vehicle_id",
        ends=kept("What happened to a vehicle."),
    )
    __table_args__ = (
        CheckConstraint(
            "currency_code IS NOT NULL OR (estimated_repair IS NULL AND "
            "actual_repair IS NULL AND other_costs IS NULL AND payout IS NULL)",
            name="ck_vehicle_incidents_priced",
        ),
        {"schema": SCHEMA},
    )

    vehicle_id: Mapped[UUID] = link("vehicle", "Vehicle", uses=_SHOWN)
    what: Mapped[IncidentKind] = choice(
        "What happened", IncidentKind, uses=_SHOWN | Use.FILTER
    )
    severity: Mapped[Severity] = choice("Severity", Severity, uses=_SHOWN | Use.FILTER)
    happened_on: Mapped[date] = day("Happened on", uses=_SHOWN | Use.SORT)
    place: Mapped[str | None] = words("Where", 300, uses=_SHOWN)
    description: Mapped[str] = words("Description", uses=_SHOWN | Use.SEARCH)
    reported_by_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Reported by",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN,
    )
    driver_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Driver then",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    status: Mapped[IncidentStatus] = choice(
        "Status",
        IncidentStatus,
        default=IncidentStatus.REPORTED,
        uses=_SHOWN | Use.FILTER,
    )
    police_report_number: Mapped[str | None] = words(
        "Police report number", 50, uses=_SHOWN
    )
    police_report_on: Mapped[date | None] = day("Police report date", uses=_SHOWN)
    third_party: Mapped[bool] = flag("Third party involved", False, uses=_SHOWN)
    third_party_details: Mapped[str | None] = words("Third party details", uses=_SHOWN)
    claim_number: Mapped[str | None] = words("Claim number", 50, uses=_SHOWN)
    claimed_on: Mapped[date | None] = day("Claim date", uses=_SHOWN)
    claim_state: Mapped[ClaimState | None] = choice("Claim", ClaimState, uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Currency", uses=_SHOWN)
    estimated_repair: Mapped[Decimal | None] = amount(
        "Estimated repair", currency="currency_code", uses=_SHOWN
    )
    actual_repair: Mapped[Decimal | None] = amount(
        "Actual repair", currency="currency_code", uses=_SHOWN
    )
    other_costs: Mapped[Decimal | None] = amount(
        "Other costs", currency="currency_code", uses=_SHOWN
    )
    payout: Mapped[Decimal | None] = amount(
        "Insurance payout", currency="currency_code", uses=_SHOWN
    )
    resolved_on: Mapped[date | None] = day("Resolved on", uses=_SHOWN)
    resolution: Mapped[str | None] = words("Resolution", uses=_SHOWN)
    notes: Mapped[str | None] = words("Notes", uses=_SHOWN)


class BookingStatus(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    OUT = "out"
    RETURNED = "returned"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"


_BOOKING = "assets.vehicle_booking.change"
_DECIDE = "assets.vehicle_booking.approve"


class VehicleBooking(Record):
    """A vehicle without a regular driver, asked for a time."""

    __tablename__ = "vehicle_bookings"
    __kind__ = kind(
        "vehicle_booking",
        "Vehicle booking",
        read="assets.vehicle_booking.read",
        change=_BOOKING,
        title="purpose",
        lifecycle=steps(
            "status",
            start="pending",
            actions=(
                action(
                    "approve",
                    "Approve",
                    right=_DECIDE,
                    from_states=("pending",),
                    to="approved",
                    decides=True,
                    undone_by="cancel",
                ),
                lets_go(
                    action(
                        "reject",
                        "Reject",
                        right=_DECIDE,
                        from_states=("pending",),
                        to="rejected",
                        decides=True,
                        reason=True,
                        undone_by="can't be undone: book again",
                    )
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=_BOOKING,
                        from_states=("pending", "approved"),
                        to="cancelled",
                        undone_by="can't be undone: book again",
                    )
                ),
                action(
                    "take_out",
                    "Take out",
                    right=_BOOKING,
                    from_states=("approved",),
                    to="out",
                    sets=("start_km",),
                    optional=("start_km",),
                    undone_by="can't be undone: bring it back, which ends the booking",
                ),
                lets_go(
                    action(
                        "no_show",
                        "Not collected",
                        right=_BOOKING,
                        from_states=("approved",),
                        to="no_show",
                        undone_by="can't be undone: book again",
                        no_reason="It records that nobody came.",
                    )
                ),
                lets_go(
                    action(
                        "bring_back",
                        "Bring back",
                        right=_BOOKING,
                        from_states=("out",),
                        to="returned",
                        sets=("end_km", "return_note"),
                        optional=("end_km", "return_note"),
                        undone_by="can't be undone: book again",
                        no_reason="It records that the vehicle came back.",
                    )
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="vehicle_id",
        ends=kept("A booking is returned, refused or cancelled; it stays."),
    )
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_vehicle_bookings_order"),
        {"schema": SCHEMA},
    )

    vehicle_id: Mapped[UUID] = link("vehicle", "Vehicle", uses=_SET_ONCE | Use.FILTER)
    person_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "For",
        prerequisite="party_person_catalog.v1",
        uses=_SET_ONCE | Use.FILTER,
    )
    starts_at: Mapped[datetime] = moment("From", uses=_SET_ONCE | Use.SORT)
    ends_at: Mapped[datetime] = moment("Until", uses=_SET_ONCE)
    purpose: Mapped[str] = words("Purpose", 500, uses=_SET_ONCE | Use.SEARCH)
    destination: Mapped[str | None] = words("Destination", 300, uses=_SET_ONCE)
    expected_km: Mapped[int | None] = whole(
        "Expected kilometres", minimum=0, uses=_SET_ONCE
    )
    status: Mapped[BookingStatus] = choice(
        "Status",
        BookingStatus,
        default=BookingStatus.PENDING,
        uses=Use.LIST | Use.PAGE | Use.FILE | Use.FILTER,
    )
    start_km: Mapped[int | None] = whole(
        "Kilometres out", minimum=0, uses=Use.PAGE | Use.FILE
    )
    end_km: Mapped[int | None] = whole(
        "Kilometres back", minimum=0, uses=Use.PAGE | Use.FILE
    )
    taken_at: Mapped[datetime | None] = moment("Taken", uses=Use.PAGE | Use.FILE)
    returned_at: Mapped[datetime | None] = moment(
        "Brought back", uses=Use.PAGE | Use.FILE
    )
    return_note: Mapped[str | None] = words("On return", uses=Use.PAGE | Use.FILE)


class CountStatus(enum.StrEnum):
    DRAFT = "draft"
    COUNTING = "counting"
    FINISHED = "finished"
    CORRECTED = "corrected"
    CANCELLED = "cancelled"


class Found(enum.StrEnum):
    TO_DO = "to_do"
    FOUND = "found"
    MISSING = "missing"
    DIFFERENT = "different"
    SOLVED = "solved"


class AssetCount(Record):
    """Checking that assets are where they should be. A correction goes through
    the asset's own actions, never through the count."""

    __tablename__ = "asset_counts"
    __kind__ = kind(
        "asset_count",
        "Asset count",
        read="assets.count.read",
        change="assets.count.change",
        title="title",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "start",
                    "Start counting",
                    right="assets.count.run",
                    from_states=("draft",),
                    to="counting",
                    undone_by="cancel",
                ),
                action(
                    "finish",
                    "Finish",
                    right="assets.count.run",
                    from_states=("counting",),
                    to="finished",
                    undone_by="can't be undone: corrected marks it done",
                ),
                action(
                    "corrected",
                    "Mark corrected",
                    right="assets.count.run",
                    from_states=("finished",),
                    to="corrected",
                    undone_by="can't be undone: count again",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="assets.count.run",
                        from_states=("draft", "counting"),
                        to="cancelled",
                        reason=True,
                        undone_by="restart",
                    )
                ),
                action(
                    "restart",
                    "Start again",
                    right="assets.count.run",
                    from_states=("cancelled",),
                    to="draft",
                    undone_by="cancel",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("A count is finished or cancelled; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_asset_counts_number"),
        {"schema": SCHEMA},
    )

    # Empty only for a moment: the create form is not offered for a numbered
    # field that must be filled.
    number: Mapped[str | None] = numbered(
        "Number", series="assets.count", prefix="AC-", length=40, uses=_NUMBERED
    )
    title: Mapped[str] = words("Title", 200, uses=_SHOWN | Use.SEARCH)
    planned_on: Mapped[date] = day("Planned on", uses=_SHOWN | Use.SORT)
    status: Mapped[CountStatus] = choice(
        "Status", CountStatus, default=CountStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )

    #: Loaded and deleted by the ORM, so that each change is recorded.
    lines: Mapped[list[AssetCountLine]] = relationship(cascade="all, delete")


class AssetCountLine(Base, TimestampMixin):
    __tablename__ = "asset_count_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_asset_count_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "count_id", "asset_id", name="uq_asset_count_lines_asset"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "count_id"],
            [f"{SCHEMA}.asset_counts.tenant_id", f"{SCHEMA}.asset_counts.id"],
            name="fk_asset_count_lines_count",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_count_lines_asset",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "found IN ('to_do', 'found', 'missing', 'different', 'solved')",
            name="ck_asset_count_lines_found",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_asset_count_lines_tenant",
        ),
        nullable=False,
    )
    count_id: Mapped[UUID] = linked("asset_count", "Count")
    asset_id: Mapped[UUID] = linked("asset", "Asset")
    expected_holder_id: Mapped[UUID | None] = unguarded(
        "Expected holder", why="a person, kept as it was"
    )
    expected_location_id: Mapped[UUID | None] = unguarded(
        "Expected location", why="a place, kept as it was"
    )
    found: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)


class HandoutAnswer(enum.StrEnum):
    WAITING = "waiting"
    RECEIVED = "received"
    NOT_RECEIVED = "not_received"


class AssetHandout(Record):
    """One hand-out, as the person it was given to sees it and answers it."""

    __tablename__ = "asset_handouts"
    __kind__ = kind(
        "asset_handout",
        "Hand-out",
        read="assets.asset_handout.read",
        change="assets.asset_handout.change",
        title="asset_name",
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                action(
                    "received",
                    "I have it",
                    right="assets.asset_handout.change",
                    from_states=("waiting", "not_received"),
                    to="received",
                    undone_by="can't be undone: hand it back",
                ),
                action(
                    "not_received",
                    "Not received",
                    right="assets.asset_handout.change",
                    from_states=("waiting",),
                    to="not_received",
                    reason=True,
                    undone_by="received",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("what was handed to whom stays on record"),
        shown=(
            shown_to(
                STAFF,
                account="holder_id",
                fields=("asset_name", "asset_code", "given_on", "status"),
                actions=("received", "not_received"),
                named="Given to me",
            ),
        ),
    )
    __table_args__ = ({"schema": SCHEMA},)

    holder_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Given to",
        prerequisite="party_person_catalog.v1",
        uses=_READ | Use.FILTER,
    )
    asset_id: Mapped[UUID] = linked("asset", "Asset", uses=_READ | Use.FILTER)
    assignment_id: Mapped[UUID] = unguarded(
        "Assignment", why="the hand-out it answers, kept as it was"
    )
    asset_name: Mapped[str] = words("Asset name", 200, uses=_READ | Use.SEARCH)
    asset_code: Mapped[str] = words("Asset number", 80, uses=_READ | Use.SEARCH)
    given_on: Mapped[date] = day("Given on", uses=_READ)
    note: Mapped[str | None] = words("Why not received", 500, uses=_READ)
    status: Mapped[HandoutAnswer] = choice(
        "Answer",
        HandoutAnswer,
        default=HandoutAnswer.WAITING,
        uses=_READ | Use.FILTER,
    )


class AssetCostChange(Base):
    """A later price on an asset's book: a row of its own, added only, so that
    nothing booked is ever rewritten."""

    __tablename__ = "asset_cost_changes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_asset_cost_changes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "asset_id", "seq", name="uq_asset_cost_changes_seq"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{SCHEMA}.assets.tenant_id", f"{SCHEMA}.assets.id"],
            name="fk_asset_cost_changes_asset",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_asset_cost_changes_tenant",
        ),
        nullable=False,
    )
    asset_id: Mapped[UUID] = linked("asset", "Asset")
    book_id: Mapped[UUID] = unguarded("Book", why="kept as it was")
    #: The order among this asset's value changes.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    difference: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: To the cost; otherwise it was an expense.
    to_cost: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    residual_percent: Mapped[Decimal] = mapped_column(sa.Numeric(7, 4), nullable=False)
    reference: Mapped[str] = mapped_column(String(200), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    actor_id: Mapped[UUID | None] = unguarded("Actor", why="a person, kept as it was")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


TENANT_MODELS = (
    Asset,
    AssetAssignment,
    AssetMaintenance,
    AssetDisposal,
    AssetCategory,
    BookKind,
    BookTerm,
    AssetBook,
    AssetDisposalBook,
    WriteOffRun,
    WriteOffLine,
    AssetValuation,
    Vehicle,
    VehiclePaper,
    VehicleService,
    VehicleFuel,
    AssetCount,
    AssetCountLine,
    AssetLifecycleEvent,
    VehicleIncident,
    VehicleBooking,
    AssetHandout,
    AssetCostChange,
    BookOpening,
)


_ASSET_NUMBER = numbered(
    "Number", series="assets.asset", prefix="AS-", length=40, uses=_NUMBERED
)


#: The statuses an asset can be handed out from.
_HAND_OUT_FROM = ("registered", "in_service", "in_store")


def _define_existing() -> None:
    """The definitions of the two tables that were here before."""
    held = (*_HAND_OUT_FROM, "faulty", "under_repair", "out_of_service")

    def use(code: str, label: str, **more: object) -> Action:
        more.setdefault("right", "assets.asset.use")
        return action(code, label, **more)  # type: ignore[arg-type]

    existing(
        Asset,
        kind(
            "asset",
            "Asset",
            read="assets.asset.read",
            change="assets.asset.change",
            lifecycle=steps(
                "state",
                start="registered",
                # "mark repaired" decides where it goes
                left_otherwise=("under_repair",),
                # A name is no money and no date; it stays correctable.
                open={"name": ("*",)},
                actions=(
                    use(
                        "put_in_use",
                        "Put in use",
                        from_states=("registered", "in_store", "out_of_service"),
                        to="in_service",
                        ask={"on": day("In use since")},
                        start={"on": TODAY},
                        undone_by="not_in_use",
                    ),
                    lets_go(
                        use(
                            "not_in_use",
                            "Back to not in use",
                            from_states=("in_service",),
                            to="registered",
                            reason=True,
                            undone_by="put_in_use",
                        )
                    ),
                    use(
                        "hand_out",
                        "Hand out",
                        from_states=_HAND_OUT_FROM,
                        ask={
                            "holder": link_outside(
                                "kernel",
                                "party",
                                "Who takes it",
                                prerequisite="party_person_catalog.v1",
                            ),
                            "place": linked("place", "Place"),
                            "on": day("On"),
                        },
                        optional=("place",),
                        undone_by="take_back",
                    ),
                    use(
                        "move",
                        "Move",
                        from_states=(
                            *_HAND_OUT_FROM,
                            "faulty",
                            "under_repair",
                            "out_of_service",
                        ),
                        ask={"place": linked("place", "New place")},
                        undone_by=(
                            "can't be undone, because it is moved again to where "
                            "it belongs"
                        ),
                    ),
                    action(
                        "record_cost",
                        "Record cost",
                        right="assets.asset.cost",
                        from_states=("registered",),
                        ask={
                            "category": linked("asset_category", "Category"),
                            "cost": quantity("Cost"),
                            "currency": currency("Currency"),
                            "proof": words("File or reference", 200),
                        },
                        optional=("proof",),
                        undone_by=(
                            "can't be undone, because a wrong cost is recorded "
                            "again while the asset is not in use"
                        ),
                    ),
                    lets_go(
                        use(
                            "take_back",
                            "Take back",
                            from_states=held,
                            ask={"returned_as": choice("Condition", AssetCondition)},
                            optional=("returned_as",),
                            no_reason="It records that the asset came back.",
                            undone_by="hand_out",
                        )
                    ),
                    lets_go(
                        use(
                            "report_lost",
                            "Report lost",
                            from_states=held,
                            reason=True,
                            undone_by=(
                                "can't be undone, because a lost asset found "
                                "again is handed out anew"
                            ),
                        )
                    ),
                    use(
                        "report_faulty",
                        "Report faulty",
                        from_states=("registered", "in_service", "in_store"),
                        to="faulty",
                        reason=True,
                        undone_by="mark_repaired",
                    ),
                    use(
                        "send_to_repair",
                        "Send to repair",
                        from_states=("faulty",),
                        to="under_repair",
                        undone_by="mark_repaired",
                    ),
                    # the receipt or bill that made it is taken back
                    action(
                        "withdraw",
                        "Withdraw",
                        right="assets.asset.cost",
                        from_states=("registered",),
                        to="disposed",
                        job_only=True,
                        inside=("dotmac_assets.books:withdraw_bought_asset",),
                        undone_by=(
                            "can't be undone, because the line makes a new asset "
                            "when the goods come again"
                        ),
                    ),
                    # Back to what it was before: the rule decides.
                    use(
                        "mark_repaired",
                        "Mark repaired",
                        from_states=("faulty", "under_repair"),
                        undone_by="report_faulty",
                    ),
                ),
            ),
            sees=EVERYONE_WITH_THE_RIGHT,
            same_record=("tag",),
            ends=kept(
                "An asset leaves the books by a disposal or write-off; it stays."
            ),
        ),
        forms=True,
        name=words("Name", 200, uses=_SHOWN | Use.SEARCH),
        kind=words("Kind", 80, uses=_SHOWN | Use.SEARCH),
        serial_number=words("Serial number", 120, uses=_SHOWN),
        tag=words("Tag", 120, uses=_SHOWN),
        acquired_on=day("Bought on", uses=_SHOWN),
        code=_ASSET_NUMBER,
        state=choice("Status", AssetState, uses=_SHOWN | Use.FILTER),
    )
    existing(
        AssetDisposal,
        kind(
            "asset_disposal",
            "Asset disposal",
            read="assets.disposal.read",
            change="assets.disposal.change",
            title="disposal_reason",
            lifecycle=steps(
                "status",
                start="requested",
                # the sale's draft is made once the sale is approved
                open={"invoice_draft_id": ("approved",)},
                actions=(
                    action(
                        "approve",
                        "Approve",
                        right="assets.disposal.approve",
                        from_states=("requested",),
                        to="approved",
                        decides=True,
                        undone_by="cancel",
                    ),
                    lets_go(
                        action(
                            "cancel",
                            "Cancel",
                            right="assets.disposal.cancel",
                            from_states=("requested", "approved"),
                            to="cancelled",
                            reason=True,
                            undone_by="can't be undone: ask again",
                        )
                    ),
                    action(
                        "book",
                        "Book",
                        right="assets.disposal.book",
                        from_states=("approved",),
                        to="booked",
                        sets=("disposed_on",),
                        optional=("disposed_on",),
                        undone_by="reverse",
                    ),
                    reverse(
                        right="assets.disposal.reverse",
                        from_states=("booked",),
                        to="reversed",
                        opens_again=("asset",),
                    ),
                ),
            ),
            sees=EVERYONE_WITH_THE_RIGHT,
            ends=kept("A disposal is cancelled or reversed; it stays."),
        ),
        forms=True,
        asset_id=linked("asset", "Asset", uses=_SHOWN),
        method=choice("How", DisposalMethod, uses=_SHOWN),
        requested_on=day("Date", uses=_SHOWN),
        recipient_ref=words("Buyer", 240, uses=_SHOWN),
        invoice_ref=words("Invoice number", 240, uses=_SHOWN),
        proceeds=quantity("Money coming in", uses=_SHOWN),
        selling_costs=quantity("Cost of disposing", uses=_SHOWN),
        disposal_reason=words("Reason", uses=_SHOWN),
        disposed_on=day("Disposed on", uses=Use.LIST | Use.PAGE),
        status=choice("Status", DisposalStatus, uses=_SHOWN | Use.FILTER),
    )


def _define_maintenance() -> None:
    move = "assets.maintenance.run"
    existing(
        AssetMaintenance,
        kind(
            "asset_maintenance",
            "Maintenance",
            plural="Maintenance records",
            read="assets.maintenance.read",
            change="assets.maintenance.change",
            title="summary",
            lifecycle=steps(
                "status",
                start="scheduled",
                open={"summary": ("in_progress",)},
                actions=(
                    action(
                        "start",
                        "Start",
                        right=move,
                        from_states=("scheduled",),
                        to="in_progress",
                        undone_by="cancel",
                    ),
                    action(
                        "finish",
                        "Finish",
                        right=move,
                        from_states=("in_progress",),
                        to="completed",
                        sets=("completed_on", "work_performed", "next_due_on"),
                        optional=("completed_on", "next_due_on"),
                        undone_by="can't be undone: record another",
                    ),
                    lets_go(
                        action(
                            "cancel",
                            "Cancel",
                            right=move,
                            from_states=("scheduled", "in_progress"),
                            to="cancelled",
                            reason=True,
                            undone_by="can't be undone: record another",
                        )
                    ),
                ),
            ),
            sees=EVERYONE_WITH_THE_RIGHT,
            ends=kept(
                "Work is finished or cancelled; it stays in the asset's history."
            ),
        ),
        forms=True,
        asset_id=linked("asset", "Asset", uses=_SHOWN),
        kind=choice("Kind", MaintenanceKind, uses=_SHOWN),
        scheduled_for=day("Planned for", uses=_SHOWN),
        summary=words("Work", 200, uses=_SHOWN | Use.SEARCH),
        description=words("Details", uses=Use.CREATE | Use.PAGE),
        completed_on=day("Done on", uses=Use.LIST | Use.PAGE),
        work_performed=words("Work done", uses=Use.PAGE),
        next_due_on=day("Next on", uses=Use.LIST | Use.PAGE),
        status=choice("Status", MaintenanceStatus, uses=_SHOWN | Use.FILTER),
    )


def _define_count_lines() -> None:
    results = tuple(item.value for item in Found)
    existing(
        AssetCountLine,
        kind(
            "asset_count_line",
            "Count line",
            read="assets.count_line.read",
            change="assets.count_line.change",
            title="found",
            lifecycle=steps(
                "found",
                start="to_do",
                # still open differences: marked again, or solved
                left_otherwise=("missing", "different"),
                open={"note": ("*",)},
                actions=(
                    action(
                        "mark",
                        "Mark",
                        right="assets.count.run",
                        from_states=results,
                        ask={"result": choice("Result", Found)},
                        sets=("note",),
                        optional=("note",),
                        undone_by=(
                            "can't be undone, because the line is marked again "
                            "while the count is open"
                        ),
                    ),
                ),
            ),
            sees=EVERYONE_WITH_THE_RIGHT,
            ends=kept("What was found at a count."),
        ),
        count_id=linked("asset_count", "Count", uses=_SHOWN),
        asset_id=linked("asset", "Asset", uses=_SHOWN),
        found=choice("Result", Found, uses=_SHOWN | Use.FILTER),
        note=words("Note", uses=_SHOWN),
    )


_define_existing()
_define_maintenance()


def _define_books() -> None:
    cost = "assets.asset.cost"
    existing(
        AssetBook,
        kind(
            "asset_book",
            "Asset book",
            read="assets.asset.read",
            change=cost,
            title="status",
            sees=EVERYONE_WITH_THE_RIGHT,
            no_export="an asset's money is read on the asset and in the reports",
            no_import="written by the asset's own actions",
            ends=kept("An asset's money is never removed; its book is closed."),
            made_by=("assets.asset.record_cost", "assets.book_opening.confirm"),
            lifecycle=steps(
                "status",
                start="active",
                open={"booked_cost": ("derecognized",)},
                actions=(
                    action(
                        "derecognize",
                        "Close",
                        right=cost,
                        from_states=("active",),
                        to="derecognized",
                        job_only=True,
                        undone_by="reopen",
                        inside=("dotmac_assets.books:_move_book",),
                    ),
                    action(
                        "reopen",
                        "Open again",
                        right=cost,
                        from_states=("derecognized",),
                        to="active",
                        job_only=True,
                        undone_by="derecognize",
                        inside=("dotmac_assets.books:_move_book",),
                    ),
                ),
            ),
        ),
        asset_id=linked("asset", "Asset"),
        status=choice("Status", BookState),
    )


_define_count_lines()
_define_books()
# ``existing`` takes the field's description over, not the number's rule.
Asset.__table__.c.code.info.update(_ASSET_NUMBER.column.info)

TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)

# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md). Buying reaches the books through this module's
# functions, which no command names.
_BOOKS_FN = "dotmac_assets.books:"
_DISPOSAL_BOOKS = ("assets.asset_disposal.approve", "assets.asset_disposal.book")
_RUN_BOOKS = ("assets.write_off_run.book", "assets.write_off_run.reverse")
_VALUE_BOOKS = ("assets.asset_valuation.book", "assets.asset_valuation.reverse")

table_words.say(
    AssetAssignment,
    written_by=(
        "assets.asset.hand_out",
        "assets.asset.take_back",
        "assets.asset.report_lost",
    ),
    shown=False,
)
table_words.say(
    AssetLifecycleEvent,
    written_by=(
        "assets.asset.put_in_use",
        "assets.asset.not_in_use",
        "assets.asset.hand_out",
        "assets.asset.move",
        "assets.asset.take_back",
        "assets.asset.report_lost",
        "assets.asset.report_faulty",
        "assets.asset.send_to_repair",
        "assets.asset.mark_repaired",
        "assets.book_opening.confirm",
        "assets.book_opening.reverse",
        "assets.asset_maintenance.start",
        "assets.asset_maintenance.finish",
        "assets.asset_maintenance.cancel",
        *_DISPOSAL_BOOKS,
        "assets.asset_disposal.cancel",
        "assets.asset_disposal.reverse",
        *_RUN_BOOKS,
        *_VALUE_BOOKS,
        "dotmac_assets.forms:new_asset",
        "dotmac_assets.forms:ask_disposal",
        "dotmac_assets.forms:plan_maintenance",
        "dotmac_assets.service:create_asset_snapshot",
        f"{_BOOKS_FN}correct_bought_cost",
        f"{_BOOKS_FN}withdraw_bought_asset",
    ),
    shown=False,
)
# Shown on the money exceptions page (a record or a total), where a check finds
# the figures disagreeing.
table_words.say(
    WriteOffLine,
    read=("accounting.exception.read",),
    written_by=("dotmac_assets.forms:prepare_run", "assets.monthly_write_off"),
    sees=table_words.STAFF,
)
table_words.say(AssetDisposalBook, written_by=_DISPOSAL_BOOKS, shown=False)
table_words.say(
    AssetCostChange,
    written_by=(f"{_BOOKS_FN}correct_bought_cost",),
    shown=False,
)

__all__ = [
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "Asset",
    "AssetAssignment",
    "AssetBook",
    "AssetCategory",
    "AssetCount",
    "AssetCountLine",
    "AssetDisposal",
    "AssetDisposalBook",
    "AssetLifecycleEvent",
    "AssetMaintenance",
    "AssetValuation",
    "BookKind",
    "BookOpening",
    "BookTerm",
    "BookingStatus",
    "ClaimState",
    "CountStatus",
    "Found",
    "IncidentKind",
    "IncidentStatus",
    "OpeningStatus",
    "Ownership",
    "RunStatus",
    "Severity",
    "ValuationStatus",
    "Vehicle",
    "VehicleBooking",
    "VehicleFuel",
    "VehicleIncident",
    "VehiclePaper",
    "VehicleService",
    "VehicleStatus",
    "Way",
    "WriteOffLine",
    "WriteOffRun",
]


# who these name when two are put together or one is retired (party_held)
says(AssetAssignment.custodian_id, holds("handed-out asset", "status = 'active'"))
says(AssetHandout.holder_id, ignored("the answer to a hand-out; see the assignment"))
says(
    VehicleBooking.person_id,
    holds("vehicle booking", "status IN ('pending', 'approved', 'out')"),
)
says(AssetCountLine.expected_holder_id, ignored("what a count expected then"))


# what a merge and a retiring do with each column that may name a person
says(Asset.custodian_id, holds("asset in their care", "state <> 'disposed'"))
says(VehicleIncident.driver_id, ignored("history, kept in the name it was made in"))
says(Vehicle.driver_id, holds("vehicle they drive", "status <> 'disposed'"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        BookOpening,
        "confirmed_by_id",
        reference(
            "Confirmed by",
            why=(
                "Who confirmed the opening; a job, which is no person, is written as "
                "all noughts."
            ),
        ),
    ),
    (
        AssetValuation,
        "booked_by_id",
        reference(
            "Booked by",
            why=(
                "Who booked the valuation; a job, which is no person, is written as "
                "all noughts."
            ),
        ),
    ),
    (
        WriteOffRun,
        "booked_by_id",
        reference(
            "Booked by",
            why=(
                "Who booked the write-off; all noughts where the monthly job booked "
                "it."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
