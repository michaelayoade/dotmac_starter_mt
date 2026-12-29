"""Tenant expense persistence in the allocated ``mod_expenses`` schema."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import other_work, table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import link as linked
from dotmac_kernel.doctype import reference
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.other_work import OtherWorkState
from dotmac_kernel.party_held import holds, says
from dotmac_kernel.record_secrets import Secret, SecretValue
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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_expenses.contracts import (
    ClaimLiabilityStatus,
    ClaimStatus,
    EvaluationResult,
    LimitAction,
    LimitPeriod,
    PolicyStatus,
    PolicyTarget,
    ReceiptVerificationStatus,
)

SCHEMA = module_schema("expenses")


def _enum(enum_type: type, name: str) -> sa.Enum:
    return sa.Enum(
        enum_type,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


class PaidBy(StrEnum):
    #: The person paid and is owed.
    PERSON = "person"
    #: A company card paid; nothing is owed to the person.
    COMPANY_CARD = "company_card"


class CardKind(StrEnum):
    PAY_LATER = "pay_later"
    DEBIT = "debit"
    PREPAID = "prepaid"


class CardStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"
    ENDED = "ended"


class CardLineState(StrEnum):
    TO_EXPLAIN = "to_explain"
    IN_CLAIM = "in_claim"
    PRIVATE = "private"
    MATCHED = "matched"
    DISPUTED = "disputed"
    DOUBLE = "double"
    REMOVED = "removed"


class CardLineDirection(StrEnum):
    OUT = "out"
    IN = "in"


class AdvanceKind(StrEnum):
    ADVANCE = "advance"
    #: Private spending on a company card: money owed back, never paid out.
    PRIVATE_CARD = "private_card"
    #: Paid in another application above what is approved here: owed back.
    PAID_TWICE = "paid_twice"


def _card_link(table: str, column: str, target: str) -> ForeignKeyConstraint:
    """Between card lines and what explains them, which name each other:
    checked at commit."""
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{target}.tenant_id", f"{SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
        deferrable=True,
        initially="DEFERRED",
        use_alter=True,
    )


class ExpenseCategory(Base, TimestampMixin):
    __tablename__ = "expense_categories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_categories_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_expense_categories_tenant_code"),
        CheckConstraint(
            "receipt_threshold IS NULL OR receipt_threshold >= 0",
            name="ck_expense_categories_receipt_threshold",
        ),
        CheckConstraint(
            "max_amount_per_line IS NULL OR max_amount_per_line > 0",
            name="ck_expense_categories_line_limit",
        ),
        CheckConstraint(
            "max_amount_per_claim IS NULL OR max_amount_per_claim > 0",
            name="ck_expense_categories_claim_limit",
        ),
        CheckConstraint(
            "over_limit IN ('refuse', 'warn') "
            "AND missing_receipt IN ('refuse', 'warn')",
            name="ck_expense_categories_beyond",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_receipt: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    receipt_threshold: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    max_amount_per_line: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    max_amount_per_claim: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    #: ``refuse`` or ``warn``: a warning is handed in with a reason on the line.
    #: The tax whose VAT on a receipt is deducted; none: it is cost.
    tax_code: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    tax_code_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    over_limit: Mapped[str] = mapped_column(
        String(8), nullable=False, default="refuse", server_default="refuse"
    )
    missing_receipt: Mapped[str] = mapped_column(
        String(8), nullable=False, default="refuse", server_default="refuse"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    #: The ledger account this category's cost goes to.
    expense_account_id: Mapped[UUID | None] = unguarded(
        "Expense account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )


class ExpensePolicy(Base, TimestampMixin):
    __tablename__ = "expense_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_policies_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "code",
            "version",
            name="uq_expense_policies_tenant_code_version",
        ),
        CheckConstraint("version > 0", name="ck_expense_policies_positive_version"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_expense_policies_effective_dates",
        ),
        Index(
            "ix_expense_policies_tenant_effective",
            "tenant_id",
            "status",
            "effective_from",
            "effective_to",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[PolicyStatus] = mapped_column(
        _enum(PolicyStatus, "expense_policy_status"),
        nullable=False,
        default=PolicyStatus.DRAFT,
        server_default=PolicyStatus.DRAFT.value,
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    rules: Mapped[list[ExpensePolicyRule]] = relationship(
        back_populates="policy",
        cascade="all, delete",
        order_by="ExpensePolicyRule.priority, ExpensePolicyRule.code",
    )


class ExpensePolicyRule(Base, TimestampMixin):
    __tablename__ = "expense_policy_rules"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_expense_policy_rules_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "policy_id",
            "code",
            name="uq_expense_policy_rules_policy_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.expense_policies.tenant_id", f"{SCHEMA}.expense_policies.id"],
            ondelete="CASCADE",
            name="fk_expense_policy_rules_policy",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [
                f"{SCHEMA}.expense_categories.tenant_id",
                f"{SCHEMA}.expense_categories.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_policy_rules_category",
        ),
        CheckConstraint(
            "limit_amount > 0", name="ck_expense_policy_rules_positive_limit"
        ),
        CheckConstraint("priority >= 0", name="ck_expense_policy_rules_priority"),
        Index(
            "ix_expense_policy_rules_tenant_policy",
            "tenant_id",
            "policy_id",
            "priority",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    policy_id: Mapped[UUID] = unguarded(
        "Policy",
        why="guarded by the database key to expense_policies, which is no record kind",
    )
    category_id: Mapped[UUID | None] = unguarded(
        "Category",
        why="guarded by the database key to expense_categories, which is no record "
        "kind",
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    target: Mapped[PolicyTarget] = mapped_column(
        _enum(PolicyTarget, "expense_policy_target"), nullable=False
    )
    period: Mapped[LimitPeriod] = mapped_column(
        _enum(LimitPeriod, "expense_limit_period"), nullable=False
    )
    action: Mapped[LimitAction] = mapped_column(
        _enum(LimitAction, "expense_limit_action"), nullable=False
    )
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    applicability_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)

    policy: Mapped[ExpensePolicy] = relationship(back_populates="rules")


class ExpenseClaim(Base, TimestampMixin):
    __tablename__ = "expense_claims"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_claims_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "reference", name="uq_expense_claims_tenant_reference"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claimant_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_expense_claims_claimant_party",
        ),
        CheckConstraint(
            "expense_period_end IS NULL OR expense_period_start IS NULL "
            "OR expense_period_end >= expense_period_start",
            name="ck_expense_claims_period_dates",
        ),
        CheckConstraint(
            "total_claimed_amount > 0 OR (total_claimed_amount = 0 "
            "AND status IN ('draft', 'cancelled'))",
            name="ck_expense_claims_positive_claimed",
        ),
        CheckConstraint(
            "total_approved_amount IS NULL OR total_approved_amount >= 0",
            name="ck_expense_claims_nonnegative_approved",
        ),
        Index(
            "ix_expense_claims_tenant_claimant",
            "tenant_id",
            "claimant_party_id",
            "status",
        ),
        Index("ix_expense_claims_tenant_date", "tenant_id", "claim_date", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(80), nullable=False)
    claimant_party_id: Mapped[UUID] = unguarded(
        "Claimant party",
        why="guarded by the database key to parties, which is no record kind",
    )
    #: The approval process run deciding this claim; no foreign key across
    #: module schemas (ADR-0024).
    approval_run_id: Mapped[UUID | None] = unguarded(
        "Approval run", why="a run of approvals"
    )
    purpose: Mapped[str] = mapped_column(String(500), nullable=False)
    claim_date: Mapped[date] = mapped_column(Date, nullable=False)
    expense_period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    expense_period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    paid_by: Mapped[str] = mapped_column(
        String(16), nullable=False, default="person", server_default="person"
    )
    #: The card manager who said what a card claim was for, when not its holder;
    #: they are no approver of it.
    explained_by_party_id: Mapped[UUID | None] = unguarded(
        "Explained by", why="a person, kept as it was"
    )
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    #: The company's currency for one unit, as first booked; none for its own.
    rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_claimed_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False
    )
    total_approved_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    status: Mapped[ClaimStatus] = mapped_column(
        _enum(ClaimStatus, "expense_claim_status"),
        nullable=False,
        default=ClaimStatus.DRAFT,
        server_default=ClaimStatus.DRAFT.value,
    )
    evaluation_batch_id: Mapped[UUID | None] = unguarded(
        "Evaluation batch", why="kept as history; names no one record kind"
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decision_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    lines: Mapped[list[ExpenseClaimLine]] = relationship(
        back_populates="claim",
        cascade="all, delete-orphan",
        order_by="ExpenseClaimLine.sequence, ExpenseClaimLine.created_at",
    )


class ExpenseClaimLine(Base):
    __tablename__ = "expense_claim_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_claim_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "claim_id",
            "sequence",
            name="uq_expense_claim_lines_claim_sequence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{SCHEMA}.expense_claims.tenant_id", f"{SCHEMA}.expense_claims.id"],
            ondelete="CASCADE",
            name="fk_expense_claim_lines_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [
                f"{SCHEMA}.expense_categories.tenant_id",
                f"{SCHEMA}.expense_categories.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_claim_lines_category",
        ),
        CheckConstraint(
            "claimed_amount > 0", name="ck_expense_claim_lines_positive_claimed"
        ),
        CheckConstraint(
            "approved_amount IS NULL OR (approved_amount >= 0 "
            "AND approved_amount <= claimed_amount)",
            name="ck_expense_claim_lines_approved_range",
        ),
        CheckConstraint("sequence >= 0", name="ck_expense_claim_lines_sequence"),
        Index("ix_expense_claim_lines_project", "tenant_id", "project_id"),
        Index("ix_expense_claim_lines_vehicle", "tenant_id", "vehicle_id"),
        Index("ix_expense_claim_lines_tenant_claim", "tenant_id", "claim_id"),
        _card_link("expense_claim_lines", "card_line_id", "expense_card_lines"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    claim_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    category_id: Mapped[UUID] = unguarded(
        "Category",
        why="guarded by the database key to expense_categories, which is no record "
        "kind",
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    #: The card line this claims, on a claim paid by company card.
    card_line_id: Mapped[UUID | None] = unguarded(
        "Card line", why="set by the card commands only"
    )
    #: The card manager who said what this line was for or accepted it without
    #: proof; they are no approver of its claim.
    explained_by_party_id: Mapped[UUID | None] = unguarded(
        "Explained by", why="a person, kept as it was"
    )
    #: The same amount claimed with the other kind of money, seen at hand-in.
    same_amount_note: Mapped[str | None] = mapped_column(String(500))
    #: "No proof, accepted", and why.
    no_proof_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    claimed_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    approved_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    #: Why an approver allowed less than claimed.
    lowered_reason: Mapped[str | None] = mapped_column(String(500))
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    #: VAT inside the claimed amount.
    tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    vendor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    visit_id: Mapped[UUID | None] = reference(
        "Visit",
        why="a visit, where visits are installed",
        of="work_orders.visit",
        kept="visit_name",
    )
    visit_name: Mapped[str | None] = mapped_column(String(200))
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="a project, where projects are installed",
        of="projects.project",
        kept="project_name",
    )
    project_name: Mapped[str | None] = mapped_column(String(200))
    vehicle_id: Mapped[UUID | None] = reference(
        "Vehicle",
        why="a vehicle, where the fleet is installed",
        of="assets.vehicle",
        kept="vehicle_name",
    )
    vehicle_name: Mapped[str | None] = mapped_column(String(200))
    #: A job of the other application the money was spent on
    #: (``dotmac_kernel.other_work``): its name as chosen or typed, and the
    #: reference. Frozen with the line once the claim is submitted.
    other_work_name: Mapped[str | None] = mapped_column(String(200))
    other_work_state: Mapped[OtherWorkState | None] = mapped_column(
        sa.Enum(
            OtherWorkState,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=11,
        )
    )
    other_work_connection: Mapped[UUID | None] = unguarded(
        "Connection", why="the integrator's connection, kept as it was"
    )
    other_work_kind: Mapped[str | None] = mapped_column(String(20))
    other_work_id: Mapped[str | None] = mapped_column(String(64))
    other_work_number: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )

    claim: Mapped[ExpenseClaim] = relationship(back_populates="lines")
    receipts: Mapped[list[ExpenseReceipt]] = relationship(
        back_populates="claim_line",
        cascade="all, delete-orphan",
        order_by="ExpenseReceipt.created_at",
    )


other_work.boxed(ExpenseClaimLine)


class ExpenseReceipt(Base):
    __tablename__ = "expense_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_receipts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "claim_line_id",
            "file_id",
            name="uq_expense_receipts_line_file",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_line_id"],
            [
                f"{SCHEMA}.expense_claim_lines.tenant_id",
                f"{SCHEMA}.expense_claim_lines.id",
            ],
            ondelete="CASCADE",
            name="fk_expense_receipts_claim_line",
        ),
        CheckConstraint("size_bytes > 0", name="ck_expense_receipts_positive_size"),
        CheckConstraint(
            "gross_amount IS NULL OR gross_amount >= 0",
            name="ck_expense_receipts_nonnegative_amount",
        ),
        Index("ix_expense_receipts_tenant_line", "tenant_id", "claim_line_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    claim_line_id: Mapped[UUID] = linked("expense_claim_line", "Claim line")
    file_id: Mapped[UUID] = mapped_column(
        Uuid(),
        nullable=False,
        info={
            "file_reference": True,
            **unguarded("File", why="a stored file of files").column.info,
        },
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size_bytes: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    receipt_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    merchant_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    gross_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    currency_code: Mapped[str | None] = mapped_column(String(3), nullable=True)
    verification_status: Mapped[ReceiptVerificationStatus] = mapped_column(
        _enum(ReceiptVerificationStatus, "expense_receipt_verification_status"),
        nullable=False,
        default=ReceiptVerificationStatus.PENDING,
        server_default=ReceiptVerificationStatus.PENDING.value,
    )
    verification_reference: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )

    claim_line: Mapped[ExpenseClaimLine] = relationship(back_populates="receipts")


class ExpensePolicyEvaluation(Base):
    __tablename__ = "expense_policy_evaluations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_expense_policy_evaluations_tenant_id_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.expense_policies.tenant_id", f"{SCHEMA}.expense_policies.id"],
            ondelete="RESTRICT",
            name="fk_expense_policy_evaluations_policy",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                f"{SCHEMA}.expense_policy_rules.tenant_id",
                f"{SCHEMA}.expense_policy_rules.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_policy_evaluations_rule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{SCHEMA}.expense_claims.tenant_id", f"{SCHEMA}.expense_claims.id"],
            ondelete="RESTRICT",
            name="fk_expense_policy_evaluations_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_line_id"],
            [
                f"{SCHEMA}.expense_claim_lines.tenant_id",
                f"{SCHEMA}.expense_claim_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_policy_evaluations_claim_line",
        ),
        CheckConstraint(
            "claim_id IS NOT NULL", name="ck_expense_policy_evaluations_one_subject"
        ),
        CheckConstraint(
            "actual_amount >= 0", name="ck_expense_policy_evaluations_actual"
        ),
        Index("ix_expense_policy_evaluations_batch", "tenant_id", "batch_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    batch_id: Mapped[UUID] = unguarded(
        "Batch", why="kept as history; names no one record kind"
    )
    policy_id: Mapped[UUID | None] = unguarded(
        "Policy",
        why="guarded by the database key to expense_policies, which is no record kind",
    )
    rule_id: Mapped[UUID | None] = unguarded(
        "Rule",
        why="guarded by the database key to expense_policy_rules, which is no record "
        "kind",
    )
    claim_id: Mapped[UUID | None] = linked("expense_claim", "Claim")
    claim_line_id: Mapped[UUID | None] = linked("expense_claim_line", "Claim line")
    result: Mapped[EvaluationResult] = mapped_column(
        _enum(EvaluationResult, "expense_evaluation_result"), nullable=False
    )
    reason_code: Mapped[str] = mapped_column(String(120), nullable=False)
    actual_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    limit_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


class ExpenseLifecycleEvent(Base):
    __tablename__ = "expense_lifecycle_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_expense_lifecycle_events_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{SCHEMA}.expense_claims.tenant_id", f"{SCHEMA}.expense_claims.id"],
            ondelete="RESTRICT",
            name="fk_expense_lifecycle_events_claim",
        ),
        CheckConstraint(
            "claim_id IS NOT NULL", name="ck_expense_lifecycle_events_one_subject"
        ),
        Index(
            "ix_expense_lifecycle_events_claim", "tenant_id", "claim_id", "occurred_at"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    claim_id: Mapped[UUID | None] = linked("expense_claim", "Claim")
    from_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    to_status: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    decision_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


# --- a2: claim liability ------------------------------------------------------------

MONEY = Numeric(20, 6)
_LIABILITY_STATUSES = "('open', 'partially_settled', 'settled', 'reversed')"
LIABILITY_AMOUNTS_CHECK = (
    "amount > 0 AND amount_settled >= 0 "
    "AND amount + amount_adjusted >= 0 "
    "AND amount_settled <= amount + amount_adjusted"
)
# Status is DERIVED from the amounts (payroll a6 rule): settled when the settled
# amount equals the effective amount (a full write-down gives settled with
# settled 0), open when nothing is settled, otherwise partially settled.
# ``reversed`` is the one status the amounts cannot derive: it implies nothing
# settled and nothing adjusted.
LIABILITY_STATUS_CHECK = (
    "(status = 'reversed' AND amount_settled = 0 AND amount_adjusted = 0) "
    "OR (status = 'settled' AND amount_settled = amount + amount_adjusted) "
    "OR (status = 'open' AND amount_settled = 0 "
    "AND amount_settled < amount + amount_adjusted) "
    "OR (status = 'partially_settled' AND amount_settled > 0 "
    "AND amount_settled < amount + amount_adjusted)"
)


def _tenant_id() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


def _liability_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "liability_id"],
        [f"{SCHEMA}.claim_liabilities.tenant_id", f"{SCHEMA}.claim_liabilities.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_liability",
    )


@audited()
class ClaimLiability(Base):
    """What an accepted (or historically admitted) claim owes the claimant.

    ``amount`` is the acceptance-bound original and is never changed; the two
    projections ``amount_settled`` and ``amount_adjusted`` and the derived
    ``status`` are the only columns that move, guarded by a database trigger.
    """

    __tablename__ = "claim_liabilities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_claim_liabilities_tenant_id_id"),
        UniqueConstraint("tenant_id", "claim_id", name="uq_claim_liabilities_claim"),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{SCHEMA}.expense_claims.tenant_id", f"{SCHEMA}.expense_claims.id"],
            ondelete="RESTRICT",
            name="fk_claim_liabilities_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claimant_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_claim_liabilities_claimant_party",
        ),
        CheckConstraint(LIABILITY_AMOUNTS_CHECK, name="ck_claim_liabilities_amounts"),
        CheckConstraint(
            f"status IN {_LIABILITY_STATUSES}", name="ck_claim_liabilities_status"
        ),
        CheckConstraint(LIABILITY_STATUS_CHECK, name="ck_claim_liabilities_derived"),
        CheckConstraint(
            "origin IN ('accepted', 'historical')", name="ck_claim_liabilities_origin"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_claim_liabilities_minor_units"
        ),
        CheckConstraint(
            "(origin = 'accepted' AND input_vat_mode IN ('none', 'immediate') "
            "AND acceptance_reference IS NOT NULL) "
            "OR (origin = 'historical' AND input_vat_mode IS NULL "
            "AND acceptance_reference IS NULL)",
            name="ck_claim_liabilities_origin_facts",
        ),
        Index(
            "ix_claim_liabilities_tenant_claimant",
            "tenant_id",
            "claimant_party_id",
            "status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    claim_id: Mapped[UUID] = linked("expense_claim", "Claim")
    claimant_party_id: Mapped[UUID] = unguarded(
        "Claimant party",
        why="guarded by the database key to parties, which is no record kind",
    )
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    liability_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    input_vat_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    acceptance_reference: Mapped[str | None] = mapped_column(String(240), nullable=True)
    #: Fixed at acceptance. A card claim owes nobody: its account is the
    #: waiting account and nothing is outstanding.
    paid_by: Mapped[str] = mapped_column(
        String(16), nullable=False, default="person", server_default="person"
    )
    accepted_by: Mapped[str] = mapped_column(String(255), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    amount_settled: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0"), server_default="0"
    )
    amount_adjusted: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ClaimLiabilityStatus.OPEN.value,
        server_default=ClaimLiabilityStatus.OPEN.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )

    lines: Mapped[list[ClaimLiabilityLine]] = relationship(
        back_populates="liability",
        order_by="ClaimLiabilityLine.line_number",
    )


class ClaimLiabilityLine(Base):
    """One accepted claim line: net, tax and the frozen account refs."""

    __tablename__ = "claim_liability_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_liability_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "claim_line_id",
            name="uq_claim_liability_lines_claim_line",
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "line_number",
            name="uq_claim_liability_lines_number",
        ),
        _liability_fk("claim_liability_lines"),
        ForeignKeyConstraint(
            ["tenant_id", "claim_line_id"],
            [
                f"{SCHEMA}.expense_claim_lines.tenant_id",
                f"{SCHEMA}.expense_claim_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_claim_liability_lines_claim_line",
        ),
        CheckConstraint("net_amount > 0", name="ck_claim_liability_lines_net"),
        CheckConstraint("tax_amount >= 0", name="ck_claim_liability_lines_tax"),
        CheckConstraint(
            "tax_amount = 0 OR (tax_account_ref IS NOT NULL "
            "AND tax_account_ref <> expense_account_ref)",
            name="ck_claim_liability_lines_tax_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    claim_line_id: Mapped[UUID] = linked("expense_claim_line", "Claim line")
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    expense_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    dimension_refs: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)
    tax_account_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    net_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)

    liability: Mapped[ClaimLiability] = relationship(back_populates="lines")


@audited()
class ClaimLiabilitySettlement(Base):
    __tablename__ = "claim_liability_settlements"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_liability_settlements_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "settlement_ref",
            name="uq_claim_liability_settlements_ref",
        ),
        _liability_fk("claim_liability_settlements"),
        CheckConstraint("amount > 0", name="ck_claim_liability_settlements_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    settlement_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@audited()
class ClaimSettlementReversal(Base):
    """A bank return: one whole settlement given back, append-only."""

    __tablename__ = "claim_settlement_reversals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_settlement_reversals_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "settlement_id",
            name="uq_claim_settlement_reversals_settlement",
        ),
        _liability_fk("claim_settlement_reversals"),
        ForeignKeyConstraint(
            ["tenant_id", "settlement_id"],
            [
                f"{SCHEMA}.claim_liability_settlements.tenant_id",
                f"{SCHEMA}.claim_liability_settlements.id",
            ],
            ondelete="RESTRICT",
            name="fk_claim_settlement_reversals_settlement",
        ),
        CheckConstraint("amount > 0", name="ck_claim_settlement_reversals_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    settlement_id: Mapped[UUID] = unguarded(
        "Settlement",
        why="guarded by the database key to claim_liability_settlements, which is no "
        "record kind",
    )
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    return_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reversed_by: Mapped[str] = mapped_column(String(255), nullable=False)
    reversed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ClaimLiabilityAdjustment(Base):
    __tablename__ = "claim_liability_adjustments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_liability_adjustments_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "adjustment_ref",
            name="uq_claim_liability_adjustments_ref",
        ),
        _liability_fk("claim_liability_adjustments"),
        CheckConstraint("amount <> 0", name="ck_claim_liability_adjustments_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    adjustment_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    offset_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    adjusted_by: Mapped[str] = mapped_column(String(255), nullable=False)
    adjusted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ClaimLiabilityReversal(Base):
    """Reversal of an acceptance (OPEN only, terminal)."""

    __tablename__ = "claim_liability_reversals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_liability_reversals_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "liability_id", name="uq_claim_liability_reversals_liability"
        ),
        _liability_fk("claim_liability_reversals"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reversed_by: Mapped[str] = mapped_column(String(255), nullable=False)
    reversed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalClaimReceipt(Base):
    """Permanent evidence that a legacy claim was admitted with no GL."""

    __tablename__ = "historical_claim_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_claim_receipts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "claim_id", name="uq_historical_claim_receipts_claim"
        ),
        UniqueConstraint(
            "tenant_id", "liability_id", name="uq_historical_claim_receipts_liability"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_claim_id",
            name="uq_historical_claim_receipts_source",
        ),
        _liability_fk("historical_claim_receipts"),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{SCHEMA}.expense_claims.tenant_id", f"{SCHEMA}.expense_claims.id"],
            ondelete="RESTRICT",
            name="fk_historical_claim_receipts_claim",
        ),
        CheckConstraint("residual > 0", name="ck_historical_claim_receipts_residual"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    claim_id: Mapped[UUID] = linked("expense_claim", "Claim")
    liability_id: Mapped[UUID] = unguarded(
        "Liability",
        why="guarded by the database key to claim_liabilities, which is no record kind",
    )
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_claim_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    facts_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(68), nullable=False
    )
    source_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    carried_evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    carried_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    admitted_by: Mapped[str] = mapped_column(String(255), nullable=False)
    net_payable_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    settled_before_admission: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    residual: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    carried_control_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    original_posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@audited()
class ClaimAccountingReceipt(Base):
    """The assembly's proof that one consequence was posted (fingerprint-bound)."""

    __tablename__ = "claim_accounting_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_accounting_receipts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "document_kind",
            "document_id",
            name="uq_claim_accounting_receipts_document",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    document_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    document_id: Mapped[UUID] = unguarded(
        "Document", why="the claim or advance it belongs to, whichever it is"
    )
    consequence_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    accounting_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


ADVANCE_STATUSES = (
    "draft",
    "submitted",
    "approved",
    "rejected",
    "paid_out",
    "settled",
    "cancelled",
)


class AdvanceStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAID_OUT = "paid_out"
    SETTLED = "settled"
    CANCELLED = "cancelled"


class CashAdvance(Base, TimestampMixin):
    """Money given before spending. What is left is ``paid_amount`` minus its
    live uses; it is ``settled`` when that is zero."""

    __tablename__ = "expense_cash_advances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_cash_advances_tenant_id"),
        UniqueConstraint(
            "tenant_id", "reference", name="uq_expense_cash_advances_reference"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_expense_cash_advances_person",
        ),
        CheckConstraint("amount > 0", name="ck_expense_cash_advances_amount"),
        CheckConstraint(
            "approved_amount IS NULL OR "
            "(approved_amount > 0 AND approved_amount <= amount)",
            name="ck_expense_cash_advances_approved",
        ),
        CheckConstraint(
            f"status IN {ADVANCE_STATUSES}", name="ck_expense_cash_advances_status"
        ),
        _card_link("expense_cash_advances", "card_line_id", "expense_card_lines"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    reference: Mapped[str] = mapped_column(String(80), nullable=False)
    person_party_id: Mapped[UUID] = unguarded(
        "Person party",
        why="guarded by the database key to parties, which is no record kind",
    )
    requested_by_id: Mapped[UUID] = unguarded(
        "Requested by", why="a person, kept as it was"
    )
    kind: Mapped[str] = mapped_column(
        String(24), nullable=False, default="advance", server_default="advance"
    )
    #: The card line private spending came from.
    card_line_id: Mapped[UUID | None] = unguarded(
        "Card line", why="set by the card commands only"
    )
    #: The person themself, when they said it was private.
    said_by_party_id: Mapped[UUID | None] = unguarded(
        "Said by", why="a person, kept as it was"
    )
    taken_back_on: Mapped[date | None] = mapped_column(Date)
    purpose: Mapped[str] = mapped_column(String(500), nullable=False)
    requested_on: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    #: The company's currency for one unit, as first booked; none for its own.
    rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    approved_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    lowered_reason: Mapped[str | None] = mapped_column(String(500))
    approved_by_id: Mapped[UUID | None] = unguarded(
        "Approved by", why="a person, kept as it was"
    )
    approval_run_id: Mapped[UUID | None] = unguarded(
        "Approval run", why="a run of approvals"
    )
    decision_reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[AdvanceStatus] = mapped_column(
        sa.Enum(
            AdvanceStatus,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=16,
        ),
        nullable=False,
        default=AdvanceStatus.DRAFT,
        server_default="draft",
    )
    paid_on: Mapped[date | None] = mapped_column(Date)
    paid_reference: Mapped[str | None] = mapped_column(String(160))
    paid_from_account_id: Mapped[UUID | None] = unguarded(
        "Paid from account", why="a ledger account, of accounting"
    )
    #: Counts the payments of this advance: one taken back is paid again as a
    #: new document in the books.
    payment_id: Mapped[UUID | None] = unguarded(
        "Payment", why="names one payment in the books"
    )


@audited()
class AdvanceUse(Base):
    """One use of an advance: against a claim, or paid back. Never overwritten;
    undone by its own counter-booking."""

    __tablename__ = "expense_advance_uses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_advance_uses_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "advance_id"],
            [
                f"{SCHEMA}.expense_cash_advances.tenant_id",
                f"{SCHEMA}.expense_cash_advances.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_advance_uses_advance",
        ),
        CheckConstraint("amount > 0", name="ck_expense_advance_uses_amount"),
        CheckConstraint(
            "(liability_id IS NULL) = (settlement_id IS NULL)",
            name="ck_expense_advance_uses_target",
        ),
        # One advance stands against one claim once.
        Index(
            "uq_expense_advance_uses_live_claim",
            "tenant_id",
            "advance_id",
            "liability_id",
            unique=True,
            postgresql_where=sa.text("undone_on IS NULL AND liability_id IS NOT NULL"),
            sqlite_where=sa.text("undone_on IS NULL AND liability_id IS NOT NULL"),
        ),
        _card_link("expense_advance_uses", "card_line_id", "expense_card_lines"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    advance_id: Mapped[UUID] = linked("cash_advance", "Advance")
    liability_id: Mapped[UUID | None] = unguarded(
        "Liability", why="kept as history; names no one record kind"
    )
    settlement_id: Mapped[UUID | None] = unguarded(
        "Settlement", why="kept as history; names no one record kind"
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    used_on: Mapped[date] = mapped_column(Date, nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The card line that paid it back.
    card_line_id: Mapped[UUID | None] = unguarded(
        "Card line", why="set by the card commands only"
    )
    undone_on: Mapped[date | None] = mapped_column(Date)
    undone_reason: Mapped[str | None] = mapped_column(Text)


class PayeeAccount(Base, TimestampMixin):
    """Where one claim or advance is paid to. Written only while it is a draft,
    so nothing changes after the approval."""

    __tablename__ = "expense_payee_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_payee_accounts_tenant_id"),
        UniqueConstraint(
            "tenant_id", "document_id", name="uq_expense_payee_accounts_document"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    document_id: Mapped[UUID] = unguarded(
        "Document", why="the claim or advance it belongs to, whichever it is"
    )
    bank_code: Mapped[str] = mapped_column(String(40), nullable=False)
    account_name: Mapped[str] = mapped_column(String(160), nullable=False)
    account_secret_sealed: Mapped[SecretValue | None] = mapped_column(
        Secret(), nullable=True
    )


# --- company cards ------------------------------------------------------------------


def _card_key(table: str, column: str, target: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{target}.tenant_id", f"{SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


class CompanyCard(Base, TimestampMixin):
    """A card the company has. Only its last four digits are kept."""

    __tablename__ = "expense_cards"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_cards_tenant_id"),
        UniqueConstraint("tenant_id", "name", name="uq_expense_cards_tenant_name"),
        # digits only is the migration's (``~``) and the command's
        CheckConstraint("length(last_four) = 4", name="ck_expense_cards_last_four"),
        CheckConstraint(
            "card_kind IN ('pay_later', 'debit', 'prepaid')",
            name="ck_expense_cards_kind",
        ),
        CheckConstraint(
            "status IN ('active', 'blocked', 'ended')", name="ck_expense_cards_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    card_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    issuer: Mapped[str] = mapped_column(String(160), nullable=False)
    last_four: Mapped[str] = mapped_column(String(4), nullable=False)
    expiry_month: Mapped[str | None] = mapped_column(String(7))
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    line_limit: Mapped[Decimal | None] = mapped_column(MONEY)
    monthly_limit: Mapped[Decimal | None] = mapped_column(MONEY)
    account_id: Mapped[UUID | None] = unguarded(
        "Card account",
        why="a ledger account, of accounting",
        of="accounting.account",
        uses=Use.PAGE | Use.CREATE | Use.CHANGE,
    )
    bank_account_id: Mapped[UUID | None] = unguarded(
        "Bank account",
        why="a bank account, of banking",
        of="banking.bank_account",
        uses=Use.PAGE | Use.CREATE,
    )
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )


@audited()
class CardHolding(Base, TimestampMixin):
    """Who held a card, from a day to a day."""

    __tablename__ = "expense_card_holdings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_card_holdings_tenant_id"),
        _card_key("expense_card_holdings", "card_id", "expense_cards"),
        ForeignKeyConstraint(
            ["tenant_id", "person_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_expense_card_holdings_person",
        ),
        CheckConstraint(
            "to_day IS NULL OR to_day >= from_day", name="ck_expense_card_holdings_days"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    card_id: Mapped[UUID] = linked("company_card", "Card")
    person_party_id: Mapped[UUID] = unguarded(
        "Holder",
        why="guarded by the database key to parties, which is no record kind",
    )
    from_day: Mapped[date] = mapped_column(Date, nullable=False)
    to_day: Mapped[date | None] = mapped_column(Date)


class CardLine(Base, TimestampMixin):
    """One line of a card's statement. ``booked_amount`` is what stands in the
    waiting account, in the company's currency."""

    __tablename__ = "expense_card_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_card_lines_tenant_id"),
        UniqueConstraint("tenant_id", "source", name="uq_expense_card_lines_source"),
        _card_key("expense_card_lines", "card_id", "expense_cards"),
        CheckConstraint("amount > 0", name="ck_expense_card_lines_amount"),
        CheckConstraint("direction IN ('out', 'in')", name="ck_expense_card_lines_way"),
        CheckConstraint(
            "status IN ('to_explain', 'in_claim', 'private', 'matched', 'disputed', "
            "'double', 'removed')",
            name="ck_expense_card_lines_status",
        ),
        Index("ix_expense_card_lines_status", "tenant_id", "status", "day"),
        _card_link("expense_card_lines", "claim_line_id", "expense_claim_lines"),
        _card_link("expense_card_lines", "advance_id", "expense_cash_advances"),
        _card_link("expense_card_lines", "matched_line_id", "expense_card_lines"),
        ForeignKeyConstraint(
            ["tenant_id", "holder_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_expense_card_lines_holder",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    card_id: Mapped[UUID] = linked("company_card", "Card")
    day: Mapped[date] = mapped_column(Date, nullable=False)
    direction: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    booked_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    booked_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    #: None where there are no books.
    booked_day: Mapped[date | None] = mapped_column(Date)
    waiting_account_id: Mapped[UUID | None] = unguarded(
        "Waiting account", why="a ledger account, of accounting"
    )
    words: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    merchant: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    reference: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="to_explain", server_default="to_explain"
    )
    holder_party_id: Mapped[UUID | None] = unguarded(
        "Holder", why="who held the card on the line's day, kept as it was"
    )
    claim_line_id: Mapped[UUID | None] = unguarded(
        "Claim line", why="set by the card commands only"
    )
    advance_id: Mapped[UUID | None] = unguarded(
        "Private advance", why="set by the card commands only"
    )
    #: Who said the line already stands in the opening balance; nothing booked.
    opening_by_party_id: Mapped[UUID | None] = unguarded(
        "In the opening balance, said by", why="a person, kept as it was"
    )
    #: For money back: the line it refunds or the private spending it repays.
    matched_line_id: Mapped[UUID | None] = unguarded(
        "Matched line", why="set by the card commands only"
    )
    cleared_on: Mapped[date | None] = mapped_column(Date)


class CardRefund(Base, TimestampMixin):
    """A purchase matched to its money back, kept when undone. Its id names the
    books entry and the tax taken back."""

    __tablename__ = "expense_card_refunds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_card_refunds_tenant_id"),
        _card_link("expense_card_refunds", "back_line_id", "expense_card_lines"),
        _card_link("expense_card_refunds", "bought_line_id", "expense_card_lines"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    back_line_id: Mapped[UUID] = unguarded(
        "Money back", why="set by the card commands only"
    )
    bought_line_id: Mapped[UUID] = unguarded(
        "Purchase", why="set by the card commands only"
    )
    #: The claim line whose cost it took back; none where nothing was claimed.
    claim_line_id: Mapped[UUID | None] = unguarded("Claim line", why="kept as it was")
    booked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: What of the purchase this takes, in our money, and of its tax.
    share_booked: Mapped[Decimal | None] = mapped_column(MONEY)
    tax_taken: Mapped[Decimal | None] = mapped_column(MONEY)
    #: The tax the claim line said was in this share.
    tax_charged: Mapped[Decimal | None] = mapped_column(MONEY)
    #: What of the money back this row answers, in our money.
    back_booked: Mapped[Decimal | None] = mapped_column(MONEY)
    refunded_on: Mapped[date] = mapped_column(Date, nullable=False)
    undone_on: Mapped[date | None] = mapped_column(Date)


TENANT_TABLES: tuple[str, ...] = (
    "expense_categories",
    "expense_policies",
    "expense_policy_rules",
    "expense_claims",
    "expense_claim_lines",
    "expense_receipts",
    "expense_policy_evaluations",
    "expense_lifecycle_events",
    "claim_liabilities",
    "claim_liability_lines",
    "claim_liability_settlements",
    "claim_settlement_reversals",
    "claim_liability_adjustments",
    "claim_liability_reversals",
    "historical_claim_receipts",
    "claim_accounting_receipts",
    "expense_cash_advances",
    "expense_advance_uses",
    "expense_payee_accounts",
    "expense_cards",
    "expense_card_holdings",
    "expense_card_lines",
    "expense_card_refunds",
)

# What the tables that are no record of their own say of themselves (stage
# 12.6): who is asked to read one, every writer, and whom it is narrowed to.
_PAY = ("expenses.payments.record",)
_CLAIMS = ("expenses.claims.read",)
#: A money total is made from the table: the books' exceptions page shows the
#: difference per account, its amount only to who may solve that line.
_EXCEPTIONS = ("accounting.exception.read",)
_A = "dotmac_expenses.approval:"
_C = "expenses.expense_claim."
# an approval that completes books the claim
_APPROVALS = tuple(
    _A + name
    for name in (
        "submit_claim_for_approval",
        "vote_on_claim",
        "complete_claim_task",
        "reconcile_claim",
    )
)
_HISTORY = "dotmac_expenses.liability:admit_historical_claim_liability"
_ACCEPT = (_C + "book", *_APPROVALS, _HISTORY)
_WITHDRAW = _C + "withdraw_approval"
_SETTLE = (_C + "use_advance", _C + "pay", "dotmac_expenses.bank_pay:_claim_paid")

table_words.say(
    ClaimLiability,
    # what is owed is listed with the payments to make
    read=(*_PAY, *_EXCEPTIONS),
    written_by=(
        *_ACCEPT,
        *_SETTLE,
        _C + "take_back_payment",
        "expenses.cash_advance.take_back_use",
        _WITHDRAW,
    ),
    sees=table_words.STAFF,
)
table_words.say(
    ClaimLiabilityLine,
    read=_EXCEPTIONS,
    written_by=_ACCEPT,
    sees=table_words.STAFF,
)
table_words.say(ClaimLiabilitySettlement, written_by=_SETTLE, shown=False)
table_words.say(
    ClaimSettlementReversal,
    written_by=(
        _C + "take_back_payment",
        "expenses.cash_advance.take_back_use",
        _WITHDRAW,
    ),
    shown=False,
)
table_words.say(
    ClaimLiabilityAdjustment,
    read=_EXCEPTIONS,
    written_by=(_WITHDRAW,),
    sees=table_words.STAFF,
)
table_words.say(
    ClaimLiabilityReversal,
    read=_EXCEPTIONS,
    written_by=(_WITHDRAW,),
    sees=table_words.STAFF,
)
table_words.say(HistoricalClaimReceipt, written_by=(_HISTORY,), shown=False)
table_words.say(
    AdvanceUse,
    read=(*_PAY, *_EXCEPTIONS),
    written_by=(
        _C + "use_advance",
        "expenses.cash_advance.repaid",
        "expenses.cash_advance.take_back_use",
        "expenses.card_line.repays",
        "expenses.card_line.refund_of",
        "expenses.card_line.not_a_refund",
        _WITHDRAW,
    ),
    sees="nobody outside staff; a person sees only what is left of their own advance",
)
table_words.say(
    CardHolding,
    written_by=(
        "expenses.company_card.hand_out",
        "expenses.company_card.end_holding",
        # a leaver's holding ends: the day job, and whatever takes lines in
        "expenses.card_leavers",
        "dotmac_expenses.cards:add_lines",
    ),
    shown=False,
)
table_words.say(
    CardRefund,
    read=_EXCEPTIONS,
    written_by=("expenses.card_line.refund_of", "expenses.card_line.not_a_refund"),
    sees=table_words.STAFF,
)
table_words.say(
    ExpenseLifecycleEvent,
    written_by=(
        "dotmac_expenses.forms:new_own_claim",
        "expenses.card_line.explain",
        _C + "submit",
        _C + "cancel",
        _C + "reopen",
        *_ACCEPT,
        _WITHDRAW,
    ),
    shown=False,
)
table_words.say(
    ExpensePolicyEvaluation,
    # the claim's page lists the limits it broke
    read=_CLAIMS,
    written_by=(_C + "submit", *_APPROVALS),
    sees=table_words.STAFF,
)
table_words.say(
    ExpenseReceipt,
    read=("expenses.receipts.check",),
    written_by=(
        "dotmac_expenses.forms:own_receipt",
        "dotmac_expenses.forms:remove_line",
        _C + "check_receipt",
        "dotmac_expenses.service:attach_receipt",
        "dotmac_expenses.service:attach_stored_receipt",
        "dotmac_expenses.service:revise_claim",
    ),
    sees="staff who check receipts, and the approver a claim waits for",
)

ALL_MODELS = (
    CompanyCard,
    CardHolding,
    CardLine,
    CardRefund,
    ExpenseCategory,
    ExpensePolicy,
    ExpensePolicyRule,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
    ExpensePolicyEvaluation,
    ExpenseLifecycleEvent,
    ClaimLiability,
    ClaimLiabilityLine,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    ClaimLiabilityAdjustment,
    ClaimLiabilityReversal,
    HistoricalClaimReceipt,
    ClaimAccountingReceipt,
    CashAdvance,
    AdvanceUse,
    PayeeAccount,
)

_TABLE_BY_NAME: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__) for model in ALL_MODELS
}


def metadata_table(table_name: str) -> sa.Table:
    """Return one declared table for composition and live-catalogue gates."""

    return _TABLE_BY_NAME[table_name]


__all__ = [
    "ADVANCE_STATUSES",
    "AdvanceStatus",
    "ALL_MODELS",
    "AdvanceUse",
    "CashAdvance",
    "PayeeAccount",
    "LIABILITY_AMOUNTS_CHECK",
    "LIABILITY_STATUS_CHECK",
    "MONEY",
    "SCHEMA",
    "ClaimAccountingReceipt",
    "ClaimLiability",
    "ClaimLiabilityAdjustment",
    "ClaimLiabilityLine",
    "ClaimLiabilityReversal",
    "ClaimLiabilitySettlement",
    "ClaimSettlementReversal",
    "HistoricalClaimReceipt",
    "TENANT_TABLES",
    "AdvanceKind",
    "CardHolding",
    "CardRefund",
    "CardKind",
    "CardLine",
    "CardLineDirection",
    "CardLineState",
    "CardStatus",
    "CompanyCard",
    "PaidBy",
    "ExpenseCategory",
    "ExpenseClaim",
    "ExpenseClaimLine",
    "ExpenseLifecycleEvent",
    "ExpensePolicy",
    "ExpensePolicyEvaluation",
    "ExpensePolicyRule",
    "ExpenseReceipt",
    "metadata_table",
]


# who these name when two are put together or one is retired (party_held)
# an approved claim not yet taken up as a debt is money owed all the same
_CLAIM_OPEN = (
    "status IN ('draft', 'submitted', 'approval_withdrawn') OR "
    "(status = 'approved' AND paid_by <> 'company_card' AND NOT EXISTS "
    "(SELECT 1 FROM mod_expenses.claim_liabilities l WHERE "
    "l.tenant_id = expense_claims.tenant_id AND l.claim_id = expense_claims.id))"
)
says(ExpenseClaim.claimant_party_id, holds("expense claim", _CLAIM_OPEN))
says(
    ClaimLiability.claimant_party_id,
    holds(
        "money owed on a claim",
        # what a company card paid is not owed to the person
        "status IN ('open', 'partially_settled') AND paid_by <> 'company_card'",
        in_merge="status IN ('open', 'partially_settled')",
    ),
)
says(
    CashAdvance.person_party_id,
    holds("cash advance", "status NOT IN ('rejected', 'settled', 'cancelled')"),
)
says(
    CardHolding.person_party_id,
    holds("company card", "to_day IS NULL OR to_day >= :today"),
)
says(
    CardLine.holder_party_id,
    holds("card line to explain", "status IN ('to_explain', 'disputed')"),
)
