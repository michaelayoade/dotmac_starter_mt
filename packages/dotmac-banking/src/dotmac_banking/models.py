"""Tenant-scoped banking masters, observations and reconciliation evidence."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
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
    moment,
    must,
    none,
    quantity,
    reference,
    removed_only,
    reverse,
    secret,
    steps,
    text,
    whole,
)
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.money import currency as money_currency
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_secrets import Secret, SecretValue
from dotmac_kernel.suggestions import suggested
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("banking")
MONEY = Numeric(20, 6)


def _minor_units(context: Any) -> int:
    return money_currency(context.get_current_parameters()["currency_code"]).minor_units


_SHOWN = Use.LIST | Use.FORM | Use.FILE


class InstitutionStatus(enum.StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"


class AccountStatus(enum.StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CLOSED = "closed"


class AccountHolds(enum.StrEnum):
    """What the money on a bank account is: ours, or what we owe on a card.
    Fixed when the account is made. A debit or prepaid card holds our money."""

    OUR_MONEY = "our_money"
    OWED_ON_A_CARD = "owed_on_a_card"


class StatementStatus(enum.StrEnum):
    IMPORTED = "imported"
    RECONCILED = "reconciled"
    CLOSED = "closed"


class LineDirection(enum.StrEnum):
    CREDIT = "credit"
    DEBIT = "debit"


class MatchStatus(enum.StrEnum):
    ACCEPTED = "accepted"
    REVERSED = "reversed"


class ReconciliationStatus(enum.StrEnum):
    PREPARED = "prepared"
    APPROVED = "approved"
    REJECTED = "rejected"


class BankFileStatus(enum.StrEnum):
    #: Payments may still be left out; nothing can be taken to the bank.
    DRAFT = "draft"
    MADE = "made"


class BankFileLineStatus(enum.StrEnum):
    #: In the file; the bank may have it.
    WAITING = "waiting"
    PAID = "paid"
    NOT_PAID = "not_paid"
    #: The bank has not said; it is not paid again before somebody has looked.
    UNKNOWN = "unknown"
    #: Taken out before the file was finished; it stays ready to pay.
    LEFT_OUT = "left_out"


class TransferStatus(enum.StrEnum):
    RECORDED = "recorded"
    REVERSED = "reversed"


def _held(values: type[enum.StrEnum], length: int) -> Enum:
    """A status or choice kept as text, as the table already holds it."""
    return Enum(
        values,
        native_enum=False,
        values_callable=lambda cls: [item.value for item in cls],
        length=length,
    )


def _tenant_identity(table: str) -> tuple[UniqueConstraint, dict[str, str]]:
    return (
        UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        schema_table_args(SCHEMA),
    )


class BankInstitution(Base, TimestampMixin):
    __tablename__ = "bank_institutions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_institutions_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_bank_institutions_code"),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_bank_institutions_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    clearing_code: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(_held(InstitutionStatus, 20), nullable=False)


class BankAccount(Base, TimestampMixin):
    __tablename__ = "bank_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_accounts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_code", name="uq_bank_accounts_account_code"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "institution_id"],
            [
                f"{SCHEMA}.bank_institutions.tenant_id",
                f"{SCHEMA}.bank_institutions.id",
            ],
            ondelete="RESTRICT",
            name="fk_bank_accounts_institution",
        ),
        CheckConstraint(
            "status IN ('active','suspended','closed')",
            name="ck_bank_accounts_status",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_bank_accounts_minor_units"
        ),
        CheckConstraint(
            "NOT (is_private AND shown_on_invoices)",
            name="ck_bank_accounts_private_not_shown",
        ),
        CheckConstraint(
            "holds IN ('our_money','owed_on_a_card')",
            name="ck_bank_accounts_holds",
        ),
        CheckConstraint(
            "NOT (holds = 'owed_on_a_card' AND shown_on_invoices)",
            name="ck_bank_accounts_card_not_shown",
        ),
        Index("ix_bank_accounts_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    institution_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_code: Mapped[str] = mapped_column(String(60), nullable=False)
    account_name: Mapped[str] = mapped_column(String(200), nullable=False)
    #: The full number, sealed. Unique per bank and currency: ``accounts`` asks.
    number_secret_sealed: Mapped[SecretValue | None] = mapped_column(
        Secret(), nullable=True
    )
    number_end: Mapped[str | None] = mapped_column(String(4))
    number_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    account_type_code: Mapped[str] = mapped_column(String(60), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    #: Taken from the currency; no form asks it.
    minor_units: Mapped[int] = mapped_column(
        Integer, nullable=False, default=_minor_units
    )
    cash_account_ref: Mapped[str | None] = mapped_column(String(240))
    holds: Mapped[str] = mapped_column(
        _held(AccountHolds, 20),
        nullable=False,
        default=AccountHolds.OUR_MONEY,
        server_default=AccountHolds.OUR_MONEY.value,
    )
    status: Mapped[str] = mapped_column(
        _held(AccountStatus, 20), nullable=False, default="active"
    )
    #: Its statement lines are seen only with the private right.
    is_private: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: Customers may transfer to it: set only by its action
    #: (``customer_accounts``), with the words as a customer reads them.
    shown_on_invoices: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    printed_account_name: Mapped[str | None] = mapped_column(String(200))
    printed_bank_name: Mapped[str | None] = mapped_column(String(200))
    printed_routing_code: Mapped[str | None] = mapped_column(String(40))
    #: The day a person compared the account with the bank up to: asked only
    #: after a restore (``bankfile``).
    compared_until: Mapped[date | None] = mapped_column(Date)
    #: When that was said: a word that was said before a restore lies in the
    #: backup and opens nothing.
    compared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BankStatement(Base):
    __tablename__ = "bank_statements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_statements_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_id", "statement_ref", name="uq_bank_statements_ref"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "source_version",
            name="uq_bank_statements_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_statements_account",
        ),
        CheckConstraint("period_end >= period_start", name="ck_bank_statements_period"),
        CheckConstraint(
            "status IN ('imported','reconciled','closed')",
            name="ck_bank_statements_status",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_bank_statements_minor_units"
        ),
        CheckConstraint(
            "total_credits >= 0 AND total_debits >= 0 AND total_lines >= 0 AND "
            "matched_lines >= 0 AND matched_lines <= total_lines",
            name="ck_bank_statements_totals",
        ),
        Index("ix_bank_statements_period", "tenant_id", "account_id", "period_end"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    statement_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    opening_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    closing_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    total_credits: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_debits: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(_held(StatementStatus, 20), nullable=False)
    total_lines: Mapped[int] = mapped_column(Integer, nullable=False)
    matched_lines: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    imported_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    lines: Mapped[list[BankStatementLine]] = relationship(
        back_populates="statement",
        cascade="all, delete-orphan",
        order_by="BankStatementLine.line_number",
    )


class BankStatementLine(Base):
    __tablename__ = "bank_statement_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_bank_statement_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "statement_id", "line_number", name="uq_statement_line_no"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "statement_id"],
            [f"{SCHEMA}.bank_statements.tenant_id", f"{SCHEMA}.bank_statements.id"],
            ondelete="CASCADE",
            name="fk_statement_lines_statement",
        ),
        CheckConstraint(
            "direction IN ('credit','debit')", name="ck_statement_lines_direction"
        ),
        CheckConstraint("amount > 0", name="ck_statement_lines_amount"),
        Index("ix_statement_lines_date", "tenant_id", "transaction_date"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    statement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date | None] = mapped_column(Date)
    direction: Mapped[str] = mapped_column(_held(LineDirection, 12), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    external_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(200))
    counterparty: Mapped[str | None] = mapped_column(String(240))
    bank_transaction_code: Mapped[str | None] = mapped_column(String(80))
    is_matched: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: "" , "doubtful" (perhaps the same money twice), "confirmed" (it is not)
    #: or "double" (it is: the line ``same_as_id`` names counts for both).
    check_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="", server_default=""
    )
    same_as_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The money a person said this line is not: never suggested for it again,
    #: until "offer them again".
    turned_down: Mapped[list | None] = mapped_column(JSON)
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    statement: Mapped[BankStatement] = relationship(back_populates="lines")


@audited()
class CashAccountObservation(Base):
    __tablename__ = "cash_account_observations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_cash_account_observations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "source_version",
            name="uq_cash_observations_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_cash_observations_account",
        ),
        CheckConstraint(
            "direction IN ('credit','debit')", name="ck_cash_observations_direction"
        ),
        CheckConstraint("amount > 0", name="ck_cash_observations_amount"),
        CheckConstraint(
            "status IN ('standing','withdrawn')", name="ck_cash_observations_status"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_cash_observations_minor_units"
        ),
        Index("ix_cash_observations_date", "tenant_id", "account_id", "effective_on"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    effective_on: Mapped[date] = mapped_column(Date, nullable=False)
    direction: Mapped[str] = mapped_column(String(12), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(200))
    counterparty_ref: Mapped[str | None] = mapped_column(String(240))
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: ``withdrawn``: the money never came or went; it counts nowhere.
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="standing", server_default="standing"
    )


class MatchPolicy(Base, TimestampMixin):
    __tablename__ = "match_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_match_policies_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_match_policies_code"),
        CheckConstraint("amount_tolerance >= 0", name="ck_match_policy_tolerance"),
        CheckConstraint("date_window_days >= 0", name="ck_match_policy_window"),
        CheckConstraint(
            "reference_match_mode IN ('none','contains','exact')",
            name="ck_match_policy_reference_mode",
        ),
        CheckConstraint(
            "direction IS NULL OR direction IN ('credit','debit')",
            name="ck_match_policy_direction",
        ),
        CheckConstraint(
            "amount_weight >= 0 AND date_weight >= 0 AND reference_weight >= 0 "
            "AND amount_weight + date_weight + reference_weight = 100",
            name="ck_match_policy_weights",
        ),
        CheckConstraint(
            "minimum_confidence BETWEEN 0 AND 100",
            name="ck_match_policy_confidence",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    amount_tolerance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    date_window_days: Mapped[int] = mapped_column(Integer, nullable=False)
    reference_match_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_weight: Mapped[int] = mapped_column(Integer, nullable=False)
    date_weight: Mapped[int] = mapped_column(Integer, nullable=False)
    reference_weight: Mapped[int] = mapped_column(Integer, nullable=False)
    minimum_confidence: Mapped[int] = mapped_column(Integer, nullable=False)
    direction: Mapped[str | None] = mapped_column(String(12))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class MatchDecision(Base):
    __tablename__ = "match_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_match_decisions_tenant_id_id"),
        #: One live match per line; an undone one no longer blocks the next.
        Index(
            "uq_match_decisions_live_line",
            "tenant_id",
            "statement_line_id",
            unique=True,
            postgresql_where=sql_text("status = 'accepted'"),
            sqlite_where=sql_text("status = 'accepted'"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "statement_line_id"],
            [
                f"{SCHEMA}.bank_statement_lines.tenant_id",
                f"{SCHEMA}.bank_statement_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_match_decisions_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.match_policies.tenant_id", f"{SCHEMA}.match_policies.id"],
            ondelete="RESTRICT",
            name="fk_match_decisions_policy",
        ),
        CheckConstraint(
            "status IN ('accepted','reversed')", name="ck_match_decisions_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    statement_line_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_id: Mapped[UUID | None] = mapped_column(Uuid())
    status: Mapped[str] = mapped_column(_held(MatchStatus, 20), nullable=False)
    decided_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Loaded and recorded where the database takes them away with it.
    allocations: Mapped[list[MatchAllocation]] = relationship(cascade="all, delete")
    #: What was matched, as one value, so the same request is known again.
    content_ref: Mapped[str] = mapped_column(
        String(80), nullable=False, default="", server_default=""
    )
    reversed_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reversal_reason: Mapped[str | None] = mapped_column(String(500))


@audited()
class MatchAllocation(Base):
    __tablename__ = "match_allocations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_match_allocations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "decision_id",
            "observation_id",
            name="uq_match_allocations_pair",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "decision_id"],
            [f"{SCHEMA}.match_decisions.tenant_id", f"{SCHEMA}.match_decisions.id"],
            ondelete="CASCADE",
            name="fk_match_allocations_decision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "observation_id"],
            [
                f"{SCHEMA}.cash_account_observations.tenant_id",
                f"{SCHEMA}.cash_account_observations.id",
            ],
            ondelete="RESTRICT",
            name="fk_match_allocations_observation",
        ),
        CheckConstraint("amount > 0", name="ck_match_allocations_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    decision_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    observation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class Reconciliation(Base):
    __tablename__ = "reconciliations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reconciliations_tenant_id_id"),
        #: One that stands per statement; a refused one stays as history.
        Index(
            "uq_reconciliations_statement",
            "tenant_id",
            "statement_id",
            unique=True,
            postgresql_where=sql_text("status <> 'rejected'"),
            sqlite_where=sql_text("status <> 'rejected'"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "statement_id"],
            [f"{SCHEMA}.bank_statements.tenant_id", f"{SCHEMA}.bank_statements.id"],
            ondelete="RESTRICT",
            name="fk_reconciliations_statement",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_reconciliations_account",
        ),
        CheckConstraint(
            "status IN ('prepared','approved','rejected')",
            name="ck_reconciliations_status",
        ),
        CheckConstraint(
            "total_lines >= 0 AND matched_lines >= 0 AND matched_lines <= total_lines",
            name="ck_reconciliations_counts",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    statement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    status: Mapped[str] = mapped_column(_held(ReconciliationStatus, 20), nullable=False)
    #: The account and the statement's last day; the first day of the chain.
    account_id: Mapped[UUID | None] = mapped_column(Uuid())
    as_of: Mapped[date | None] = mapped_column(Date)
    chain_start: Mapped[date | None] = mapped_column(Date)
    cash_opening_balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    cash_closing_balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    statement_closing_balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    difference: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_lines: Mapped[int] = mapped_column(Integer, nullable=False)
    matched_lines: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    prepared_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    prepared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The approved one this was opened from.
    previous_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: What the bank has and we don't, and the other way round, as approved.
    left_over: Mapped[list | None] = mapped_column(JSON)
    refused_reason: Mapped[str | None] = mapped_column(String(500))


class BankTransfer(Base, TimestampMixin):
    """Money moved between two accounts of our own. Whether it is in the books
    is a second fact, asked of the ledger."""

    __tablename__ = "bank_transfers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_transfers_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "from_account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_transfers_from_account_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "to_account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_transfers_to_account_id",
        ),
        CheckConstraint("amount > 0", name="ck_bank_transfers_amount"),
        CheckConstraint(
            "from_account_id <> to_account_id", name="ck_bank_transfers_accounts"
        ),
        CheckConstraint("rate IS NULL OR rate > 0", name="ck_bank_transfers_rate"),
        #: A reversed transfer no longer blocks its reference.
        Index(
            "uq_bank_transfers_live_ref",
            "tenant_id",
            "reference",
            unique=True,
            postgresql_where=sql_text("status = 'recorded'"),
            sqlite_where=sql_text("status = 'recorded'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    from_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    to_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The one date of the transfer: in matching, reconciliation and the books.
    on: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    #: Company currency per unit, for accounts in another currency.
    rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    status: Mapped[str] = mapped_column(_held(TransferStatus, 20), nullable=False)
    recorded_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reversed_on: Mapped[date | None] = mapped_column(Date)


class PayeeType(enum.StrEnum):
    VENDOR = "vendor"
    CUSTOMER = "customer"
    EMPLOYEE = "employee"
    BANK = "bank"
    TAX = "tax"
    UTILITY = "utility"
    OTHER = "other"


class Payee(Record):
    """Whom money is paid to or comes from. Switched off, never deleted."""

    __tablename__ = "payees"
    __kind__ = kind(
        "payee",
        "Payee",
        no_own_fields="who money is paid to and how it is booked",
        read="banking.payee.read",
        change="banking.payee.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
        a_party=True,
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_payees_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 200, uses=_SHOWN | Use.SEARCH)
    payee_type: Mapped[PayeeType] = choice(
        "Type", PayeeType, default=PayeeType.OTHER, uses=_SHOWN | Use.FILTER
    )
    #: Words to recognise it by in a statement line, separated by ``|``.
    name_patterns: Mapped[str | None] = text("Words to recognise", uses=Use.FORM)
    notes: Mapped[str | None] = text("Notes", uses=Use.FORM)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True)
    match_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_matched_at: Mapped[datetime | None] = moment(
        "Last matched", uses=Use.LIST | Use.FILE
    )


class BookingRule(Record):
    """Words in a bank line, and the ledger account such money is booked to."""

    __tablename__ = "booking_rules"
    __kind__ = kind(
        "booking_rule",
        "Booking rule",
        no_own_fields="who money is paid to and how it is booked",
        read="banking.booking_rule.read",
        change="banking.booking_rule.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_booking_rules_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 200, uses=_SHOWN | Use.SEARCH)
    #: Words looked for in a line, separated by ``|``.
    words: Mapped[str] = text("Words in the line", uses=_SHOWN)
    direction: Mapped[LineDirection | None] = choice(
        "In or out", LineDirection, uses=_SHOWN | Use.FILTER
    )
    ledger_account_ref: Mapped[str] = text("Ledger account", 240, uses=_SHOWN)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True)


_SIGN = "banking.reconciliation.approve"


def _by(
    code: str, label: str, right: str, start: tuple[str, ...], to: str, **more: Any
) -> Action:
    return action(code, label, right=right, from_states=start, to=to, **more)


def _layouts(ctx: Any, record_id: UUID) -> Any:
    from dotmac_banking.takes import layout_choices

    return layout_choices(ctx, record_id)


def _unconfirmed(ctx: Any, record_id: UUID) -> Any:
    from dotmac_banking.bankfile import unconfirmed_choices

    return unconfirmed_choices(ctx, record_id)


#: Held by nobody until given.
CONFIRM_BY_HAND = "banking.account.confirm_by_hand"


# ── The definitions of the tables above ──────────────────────────────────────


class ConfirmationStatus(enum.StrEnum):
    STANDING = "standing"
    WITHDRAWN = "withdrawn"


existing(
    BankInstitution,
    kind(
        "bank_institution",
        "Bank",
        read="banking.bank.read",
        change="banking.bank.change",
        lifecycle=steps(
            "status",
            start="active",
            actions=(
                lets_go(
                    _by(
                        "retire",
                        "Retire",
                        "banking.bank.change",
                        ("active",),
                        "retired",
                        undone_by="use_again",
                    )
                ),
                _by(
                    "use_again",
                    "Use again",
                    "banking.bank.change",
                    ("retired",),
                    "active",
                    undone_by="retire",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("Accounts name it."),
    ),
    forms=True,
    code=text("Code", 60, uses=_SHOWN | Use.SEARCH, fixed=True),
    name=text("Name", 200, uses=_SHOWN | Use.SEARCH),
    country_code=text("Country", 2, uses=_SHOWN | Use.FILTER),
    clearing_code=text("Clearing number", 40, uses=_SHOWN),
    status=choice("Status", InstitutionStatus, uses=_SHOWN | Use.FILTER),
)

_ACCOUNT_RIGHT = "banking.account.change"

#: The full account number is in no list, export, API or history.
existing(
    BankAccount,
    kind(
        "bank_account",
        "Bank account",
        read="banking.account.read",
        change=_ACCOUNT_RIGHT,
        lifecycle=steps(
            "status",
            start="active",
            open={"account_name": ("suspended",)},
            actions=(
                lets_go(
                    _by(
                        "suspend",
                        "Suspend",
                        _ACCOUNT_RIGHT,
                        ("active",),
                        "suspended",
                        undone_by="use_again",
                    )
                ),
                _by(
                    "use_again",
                    "Use again",
                    _ACCOUNT_RIGHT,
                    ("suspended",),
                    "active",
                    undone_by="suspend",
                ),
                lets_go(
                    _by(
                        "close",
                        "Close",
                        _ACCOUNT_RIGHT,
                        ("active", "suspended"),
                        "closed",
                        reason=True,
                        undone_by=(
                            "can't be undone, because a closed account stays closed"
                        ),
                    )
                ),
                _by(
                    "bank_file",
                    "Make bank file",
                    "banking.bank_file.make",
                    ("active",),
                    "",
                    undone_by=("leaving its lines out, while the file is a draft"),
                ),
                _by(
                    "check_names",
                    "Check account names",
                    "banking.bank_file.make",
                    ("active",),
                    "",
                    undone_by=(
                        "can't be undone, because the bank has been asked and "
                        "its answer is kept"
                    ),
                ),
                _by(
                    "confirm_payee",
                    "Confirm a payee's account by hand",
                    CONFIRM_BY_HAND,
                    ("active",),
                    "",
                    reason=True,
                    ask={"payment": suggested("Payment", of=_unconfirmed)},
                    undone_by="can't be undone here; the confirmation is withdrawn",
                ),
                _by(
                    "make_private",
                    "Make private",
                    "banking.account.privacy",
                    ("active", "suspended", "closed"),
                    "",
                    undone_by="make_open",
                ),
                _by(
                    "make_open",
                    "No longer private",
                    "banking.account.privacy",
                    ("active", "suspended", "closed"),
                    "",
                    reason=True,
                    undone_by="make_private",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="account_name",
        ends=kept("Money and statements stand on it."),
    ),
    forms=True,
    institution_id=link("bank_institution", "Bank", uses=_SHOWN),
    account_code=text("Name on our lists", 60, uses=_SHOWN),
    account_name=text("Account name", 200, uses=_SHOWN | Use.SEARCH),
    account_type_code=text("Kind", 60, uses=_SHOWN | Use.FILTER),
    currency_code=currency("Currency", uses=_SHOWN | Use.FILTER),
    cash_account_ref=text("Ledger account", 240, uses=Use.FORM),
    holds=choice(
        "Holds",
        AccountHolds,
        uses=Use.LIST | Use.PAGE | Use.CREATE | Use.FILTER,
    ),
    status=choice("Status", AccountStatus, uses=_SHOWN | Use.FILTER),
    is_private=flag("Private lines", False, uses=Use.LIST | Use.PAGE),
    shown_on_invoices=flag(
        "Customers may transfer to this account", False, uses=Use.LIST | Use.PAGE
    ),
    printed_account_name=text("Account name customers read", 200, uses=Use.PAGE),
    printed_bank_name=text("Bank name customers read", 200, uses=Use.PAGE),
    printed_routing_code=text("Bank code customers read", 40, uses=Use.PAGE),
    number_secret_sealed=secret(
        "Account number",
        changed="number_changed_at",
        show="banking.account.show_number",
    ),
    number_end=text("Number ends in", 4, uses=Use.LIST | Use.FILE),
    number_changed_at=moment("Number changed", uses=Use.PAGE),
    compared_until=day("Compared with the bank up to", uses=Use.PAGE),
)

existing(
    BankStatement,
    kind(
        "bank_statement",
        "Bank statement",
        read="banking.statement.read",
        change="banking.statement.import",
        lifecycle=steps(
            "status",
            start="imported",
            actions=(
                _by(
                    "prepare",
                    "Prepare reconciliation",
                    "banking.reconciliation.prepare",
                    ("imported",),
                    "",
                    undone_by=("deleting the reconciliation before it is approved"),
                ),
                _by(
                    "book_by_rules",
                    "Book by rules",
                    "banking.statement.match",
                    ("imported", "reconciled"),
                    "",
                    undone_by=("undoing each match it made"),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="statement_ref",
        ends=kept("The bank's own evidence."),
        must=(must("closing_balance", at="prepare", checked_in_code=True),),
    ),
    account_id=link("bank_account", "Bank account"),
    statement_ref=text("Number", 160, uses=_SHOWN | Use.SEARCH),
    period_start=day("From", uses=_SHOWN),
    period_end=day("Until", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    opening_balance=amount("Opening balance", currency="currency_code", uses=_SHOWN),
    closing_balance=amount("Closing balance", currency="currency_code", uses=_SHOWN),
    total_credits=amount("Total in", currency="currency_code", uses=_SHOWN),
    total_debits=amount("Total out", currency="currency_code", uses=_SHOWN),
    status=choice("Status", StatementStatus, uses=_SHOWN | Use.FILTER),
    total_lines=whole("Lines", uses=_SHOWN),
    matched_lines=whole("Matched", uses=_SHOWN),
    source_ref=text("Came from", 240, uses=Use.FILE),
    imported_at=moment("Imported", uses=Use.LIST | Use.FILE),
)

existing(
    BankStatementLine,
    kind(
        "bank_statement_line",
        "Statement line",
        read="banking.statement_line.read",
        change="banking.statement.import",
        lifecycle=none("never changed; matched or not"),
        sees=THROUGH_PARENT,
        parent="statement_id",
        numbered=True,
        line="line_number",
        title="description",
        ends=kept("The bank's own evidence."),
    ),
    statement_id=link("bank_statement", "Statement", uses=_SHOWN),
    line_number=whole("Line", uses=_SHOWN),
    transaction_date=day("Date", uses=_SHOWN),
    value_date=day("Value date", uses=_SHOWN),
    direction=choice("In or out", LineDirection, uses=_SHOWN | Use.FILTER),
    amount=quantity("Amount", uses=_SHOWN),
    external_ref=text("Id at the bank", 200, uses=_SHOWN),
    description=text("Description", 500, uses=_SHOWN | Use.SEARCH),
    reference=text("Reference", 200, uses=_SHOWN | Use.SEARCH),
    counterparty=text("Other party", 240, uses=_SHOWN),
    bank_transaction_code=text("Bank's code", 80, uses=Use.FILE),
    check_state=text("Check", 20, uses=_SHOWN | Use.FILTER),
    matched_at=moment("Matched at", uses=Use.LIST),
)

existing(
    MatchDecision,
    kind(
        "bank_match",
        "Bank match",
        read="banking.match.read",
        change="banking.statement.match",
        lifecycle=steps(
            "status",
            start="accepted",
            actions=(
                lets_go(
                    _by(
                        "undo",
                        "Undo match",
                        "banking.statement.match",
                        ("accepted",),
                        "reversed",
                        reason=True,
                        undone_by=(
                            "can't be undone, "
                            "because the line is open again and matched anew"
                        ),
                    )
                ),
                #: A line booked by a rule: the booking goes back with it.
                reverse(
                    right="banking.match.take_back",
                    from_states=("accepted",),
                    to="reversed",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="status",
        ends=kept("The history of the books."),
    ),
    statement_line_id=link("bank_statement_line", "Statement line"),
    status=choice("Status", MatchStatus, uses=_SHOWN | Use.FILTER),
    decided_at=moment("Matched at", uses=Use.LIST | Use.FILE),
    reversed_at=moment("Undone at", uses=Use.LIST),
    reversal_reason=text("Why undone", 500, uses=Use.FILE),
)

existing(
    Reconciliation,
    kind(
        "bank_reconciliation",
        "Reconciliation",
        read="banking.reconciliation.read",
        change="banking.reconciliation.prepare",
        lifecycle=steps(
            "status",
            start="prepared",
            actions=(
                _by(
                    "approve",
                    "Approve",
                    _SIGN,
                    ("prepared",),
                    "approved",
                    undone_by="correct",
                ),
                lets_go(
                    _by(
                        "refuse",
                        "Refuse",
                        _SIGN,
                        ("prepared",),
                        "rejected",
                        reason=True,
                        undone_by="can't be undone, because a new one is prepared",
                    )
                ),
                _by(
                    "correct",
                    "Correct",
                    _SIGN,
                    ("approved",),
                    "rejected",
                    reason=True,
                    undone_by="can't be undone, because a new one is prepared",
                ),
                lets_go(
                    _by(
                        "delete",
                        "Delete",
                        "banking.reconciliation.prepare",
                        ("prepared", "rejected"),
                        "",
                        undone_by="can't be undone, because a new one is prepared",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="status",
        ends=removed_only("while it is not approved"),
    ),
    private=(
        "left_over",
        "previous_id",
        "chain_start",
        "prepared_by_id",
        "approved_by_id",
        "snapshot_ref",
    ),
    account_id=link("bank_account", "Bank account", uses=_SHOWN),
    statement_id=link("bank_statement", "Statement", uses=_SHOWN),
    status=choice("Status", ReconciliationStatus, uses=_SHOWN | Use.FILTER),
    as_of=day("As of", uses=_SHOWN),
    cash_opening_balance=quantity("Our opening", minimum=None, uses=_SHOWN),
    cash_closing_balance=quantity("Our closing", minimum=None, uses=_SHOWN),
    statement_closing_balance=quantity("Bank closing", minimum=None, uses=_SHOWN),
    difference=quantity("Difference", minimum=None, uses=_SHOWN),
    total_lines=whole("Lines", uses=Use.LIST),
    matched_lines=whole("Matched", uses=Use.LIST),
    prepared_at=moment("Prepared at", uses=Use.LIST | Use.FILE),
    approved_at=moment("Approved at", uses=Use.LIST | Use.FILE),
    refused_reason=text("Why refused or corrected", 500, uses=Use.FILE),
)


@audited()
class PaymentClaim(Base):
    """A payment taken once: by a line of a bank file, or by hand."""

    __tablename__ = "payment_claims"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_claims_tenant_id_id"),
        Index(
            "uq_payment_claims_live",
            "tenant_id",
            "source_kind",
            "source_id",
            unique=True,
            postgresql_where=sql_text("released_at IS NULL"),
            sqlite_where=sql_text("released_at IS NULL"),
        ),
        CheckConstraint("way IN ('file','hand')", name="ck_payment_claims_way"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    source_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    source_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    way: Mapped[str] = mapped_column(String(8), nullable=False)
    file_line_id: Mapped[UUID | None] = mapped_column(Uuid())
    reference: Mapped[str] = mapped_column(String(200), nullable=False)
    claimed_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    released_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(500))
    #: The note of this money at the bank (`paid_out`), once asked for.
    note_ref: Mapped[str | None] = mapped_column(String(200))


class AccountConfirmation(Base):
    """A payee's account a person confirmed by hand. See ``confirmations``."""

    __tablename__ = "account_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_account_confirmations_tenant_id_id"
        ),
        Index(
            "uq_account_confirmations_standing",
            "tenant_id",
            "number_fingerprint",
            unique=True,
            postgresql_where=sql_text("status = 'standing'"),
            sqlite_where=sql_text("status = 'standing'"),
        ),
        CheckConstraint(
            "status IN ('standing','withdrawn')",
            name="ck_account_confirmations_status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    number_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    #: What kind of payment it was confirmed for: a private one stays hidden.
    source_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    payee_name: Mapped[str] = mapped_column(String(200), nullable=False)
    bank_code: Mapped[str] = mapped_column(String(40), nullable=False)
    number_end: Mapped[str] = mapped_column(String(4), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    confirmed_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The name of who confirmed, as it was then.
    confirmed_by: Mapped[str] = mapped_column(String(200), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class BankFile(Base):
    """Payments taken together for the bank, made once."""

    __tablename__ = "bank_files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_files_tenant_id_id"),
        UniqueConstraint("tenant_id", "request_ref", name="uq_bank_files_request"),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.bank_accounts.tenant_id", f"{SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_files_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[BankFileStatus] = mapped_column(
        _held(BankFileStatus, 20), nullable=False
    )
    request_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    items_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    made_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BankFileTake(Base):
    """Who took a file to the bank, when, and why again."""

    __tablename__ = "bank_file_takes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_file_takes_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{SCHEMA}.bank_files.tenant_id", f"{SCHEMA}.bank_files.id"],
            ondelete="RESTRICT",
            name="fk_bank_file_takes_file",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    file_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    taken_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    layout_code: Mapped[str] = mapped_column(String(120), nullable=False)
    layout_version: Mapped[int] = mapped_column(Integer, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)


class BankFileLine(Base):
    """One payment as it was when the file was made."""

    __tablename__ = "bank_file_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_file_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "file_id", "line_number", name="uq_bank_file_lines_number"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{SCHEMA}.bank_files.tenant_id", f"{SCHEMA}.bank_files.id"],
            ondelete="RESTRICT",
            name="fk_bank_file_lines_file",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{SCHEMA}.account_confirmations.tenant_id",
                f"{SCHEMA}.account_confirmations.id",
            ],
            ondelete="RESTRICT",
            name="fk_bank_file_lines_confirmation",
        ),
        CheckConstraint(
            "status IN ('waiting','paid','not_paid','unknown','left_out')",
            name="ck_bank_file_lines_status",
        ),
        CheckConstraint("amount > 0", name="ck_bank_file_lines_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    file_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The person's word the line went in on, where the name was not checked.
    confirmation_id: Mapped[UUID | None] = mapped_column(Uuid())
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    source_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    payee_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    payee_name: Mapped[str] = mapped_column(String(200), nullable=False)
    bank_code: Mapped[str] = mapped_column(String(40), nullable=False)
    account_secret_sealed: Mapped[SecretValue] = mapped_column(Secret(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    reference: Mapped[str] = mapped_column(String(35), nullable=False)
    status: Mapped[BankFileLineStatus] = mapped_column(
        _held(BankFileLineStatus, 20), nullable=False
    )
    said_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    said_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_on: Mapped[date | None] = mapped_column(Date)
    bank_reference: Mapped[str | None] = mapped_column(String(200))
    reason: Mapped[str | None] = mapped_column(String(500))


existing(
    BankFile,
    kind(
        "bank_file",
        "Bank file",
        read="banking.bank_file.read",
        change="banking.bank_file.make",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                _by(
                    "finish",
                    "Finish the file",
                    "banking.bank_file.make",
                    ("draft",),
                    "made",
                    undone_by=("saying of each line that the bank didn't pay it"),
                ),
                action(
                    "paid_all",
                    "The bank paid this file",
                    right="banking.bank_file.confirm",
                    from_states=("made",),
                    ask={
                        "paid_on": day("Date paid"),
                        "reference": text("Reference", 200),
                    },
                    undone_by=(
                        "the paid record's own reversal: money back, or marked paid "
                        "by mistake"
                    ),
                ),
                action(
                    "take",
                    "Take the file",
                    right="banking.bank_file.make",
                    from_states=("made",),
                    ask={
                        "layout": suggested("Layout", of=_layouts),
                        "why_again": text("Why again (if taken before)", 500),
                        "accept_warnings": flag("Take it with its warnings", False),
                    },
                    optional=("why_again", "accept_warnings"),
                    undone_by="can't be undone, because the file has left the program",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="status",
        ends=kept("Evidence of what was paid."),
    ),
    private=("items_digest", "made_by_id", "request_ref"),
    account_id=link("bank_account", "Paid from", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    status=choice("Status", BankFileStatus, uses=Use.LIST),
    line_count=whole("Lines", uses=Use.LIST),
    total=quantity("Total", uses=_SHOWN),
    made_at=moment("Made at", uses=Use.LIST | Use.FILE),
)

existing(
    BankFileLine,
    kind(
        "bank_payment",
        "Bank payment",
        read="banking.bank_payment.read",
        change="banking.bank_file.confirm",
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                lets_go(
                    _by(
                        "leave_out",
                        "Leave out",
                        "banking.bank_file.make",
                        ("waiting",),
                        "left_out",
                        undone_by=(
                            "can't be undone, because another file may now pay it"
                        ),
                    )
                ),
                _by(
                    "paid",
                    "The bank paid it",
                    "banking.bank_file.confirm",
                    ("waiting", "unknown"),
                    "paid",
                    # not ``paid_on``/``reference``: the line's own columns
                    ask={
                        "day_paid": day("Date paid"),
                        "payment_reference": text("Reference", 200),
                    },
                    undone_by=(
                        "the paid record's own reversal: money back, or marked paid "
                        "by mistake"
                    ),
                ),
                _by(
                    "not_paid",
                    "The bank did not pay it",
                    "banking.bank_file.release",
                    ("waiting", "unknown"),
                    "not_paid",
                    reason=True,
                    undone_by=("can't be undone, because another file may now pay it"),
                ),
                _by(
                    "unknown",
                    "The bank has not said",
                    "banking.bank_file.confirm",
                    ("waiting",),
                    "unknown",
                    reason=True,
                    undone_by=("the bank's answer: paid, or not paid"),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="payee_name",
        ends=kept("Evidence of what was paid."),
        unrecorded=("bank_code",),
    ),
    private=(
        "source_kind",
        "source_id",
        "payee_ref",
        "said_by_id",
        "account_secret_sealed",
    ),
    file_id=link("bank_file", "File", uses=_SHOWN),
    confirmation_id=link("account_confirmation", "Confirmed by", uses=_SHOWN),
    line_number=whole("Line", uses=Use.LIST),
    payee_name=text("Paid to", 200, uses=_SHOWN),
    bank_code=text("Bank code", 40, uses=_SHOWN),
    amount=quantity("Amount", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    reference=text("Reference", 35, uses=_SHOWN),
    status=choice("Status", BankFileLineStatus, uses=_SHOWN | Use.FILTER),
    said_at=moment("Said at", uses=Use.LIST),
    paid_on=day("Paid on", uses=_SHOWN),
    bank_reference=text("Bank's reference", 200, uses=Use.FILE),
    reason=text("Why not paid", 500, uses=Use.FILE),
)


existing(
    AccountConfirmation,
    kind(
        "account_confirmation",
        "Account confirmed by hand",
        read="banking.account_confirmation.read",
        change=CONFIRM_BY_HAND,
        lifecycle=steps(
            "status",
            start="standing",
            actions=(
                action(
                    "withdraw",
                    "Withdraw",
                    right=CONFIRM_BY_HAND,
                    from_states=("standing",),
                    to="withdrawn",
                    reason=True,
                    undone_by="can't be undone; the account is confirmed again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        # a payment's line names it by who said so
        title="confirmed_by",
        ends=kept("Payments were made on it."),
        unrecorded=("bank_code", "number_end"),
    ),
    private=("source_kind", "confirmed_by_id", "number_fingerprint"),
    confirmed_by=text("Confirmed by", 200, uses=_SHOWN | Use.SEARCH),
    payee_name=text("Paid to", 200, uses=_SHOWN | Use.SEARCH),
    bank_code=text("Bank code", 40, uses=_SHOWN),
    number_end=text("Account ends", 4, uses=_SHOWN),
    reason=text("Why confirmed", 500, uses=_SHOWN),
    status=choice("Status", ConfirmationStatus, uses=_SHOWN | Use.FILTER),
    confirmed_at=moment("Confirmed at", uses=_SHOWN),
)


existing(
    BankTransfer,
    kind(
        "bank_transfer",
        "Transfer between accounts",
        read="banking.transfer.read",
        change="banking.transfer.change",
        lifecycle=steps(
            "status",
            start="recorded",
            actions=(
                reverse(
                    right="banking.transfer.reverse",
                    from_states=("recorded",),
                    to="reversed",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        ends=kept("Money moved."),
    ),
    forms=True,
    reference=text("Reference", 160, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    from_account_id=link("bank_account", "From", uses=Use.LIST | Use.CREATE),
    to_account_id=link("bank_account", "To", uses=Use.LIST | Use.CREATE),
    on=day("Date", uses=_SHOWN | Use.CREATE),
    currency_code=currency("Currency", uses=_SHOWN),
    amount=amount("Amount", currency="currency_code", uses=_SHOWN | Use.CREATE),
    status=choice("Status", TransferStatus, uses=_SHOWN | Use.FILTER),
    recorded_at=moment("Recorded at", uses=Use.LIST | Use.FILE),
    reversed_on=day("Reversed on", uses=Use.LIST),
    rate=quantity("Rate (another currency)", uses=Use.PAGE | Use.CREATE),
)

existing(
    CashAccountObservation,
    kind(
        "cash_observation",
        "Money noted",
        plural="Money seen elsewhere",
        read="banking.cash_observation.read",
        change="banking.cash_observation.change",
        lifecycle=none("standing or withdrawn"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="description",
        ends=kept("Money seen."),
        never_from_file=(
            "It states money that was seen: bank statements have their own import."
        ),
    ),
    forms=True,
    account_id=link("bank_account", "Account", uses=Use.LIST | Use.CREATE),
    effective_on=day("Date", uses=_SHOWN | Use.CREATE),
    direction=choice("Money", LineDirection, uses=_SHOWN | Use.CREATE),
    amount=amount("Amount", currency="currency_code", uses=_SHOWN | Use.CREATE),
    currency_code=currency("Currency", uses=_SHOWN),
    minor_units=whole("Decimals", uses=Use.PAGE),
    source_ref=text("Seen in", 240, uses=Use.LIST | Use.CREATE),
    evidence_ref=text("Evidence", 240, uses=Use.PAGE | Use.CREATE),
    description=text("Description", 500, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    reference=text("Reference", 200, uses=Use.LIST | Use.CREATE),
    counterparty_ref=text("Other party", 240, uses=Use.PAGE | Use.CREATE),
    source_version=text("Version", 100, uses=Use.PAGE),
    status=text("Status", 20, uses=_SHOWN | Use.FILTER),
    observed_at=moment("Noted at", uses=Use.PAGE),
)


TENANT_MODELS = (
    BankInstitution,
    BankAccount,
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchPolicy,
    MatchDecision,
    MatchAllocation,
    Reconciliation,
    Payee,
    BookingRule,
    BankTransfer,
    PaymentClaim,
    AccountConfirmation,
    BankFile,
    BankFileLine,
    BankFileTake,
)


TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)

# who reads and writes it (stage 12.6)
table_words.say(
    BankFileTake,
    read=("banking.bank_file.read",),
    written_by=("dotmac_banking.bankfile:take_bank_file",),
    sees=table_words.STAFF,
)

__all__ = [
    "BankFileTake",
    "BankFile",
    "BankFileLine",
    "BankFileLineStatus",
    "BankFileStatus",
    "PaymentClaim",
    "AccountStatus",
    "BankTransfer",
    "InstitutionStatus",
    "LineDirection",
    "MatchStatus",
    "StatementStatus",
    "TransferStatus",
    "BankAccount",
    "BankInstitution",
    "BankStatement",
    "BankStatementLine",
    "CashAccountObservation",
    "MatchAllocation",
    "MatchDecision",
    "MatchPolicy",
    "Payee",
    "PayeeType",
    "Reconciliation",
    "TENANT_MODELS",
    "TENANT_TABLES",
]
table_words.say(
    MatchAllocation,
    written_by=(
        "banking.match.accept",
        "banking.match.book",
    ),
    read=("accounting.exception.read",),
    sees=table_words.STAFF,
)


# what a merge and a retiring do with each column that may name a person
says(BankStatementLine.counterparty, ignored("words, not a person"))
says(CashAccountObservation.counterparty_ref, ignored("words, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AccountConfirmation,
        "confirmed_by_id",
        reference("Confirmed by", why="Who confirmed the account."),
    ),
    (
        BankFileLine,
        "source_id",
        reference(
            "Paid record",
            why=(
                "The record paid, of the kind the line names, in whichever "
                "module asks for the payment; no database key."
            ),
        ),
    ),
    (
        BankFileLine,
        "said_by_id",
        reference(
            "Said by",
            why=(
                "Who said what became of the line; a payment let go by that is let go "
                "in their name."
            ),
        ),
    ),
    (
        BankFileTake,
        "taken_by_id",
        reference("Taken by", why="Who took the file, listed with its takes."),
    ),
    (
        BankFile,
        "made_by_id",
        reference(
            "Made by", why="Who made the file; its payments are claimed in their name."
        ),
    ),
    (
        BankStatementLine,
        "same_as_id",
        reference(
            "Same as",
            why=(
                "The other statement line a person said is the same money; a line "
                "named here is not offered again."
            ),
        ),
    ),
    (
        BankStatement,
        "imported_by_id",
        reference(
            "Imported by",
            why=(
                "Who imported the statement; a job is written as a lasting id made of "
                "its name."
            ),
        ),
    ),
    (
        BankTransfer,
        "recorded_by_id",
        reference(
            "Recorded by",
            why=(
                "Who recorded the transfer; a job is written as a lasting id made of "
                "its name."
            ),
        ),
    ),
    (
        MatchDecision,
        "decided_by_id",
        reference(
            "Decided by",
            why=(
                "Who matched the line; a job is written as a lasting id made of its "
                "name."
            ),
        ),
    ),
    (
        MatchDecision,
        "reversed_by_id",
        reference(
            "Reversed by",
            why=(
                "Who reversed the match; a job is written as a lasting id made of its "
                "name."
            ),
        ),
    ),
    (
        PaymentClaim,
        "source_id",
        reference(
            "Paid record",
            why=(
                "The record paid, of the kind the claim names, in whichever "
                "module asks for the payment; no database key."
            ),
        ),
    ),
    (
        PaymentClaim,
        "file_line_id",
        reference(
            "Bank file line",
            why=("The line of a bank file that took the payment; no database " "key."),
        ),
    ),
    (
        PaymentClaim,
        "claimed_by_id",
        reference("Claimed by", why="Who took the payment to pay it."),
    ),
    (
        PaymentClaim,
        "released_by_id",
        reference(
            "Released by",
            why="Who released the payment, or said what became of its bank file line.",
        ),
    ),
    (
        Reconciliation,
        "prepared_by_id",
        reference(
            "Prepared by",
            why=(
                "Who prepared it; where a second person is asked for, they cannot "
                "approve it. A job is written as a lasting id made of its name."
            ),
        ),
    ),
    (
        Reconciliation,
        "approved_by_id",
        reference(
            "Approved by",
            why=(
                "Who approved the reconciliation; a job is written as a lasting id "
                "made of its name."
            ),
        ),
    ),
    (
        Reconciliation,
        "previous_id",
        reference(
            "Opened from",
            why=(
                "The approved reconciliation this one was opened from; approval is "
                "refused once it is no longer the last."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
