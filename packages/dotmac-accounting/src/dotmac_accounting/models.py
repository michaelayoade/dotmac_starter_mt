"""Tenant accounting persistence in the allocated ``mod_accounting`` schema."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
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
from sqlalchemy.orm import Mapped, mapped_column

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
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    dimension_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid())
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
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
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_document_kind",
            "source_document_id",
            "source_version",
            name="uq_journal_entries_source_identity",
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
            "total_debit >= 0 AND total_credit >= 0",
            name="ck_journal_entries_totals_nonnegative",
        ),
        CheckConstraint(
            "total_debit_functional >= 0 AND total_credit_functional >= 0",
            name="ck_journal_entries_functional_nonnegative",
        ),
        Index("ix_journal_entries_tenant_status", "tenant_id", "status"),
        Index("ix_journal_entries_tenant_period", "tenant_id", "fiscal_period_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    fiscal_period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[str] = mapped_column(String(50), nullable=False)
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
    posted_by: Mapped[str | None] = mapped_column(String(255))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reverses_journal_id: Mapped[UUID | None] = mapped_column(Uuid())
    reversal_journal_id: Mapped[UUID | None] = mapped_column(Uuid())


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
            ondelete="CASCADE",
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


ALL_MODELS = (
    AccountCategory,
    Account,
    FiscalYear,
    FiscalPeriod,
    AccountingDimension,
    AccountingDimensionValue,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    PostedLedgerLine,
    PostedLedgerDimension,
    PeriodEvent,
    AccountChange,
    PostingIntakeRow,
    PostingIntakeWindow,
    PostingOpeningSeal,
    PostingIntakeConflict,
)
TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


def metadata_table(name: str) -> sa.Table:
    return Base.metadata.tables[f"{SCHEMA}.{name}"]


__all__ = [
    "ALL_MODELS",
    "TABLES",
    "Account",
    "AccountCategory",
    "AccountChange",
    "AccountingDimension",
    "AccountingDimensionValue",
    "FiscalPeriod",
    "FiscalYear",
    "JournalEntry",
    "JournalLine",
    "JournalLineDimension",
    "PeriodEvent",
    "PostedLedgerDimension",
    "PostedLedgerLine",
    "PostingIntakeConflict",
    "PostingIntakeRow",
    "PostingIntakeWindow",
    "PostingOpeningSeal",
    "metadata_table",
]
