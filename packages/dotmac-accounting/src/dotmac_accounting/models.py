"""Tenant accounting persistence in the allocated ``mod_accounting`` schema."""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited, copy_of
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Action,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    lets_go,
    link,
    moment,
    must,
    none,
    quantity,
    reference,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.record_numbers import series_rule, takes_number
from sqlalchemy import (
    JSON,
    Boolean,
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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    JournalKind,
    JournalStatus,
    NormalBalance,
    PeriodStatus,
)

SCHEMA = module_schema("accounting")
MONEY = Numeric(20, 6)
#: A journal that still stands, which holds its old number (also in ac_0027).
#: One entry that stands of a document booked through the ledger (ac_0032).
_BOOKED_STANDS = "status = 'POSTED' AND source_version LIKE 'book:%'"
_OLD_STANDS = (
    "old_number IS NOT NULL AND old_number <> '' AND status NOT IN ('VOID', 'REVERSED')"
)
RATE = Numeric(20, 10)


def _enum(enum_type: type[enum.Enum], name: str) -> sa.Enum:
    return sa.Enum(
        enum_type,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


def _tenant_id() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class AccountCategory(Base, TimestampMixin):
    __tablename__ = "account_categories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_account_categories_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_account_categories_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [
                f"{SCHEMA}.account_categories.tenant_id",
                f"{SCHEMA}.account_categories.id",
            ],
            ondelete="RESTRICT",
            name="fk_account_categories_tenant_parent",
        ),
        Index("ix_account_categories_tenant_parent", "tenant_id", "parent_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    account_class: Mapped[AccountClass] = mapped_column(
        _enum(AccountClass, "accounting_account_class"), nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid())
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class Account(Base, TimestampMixin):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_accounts_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_accounts_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [
                f"{SCHEMA}.account_categories.tenant_id",
                f"{SCHEMA}.account_categories.id",
            ],
            ondelete="RESTRICT",
            name="fk_accounts_tenant_category",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.accounts.tenant_id", f"{SCHEMA}.accounts.id"],
            ondelete="RESTRICT",
            name="fk_accounts_tenant_parent",
        ),
        CheckConstraint(
            "currency_code IS NULL OR length(currency_code) = 3",
            name="ck_accounts_currency_length",
        ),
        Index("ix_accounts_tenant_category", "tenant_id", "category_id"),
        Index("ix_accounts_tenant_parent", "tenant_id", "parent_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    category_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid())
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[AccountKind] = mapped_column(
        _enum(AccountKind, "accounting_account_kind"), nullable=False
    )
    normal_balance: Mapped[NormalBalance] = mapped_column(
        _enum(NormalBalance, "accounting_normal_balance"), nullable=False
    )
    currency_code: Mapped[str | None] = mapped_column(String(3))
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    posting_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    #: The one definition of a cash account, for every report (ac_0007).
    is_cash: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )


class FiscalYear(Base, TimestampMixin):
    __tablename__ = "fiscal_years"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiscal_years_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_fiscal_years_tenant_code"),
        CheckConstraint("start_date <= end_date", name="ck_fiscal_years_date_order"),
        Index("ix_fiscal_years_tenant_dates", "tenant_id", "start_date", "end_date"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)


class FiscalPeriod(Base, TimestampMixin):
    __tablename__ = "fiscal_periods"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiscal_periods_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "fiscal_year_id",
            "period_number",
            name="uq_fiscal_periods_year_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_year_id"],
            [f"{SCHEMA}.fiscal_years.tenant_id", f"{SCHEMA}.fiscal_years.id"],
            ondelete="RESTRICT",
            name="fk_fiscal_periods_tenant_year",
        ),
        CheckConstraint("start_date <= end_date", name="ck_fiscal_periods_date_order"),
        CheckConstraint("period_number > 0", name="ck_fiscal_periods_number_positive"),
        Index("ix_fiscal_periods_tenant_dates", "tenant_id", "start_date", "end_date"),
        Index("ix_fiscal_periods_tenant_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_year_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    period_number: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_adjustment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    status: Mapped[PeriodStatus] = mapped_column(
        _enum(PeriodStatus, "accounting_period_status"),
        nullable=False,
        default=PeriodStatus.FUTURE,
        server_default=PeriodStatus.FUTURE.value,
    )
    reopen_token: Mapped[UUID | None] = mapped_column(Uuid())


class AccountingDimension(Base, TimestampMixin):
    __tablename__ = "accounting_dimensions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_accounting_dimensions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "code", name="uq_accounting_dimensions_tenant_code"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    #: The record list it follows, by code; "" when its values are typed.
    record_kind: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )


class AccountingDimensionValue(Base, TimestampMixin):
    __tablename__ = "accounting_dimension_values"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_accounting_dimension_values_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "dimension_id",
            "code",
            name="uq_accounting_dimension_values_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dimension_id"],
            [
                f"{SCHEMA}.accounting_dimensions.tenant_id",
                f"{SCHEMA}.accounting_dimensions.id",
            ],
            ondelete="RESTRICT",
            name="fk_accounting_dimension_values_dimension",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [
                f"{SCHEMA}.accounting_dimension_values.tenant_id",
                f"{SCHEMA}.accounting_dimension_values.id",
            ],
            ondelete="RESTRICT",
            name="fk_accounting_dimension_values_parent",
        ),
        Index("ix_accounting_dimension_values_dimension", "tenant_id", "dimension_id"),
        UniqueConstraint(
            "tenant_id",
            "dimension_id",
            "record_id",
            name="uq_accounting_dimension_values_record",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    dimension_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid())
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    #: The followed record. An id of another module: no key in the database.
    record_id: Mapped[UUID | None] = mapped_column(Uuid())
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class JournalEntry(Base, TimestampMixin):
    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_journal_entries_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "number", name="uq_journal_entries_tenant_number"
        ),
        # once among the journals that still stand
        Index(
            "uq_journal_entries_old_number",
            "tenant_id",
            "old_number",
            unique=True,
            postgresql_where=sa.text(_OLD_STANDS),
            sqlite_where=sa.text(_OLD_STANDS),
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_document_kind",
            "source_document_id",
            "source_version",
            name="uq_journal_entries_source_identity",
        ),
        Index(
            "uq_journal_entries_one_booked",
            "tenant_id",
            "source_owner",
            "source_document_kind",
            "source_document_id",
            unique=True,
            postgresql_where=sa.text(_BOOKED_STANDS),
            sqlite_where=sa.text(_BOOKED_STANDS),
        ),
        UniqueConstraint(
            "tenant_id",
            "reverses_journal_id",
            name="uq_journal_entries_single_reversal",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_period_id"],
            [f"{SCHEMA}.fiscal_periods.tenant_id", f"{SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name="fk_journal_entries_tenant_period",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reverses_journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_journal_entries_tenant_reverses",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reversal_journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_journal_entries_tenant_reversal",
            use_alter=True,
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_journal_entries_currency"
        ),
        CheckConstraint("exchange_rate > 0", name="ck_journal_entries_rate_positive"),
        CheckConstraint(
            "(void_asked_by IS NULL) = (void_asked_at IS NULL) AND "
            "(void_asked_by IS NULL) = (void_reason IS NULL)",
            name="ck_journal_entries_void_asked",
        ),
        CheckConstraint(
            "total_debit >= 0 AND total_credit >= 0",
            name="ck_journal_entries_totals_nonnegative",
        ),
        CheckConstraint(
            "total_debit_functional >= 0 AND total_credit_functional >= 0",
            name="ck_journal_entries_functional_nonnegative",
        ),
        # a file asks each of its journals whether it stands here (`same_entry`)
        Index(
            "ix_journal_entries_said",
            "tenant_id",
            "posting_date",
            "total_debit",
            "currency_code",
            postgresql_where=sa.text("old_number IS NULL"),
            sqlite_where=sa.text("old_number IS NULL"),
        ),
        Index("ix_journal_entries_tenant_status", "tenant_id", "status"),
        Index("ix_journal_entries_tenant_period", "tenant_id", "fiscal_period_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[str] = mapped_column(String(50), nullable=False)
    #: What it was numbered where it came from; kept, never a number of ours.
    old_number: Mapped[str | None] = mapped_column(String(50))
    #: Why a file's journal is another one than an equal one here (D-2475).
    another_entry: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[JournalKind] = mapped_column(
        _enum(JournalKind, "accounting_journal_kind"), nullable=False
    )
    status: Mapped[JournalStatus] = mapped_column(
        _enum(JournalStatus, "accounting_journal_status"),
        nullable=False,
        default=JournalStatus.DRAFT,
        server_default=JournalStatus.DRAFT.value,
    )
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    posting_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    reference: Mapped[str | None] = mapped_column(String(255))
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    total_debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_debit_functional: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_credit_functional: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    source_document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    made_by: Mapped[str | None] = mapped_column(String(255))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    posted_by: Mapped[str | None] = mapped_column(String(255))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reverses_journal_id: Mapped[UUID | None] = mapped_column(Uuid())
    reversal_journal_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Who asked to void a draft, when and why, where somebody else must
    #: approve voiding: all three or none. A void journal keeps them.
    void_asked_by: Mapped[str | None] = mapped_column(String(255))
    void_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)


class JournalLine(Base, TimestampMixin):
    __tablename__ = "journal_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_journal_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "journal_id",
            "line_number",
            name="uq_journal_lines_journal_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_journal_lines_tenant_journal",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.accounts.tenant_id", f"{SCHEMA}.accounts.id"],
            ondelete="RESTRICT",
            name="fk_journal_lines_tenant_account",
        ),
        CheckConstraint(
            "(debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)",
            name="ck_journal_lines_one_side",
        ),
        CheckConstraint(
            "(debit_functional > 0 AND credit_functional = 0) OR "
            "(credit_functional > 0 AND debit_functional = 0)",
            name="ck_journal_lines_functional_one_side",
        ),
        Index("ix_journal_lines_tenant_journal", "tenant_id", "journal_id"),
        Index("ix_journal_lines_tenant_account", "tenant_id", "account_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    journal_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    debit_functional: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    credit_functional: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)

    #: Loaded and removed with their line, so the audit sees each go.
    dimensions: Mapped[list[JournalLineDimension]] = relationship(cascade="all, delete")


@audited()
class JournalLineDimension(Base):
    __tablename__ = "journal_line_dimensions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_journal_line_dimensions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "journal_line_id",
            "dimension_id",
            name="uq_journal_line_dimensions_one_value",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "journal_line_id"],
            [f"{SCHEMA}.journal_lines.tenant_id", f"{SCHEMA}.journal_lines.id"],
            ondelete="CASCADE",
            name="fk_journal_line_dimensions_tenant_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dimension_id"],
            [
                f"{SCHEMA}.accounting_dimensions.tenant_id",
                f"{SCHEMA}.accounting_dimensions.id",
            ],
            ondelete="RESTRICT",
            name="fk_journal_line_dimensions_tenant_dimension",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dimension_value_id"],
            [
                f"{SCHEMA}.accounting_dimension_values.tenant_id",
                f"{SCHEMA}.accounting_dimension_values.id",
            ],
            ondelete="RESTRICT",
            name="fk_journal_line_dimensions_tenant_value",
        ),
        Index("ix_journal_line_dimensions_tenant_line", "tenant_id", "journal_line_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    journal_line_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_value_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class JournalRepeat(Base):
    """A journal made by hand that comes again, each time as a draft."""

    __tablename__ = "journal_repeats"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_journal_repeats_tenant_id_id"),
        UniqueConstraint("tenant_id", "journal_id", name="uq_journal_repeats_journal"),
        ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_journal_repeats_journal",
        ),
        CheckConstraint(
            "every IN ('month','quarter','year')", name="ck_journal_repeats_every"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    journal_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The journal's number, for the list.
    title: Mapped[str] = mapped_column(String(50), nullable=False)
    every: Mapped[str] = mapped_column(String(10), nullable=False)
    #: The first one's day of the month is kept where a month has it.
    first_on: Mapped[date] = mapped_column(Date, nullable=False)
    made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_on: Mapped[date] = mapped_column(Date, nullable=False)
    until_on: Mapped[date | None] = mapped_column(Date)
    stopped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    set_by: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MonthLeftOpen(Base):
    """What was still open when a month was closed. Added and never changed."""

    __tablename__ = "month_left_open"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_month_left_open_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [f"{SCHEMA}.fiscal_periods.tenant_id", f"{SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name="fk_month_left_open_period",
        ),
        Index("ix_month_left_open_period", "tenant_id", "period_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    what: Mapped[str] = mapped_column(String(120), nullable=False)
    item: Mapped[str] = mapped_column(String(400), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The right that shows this line: the one the open month asks for its kind.
    #: Empty (kept before rights were noted): nobody is shown it, it is counted.
    read_right: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    #: How many open things the line is, so hidden ones are counted rightly.
    stands_for: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )


def _month_table(name: str) -> tuple:
    return (
        UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [f"{SCHEMA}.fiscal_periods.tenant_id", f"{SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name=f"fk_{name}_period",
        ),
        Index(f"ix_{name}_period", "tenant_id", "period_id"),
        schema_table_args(SCHEMA),
    )


class MonthSignature(Base):
    """Who signed for a closed month's reports, and which files stood then.
    Added and never changed."""

    __tablename__ = "month_signatures"
    __table_args__ = _month_table("month_signatures")

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    signed_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    files: Mapped[list] = mapped_column(
        JSON, nullable=False, info={"file_reference": True}
    )


class MonthFileReplacement(Base):
    """A file of a closed month said to be replaced by another; both stay."""

    __tablename__ = "month_file_replacements"
    __table_args__ = _month_table("month_file_replacements")

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    by_file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    replaced_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    replaced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


#: Written from the journal's lines when they post; says nothing of its own.
@copy_of(JournalLine)
class PostedLedgerLine(Base):
    __tablename__ = "posted_ledger_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_posted_ledger_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "journal_line_id", name="uq_posted_ledger_lines_journal_line"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_posted_ledger_lines_tenant_journal",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "journal_line_id"],
            [f"{SCHEMA}.journal_lines.tenant_id", f"{SCHEMA}.journal_lines.id"],
            ondelete="RESTRICT",
            name="fk_posted_ledger_lines_tenant_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_period_id"],
            [f"{SCHEMA}.fiscal_periods.tenant_id", f"{SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name="fk_posted_ledger_lines_tenant_period",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.accounts.tenant_id", f"{SCHEMA}.accounts.id"],
            ondelete="RESTRICT",
            name="fk_posted_ledger_lines_tenant_account",
        ),
        CheckConstraint(
            "(debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)",
            name="ck_posted_ledger_lines_one_side",
        ),
        Index(
            "ix_posted_ledger_lines_tenant_account_period",
            "tenant_id",
            "account_id",
            "fiscal_period_id",
        ),
        Index(
            "ix_posted_ledger_lines_tenant_posting_date", "tenant_id", "posting_date"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    journal_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    journal_line_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fiscal_period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_code: Mapped[str] = mapped_column(String(40), nullable=False)
    journal_number: Mapped[str] = mapped_column(String(50), nullable=False)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    posting_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    original_debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    original_credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    source_document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    posted_by: Mapped[str] = mapped_column(String(255), nullable=False)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


@copy_of(JournalLineDimension)
class PostedLedgerDimension(Base):
    __tablename__ = "posted_ledger_dimensions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_posted_ledger_dimensions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "ledger_line_id",
            "dimension_code",
            name="uq_posted_ledger_dimensions_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ledger_line_id"],
            [
                f"{SCHEMA}.posted_ledger_lines.tenant_id",
                f"{SCHEMA}.posted_ledger_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_posted_ledger_dimensions_tenant_line",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    ledger_line_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_code: Mapped[str] = mapped_column(String(40), nullable=False)
    dimension_value_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    value_code: Mapped[str] = mapped_column(String(80), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@audited()
class PeriodEvent(Base):
    __tablename__ = "period_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_period_events_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [f"{SCHEMA}.fiscal_periods.tenant_id", f"{SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name="fk_period_events_tenant_period",
        ),
        Index(
            "ix_period_events_tenant_period", "tenant_id", "period_id", "occurred_at"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str] = mapped_column(String(24), nullable=False)
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class AccountChange(Base):
    """Append-only history of governed account maintenance.

    One row per RECODE, FLAGS, RETIRE or ACTIVATE with the full before/after
    snapshot, reason and actor. The account's ``id`` never changes; posted
    ledger lines keep the ``account_code`` they were posted under.
    ``applied_txid`` is stamped by the database so the account guard can tie a
    mutation of the account to a change row written in the same transaction.
    """

    __tablename__ = "account_changes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_account_changes_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.accounts.tenant_id", f"{SCHEMA}.accounts.id"],
            ondelete="RESTRICT",
            name="fk_account_changes_tenant_account",
        ),
        CheckConstraint(
            "change_kind IN ('RECODE','FLAGS','RETIRE','ACTIVATE')",
            name="ck_account_changes_kind",
        ),
        Index(
            "ix_account_changes_tenant_account",
            "tenant_id",
            "account_id",
            "occurred_at",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    change_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    old_code: Mapped[str] = mapped_column(String(40), nullable=False)
    new_code: Mapped[str] = mapped_column(String(40), nullable=False)
    old_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    new_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    old_posting_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    new_posting_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    old_is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    new_is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    applied_txid: Mapped[int | None] = mapped_column(sa.BigInteger())
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


INTAKE_STATES = ("received", "posted", "no_posting", "waiting", "refused")
INTAKE_WAITING_REASONS = (
    "account_unmapped",
    "period_not_open",
    "predecessor_pending",
    "source_window_open",
    "fx_unsupported",
    "opening_seal_pending",
)
INTAKE_REFUSAL_REASONS = (
    "integrity_digest_conflict",
    "unbalanced",
    "undeclared_role",
    "opening_after_seal",
    "role_key_mismatch",
    "negation_mismatch",
    "currency_inconsistent",
    "predecessor_unposted",
)
INTAKE_WINDOW_STATES = ("open", "reconciled", "mismatch")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class PostingIntakeRow(Base):
    """One received ``accounting.posting.consequence.v1`` (ac_0005).

    Identity (owner, document kind/id, version) is unique per tenant and is the
    journal ``SourceIdentity`` without the fingerprint. Identity, digest and the
    payload evidence never change; the runtime role may update only the state
    columns, and ``posted``, ``no_posting`` and ``refused`` are terminal. Rows
    are never deleted. A posted financial record is corrected by a reversal
    consequence, not by editing or removing a row.
    """

    __tablename__ = "posting_intake_rows"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_posting_intake_rows_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            "version",
            name="uq_posting_intake_rows_source_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [f"{SCHEMA}.journal_entries.tenant_id", f"{SCHEMA}.journal_entries.id"],
            ondelete="RESTRICT",
            name="fk_posting_intake_rows_tenant_journal",
        ),
        CheckConstraint(
            _in("state", INTAKE_STATES), name="ck_posting_intake_rows_state"
        ),
        CheckConstraint(
            _in("disposition", ("post", "no_posting", "opening")),
            name="ck_posting_intake_rows_disposition",
        ),
        CheckConstraint(
            "(state = 'waiting') = (waiting_reason IS NOT NULL)",
            name="ck_posting_intake_rows_waiting_reason",
        ),
        CheckConstraint(
            "waiting_reason IS NULL OR "
            + _in("waiting_reason", INTAKE_WAITING_REASONS),
            name="ck_posting_intake_rows_waiting_vocab",
        ),
        CheckConstraint(
            "(state = 'refused') = (refusal_reason IS NOT NULL)",
            name="ck_posting_intake_rows_refusal_reason",
        ),
        CheckConstraint(
            "refusal_reason IS NULL OR "
            + _in("refusal_reason", INTAKE_REFUSAL_REASONS),
            name="ck_posting_intake_rows_refusal_vocab",
        ),
        CheckConstraint(
            "(state = 'posted') = (journal_id IS NOT NULL)",
            name="ck_posting_intake_rows_posted_journal",
        ),
        CheckConstraint(
            "(state IN ('posted','no_posting','refused')) = (resolved_at IS NOT NULL)",
            name="ck_posting_intake_rows_resolved",
        ),
        CheckConstraint(
            "(reverses_owner IS NULL) = (reverses_document_kind IS NULL) "
            "AND (reverses_owner IS NULL) = (reverses_document_id IS NULL) "
            "AND (reverses_owner IS NULL) = (reverses_version IS NULL)",
            name="ck_posting_intake_rows_reverses_all_or_none",
        ),
        CheckConstraint(
            "NOT exact_negation OR reverses_owner IS NOT NULL",
            name="ck_posting_intake_rows_negation_needs_reverses",
        ),
        CheckConstraint(
            "length(source_fingerprint) = 64 AND length(consequence_digest) = 64",
            name="ck_posting_intake_rows_digest_length",
        ),
        CheckConstraint(
            "attempts >= 0 AND transfer_suppressed >= 0",
            name="ck_posting_intake_rows_counters",
        ),
        Index(
            "ix_posting_intake_rows_partition",
            "tenant_id",
            "owner",
            "partition_key",
            "occurred_at",
        ),
        Index(
            "ix_posting_intake_rows_due",
            "tenant_id",
            "state",
            "next_attempt_at",
        ),
        Index("ix_posting_intake_rows_occurred", "tenant_id", "owner", "occurred_at"),
        Index(
            "uq_posting_intake_rows_posted_journal",
            "tenant_id",
            "journal_id",
            unique=True,
            postgresql_where=sa.text("state = 'posted'"),
            sqlite_where=sa.text("state = 'posted'"),
        ),
        Index(
            "ix_posting_intake_rows_opening",
            "tenant_id",
            "owner",
            "opening_window_ref",
            "opening_admission",
        ),
        Index("ix_posting_intake_rows_business_date", "tenant_id", "business_date"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    consequence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    partition_key: Mapped[str] = mapped_column(String(255), nullable=False)
    sequence: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    committed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    disposition: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64))
    reverses_owner: Mapped[str | None] = mapped_column(String(120))
    reverses_document_kind: Mapped[str | None] = mapped_column(String(120))
    reverses_document_id: Mapped[str | None] = mapped_column(String(255))
    reverses_version: Mapped[str | None] = mapped_column(String(120))
    exact_negation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    #: Set at insert for ``opening`` rows (immutable evidence copied from the
    #: payload), so seal reconciliation counts with an index, not a payload scan.
    opening_window_ref: Mapped[str | None] = mapped_column(String(255))
    opening_admission: Mapped[str | None] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="received", server_default="received"
    )
    waiting_reason: Mapped[str | None] = mapped_column(String(32))
    refusal_reason: Mapped[str | None] = mapped_column(String(40))
    wait_detail: Mapped[dict[str, object] | None] = mapped_column(JSON)
    journal_id: Mapped[UUID | None] = mapped_column(Uuid())
    predecessor: Mapped[str | None] = mapped_column(String(120))
    posting_date: Mapped[date | None] = mapped_column(Date)
    moved_reason: Mapped[str | None] = mapped_column(String(40))
    transfer_suppressed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    timing_digest: Mapped[str | None] = mapped_column(String(64))
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    state_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PostingIntakeWindow(Base):
    """Per-owner UTC-day reconciliation window (ac_0005).

    Counts and chained digests of the intake and of the producer's summary; the
    window is ``reconciled`` only when both are equal. A reconciled window's
    summary never changes; only ``last_checked_at`` advances (rolling rescan).
    """

    __tablename__ = "posting_intake_windows"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_posting_intake_windows_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "owner", "window_date", name="uq_posting_intake_windows_day"
        ),
        CheckConstraint(
            _in("state", INTAKE_WINDOW_STATES), name="ck_posting_intake_windows_state"
        ),
        CheckConstraint(
            "state <> 'reconciled' OR (producer_count = intake_count "
            "AND producer_digest = intake_digest AND reconciled_at IS NOT NULL)",
            name="ck_posting_intake_windows_reconciled_equal",
        ),
        CheckConstraint(
            "intake_count >= 0 AND (producer_count IS NULL OR producer_count >= 0)",
            name="ck_posting_intake_windows_counts",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    window_date: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    intake_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    intake_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    producer_count: Mapped[int | None] = mapped_column(Integer)
    producer_digest: Mapped[str | None] = mapped_column(String(64))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PostingOpeningSeal(Base):
    """The producer's opening-seal statement for one opening window (ac_0005).

    ``sealed_at``, the producer count/digest and the held partition keys are
    evidence and never change; a second, different statement is recorded as a
    ``PostingIntakeConflict``. The intake side (count and chained digest of the
    window's ``pre_seal`` rows) is recomputed; ``reconciled`` only when equal.
    """

    __tablename__ = "posting_opening_seals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_posting_opening_seals_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "owner", "window_ref", name="uq_posting_opening_seals_window"
        ),
        CheckConstraint(
            _in("state", INTAKE_WINDOW_STATES), name="ck_posting_opening_seals_state"
        ),
        CheckConstraint(
            "state <> 'reconciled' OR (producer_count = intake_count "
            "AND producer_digest = intake_digest AND reconciled_at IS NOT NULL)",
            name="ck_posting_opening_seals_reconciled_equal",
        ),
        CheckConstraint(
            "intake_count >= 0 AND producer_count >= 0",
            name="ck_posting_opening_seals_counts",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    window_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    sealed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    producer_count: Mapped[int] = mapped_column(Integer, nullable=False)
    producer_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    held_partition_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    intake_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    intake_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PostingIntakeConflict(Base):
    """Append-only record that an identity (or a seal statement) arrived again
    with different content (ac_0005). Never updated, never deleted."""

    __tablename__ = "posting_intake_conflicts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_posting_intake_conflicts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "subject_kind",
            "document_kind",
            "document_id",
            "version",
            "received_digest",
            name="uq_posting_intake_conflicts_subject",
        ),
        CheckConstraint(
            "length(existing_digest) = 64 AND length(received_digest) = 64",
            name="ck_posting_intake_conflicts_digest_length",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    subject_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    existing_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    received_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    existing_state: Mapped[str | None] = mapped_column(String(16))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


@audited()
class RefusedBooking(Base):
    """A booking another module owes and the ledger refused (ac_0007). It is
    read with what is not booked until it is booked or the document reversed."""

    __tablename__ = "refused_bookings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_refused_bookings_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            name="uq_refused_bookings_document",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    refused_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: It was refused while its month was closed or opened again: a later
    #: reopening may take it.
    month_closed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: The entry as asked (ac_0022, `refused_entry`); what "Book again" books.
    #: None: refused before it was kept.
    entry: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class OpeningWord(Base):
    """A person's word that a document stands in the opening balance, or that
    word taken back (ac_0026). Added and never changed; the newest of a
    document counts."""

    __tablename__ = "opening_words"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_opening_words_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "document_id",
            "number",
            name="uq_opening_words_number",
        ),
        CheckConstraint("word IN ('said', 'taken back')", name="ck_opening_words_word"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    word: Mapped[str] = mapped_column(String(12), nullable=False)
    invoice_day: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


@audited()
class OpeningUse(Base):
    """A payment that took the opening balance's rate from such a word, with its
    entry, so that the currency difference can be made again (ac_0026). Added
    and never changed. ``word_number`` 0 is no word: another application has
    taken the payment back, and ``entry`` is the one that did (D-1254)."""

    __tablename__ = "opening_uses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_opening_uses_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "document_id",
            "word_number",
            "payment_owner",
            "payment_kind",
            "payment_id",
            name="uq_opening_uses_payment",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    word_number: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    payment_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    payment_id: Mapped[str] = mapped_column(String(255), nullable=False)
    entry: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


#: Words of a total that are not its content: the checksum, and whether a
#: closed month may take it (D-1968), a word about the month. Named here as well as
#: in dotmac-posting-contracts: a word turned to "no content" there is found (D-2295).
NOT_CONTENT: Final = ("checksum", "may_post_later")


def received_before(row: Any, mark: str | None, confirmed: datetime | None) -> bool:
    """Received before the confirmed restore of its sender and not come again
    since (D-1806). ``row``: a kept total or control figure."""
    if confirmed is None or row.mark == mark:
        return False
    came = row.received_at
    came = came if came.tzinfo else came.replace(tzinfo=UTC)
    return came < (confirmed if confirmed.tzinfo else confirmed.replace(tzinfo=UTC))


class ControlFigureReceived(Base):
    """A sending application's control figure, as it came (ac_0016). The money
    checks hold it against the books; nothing is booked from it. Never changed."""

    __tablename__ = "control_figures"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_control_figures_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "sender", "number", "mark", name="uq_control_figures_number"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    #: The connection it came over.
    sender: Mapped[str] = mapped_column(String(64), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: The sending application and its restore mark then (ac_0030).
    application: Mapped[str | None] = mapped_column(String(120))
    mark: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )


class ReceivedTotal(Base):
    """That a sending application's daily total arrived, whether or not anything
    is booked from it, and how many documents it holds (ac_0016)."""

    __tablename__ = "received_totals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_received_totals_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "sender",
            "currency",
            "number",
            "mark",
            name="uq_received_totals_number",
        ),
        CheckConstraint(
            "counts IS NULL OR "
            "(counts_by <> '' AND counts_at IS NOT NULL AND counts_why <> '')",
            name="ck_received_totals_word_said",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    sender: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    documents: Mapped[int] = mapped_column(Integer, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: Of the whole message: other content under its number is refused.
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    #: Of a summed total without its documents' ids (ac_0029); none for one
    #: document's own total, or where it arrived before this was kept.
    amounts_fingerprint: Mapped[str | None] = mapped_column(String(64))
    #: When a total first came under this number that differed and was taken as
    #: this one, its amounts being the same (ac_0029).
    same_amounts_seen_on: Mapped[date | None] = mapped_column(Date)
    #: The sender's own id of the total: the same one by any connection
    #: (ac_0023). What it is booked and its VAT placed under.
    total_id: Mapped[str | None] = mapped_column(String(64))
    #: The words for its taxes when it was taken in (ac_0024): what it is
    #: booked and compared with, whatever the setting says later.
    tax_words: Mapped[dict[str, str] | None] = mapped_column(JSON)
    day: Mapped[date | None] = mapped_column(Date)
    #: The VAT it says, and whether that is in the tax register (ac_0023).
    figures: Mapped[list[Any] | None] = mapped_column(JSON)
    vat_placed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    vat_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    # -- after a restore of the sender (ac_0030, D-1806) ----------------------
    application: Mapped[str | None] = mapped_column(String(120))
    mark: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )
    #: The sender's id as last told; ``total_id`` stays the one booked under.
    told_id: Mapped[str | None] = mapped_column(String(64))
    module: Mapped[str | None] = mapped_column(String(120))
    rate: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    amount: Mapped[Decimal | None] = mapped_column(MONEY)
    message: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    #: Why nothing books it; empty: it is not held.
    held: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    #: The number it is booked under, where it took a lost one's place.
    booked_number: Mapped[int | None] = mapped_column(Integer)
    replaced_by: Mapped[UUID | None] = mapped_column(sa.Uuid)
    #: Of the buttons before ac_0032, which stops where it holds a word. Nothing
    #: writes it any more.
    settled_how: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    #: Whether it counts (ac_0032). Empty: as the sender says, it counts while the
    #: sender tells it. Yes or no: a person's word, with who, when and why.
    counts: Mapped[bool | None] = mapped_column(Boolean)
    counts_by: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    counts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    counts_why: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    #: The line of what is not booked that names it.
    listed: Mapped[str | None] = mapped_column(String(64))
    #: The n of its own entry "book:n" (ac_0032), written where it is booked;
    #: 0: taken out, or never booked and gone. Empty: not noted, its identity
    #: tells.
    entry_n: Mapped[int | None] = mapped_column(Integer)


class TotalBookingNothing(Base):
    """A daily total that arrived and that the posting rules book as nothing
    (ac_0016). Noted once, so that it is neither an error nor unsaid."""

    __tablename__ = "totals_booking_nothing"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_totals_booking_nothing_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            name="uq_totals_booking_nothing_document",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    noted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MoneyFindingSolved(Base):
    """What a money check found once and no longer does, as it last said it."""

    __tablename__ = "money_findings_solved"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_money_findings_solved_tenant_id_id"
        ),
        Index("ix_money_findings_solved_on", "tenant_id", "solved_on"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    check_code: Mapped[str] = mapped_column(String(40), nullable=False)
    owner: Mapped[str] = mapped_column(String(60), nullable=False)
    record_id: Mapped[str] = mapped_column(String(255), nullable=False)
    what: Mapped[str] = mapped_column(Text, nullable=False)
    solve: Mapped[str] = mapped_column(Text, nullable=False)
    #: The right the finding asked of who reads it, kept with it.
    solver_right: Mapped[str] = mapped_column(String(120), nullable=False)
    since: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None] = mapped_column(MONEY)
    solved_on: Mapped[date] = mapped_column(Date, nullable=False)


class RunStatus(enum.StrEnum):
    DRAFT = "draft"
    BOOKED = "booked"
    REVERSED = "reversed"
    DISCARDED = "discarded"


def _run_status() -> Mapped[RunStatus]:
    return mapped_column(
        sa.Enum(
            RunStatus,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=12,
        ),
        nullable=False,
        default=RunStatus.DRAFT,
    )


def _run_table(name: str, *items: Any) -> tuple[Any, ...]:
    return (
        UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        *items,
        schema_table_args(SCHEMA),
    )


def _of(table: str, column: str, parent: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{parent}.tenant_id", f"{SCHEMA}.{parent}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


class OpeningSet(Base, TimestampMixin):
    """One group of accounts' balances on the day the books begin."""

    __tablename__ = "opening_sets"
    __table_args__ = _run_table(
        "opening_sets",
        Index(
            "uq_opening_sets_live",
            "tenant_id",
            "account_set",
            "currency_code",
            unique=True,
            postgresql_where=sa.text("status IN ('draft','booked')"),
            sqlite_where=sa.text("status IN ('draft','booked')"),
        ),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    account_set: Mapped[str] = mapped_column(String(60), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    status: Mapped[RunStatus] = _run_status()


class OpeningLine(Base, TimestampMixin):
    __tablename__ = "opening_lines"
    __table_args__ = _run_table(
        "opening_lines",
        _of("opening_lines", "set_id", "opening_sets"),
        _of("opening_lines", "account_id", "accounts"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    set_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)


class YearClose(Base, TimestampMixin):
    __tablename__ = "year_closes"
    __table_args__ = _run_table(
        "year_closes", _of("year_closes", "fiscal_year_id", "fiscal_years")
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_year_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    status: Mapped[RunStatus] = _run_status()
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Revaluation(Base, TimestampMixin):
    __tablename__ = "revaluations"
    __table_args__ = _run_table(
        "revaluations",
        Index(
            "uq_revaluations_booked",
            "tenant_id",
            "as_of",
            unique=True,
            postgresql_where=sa.text("status = 'booked'"),
            sqlite_where=sa.text("status = 'booked'"),
        ),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[RunStatus] = _run_status()


class RevaluationRate(Base, TimestampMixin):
    __tablename__ = "revaluation_rates"
    __table_args__ = _run_table(
        "revaluation_rates",
        UniqueConstraint(
            "tenant_id",
            "revaluation_id",
            "currency_code",
            name="uq_revaluation_rates_currency",
        ),
        _of("revaluation_rates", "revaluation_id", "revaluations"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    revaluation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)


class MoneyException(Base, TimestampMixin):
    """What the last run of a money check found. Replaced by the next run."""

    __tablename__ = "money_exceptions"
    __table_args__ = _run_table(
        "money_exceptions",
        Index("ix_money_exceptions_check", "tenant_id", "check_code", "owner"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    check_code: Mapped[str] = mapped_column(String(40), nullable=False)
    owner: Mapped[str] = mapped_column(String(60), nullable=False)
    record_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    record_id: Mapped[str] = mapped_column(String(255), nullable=False)
    what: Mapped[str] = mapped_column(Text, nullable=False)
    solve: Mapped[str] = mapped_column(Text, nullable=False)
    solver_right: Mapped[str] = mapped_column(String(120), nullable=False)
    since: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None] = mapped_column(MONEY)


class MoneyCheckRun(Base, TimestampMixin):
    __tablename__ = "money_check_runs"
    __table_args__ = _run_table(
        "money_check_runs",
        UniqueConstraint(
            "tenant_id", "check_code", "owner", name="uq_money_check_runs_check"
        ),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    check_code: Mapped[str] = mapped_column(String(40), nullable=False)
    owner: Mapped[str] = mapped_column(String(60), nullable=False)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    found: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    failed: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)


@audited()
class UnsettledPayment(Base, TimestampMixin):
    """A foreign payment booked without saying which document it pays off, so
    no currency difference was booked for it."""

    __tablename__ = "unsettled_payments"
    __table_args__ = _run_table(
        "unsettled_payments",
        _of("unsettled_payments", "journal_id", "journal_entries"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    journal_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class StatementBasis(enum.StrEnum):
    MOVEMENT = "movement"
    BALANCE = "balance"
    CASH = "cash"


class StatementLayout(Base, TimestampMixin):
    """A statement's shape, made on a page."""

    __tablename__ = "statement_layouts"
    __table_args__ = _run_table(
        "statement_layouts",
        UniqueConstraint("tenant_id", "code", name="uq_statement_layouts_code"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    basis: Mapped[StatementBasis] = mapped_column(
        sa.Enum(
            StatementBasis,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=12,
        ),
        nullable=False,
    )
    #: Layouts with the same word are read together, in the order of their codes.
    pack: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    #: One set of lines per month of the period.
    by_month: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)


#: A percentage names both its lines and has no accounts of its own.
_RATIO_WHOLE = (
    "(ratio_of IS NULL AND ratio_over IS NULL) OR (ratio_of IS NOT NULL "
    "AND ratio_over IS NOT NULL AND from_code = '' AND to_code = '')"
)


class StatementLayoutLine(Base, TimestampMixin):
    __tablename__ = "statement_layout_lines"
    __table_args__ = _run_table(
        "statement_layout_lines",
        _of("statement_layout_lines", "layout_id", "statement_layouts"),
        CheckConstraint(_RATIO_WHOLE, name="ck_statement_layout_lines_ratio"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    layout_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    #: Account codes, both included; empty "from": a total of the lines above.
    from_code: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    to_code: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    reverse_sign: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False
    )
    #: Both or neither: the line shows the line at ``ratio_of`` as a percentage
    #: of the line at ``ratio_over`` (their order numbers, both above it).
    ratio_of: Mapped[int | None] = mapped_column(sa.Integer)
    ratio_over: Mapped[int | None] = mapped_column(sa.Integer)
    is_active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)


class Budget(Base, TimestampMixin):
    """What may be spent in a year on an account, for a department or for all."""

    __tablename__ = "budgets"
    __table_args__ = _run_table(
        "budgets",
        _of("budgets", "fiscal_year_id", "fiscal_years"),
        _of("budgets", "account_id", "accounts"),
        _of("budgets", "dimension_value_id", "accounting_dimension_values"),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_year_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_value_id: Mapped[UUID | None] = mapped_column(Uuid())
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: Taken out of the working budget; approved versions keep their own copy.
    removed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )


class MonthCheckAsked(Base):
    """A check the months were asked to make, as last answered by its module.
    It outlives the module: then the months say it was not made."""

    __tablename__ = "month_checks_asked"
    __table_args__ = _run_table(
        "month_checks_asked",
        UniqueConstraint("tenant_id", "code", name="uq_month_checks_asked_code"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    #: "nothing", "warn" or "block", as the module's setting last said
    level: Mapped[str] = mapped_column(String(8), nullable=False)
    asked_by: Mapped[str] = mapped_column(String(80), nullable=False)
    set_by: Mapped[str] = mapped_column(String(200), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_by: Mapped[str | None] = mapped_column(String(80))
    stop_reason: Mapped[str | None] = mapped_column(String(400))


class BudgetApproval(Base):
    """A year's budget as approved on a day. Added and never changed."""

    __tablename__ = "budget_approvals"
    __table_args__ = _run_table(
        "budget_approvals",
        _of("budget_approvals", "fiscal_year_id", "fiscal_years"),
        UniqueConstraint(
            "tenant_id",
            "fiscal_year_id",
            "version",
            name="uq_budget_approvals_version",
        ),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_year_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approved_by: Mapped[str] = mapped_column(String(80), nullable=False)
    #: From this day it is the year's budget; set back: earlier than the day it
    #: was approved on.
    counts_from: Mapped[date] = mapped_column(Date, nullable=False)
    set_back: Mapped[bool] = mapped_column(Boolean, nullable=False)


class BudgetFigure(Base):
    """One figure of an approved budget. Added and never changed."""

    __tablename__ = "budget_figures"
    __table_args__ = _run_table(
        "budget_figures",
        _of("budget_figures", "approval_id", "budget_approvals"),
        _of("budget_figures", "account_id", "accounts"),
        _of("budget_figures", "dimension_value_id", "accounting_dimension_values"),
        UniqueConstraint(
            "tenant_id", "approval_id", "line", name="uq_budget_figures_line"
        ),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    approval_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dimension_value_id: Mapped[UUID | None] = mapped_column(Uuid())
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


ALL_MODELS = (
    RefusedBooking,
    AccountCategory,
    Account,
    FiscalYear,
    FiscalPeriod,
    AccountingDimension,
    AccountingDimensionValue,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    JournalRepeat,
    MonthLeftOpen,
    MonthSignature,
    MonthFileReplacement,
    PostedLedgerLine,
    PostedLedgerDimension,
    PeriodEvent,
    AccountChange,
    PostingIntakeRow,
    PostingIntakeWindow,
    PostingOpeningSeal,
    PostingIntakeConflict,
    OpeningSet,
    OpeningLine,
    YearClose,
    Revaluation,
    RevaluationRate,
    MoneyException,
    MoneyCheckRun,
    UnsettledPayment,
    StatementLayout,
    StatementLayoutLine,
    Budget,
    BudgetApproval,
    BudgetFigure,
    MonthCheckAsked,
    ControlFigureReceived,
    ReceivedTotal,
    MoneyFindingSolved,
    TotalBookingNothing,
    OpeningWord,
    OpeningUse,
)
# ── what these records are ──────────────────────────────────────────────────
#
# Said on the tables that are already there, so pages, lists and history come
# from here. Where ``forms`` is on, the forms go by the module's own functions
# (``forms.py``); everywhere else ``service`` is the only road that writes. A
# month's and a journal's status stay plain "running"
# statuses, not actions: see the package README.

_SHOWN = Use.LIST
_FOUND = Use.LIST | Use.SEARCH | Use.FILE
_PICKED = Use.LIST | Use.FILTER | Use.FILE
_PAGE = Use.PAGE

_APPROVER = "accounting.journal.approve"


#: Asked where a control of the month takes a reason instead of stopping it.
_OPEN_REASON: Final[dict[str, Any]] = {
    "ask": {"open_reason": text("Why it goes ahead with a check open", 400)},
    "optional": ("open_reason",),
}


def _asked_reason(act: str) -> Any:
    """The press's form opens with the reason the act was asked with."""

    def held(ctx: Any, month: Any) -> str | None:
        # the month's approval reads these records
        from dotmac_accounting.month_approval import form_reason

        return form_reason(ctx.db, month.tenant_id, month.id, act)

    return held


def _by(
    code: str, label: str, right: str, begins: tuple[str, ...], to: str, **more: Any
) -> Action:
    return action(code, label, right=right, from_states=begins, to=to, **more)


existing(
    AccountCategory,
    declare_kind(
        "account_category",
        "Account category",
        plural="Account categories",
        read="accounting.account_category.read",
        change="accounting.account_category.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="is_active",
    ),
    forms=True,
    code=text("Code", 30, uses=_FOUND | Use.CREATE),
    name=text("Name", 160, uses=_FOUND | Use.FORM),
    account_class=choice("Group", AccountClass, uses=_PICKED | Use.CREATE),
    description=text("Description", uses=_PAGE | Use.FORM),
    parent_id=link("account_category", "Under", uses=_PAGE | Use.CREATE),
    is_active=flag("Active", True, uses=_PICKED),
)

existing(
    Account,
    declare_kind(
        "account",
        "Account",
        read="accounting.account.read",
        change="accounting.account.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="is_active",
    ),
    forms=True,
    code=text("Code", 40, uses=_FOUND | Use.FORM),
    name=text("Name", 200, uses=_FOUND | Use.FORM),
    category_id=link("account_category", "Category", uses=_PICKED | Use.FORM),
    parent_id=link("account", "Under account", uses=_PAGE | Use.CREATE),
    kind=choice("Kind", AccountKind, uses=_PICKED | Use.FORM),
    normal_balance=choice("Normal side", NormalBalance, uses=_SHOWN | Use.FORM),
    currency_code=text("Currency", 3, uses=_SHOWN | Use.FORM),
    description=text("Description", uses=_PAGE | Use.FORM),
    is_active=flag("Active", True, uses=_PICKED),
    posting_allowed=flag("Can be booked on", True, uses=_PICKED),
    is_cash=flag("Counts as cash", False, uses=_PICKED | Use.FORM),
)

existing(
    FiscalYear,
    declare_kind(
        "fiscal_year",
        "Fiscal year",
        read="accounting.fiscal_year.read",
        change="accounting.fiscal_year.change",
        lifecycle=none("closed when its months are"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("The books stand in it."),
    ),
    forms=True,
    code=text("Code", 20, uses=_FOUND | Use.CREATE),
    name=text("Name", 80, uses=_FOUND | Use.CREATE),
    start_date=day("From", uses=_SHOWN | Use.CREATE),
    end_date=day("Until", uses=_SHOWN | Use.CREATE),
)

existing(
    FiscalPeriod,
    declare_kind(
        "fiscal_period",
        "Month",
        # a month is read by whoever may read its year
        read="accounting.fiscal_year.read",
        change="accounting.period.change",
        lifecycle=steps(
            "status",
            start="FUTURE",
            actions=(
                _by(
                    "open",
                    "Open",
                    "accounting.period.open",
                    ("FUTURE",),
                    "OPEN",
                    undone_by="can't be undone, because an opened month holds entries",
                ),
                _by(
                    "close",
                    "Close",
                    "accounting.period.close",
                    ("OPEN", "REOPENED"),
                    "SOFT_CLOSED",
                    undone_by="reopen",
                    start={"open_reason": _asked_reason("close")},
                    **_OPEN_REASON,
                ),
                _by(
                    "reopen",
                    "Reopen",
                    "accounting.period.reopen",
                    ("SOFT_CLOSED",),
                    "REOPENED",
                    reason=True,
                    start={"why": _asked_reason("reopen")},
                    undone_by="close",
                ),
                _by(
                    "lock",
                    "Lock",
                    "accounting.period.reopen",
                    ("SOFT_CLOSED",),
                    "LOCKED",
                    undone_by="can't be undone, because a locked month is final",
                    start={"open_reason": _asked_reason("lock")},
                    **_OPEN_REASON,
                ),
                # where another person approves (month_close_needs_approval)
                _by(
                    "ask_close",
                    "Ask to close",
                    "accounting.period.close",
                    ("OPEN", "REOPENED"),
                    "",
                    undone_by="can't be undone, because the asking is kept",
                    **_OPEN_REASON,
                ),
                _by(
                    "ask_reopen",
                    "Ask to reopen",
                    "accounting.period.reopen",
                    ("SOFT_CLOSED",),
                    "",
                    reason=True,
                    undone_by="can't be undone, because the asking is kept",
                ),
                _by(
                    "ask_lock",
                    "Ask to lock",
                    "accounting.period.reopen",
                    ("SOFT_CLOSED",),
                    "",
                    undone_by="can't be undone, because the asking is kept",
                    **_OPEN_REASON,
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="fiscal_year_id",
        numbered=True,
        line="period_number",
        # the month's reports, once it is closed
        files=("SOFT_CLOSED", "LOCKED"),
        ends=kept("The books stand in it."),
    ),
    private=("reopen_token",),
    name=text("Name", 80, uses=_FOUND),
    # first column of the table: a list shows it
    fiscal_year_id=link("fiscal_year", "Fiscal year", uses=_SHOWN),
    period_number=whole("Number", uses=_SHOWN),
    start_date=day("From", uses=_SHOWN),
    end_date=day("Until", uses=_SHOWN),
    status=choice("Status", PeriodStatus, uses=_PICKED),
    is_adjustment=flag("Extra month for corrections", False, uses=_PAGE),
)

#: A journal made by hand is numbered from this series.
JOURNAL_NUMBER = series_rule("Journal number", series="journal", prefix="JV")

existing(
    JournalEntry,
    declare_kind(
        "journal",
        "Journal",
        from_file="A draft: people send it in, approve and post it.",
        read="accounting.journal.read",
        change="accounting.journal.change",
        lifecycle=steps(
            "status",
            start="DRAFT",
            actions=(
                _by(
                    "send_in",
                    "Send in",
                    "accounting.journal.change",
                    ("DRAFT",),
                    "SUBMITTED",
                    bulk=True,
                    undone_by="send_back",
                ),
                _by(
                    "approve",
                    "Approve",
                    _APPROVER,
                    ("SUBMITTED",),
                    "APPROVED",
                    bulk=True,
                    undone_by="send_back",
                ),
                lets_go(
                    _by(
                        "send_back",
                        "Send back",
                        _APPROVER,
                        ("SUBMITTED", "APPROVED"),
                        "DRAFT",
                        undone_by="send_in",
                    )
                ),
                _by(
                    "post",
                    "Post",
                    "accounting.journal.post",
                    ("DRAFT", "APPROVED"),
                    "POSTED",
                    undone_by="reverse",
                ),
                _by(
                    "ask_void",
                    "Ask to void",
                    "accounting.journal.change",
                    ("DRAFT",),
                    "",
                    reason=True,
                    bulk=True,
                    undone_by="keep_void",
                ),
                _by(
                    "keep_void",
                    "Keep it",
                    "accounting.journal.change",
                    ("DRAFT",),
                    "",
                    bulk=True,
                    undone_by="ask_void",
                ),
                lets_go(
                    _by(
                        "void",
                        "Void",
                        _APPROVER,
                        ("DRAFT",),
                        "VOID",
                        reason=True,
                        undone_by="can't be undone, because a void journal stays void",
                    )
                ),
                _by(
                    "reverse",
                    "Reverse",
                    "accounting.journal.reverse",
                    ("POSTED",),
                    "REVERSED",
                    reason=True,
                    undone_by=(
                        "can't be undone, because a reversal is an entry of its own"
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("Books are corrected by reversal."),
        must=(
            must(
                "lines:journal_line",
                at=("send_in", "post"),
                least=2,
                checked_in_code=True,
            ),
            must("old_number", at="file"),
        ),
        same_record=("old_number",),
    ),
    forms=True,
    number=takes_number("Number", JOURNAL_NUMBER, length=50, uses=_FOUND),
    old_number=text("Old number", 50, uses=_FOUND | Use.CREATE),
    another_entry=text("Why it is another entry", uses=_PAGE),
    kind=choice("Kind", JournalKind, uses=_PICKED),
    status=choice("Status", JournalStatus, uses=_PICKED),
    entry_date=day("Business day", uses=_SHOWN),
    posting_date=day("Posting date", uses=_PICKED | Use.CREATE),
    fiscal_period_id=link("fiscal_period", "Month", uses=_SHOWN),
    description=text("Description", uses=_FOUND | Use.CREATE),
    reference=text("Reference", 255, uses=_FOUND | Use.CREATE),
    currency_code=currency("Currency", uses=_PICKED | Use.CREATE),
    exchange_rate=quantity("Rate", uses=_PAGE),
    total_debit=amount("Debits", currency="currency_code", uses=_SHOWN),
    total_credit=amount("Credits", currency="currency_code", uses=_SHOWN),
    total_debit_functional=quantity("Debits, company currency", uses=_PAGE),
    total_credit_functional=quantity("Credits, company currency", uses=_PAGE),
    source_owner=text("Comes from", 120, uses=_PICKED),
    source_document_kind=text("Document kind", 80, uses=_PAGE),
    source_document_id=text("Document", 255, uses=_PAGE),
    source_version=text("Document version", 120, uses=_PAGE),
    made_by=text("Made by", 255, uses=_PAGE),
    approval_reference=text("Approval", 255, uses=_PAGE),
    approved_by=text("Approved by", 255, uses=_PAGE),
    approved_at=moment("Approved at", uses=_PAGE),
    posted_by=text("Posted by", 255, uses=_PAGE),
    posted_at=moment("Posted at", uses=_PAGE),
    reverses_journal_id=link("journal", "Reverses", uses=_PAGE),
    reversal_journal_id=link("journal", "Reversed by", uses=_PAGE),
    void_asked_by=text("Void asked by", 255, uses=_PAGE),
    void_asked_at=moment("Void asked at", uses=_PAGE),
    void_reason=text("Why void was asked", uses=_PAGE),
)

existing(
    JournalLine,
    declare_kind(
        "journal_line",
        "Journal line",
        # a line is read by whoever may read its journal
        read="accounting.journal.read",
        change="accounting.journal.change",
        lifecycle=none("its journal's"),
        sees=THROUGH_PARENT,
        parent="journal_id",
        numbered=True,
        line="line_number",
        title="line_number",
        ends=kept("A line of its journal."),
    ),
    forms=True,
    journal_id=link("journal", "Journal", uses=_SHOWN | Use.CREATE),
    line_number=whole("Line", uses=_SHOWN),
    account_id=link("account", "Account", uses=_PICKED | Use.CREATE),
    description=text("Description", uses=_SHOWN | Use.CREATE),
    debit=quantity("Debit", uses=_SHOWN | Use.CREATE),
    credit=quantity("Credit", uses=_SHOWN | Use.CREATE),
    debit_functional=quantity("Debit, company currency", uses=_PAGE),
    credit_functional=quantity("Credit, company currency", uses=_PAGE),
)


def _run_steps(right: str) -> Any:
    return steps(
        "status",
        start="draft",
        actions=(
            _by("book", "Book", right, ("draft",), "booked", undone_by="reverse"),
            lets_go(
                _by(
                    "discard",
                    "Discard",
                    right,
                    ("draft",),
                    "discarded",
                    undone_by=(
                        "can't be undone, because a discarded one stays discarded"
                    ),
                )
            ),
            _by(
                "reverse",
                "Reverse",
                right,
                ("booked",),
                "reversed",
                reason=True,
                undone_by="can't be undone, because a reversal is an entry of its own",
            ),
        ),
    )


def _run_kind(
    code: str,
    name: str,
    change: str,
    title: str,
    lifecycle: Any,
    needs: tuple[Any, ...] = (),
) -> Any:
    # a run that books is never removed, nor what it was booked from
    why = "Booked entries stand on it."
    if code.endswith(("_line", "_rate")):
        why = "It stays with its run, which is reversed, never removed."
    return declare_kind(
        code,
        name,
        read=f"accounting.{code}.read",
        change=change,
        lifecycle=lifecycle,
        sees=EVERYONE_WITH_THE_RIGHT,
        title=title,
        must=needs,
        ends=kept(why),
    )


existing(
    OpeningSet,
    _run_kind(
        "opening_set",
        "Opening set",
        "accounting.opening.change",
        "account_set",
        _run_steps("accounting.opening.book"),
        needs=(must("opening_line.set_id", at="book", checked_in_code=True),),
    ),
    forms=True,
    account_set=text("Account set", 60, uses=_FOUND | Use.FORM),
    as_of=day("Balances at the end of", uses=_SHOWN | Use.FORM),
    currency_code=currency("Currency", uses=_PICKED | Use.FORM),
    exchange_rate=quantity("Rate", uses=_PAGE),
    status=choice("Status", RunStatus, uses=_PICKED),
)

existing(
    OpeningLine,
    _run_kind(
        "opening_line",
        "Opening balance",
        "accounting.opening.change",
        "debit",
        none("its set's"),
    ),
    forms=True,
    set_id=link("opening_set", "Set", uses=_PICKED | Use.FORM),
    account_id=link("account", "Account", uses=_PICKED | Use.FORM),
    debit=quantity("Debit", uses=_SHOWN | Use.FORM),
    credit=quantity("Credit", uses=_SHOWN | Use.FORM),
)

existing(
    YearClose,
    _run_kind(
        "year_close",
        "Year closing",
        "accounting.year.close",
        "status",
        _run_steps("accounting.year.close"),
    ),
    forms=True,
    private=("booked_at",),
    fiscal_year_id=link("fiscal_year", "Year", uses=_PICKED | Use.FORM),
    status=choice("Status", RunStatus, uses=_PICKED),
)

existing(
    Revaluation,
    _run_kind(
        "revaluation",
        "Revaluation",
        "accounting.revaluation.run",
        "as_of",
        _run_steps("accounting.revaluation.run"),
        needs=(
            must("revaluation_rate.revaluation_id", at="book", checked_in_code=True),
        ),
    ),
    forms=True,
    as_of=day("Month end", uses=_PICKED | Use.FORM),
    status=choice("Status", RunStatus, uses=_PICKED),
)

existing(
    RevaluationRate,
    _run_kind(
        "revaluation_rate",
        "Closing rate",
        "accounting.revaluation.run",
        "currency_code",
        none("its revaluation's"),
    ),
    forms=True,
    revaluation_id=link("revaluation", "Revaluation", uses=_PICKED | Use.FORM),
    currency_code=currency("Currency", uses=_SHOWN | Use.FORM),
    rate=quantity("Rate", uses=_SHOWN),
)

existing(
    AccountingDimension,
    declare_kind(
        "dimension",
        "Dimension",
        read="accounting.dimension.read",
        change="accounting.dimension.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="is_active",
    ),
    forms=True,
    code=text("Code", 40, uses=_FOUND | Use.FORM),
    name=text("Name", 160, uses=_FOUND | Use.FORM),
    description=text("Description", uses=_PAGE | Use.FORM),
    record_kind=text("Follows", 120, uses=_SHOWN | Use.FORM),
    is_active=flag("Active", True, uses=_PICKED),
)

existing(
    AccountingDimensionValue,
    declare_kind(
        "dimension_value",
        "Dimension value",
        read="accounting.dimension_value.read",
        change="accounting.dimension.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="is_active",
        same_record=("dimension_id", "code"),
    ),
    forms=True,
    private=("record_id", "parent_id"),
    dimension_id=link("dimension", "Dimension", uses=_PICKED | Use.FORM),
    code=text("Code", 80, uses=_FOUND | Use.FORM),
    name=text("Name", 200, uses=_FOUND | Use.FORM),
    is_active=flag("Active", True, uses=_PICKED),
)

existing(
    StatementLayout,
    declare_kind(
        "statement_layout",
        "Statement layout",
        read="accounting.statement_layout.read",
        change="accounting.statement_layout.change",
        lifecycle=none("a shape"),
        ends=kept("Its lines are ended one by one; the layout stays."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    ),
    forms=True,
    code=text("Code", 40, uses=_FOUND | Use.FORM),
    name=text("Name", 160, uses=_FOUND | Use.FORM),
    basis=choice("Counts", StatementBasis, uses=_SHOWN | Use.FORM),
    pack=text("Read together with", 60, uses=_PICKED | Use.FORM),
    by_month=flag("Month by month", False, uses=_SHOWN | Use.FORM),
)

existing(
    StatementLayoutLine,
    declare_kind(
        "statement_line",
        "Statement layout line",
        read="accounting.statement_line.read",
        change="accounting.statement_layout.change",
        lifecycle=none("its layout's"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        ends="is_active",
    ),
    forms=True,
    layout_id=link("statement_layout", "Layout", uses=_PICKED | Use.FORM),
    position=whole("Order", uses=_SHOWN | Use.FORM),
    label=text("Label", 160, uses=_FOUND | Use.FORM),
    from_code=text("From account", 40, uses=_SHOWN | Use.FORM),
    to_code=text("To account", 40, uses=_SHOWN | Use.FORM),
    reverse_sign=flag("Show the other way round", False, uses=_SHOWN | Use.FORM),
    ratio_of=whole("Percentage of the line at order", uses=_SHOWN | Use.FORM),
    ratio_over=whole("Out of the line at order", uses=_SHOWN | Use.FORM),
    is_active=flag("Shown", True, uses=_PICKED | Use.FORM),
)

existing(
    Budget,
    declare_kind(
        "budget",
        "Budget",
        read="accounting.budget.read",
        change="accounting.budget.change",
        lifecycle=none("a figure"),
        ends="removed",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="amount",
    ),
    forms=True,
    fiscal_year_id=link("fiscal_year", "Year", uses=_PICKED | Use.CREATE),
    account_id=link("account", "Account", uses=_PICKED | Use.CREATE),
    dimension_value_id=link("dimension_value", "Department", uses=_PICKED | Use.CREATE),
    amount=quantity("Amount", uses=_SHOWN | Use.FORM),
    removed=flag("Removed", False, uses=_PICKED),
)

_APPROVED = "What was approved that day."

existing(
    BudgetApproval,
    declare_kind(
        "budget_approval",
        "Approved budget",
        read="accounting.budget.read",
        change="accounting.budget.approve",
        lifecycle=none("written when a budget is approved"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="version",
        fixed=_APPROVED,
        ends=kept("The proof of what was approved; a later approval takes its place."),
    ),
    private=("approved_by",),
    fiscal_year_id=link("fiscal_year", "Year", uses=_PICKED),
    version=whole("Version", uses=_SHOWN),
    approved_at=moment("Approved at", uses=_PICKED),
    counts_from=day("Counts from", uses=_SHOWN),
    set_back=flag("Set back", False, uses=_SHOWN),
)

existing(
    BudgetFigure,
    declare_kind(
        "budget_figure",
        "Approved figure",
        read="accounting.budget.read",
        change="accounting.budget.approve",
        lifecycle=none("its approval's"),
        sees=THROUGH_PARENT,
        parent="approval_id",
        numbered=True,
        line="line",
        title="amount",
        fixed=_APPROVED,
        ends=kept("Part of what was approved."),
    ),
    approval_id=link("budget_approval", "Approved budget", uses=_SHOWN),
    line=whole("Line", uses=_SHOWN),
    account_id=link("account", "Account", uses=_PICKED),
    dimension_value_id=link("dimension_value", "Department", uses=_PICKED),
    amount=quantity("Amount", uses=_SHOWN),
)

existing(
    MonthLeftOpen,
    declare_kind(
        "month_left_open",
        "Left open at closing",
        plural="Left open at closing",
        read="accounting.fiscal_year.read",
        change="accounting.period.change",
        lifecycle=none("written when a month closes"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="what",
        row_right="read_right",
        fixed="What was open as the month closed.",
        ends=kept("What was open as the month closed."),
        made_by=("accounting.fiscal_period.close",),
    ),
    period_id=link("fiscal_period", "Month", uses=_SHOWN),
    what=text("What", 120, uses=_PICKED),
    item=text("Which", 400, uses=_FOUND),
    closed_at=moment("Closed at", uses=_PICKED),
)

existing(
    MonthCheckAsked,
    declare_kind(
        "month_check_asked",
        "Check asked at month end",
        plural="Checks asked at month end",
        read="accounting.fiscal_year.read",
        change="accounting.period.close",
        lifecycle=none("kept as asked"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        fixed="Written by the months themselves.",
        ends=kept("A check no longer asked is marked stopped, with who and why."),
        made_by=("accounting.fiscal_period.close", "accounting.open_months"),
    ),
    private=("stopped_by",),
    code=text("Code", 80, uses=_PAGE),
    label=text("Check", 120, uses=_FOUND),
    level=text("At close", 8, uses=_SHOWN),
    asked_by=text("Asked by", 80, uses=_SHOWN),
    set_by=text("Set by", 200, uses=_SHOWN),
    asked_at=moment("First asked", uses=_PICKED),
    stopped_at=moment("Stopped asking", uses=_PICKED),
    stop_reason=text("Why stopped", 400, uses=_PAGE),
)

existing(
    JournalRepeat,
    declare_kind(
        "journal_repeat",
        "Repeating entry",
        plural="Repeating entries",
        read="accounting.journal_repeat.read",
        change="accounting.journal_repeat.change",
        lifecycle=none("running or stopped"),
        ends="stopped",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
    ),
    journal_id=link("journal", "Journal", uses=_SHOWN),
    title=text("Number", 50, uses=_FOUND),
    every=text("Every", 10, uses=_PICKED),
    next_on=day("Next on", uses=_PICKED),
    until_on=day("Until", uses=_SHOWN),
    made=whole("Drafts made", uses=_SHOWN),
    stopped=flag("Stopped", False, uses=_PICKED),
)

TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


def metadata_table(name: str) -> sa.Table:
    return Base.metadata.tables[f"{SCHEMA}.{name}"]


# who reads and writes the tables that are no record (stage 12.6)
table_words.say(
    AccountChange,
    written_by=("dotmac_accounting.service:_record_account_change",),
    shown=False,
)
table_words.say(
    JournalLineDimension,
    written_by=(
        "accounting.booking.book_again",
        "accounting.booking.book_again_by_itself",
        "accounting.booking.take_out",
        "accounting.booking.book_restored",
        "accounting.journal.make",
        "accounting.journal.post",
        "accounting.journal.reverse",
        "accounting.kept.book",
        "accounting.kept.reverse",
        "accounting.opening_set.book",
        "accounting.opening_set.reverse",
        "accounting.revaluation.book",
        "accounting.revaluation.reverse",
        "accounting.total.book",
        "accounting.year_close.book",
        "accounting.year_close.reverse",
        "dotmac_accounting.service:create_journal",
        "dotmac_accounting.service:reverse_journal",
        "dotmac_accounting.repeats:_draft",
    ),
    shown=False,
)
table_words.say(
    MonthFileReplacement,
    read=("accounting.fiscal_year.read",),
    written_by=("dotmac_accounting.month_signing:replaced",),
    sees=table_words.STAFF,
)
table_words.say(
    MonthSignature,
    read=("accounting.fiscal_year.read",),
    written_by=("dotmac_accounting.month_signing:sign",),
    sees=table_words.STAFF,
)
table_words.say(
    PeriodEvent,
    written_by=(
        "accounting.booking.book_again",
        "accounting.booking.book_again_by_itself",
        "accounting.booking.take_out",
        "accounting.booking.book_restored",
        "accounting.fiscal_period.ask_close",
        "accounting.fiscal_period.ask_lock",
        "accounting.fiscal_period.ask_reopen",
        "accounting.fiscal_period.close",
        "accounting.fiscal_period.lock",
        "accounting.fiscal_period.open",
        "accounting.fiscal_period.reopen",
        "accounting.journal.post",
        "accounting.journal.reverse",
        "accounting.journal.void",
        "accounting.kept.book",
        "accounting.kept.reverse",
        "accounting.opening_set.book",
        "accounting.opening_set.reverse",
        "accounting.revaluation.book",
        "accounting.revaluation.reverse",
        "accounting.total.book",
        "accounting.year_close.book",
        "accounting.year_close.reverse",
        "dotmac_accounting.service:_event",
        "dotmac_accounting.service:void_draft_journal",
    ),
    shown=False,
)
table_words.say(
    PostedLedgerDimension,
    read=("accounting.report.read", "accounting.budget.read"),
    written_by=(
        "accounting.booking.book_again",
        "accounting.booking.book_again_by_itself",
        "accounting.booking.take_out",
        "accounting.booking.book_restored",
        "accounting.journal.post",
        "accounting.journal.reverse",
        "accounting.kept.book",
        "accounting.kept.reverse",
        "accounting.opening_set.book",
        "accounting.opening_set.reverse",
        "accounting.revaluation.book",
        "accounting.revaluation.reverse",
        "accounting.total.book",
        "accounting.year_close.book",
        "accounting.year_close.reverse",
        "dotmac_accounting.service:_append_ledger",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    PostedLedgerLine,
    read=(
        "accounting.report.read",
        "accounting.budget.read",
        "accounting.exception.read",
    ),
    written_by=(
        "accounting.booking.book_again",
        "accounting.booking.book_again_by_itself",
        "accounting.booking.take_out",
        "accounting.booking.book_restored",
        "accounting.journal.post",
        "accounting.journal.reverse",
        "accounting.kept.book",
        "accounting.kept.reverse",
        "accounting.opening_set.book",
        "accounting.opening_set.reverse",
        "accounting.revaluation.book",
        "accounting.revaluation.reverse",
        "accounting.total.book",
        "accounting.year_close.book",
        "accounting.year_close.reverse",
        "dotmac_accounting.service:_append_ledger",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    PostingIntakeRow,
    read=("accounting.report.read", "accounting.exception.read"),
    # D-792: kept and still read; nothing fills or changes it
    written_by=(table_words.NOTHING,),
    sees=table_words.STAFF,
)
#: The commands that book a document, beside the ledger other modules book by.
_BOOK_A_DOCUMENT = (
    "accounting.total.book",
    "accounting.kept.book",
    "accounting.booking.book_again",
    "accounting.booking.book_again_by_itself",
    "accounting.booking.book_restored",
)
table_words.say(
    UnsettledPayment,
    read=("accounting.exception.read",),
    written_by=("dotmac_accounting.ledger:_note_unsettled", *_BOOK_A_DOCUMENT),
    sees=table_words.STAFF,
)
# A payment that took the opening balance's rate from a person's word "in the
# opening balance". Booking the payment writes it, it is added and never
# changed or removed, and only the books read it, to make the currency
# difference again.
table_words.say(
    OpeningUse,
    written_by=("dotmac_accounting.ledger:_exchange_difference", *_BOOK_A_DOCUMENT),
    shown=False,
)

__all__ = [
    "ALL_MODELS",
    "TABLES",
    "Account",
    "AccountCategory",
    "AccountChange",
    "AccountingDimension",
    "AccountingDimensionValue",
    "Budget",
    "BudgetApproval",
    "BudgetFigure",
    "FiscalPeriod",
    "FiscalYear",
    "JournalEntry",
    "JournalLine",
    "JournalLineDimension",
    "MoneyCheckRun",
    "MoneyException",
    "OpeningLine",
    "OpeningSet",
    "PeriodEvent",
    "PostedLedgerDimension",
    "PostedLedgerLine",
    "PostingIntakeConflict",
    "PostingIntakeRow",
    "PostingIntakeWindow",
    "PostingOpeningSeal",
    "Revaluation",
    "RevaluationRate",
    "RunStatus",
    "StatementBasis",
    "StatementLayout",
    "StatementLayoutLine",
    "UnsettledPayment",
    "YearClose",
    "metadata_table",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AccountingDimensionValue,
        "record_id",
        reference(
            "Followed record",
            why=(
                "The record of another module this value follows, of the kind "
                "its dimension names; no database key."
            ),
        ),
    ),
    (
        FiscalPeriod,
        "reopen_token",
        reference(
            "Reopening",
            why=(
                "The mark of one reopening; a journal goes into the reopened month "
                "only when it carries this mark."
            ),
        ),
    ),
    (
        MonthFileReplacement,
        "file_id",
        reference(
            "File",
            why=(
                "The stored file of a signed month that was replaced; it carries a "
                "note of the replacement."
            ),
        ),
    ),
    (
        MonthFileReplacement,
        "by_file_id",
        reference("Replaced by", why="The stored file that took its place."),
    ),
    (
        MonthFileReplacement,
        "replaced_by_id",
        reference(
            "Replaced by whom",
            why="Who replaced the file, named in the note on the old one.",
        ),
    ),
    (
        MonthSignature,
        "signed_by_id",
        reference("Signed by", why="Who signed the month, named on its page."),
    ),
    (
        PostedLedgerDimension,
        "dimension_id",
        reference(
            "Dimension",
            why=(
                "A dimension of the books, copied onto the posted line, which "
                "keeps it whatever happens to the dimension."
            ),
        ),
    ),
    (
        PostedLedgerDimension,
        "dimension_value_id",
        reference(
            "Dimension value",
            why=(
                "A dimension value of the books, copied onto the posted line; totals "
                "and budgets are added up by it."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
