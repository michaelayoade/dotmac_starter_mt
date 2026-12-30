"""Tenant payables persistence in the allocated ``mod_payables`` schema."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, says
from dotmac_kernel.write_rules import never_deleted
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
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_payables.contracts import (
    CreditNoteStatus,
    InvoiceStatus,
    ObligationStatus,
    SupplierPaymentStatus,
)
from dotmac_payables.invoice_records import (
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceOffer,
)
from dotmac_payables.records import (
    ContractorMoney,
    ContractorReceived,
    ContractorUnknown,
    ContractorWork,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBankAccount,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
    SupplierOffer,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
    SupplierRefund,
    SupplierTerms,
    SupplierVisit,
)

SCHEMA = module_schema("payables")
MONEY = Numeric(20, 6)
RATE = Numeric(20, 10)

# Lifecycle evidence and separation of duties are database invariants as well as
# service rules, so a writer that bypasses the service still cannot forge them.
_NO_REVERSAL = (
    "reversed_by IS NULL AND reversed_at IS NULL AND reversal_reason IS NULL"
    " AND reversal_date IS NULL"
)
_APPROVED_EVIDENCE = (
    "approved_by IS NOT NULL AND approved_at IS NOT NULL"
    " AND approval_reference IS NOT NULL"
)
_RECORDED_EVIDENCE = (
    "recorded_by IS NOT NULL AND recorded_at IS NOT NULL AND bank_reference IS NOT NULL"
)
_NO_RECORDING = "recorded_by IS NULL AND recorded_at IS NULL AND bank_reference IS NULL"
_NO_CANCEL = "cancelled_by IS NULL AND cancelled_at IS NULL AND cancel_reason IS NULL"
SUPPLIER_PAYMENT_EVIDENCE_CHECK = (
    "(status = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL"
    " AND approval_reference IS NULL AND "
    + _NO_RECORDING
    + " AND "
    + _NO_CANCEL
    + " AND "
    + _NO_REVERSAL
    + ")"
    " OR (status = 'APPROVED' AND "
    + _APPROVED_EVIDENCE
    + " AND "
    + _NO_RECORDING
    + " AND "
    + _NO_CANCEL
    + " AND "
    + _NO_REVERSAL
    + ")"
    " OR (status = 'RECORDED' AND "
    + _APPROVED_EVIDENCE
    + " AND "
    + _RECORDED_EVIDENCE
    + " AND "
    + _NO_CANCEL
    + " AND "
    + _NO_REVERSAL
    + ")"
    " OR (status = 'CANCELLED' AND "
    + _NO_RECORDING
    + " AND cancelled_by IS NOT NULL AND cancelled_at IS NOT NULL"
    " AND cancel_reason IS NOT NULL AND " + _NO_REVERSAL + ")"
    " OR (status = 'REVERSED' AND "
    + _APPROVED_EVIDENCE
    + " AND "
    + _RECORDED_EVIDENCE
    + " AND "
    + _NO_CANCEL
    + " AND reversed_by IS NOT NULL AND reversed_at IS NOT NULL"
    " AND reversal_reason IS NOT NULL AND reversal_date IS NOT NULL)"
)
SUPPLIER_PAYMENT_WITHHOLDING_CHECK = (
    "(withholding_answer IS NULL AND withholding_authority IS NULL"
    " AND withholding_base IS NULL)"
    " OR (withholding_answer IS NOT NULL AND ("
    "(withholding_answer = 'no' AND withholding_authority IS NULL"
    " AND withholding_base IS NULL AND wht_amount = 0)"
    " OR (withholding_answer = 'yes' AND withholding_authority IS NOT NULL"
    " AND withholding_base IS NOT NULL AND withholding_base >= 0)))"
)
# D-9: separation of duties is an optional per-tenant policy. The policy in force
# is stamped on each row at preparation (`separation_enforced`, immutable); the
# database relaxes the check for a row only when that stamp is false.
SUPPLIER_PAYMENT_SOD_CHECK = (
    "NOT separation_enforced OR ("
    "(approved_by IS NULL OR lower(approved_by) <> lower(prepared_by))"
    " AND (recorded_by IS NULL OR (lower(recorded_by) <> lower(prepared_by)"
    " AND lower(recorded_by) <> lower(approved_by)))"
    " AND (reversed_by IS NULL OR (lower(reversed_by) <> lower(recorded_by)"
    " AND lower(reversed_by) <> lower(approved_by)))"
    ")"
)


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


class SupplierInvoice(Base, TimestampMixin):
    __tablename__ = "supplier_invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_supplier_invoices_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "number", name="uq_supplier_invoices_tenant_number"
        ),
        # once per supplier among the bills that count; history keeps the rest.
        # ``number_year`` is 0 unless that supplier's numbers start again yearly
        Index(
            "uq_supplier_invoices_supplier_document",
            "tenant_id",
            "supplier_ref",
            "supplier_document_number",
            "number_year",
            unique=True,
            postgresql_where=sa.text("status <> 'VOID' AND reversed_at IS NULL"),
            sqlite_where=sa.text("status <> 'VOID' AND reversed_at IS NULL"),
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_supplier_invoices_currency"
        ),
        CheckConstraint("exchange_rate > 0", name="ck_supplier_invoices_rate_positive"),
        CheckConstraint(
            "subtotal >= 0 AND tax_amount >= 0 AND total_amount > 0",
            name="ck_supplier_invoices_amounts",
        ),
        CheckConstraint(
            "total_amount = subtotal + tax_amount",
            name="ck_supplier_invoices_total",
        ),
        Index("ix_supplier_invoices_tenant_supplier", "tenant_id", "supplier_ref"),
        Index("ix_supplier_invoices_tenant_status", "tenant_id", "status"),
        Index(
            "uq_supplier_invoices_document_key",
            "tenant_id",
            "supplier_ref",
            "document_key",
            "number_year",
            unique=True,
            postgresql_where=sa.text("status <> 'VOID' AND reversed_at IS NULL"),
            sqlite_where=sa.text("status <> 'VOID' AND reversed_at IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    number: Mapped[str] = mapped_column(String(50), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    supplier_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    supplier_document_number: Mapped[str | None] = mapped_column(String(120))
    #: The number without spaces, punctuation and case: once per supplier.
    document_key: Mapped[str | None] = mapped_column(String(120))
    #: The year of the bill's date where the supplier's numbers start again.
    number_year: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: Taken back whole; its supplier number is free for the corrected bill.
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    liability_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    payment_schedule: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False)
    procurement_ref: Mapped[str | None] = mapped_column(String(255))
    receipt_evidence_fingerprint: Mapped[str | None] = mapped_column(String(64))
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[InvoiceStatus] = mapped_column(
        _enum(InvoiceStatus, "payables_invoice_status"),
        nullable=False,
        default=InvoiceStatus.DRAFT,
        server_default=InvoiceStatus.DRAFT.value,
    )
    submitted_by: Mapped[str | None] = mapped_column(String(255))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)


class SupplierInvoiceLine(Base):
    __tablename__ = "supplier_invoice_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_invoice_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "invoice_id",
            "line_number",
            name="uq_supplier_invoice_lines_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="CASCADE",
            name="fk_supplier_invoice_lines_tenant_invoice",
        ),
        CheckConstraint("quantity > 0", name="ck_supplier_invoice_lines_quantity"),
        CheckConstraint(
            "unit_price >= 0 AND line_amount >= 0 AND tax_amount >= 0",
            name="ck_supplier_invoice_lines_amounts",
        ),
        Index("ix_supplier_invoice_lines_tenant_invoice", "tenant_id", "invoice_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    line_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    posting_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    tax_account_ref: Mapped[str | None] = mapped_column(String(255))
    tax_code_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: What of the tax is booked to the tax account; unsaid: all of it.
    deductible_tax: Mapped[Decimal | None] = mapped_column(MONEY)
    dimension_refs: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)
    #: What this line bills: buying's records, another module's.
    order_id: Mapped[UUID | None] = mapped_column(Uuid())
    order_line_id: Mapped[UUID | None] = mapped_column(Uuid())
    receipt_id: Mapped[UUID | None] = mapped_column(Uuid())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditNote(Base, TimestampMixin):
    __tablename__ = "credit_notes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_credit_notes_tenant_id_id"),
        UniqueConstraint("tenant_id", "number", name="uq_credit_notes_tenant_number"),
        # ``number_year`` as on bills: 0 unless the numbers start again yearly
        UniqueConstraint(
            "tenant_id",
            "supplier_ref",
            "supplier_document_number",
            "number_year",
            name="uq_credit_notes_supplier_document",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "original_invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_credit_notes_tenant_original_invoice",
        ),
        CheckConstraint("length(currency_code) = 3", name="ck_credit_notes_currency"),
        CheckConstraint("exchange_rate > 0", name="ck_credit_notes_rate_positive"),
        CheckConstraint(
            "subtotal >= 0 AND tax_amount >= 0 AND total_amount > 0",
            name="ck_credit_notes_amounts",
        ),
        CheckConstraint(
            "total_amount = subtotal + tax_amount",
            name="ck_credit_notes_total",
        ),
        CheckConstraint(
            "available_amount >= 0 AND available_amount <= total_amount",
            name="ck_credit_notes_available",
        ),
        Index("ix_credit_notes_tenant_supplier", "tenant_id", "supplier_ref"),
        Index("ix_credit_notes_tenant_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    original_invoice_id: Mapped[UUID | None] = mapped_column(Uuid())
    number: Mapped[str] = mapped_column(String(50), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    supplier_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    supplier_document_number: Mapped[str | None] = mapped_column(String(120))
    number_year: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    credit_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    liability_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    available_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=0)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[CreditNoteStatus] = mapped_column(
        _enum(CreditNoteStatus, "payables_credit_note_status"),
        nullable=False,
        default=CreditNoteStatus.DRAFT,
        server_default=CreditNoteStatus.DRAFT.value,
    )
    submitted_by: Mapped[str | None] = mapped_column(String(255))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)


class CreditNoteLine(Base):
    __tablename__ = "credit_note_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_credit_note_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "credit_note_id",
            "line_number",
            name="uq_credit_note_lines_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{SCHEMA}.credit_notes.tenant_id", f"{SCHEMA}.credit_notes.id"],
            ondelete="CASCADE",
            name="fk_credit_note_lines_tenant_credit_note",
        ),
        CheckConstraint("quantity > 0", name="ck_credit_note_lines_quantity"),
        CheckConstraint(
            "unit_price >= 0 AND line_amount >= 0 AND tax_amount >= 0",
            name="ck_credit_note_lines_amounts",
        ),
        Index("ix_credit_note_lines_tenant_credit", "tenant_id", "credit_note_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    line_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    posting_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    tax_account_ref: Mapped[str | None] = mapped_column(String(255))
    deductible_tax: Mapped[Decimal | None] = mapped_column(MONEY)
    dimension_refs: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@audited()
class PaymentObligation(Base, TimestampMixin):
    __tablename__ = "payment_obligations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_obligations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "invoice_id",
            "sequence",
            name="uq_payment_obligations_invoice_sequence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_payment_obligations_tenant_invoice",
        ),
        CheckConstraint(
            "original_amount > 0", name="ck_payment_obligations_original_positive"
        ),
        CheckConstraint(
            "outstanding_amount >= 0 AND outstanding_amount <= original_amount",
            name="ck_payment_obligations_outstanding",
        ),
        Index("ix_payment_obligations_tenant_due", "tenant_id", "due_date", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    original_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    outstanding_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[ObligationStatus] = mapped_column(
        _enum(ObligationStatus, "payables_obligation_status"),
        nullable=False,
        default=ObligationStatus.OPEN,
        server_default=ObligationStatus.OPEN.value,
    )


@audited()
class LiabilityEvent(Base):
    __tablename__ = "liability_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_liability_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "event_kind",
            "document_kind",
            "document_id",
            "source_reference",
            name="uq_liability_events_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_liability_events_tenant_obligation",
        ),
        CheckConstraint("amount <> 0", name="ck_liability_events_amount_nonzero"),
        Index(
            "ix_liability_events_tenant_supplier",
            "tenant_id",
            "supplier_ref",
            "currency_code",
        ),
        Index(
            "ix_liability_events_tenant_document",
            "tenant_id",
            "document_kind",
            "document_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    event_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    document_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    source_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditApplication(Base):
    __tablename__ = "credit_applications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_credit_applications_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{SCHEMA}.credit_notes.tenant_id", f"{SCHEMA}.credit_notes.id"],
            ondelete="RESTRICT",
            name="fk_credit_applications_tenant_credit",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_credit_applications_tenant_obligation",
        ),
        CheckConstraint("amount > 0", name="ck_credit_applications_amount_positive"),
        Index("ix_credit_applications_tenant_credit", "tenant_id", "credit_note_id"),
        Index("ix_credit_applications_tenant_obligation", "tenant_id", "obligation_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    applied_by: Mapped[str] = mapped_column(String(255), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditNoteReversal(Base):
    """An approved credit taken back whole. The note and its applications stay
    as they were; this row says they no longer count. Append-only."""

    __tablename__ = "credit_note_reversals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "credit_note_id", name="uq_credit_note_reversals_note"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{SCHEMA}.credit_notes.tenant_id", f"{SCHEMA}.credit_notes.id"],
            ondelete="RESTRICT",
            name="fk_credit_note_reversals_note",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reason: Mapped[str] = mapped_column(String(2000), nullable=False)
    reversed_by: Mapped[str] = mapped_column(String(255), nullable=False)
    reversed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditApplicationReversal(Base):
    """One application of a credit taken back. The application stays; this row
    says it no longer counts, and the database gives the credit back from it.
    Append-only."""

    __tablename__ = "credit_application_reversals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "application_id",
            name="uq_credit_application_reversals_application",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            [
                f"{SCHEMA}.credit_applications.tenant_id",
                f"{SCHEMA}.credit_applications.id",
            ],
            ondelete="RESTRICT",
            name="fk_credit_application_reversals_application",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    application_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reason: Mapped[str] = mapped_column(String(2000), nullable=False)
    reversed_by: Mapped[str] = mapped_column(String(255), nullable=False)
    reversed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SettlementObservation(Base):
    __tablename__ = "settlement_observations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_settlement_observations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_reference",
            "source_version",
            name="uq_settlement_observations_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_settlement_observations_tenant_obligation",
        ),
        CheckConstraint(
            "amount > 0", name="ck_settlement_observations_amount_positive"
        ),
        Index(
            "ix_settlement_observations_tenant_obligation", "tenant_id", "obligation_id"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class AccountingReceipt(Base):
    __tablename__ = "accounting_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_accounting_receipts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "document_kind",
            "document_id",
            name="uq_accounting_receipts_document",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    document_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    consequence_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    accounting_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalInvoiceReceipt(Base):
    """Permanent original-recognition evidence; never a contemporary GL receipt."""

    __tablename__ = "historical_invoice_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_invoice_receipts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "invoice_id", name="uq_historical_invoice_receipts_invoice"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_invoice_id",
            name="uq_historical_invoice_receipts_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            name="fk_historical_invoice_receipts_invoice",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            name="fk_historical_invoice_receipts_obligation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.liability_events.tenant_id", f"{SCHEMA}.liability_events.id"],
            name="fk_historical_invoice_receipts_event",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_invoice_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    facts_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(68), nullable=False
    )
    source_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    original_posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SupplierPayment(Base, TimestampMixin):
    """A governed proposal to settle supplier obligations from one cash account.

    DRAFT -> APPROVED -> RECORDED, or CANCELLED from DRAFT/APPROVED. RECORDED
    asserts that money left through an external channel; it is not an execution.
    """

    __tablename__ = "supplier_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_supplier_payments_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "number", name="uq_supplier_payments_tenant_number"
        ),
        UniqueConstraint(
            "tenant_id", "reference_key", name="uq_supplier_payments_reference_key"
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_supplier_payments_currency"
        ),
        CheckConstraint("exchange_rate > 0", name="ck_supplier_payments_rate_positive"),
        CheckConstraint(
            "gross_amount > 0 AND wht_amount >= 0 AND wht_amount < gross_amount"
            " AND net_amount = gross_amount - wht_amount",
            name="ck_supplier_payments_amounts",
        ),
        CheckConstraint(
            SUPPLIER_PAYMENT_EVIDENCE_CHECK, name="ck_supplier_payments_evidence"
        ),
        CheckConstraint(SUPPLIER_PAYMENT_SOD_CHECK, name="ck_supplier_payments_sod"),
        CheckConstraint(
            SUPPLIER_PAYMENT_WITHHOLDING_CHECK, name="ck_supplier_payments_withholding"
        ),
        Index("ix_supplier_payments_tenant_supplier", "tenant_id", "supplier_ref"),
        Index("ix_supplier_payments_tenant_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    number: Mapped[str] = mapped_column(String(50), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The supplier's account as it stood at approval.
    supplier_bank_account_id: Mapped[UUID | None] = mapped_column(Uuid())
    supplier_bank_number_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    supplier_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    cash_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    payer_instrument_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    wht_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: The company's answer at approval, whom the tax is for and what it was
    #: worked out on (`WithholdingDecision`); the tax and the net stand above.
    withholding_answer: Mapped[str | None] = mapped_column(String(8))
    withholding_authority: Mapped[UUID | None] = mapped_column(Uuid())
    withholding_base: Mapped[Decimal | None] = mapped_column(MONEY)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    separation_enforced: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    status: Mapped[SupplierPaymentStatus] = mapped_column(
        _enum(SupplierPaymentStatus, "payables_supplier_payment_status"),
        nullable=False,
        default=SupplierPaymentStatus.DRAFT,
        server_default=SupplierPaymentStatus.DRAFT.value,
    )
    prepared_by: Mapped[str] = mapped_column(String(255), nullable=False)
    prepared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approval_reference: Mapped[str | None] = mapped_column(String(255))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bank_reference: Mapped[str | None] = mapped_column(String(255))
    #: `references.take`; empty on payments recorded before it was kept.
    reference_key: Mapped[str | None] = mapped_column(String(600))
    recorded_by: Mapped[str | None] = mapped_column(String(255))
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[str | None] = mapped_column(String(255))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    reversed_by: Mapped[str | None] = mapped_column(String(255))
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reversal_reason: Mapped[str | None] = mapped_column(Text)
    reversal_date: Mapped[date | None] = mapped_column(Date)


class SupplierPaymentAllocation(Base):
    __tablename__ = "supplier_payment_allocations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_payment_allocations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "payment_id",
            "line_number",
            name="uq_supplier_payment_allocations_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "payment_id",
            "obligation_id",
            name="uq_supplier_payment_allocations_obligation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            [f"{SCHEMA}.supplier_payments.tenant_id", f"{SCHEMA}.supplier_payments.id"],
            ondelete="RESTRICT",
            name="fk_supplier_payment_allocations_payment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_supplier_payment_allocations_obligation",
        ),
        CheckConstraint("amount > 0", name="ck_supplier_payment_allocations_amount"),
        Index(
            "ix_supplier_payment_allocations_tenant_obligation",
            "tenant_id",
            "obligation_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    payment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SupplierPaymentWithholding(Base):
    __tablename__ = "supplier_payment_withholdings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_payment_withholdings_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "payment_id",
            "line_number",
            name="uq_supplier_payment_withholdings_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            [f"{SCHEMA}.supplier_payments.tenant_id", f"{SCHEMA}.supplier_payments.id"],
            ondelete="RESTRICT",
            name="fk_supplier_payment_withholdings_payment",
        ),
        CheckConstraint("amount > 0", name="ck_supplier_payment_withholdings_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    payment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    certificate_ref: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class InvoiceRecognition(Base):
    """Permanent record that an imported APPROVED invoice was recognized."""

    __tablename__ = "invoice_recognitions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_invoice_recognitions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "invoice_id", name="uq_invoice_recognitions_invoice"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_invoice_id",
            name="uq_invoice_recognitions_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_invoice_recognitions_invoice",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    recognized_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approval_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_invoice_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    facts_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    recognized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalSettlementRecord(Base):
    """One immutable legacy settlement of an admitted historical invoice."""

    __tablename__ = "historical_settlements"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_settlements_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "receipt_id",
            "line_number",
            name="uq_historical_settlements_number",
        ),
        # A legacy allocation settles exactly one invoice, across all admissions.
        UniqueConstraint(
            "tenant_id",
            "source_settlement_id",
            name="uq_historical_settlements_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "receipt_id"],
            [
                f"{SCHEMA}.historical_invoice_receipts.tenant_id",
                f"{SCHEMA}.historical_invoice_receipts.id",
            ],
            ondelete="RESTRICT",
            name="fk_historical_settlements_receipt",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.payment_obligations.tenant_id",
                f"{SCHEMA}.payment_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_historical_settlements_obligation",
        ),
        CheckConstraint(
            "applied_amount > 0 AND withholding_amount >= 0"
            " AND withholding_amount <= applied_amount",
            name="ck_historical_settlements_amounts",
        ),
        CheckConstraint("exchange_rate > 0", name="ck_historical_settlements_rate"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_settlement_id: Mapped[str] = mapped_column(String(255), nullable=False)
    payment_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    settled_on: Mapped[date] = mapped_column(Date, nullable=False)
    applied_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    withholding_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    source_row_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    source_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class TaxDeferralPolicy(Base):
    """Owner fact: tax booked to one account is deferred and released on payment."""

    __tablename__ = "tax_deferral_policies"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_deferral_policies_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "deferral_account_ref",
            name="uq_tax_deferral_policies_deferral",
        ),
        CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name="ck_tax_deferral_policies_accounts",
        ),
        CheckConstraint(
            "minor_units >= 0 AND minor_units <= 6",
            name="ck_tax_deferral_policies_minor_units",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    release_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    declared_by: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    declared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SupplierPaymentTaxRelease(Base):
    """Deferred input tax released by one payment against one invoice.

    The account refs are copied from the policy at the moment of release, so the
    consequence is rebuilt from frozen rows and never from policy read later.
    """

    __tablename__ = "supplier_payment_tax_releases"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_payment_tax_releases_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "payment_id",
            "line_number",
            name="uq_supplier_payment_tax_releases_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "payment_id",
            "invoice_id",
            "deferral_account_ref",
            name="uq_supplier_payment_tax_releases_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            [f"{SCHEMA}.supplier_payments.tenant_id", f"{SCHEMA}.supplier_payments.id"],
            ondelete="RESTRICT",
            name="fk_supplier_payment_tax_releases_payment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_supplier_payment_tax_releases_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [
                f"{SCHEMA}.tax_deferral_policies.tenant_id",
                f"{SCHEMA}.tax_deferral_policies.id",
            ],
            ondelete="RESTRICT",
            name="fk_supplier_payment_tax_releases_policy",
        ),
        CheckConstraint("amount > 0", name="ck_supplier_payment_tax_releases_amount"),
        CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name="ck_supplier_payment_tax_releases_accounts",
        ),
        Index(
            "ix_supplier_payment_tax_releases_tenant_invoice", "tenant_id", "invoice_id"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    payment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    release_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalTaxDeferralRecord(Base):
    """Permanent, verifier-bound record of the deferral released before admission."""

    __tablename__ = "historical_tax_deferrals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_tax_deferrals_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "invoice_id",
            "deferral_account_ref",
            name="uq_historical_tax_deferrals_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_historical_tax_deferrals_invoice",
        ),
        CheckConstraint(
            "deferred_tax_total > 0 AND released_before_admission >= 0"
            " AND remaining >= 0"
            " AND remaining = deferred_tax_total - released_before_admission",
            name="ck_historical_tax_deferrals_amounts",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_invoice_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    facts_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(68), nullable=False
    )
    deferred_tax_total: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    released_before_admission: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    remaining: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalCreditReceipt(Base):
    """Permanent evidence that a historical overpayment was admitted as a credit."""

    __tablename__ = "historical_credit_receipts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_credit_receipts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "credit_note_id", name="uq_historical_credit_receipts_credit"
        ),
        UniqueConstraint(
            "tenant_id", "invoice_id", name="uq_historical_credit_receipts_invoice"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_invoice_id",
            name="uq_historical_credit_receipts_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{SCHEMA}.credit_notes.tenant_id", f"{SCHEMA}.credit_notes.id"],
            ondelete="RESTRICT",
            name="fk_historical_credit_receipts_credit",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_historical_credit_receipts_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.liability_events.tenant_id", f"{SCHEMA}.liability_events.id"],
            ondelete="RESTRICT",
            name="fk_historical_credit_receipts_event",
        ),
        CheckConstraint(
            "credit_amount > 0", name="ck_historical_credit_receipts_credit"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_invoice_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    facts_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    accounting_evidence_fingerprint: Mapped[str] = mapped_column(
        String(68), nullable=False
    )
    source_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    carried_evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    admitted_by: Mapped[str] = mapped_column(String(255), nullable=False)
    credit_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    carried_control_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    original_posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class HistoricalCreditSettlementRecord(Base):
    """One immutable legacy settlement of an overpaid historical invoice."""

    __tablename__ = "historical_credit_settlements"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_historical_credit_settlements_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "receipt_id",
            "line_number",
            name="uq_historical_credit_settlements_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_settlement_id",
            name="uq_historical_credit_settlements_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "receipt_id"],
            [
                f"{SCHEMA}.historical_credit_receipts.tenant_id",
                f"{SCHEMA}.historical_credit_receipts.id",
            ],
            ondelete="RESTRICT",
            name="fk_historical_credit_settlements_receipt",
        ),
        CheckConstraint(
            "applied_amount > 0 AND withholding_amount >= 0"
            " AND withholding_amount <= applied_amount",
            name="ck_historical_credit_settlements_amounts",
        ),
        CheckConstraint(
            "exchange_rate > 0", name="ck_historical_credit_settlements_rate"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_settlement_id: Mapped[str] = mapped_column(String(255), nullable=False)
    payment_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    settled_on: Mapped[date] = mapped_column(Date, nullable=False)
    applied_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    withholding_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    exchange_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    source_row_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    source_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_journal_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SupplierVisitBill(Base):
    """What payables keeps of a bill that has to do with visits: how our draft
    was made, what a person answered, and the credit a difference waits for."""

    __tablename__ = "supplier_visit_bills"
    __table_args__ = (
        UniqueConstraint("tenant_id", "bill_id", name="uq_supplier_visit_bills"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_supplier_visit_bills_tenant",
        ),
        nullable=False,
    )
    bill_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The bill as our press last left it: still the same, it takes later visits.
    made_digest: Mapped[str | None] = mapped_column(sa.String(80))
    #: "Not for visits", of the bill as it stood when a person said so.
    not_for_digest: Mapped[str | None] = mapped_column(sa.String(80))
    not_for_by: Mapped[str | None] = mapped_column(sa.String(64))
    #: The answer's own time: nothing else written on the note moves it.
    not_for_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    #: "take_off" or "leave", of this much unused advance.
    advances_choice: Mapped[str | None] = mapped_column(sa.String(8))
    advances_seen: Mapped[Decimal | None] = mapped_column(MONEY)
    #: A difference bill: our sheet's bill and the credit that takes it back.
    difference_of: Mapped[UUID | None] = mapped_column(Uuid())
    difference_credit: Mapped[UUID | None] = mapped_column(Uuid())
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        onupdate=sa.func.now(),
    )


class SupplierShare(Base):
    """A supplier as another application may read it; ``id`` is the supplier
    record's own."""

    __tablename__ = "supplier_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_supplier_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_supplier_shares_tenant",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(sa.String(320))
    phone: Mapped[str | None] = mapped_column(sa.String(80))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class CreditNoteTaxSplit(Base):
    """How one credit-note line's deferral-account tax splits at approval.

    ``deferred_amount`` reverses the deferral account; ``released_amount`` reverses
    the release account (the share of the invoice's VAT already claimed). Frozen, so
    the credit consequence is rebuilt from rows and never from later policy or state.
    """

    __tablename__ = "credit_note_tax_splits"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_credit_note_tax_splits_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "credit_note_id",
            "line_number",
            name="uq_credit_note_tax_splits_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{SCHEMA}.credit_notes.tenant_id", f"{SCHEMA}.credit_notes.id"],
            ondelete="RESTRICT",
            name="fk_credit_note_tax_splits_credit",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_credit_note_tax_splits_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [
                f"{SCHEMA}.tax_deferral_policies.tenant_id",
                f"{SCHEMA}.tax_deferral_policies.id",
            ],
            ondelete="RESTRICT",
            name="fk_credit_note_tax_splits_policy",
        ),
        CheckConstraint(
            "deferred_amount >= 0 AND released_amount >= 0"
            " AND deferred_amount + released_amount > 0",
            name="ck_credit_note_tax_splits_amounts",
        ),
        CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name="ck_credit_note_tax_splits_accounts",
        ),
        Index("ix_credit_note_tax_splits_tenant_invoice", "tenant_id", "invoice_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    release_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    deferred_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    released_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditApplicationTaxRelease(Base):
    """Deferred input tax released by one credit application (a sibling of the
    payment release rows, so payment rows and their keys stay untouched)."""

    __tablename__ = "credit_application_tax_releases"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_credit_application_tax_releases_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "application_id",
            "deferral_account_ref",
            name="uq_credit_application_tax_releases_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            [
                f"{SCHEMA}.credit_applications.tenant_id",
                f"{SCHEMA}.credit_applications.id",
            ],
            ondelete="RESTRICT",
            name="fk_credit_application_tax_releases_application",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_credit_application_tax_releases_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [
                f"{SCHEMA}.tax_deferral_policies.tenant_id",
                f"{SCHEMA}.tax_deferral_policies.id",
            ],
            ondelete="RESTRICT",
            name="fk_credit_application_tax_releases_policy",
        ),
        CheckConstraint("amount > 0", name="ck_credit_application_tax_releases_amount"),
        CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name="ck_credit_application_tax_releases_accounts",
        ),
        Index(
            "ix_credit_application_tax_releases_tenant_invoice",
            "tenant_id",
            "invoice_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    application_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    release_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


never_deleted("supplier_advance_tax_releases", "claimed input tax is evidence")


class SupplierAdvanceTaxRelease(Base):
    """Deferred input tax released by taking a paid advance off a bill (D-721).
    Signed: putting the advance back adds the same amounts negative, dated the
    day it was put back. Append-only."""

    __tablename__ = "supplier_advance_tax_releases"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_advance_tax_releases_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "use_id",
            "deferral_account_ref",
            "reverses",
            name="uq_supplier_advance_tax_releases_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "use_id"],
            [
                f"{SCHEMA}.supplier_advance_uses.tenant_id",
                f"{SCHEMA}.supplier_advance_uses.id",
            ],
            ondelete="RESTRICT",
            name="fk_supplier_advance_tax_releases_use",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            [f"{SCHEMA}.supplier_invoices.tenant_id", f"{SCHEMA}.supplier_invoices.id"],
            ondelete="RESTRICT",
            name="fk_supplier_advance_tax_releases_invoice",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [
                f"{SCHEMA}.tax_deferral_policies.tenant_id",
                f"{SCHEMA}.tax_deferral_policies.id",
            ],
            ondelete="RESTRICT",
            name="fk_supplier_advance_tax_releases_policy",
        ),
        CheckConstraint(
            "(reverses AND amount < 0) OR (NOT reverses AND amount > 0)",
            name="ck_supplier_advance_tax_releases_amount",
        ),
        CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name="ck_supplier_advance_tax_releases_accounts",
        ),
        Index(
            "ix_supplier_advance_tax_releases_tenant_invoice",
            "tenant_id",
            "invoice_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    use_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    deferral_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    release_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reverses: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    released_on: Mapped[date] = mapped_column(sa.Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ContractorWorkShare(Base):
    """A contractor's work as the finance application reads it; ``id`` is the
    record's own. Written only when one of these facts changes, so what finance
    answers does not send the line again."""

    __tablename__ = "contractor_work_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_contractor_work_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_contractor_work_shares_tenant",
        ),
        nullable=False,
    )
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    number: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    contractor: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    project: Mapped[UUID | None] = mapped_column(Uuid())
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    net: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    state: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    request: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    tick_only: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    #: The bill finance said it booked, said back to it after its restore.
    booked_on: Mapped[str | None] = mapped_column(sa.String(60))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class ContractorAnswerShare(Base):
    """What this application answers per received visit; ``id`` is the received
    line's. Written only when a fact changes."""

    __tablename__ = "contractor_answer_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_contractor_answer_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_contractor_answer_shares_tenant",
        ),
        nullable=False,
    )
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    #: The sender's own id of the line, and its own number of the visit.
    work: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    number: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    request: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    why: Mapped[str | None] = mapped_column(sa.String(40))
    bill: Mapped[str | None] = mapped_column(sa.String(60))
    reversed_bill: Mapped[str | None] = mapped_column(sa.String(60))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class ContractorInvoiceShare(Base):
    """A contractor's approved invoice as the application that pays reads it;
    ``id`` is the invoice's own. No name, address or bank account."""

    __tablename__ = "contractor_invoice_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_contractor_invoice_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_contractor_invoice_shares_tenant",
        ),
        nullable=False,
    )
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    number: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    contractor: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billed_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    due_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    net: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    what_for: Mapped[str] = mapped_column(sa.String(500), nullable=False)
    project: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    works: Mapped[list[str]] = mapped_column(sa.JSON(), nullable=False)
    approval: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    over_reason: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    answered: Mapped[str | None] = mapped_column(sa.String(12), nullable=True)
    what: Mapped[str] = mapped_column(
        sa.String(7), nullable=False, server_default="invoice"
    )
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class ContractorFormerRecipient(Base):
    """An application a published contractor line or invoice was sent to before
    another one. It is told that record's id, so that it drops its copy, and
    nothing else. On no page, list, export or search."""

    __tablename__ = "contractor_former_recipients"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_contractor_former_recipients_id"),
        UniqueConstraint(
            "tenant_id",
            "record_id",
            "application",
            name="uq_contractor_former_recipients_once",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_contractor_former_recipients_tenant",
        ),
        nullable=False,
    )
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)


# Who a published record was sent to before: only the list of its ids reads it.
# Shown only as part of a total on the money exceptions page.
table_words.say(
    SupplierAdvanceTaxRelease,
    read=("accounting.exception.read",),
    written_by=(
        "dotmac_payables.service:release_advance_tax",
        "dotmac_payables.service:take_back_advance_tax",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    ContractorFormerRecipient,
    written_by=("dotmac_payables.contractor_work:moved_on",),
    shown=False,
)
never_deleted("contractor_former_recipients", "a former recipient is never forgotten")


class InvoiceAnswerShare(Base):
    """What this application answers per received invoice; ``id`` is the
    offer's. Written only when a fact changes."""

    __tablename__ = "invoice_answer_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_invoice_answer_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_invoice_answer_shares_tenant",
        ),
        nullable=False,
    )
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    invoice: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    approval: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    why: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    bill: Mapped[str | None] = mapped_column(sa.String(60), nullable=True)
    billed: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    tax: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    paid: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    withheld: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    open_amount: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    #: Of a paid advance: what no bill has taken off and was not paid back.
    ahead_left: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    paid_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


ALL_MODELS = (
    ContractorInvoiceShare,
    ContractorFormerRecipient,
    InvoiceAnswerShare,
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceOffer,
    ContractorWorkShare,
    ContractorWork,
    ContractorMoney,
    ContractorReceived,
    ContractorUnknown,
    ContractorAnswerShare,
    SupplierOffer,
    SupplierShare,
    CreditNoteTaxSplit,
    CreditApplicationTaxRelease,
    SupplierAdvanceTaxRelease,
    TaxDeferralPolicy,
    SupplierPaymentTaxRelease,
    HistoricalTaxDeferralRecord,
    HistoricalCreditReceipt,
    HistoricalCreditSettlementRecord,
    InvoiceRecognition,
    HistoricalSettlementRecord,
    HistoricalInvoiceReceipt,
    SupplierInvoice,
    SupplierInvoiceLine,
    CreditNote,
    CreditNoteLine,
    PaymentObligation,
    LiabilityEvent,
    CreditApplication,
    CreditNoteReversal,
    CreditApplicationReversal,
    SettlementObservation,
    AccountingReceipt,
    SupplierPayment,
    SupplierPaymentAllocation,
    SupplierPaymentWithholding,
    SupplierBankAccount,
    SupplierTerms,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
    SupplierRefund,
    SupplierVisit,
    SupplierVisitBill,
)
TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


def metadata_table(name: str) -> sa.Table:
    return Base.metadata.tables[f"{SCHEMA}.{name}"]


#: What each id of this module is, where its column does not say it: a link to a
#: record, or an id that is no link, with why.
for _model, _column, _word in (
    (
        AccountingReceipt,
        "document_id",
        reference(
            "Document", why="any kind of payables document; the kind stands beside it"
        ),
    ),
    (
        SupplierPayment,
        "supplier_bank_account_id",
        reference(
            "Supplier bank account", why="the supplier's account as it was chosen"
        ),
    ),
    (
        SupplierPayment,
        "withholding_authority",
        reference(
            "Authority tax is withheld for",
            why="Tax is optional: its place, as it was chosen at approval",
        ),
    ),
    (
        CreditNote,
        "original_invoice_id",
        reference(
            "Original invoice",
            why="a database key to supplier invoices, no record of its own",
        ),
    ),
    (
        HistoricalTaxDeferralRecord,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        HistoricalTaxDeferralRecord,
        "source_invoice_id",
        reference("Source invoice", why="the number the history came with"),
    ),
    (
        InvoiceRecognition,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        InvoiceRecognition,
        "source_invoice_id",
        reference("Source invoice", why="the number the history came with"),
    ),
    (
        PaymentObligation,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        SupplierInvoiceLine,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        SupplierInvoiceLine,
        "order_id",
        reference("Order", why="the purchase order, held by purchasing"),
    ),
    (
        SupplierInvoiceLine,
        "order_line_id",
        reference("Order line", why="the order's line, held by purchasing"),
    ),
    (
        SupplierInvoiceLine,
        "receipt_id",
        reference("Receipt", why="the goods receipt, held by purchasing"),
    ),
    (
        SupplierPaymentTaxRelease,
        "payment_id",
        reference(
            "Payment", why="a database key to supplier payments, no record of its own"
        ),
    ),
    (
        SupplierPaymentTaxRelease,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        SupplierPaymentTaxRelease,
        "policy_id",
        reference(
            "Policy",
            why="a database key to tax deferral policies, no record of its own",
        ),
    ),
    (
        SupplierPaymentWithholding,
        "payment_id",
        reference(
            "Payment", why="a database key to supplier payments, no record of its own"
        ),
    ),
    (
        CreditApplication,
        "credit_note_id",
        reference(
            "Credit note", why="a database key to credit notes, no record of its own"
        ),
    ),
    (
        CreditNoteReversal,
        "credit_note_id",
        reference(
            "Credit note", why="a database key to credit notes, no record of its own"
        ),
    ),
    (
        CreditApplicationReversal,
        "application_id",
        reference(
            "Application",
            why="a database key to credit applications, no record of its own",
        ),
    ),
    (
        CreditApplication,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        CreditNoteLine,
        "credit_note_id",
        reference(
            "Credit note", why="a database key to credit notes, no record of its own"
        ),
    ),
    (
        CreditNoteTaxSplit,
        "credit_note_id",
        reference(
            "Credit note", why="a database key to credit notes, no record of its own"
        ),
    ),
    (
        CreditNoteTaxSplit,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        CreditNoteTaxSplit,
        "policy_id",
        reference(
            "Policy",
            why="a database key to tax deferral policies, no record of its own",
        ),
    ),
    (
        LiabilityEvent,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        LiabilityEvent,
        "document_id",
        reference(
            "Document", why="any kind of payables document; the kind stands beside it"
        ),
    ),
    (
        SettlementObservation,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        SupplierPaymentAllocation,
        "payment_id",
        reference(
            "Payment", why="a database key to supplier payments, no record of its own"
        ),
    ),
    (
        SupplierPaymentAllocation,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        SupplierAdvanceTaxRelease,
        "use_id",
        reference(
            "Advance settlement",
            why="a database key to the advance taken off, beside its release",
        ),
    ),
    (
        SupplierAdvanceTaxRelease,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        SupplierAdvanceTaxRelease,
        "policy_id",
        reference(
            "Policy",
            why="a database key to tax deferral policies, no record of its own",
        ),
    ),
    (
        CreditApplicationTaxRelease,
        "application_id",
        reference(
            "Application",
            why="a database key to credit applications, no record of its own",
        ),
    ),
    (
        CreditApplicationTaxRelease,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        CreditApplicationTaxRelease,
        "policy_id",
        reference(
            "Policy",
            why="a database key to tax deferral policies, no record of its own",
        ),
    ),
    (
        HistoricalCreditReceipt,
        "credit_note_id",
        reference(
            "Credit note", why="a database key to credit notes, no record of its own"
        ),
    ),
    (
        HistoricalCreditReceipt,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        HistoricalCreditReceipt,
        "event_id",
        reference(
            "Event", why="a database key to liability events, no record of its own"
        ),
    ),
    (
        HistoricalCreditReceipt,
        "source_invoice_id",
        reference("Source invoice", why="the number the history came with"),
    ),
    (
        HistoricalInvoiceReceipt,
        "invoice_id",
        reference(
            "Invoice", why="a database key to supplier invoices, no record of its own"
        ),
    ),
    (
        HistoricalInvoiceReceipt,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        HistoricalInvoiceReceipt,
        "event_id",
        reference(
            "Event", why="a database key to liability events, no record of its own"
        ),
    ),
    (
        HistoricalInvoiceReceipt,
        "source_invoice_id",
        reference("Source invoice", why="the number the history came with"),
    ),
    (
        HistoricalCreditSettlementRecord,
        "receipt_id",
        reference(
            "Receipt",
            why="a database key to historical credit receipts, no record of its own",
        ),
    ),
    (
        HistoricalCreditSettlementRecord,
        "source_settlement_id",
        reference("Source settlement", why="the number the history came with"),
    ),
    (
        HistoricalSettlementRecord,
        "receipt_id",
        reference(
            "Receipt",
            why="a database key to historical invoice receipts, no record of its own",
        ),
    ),
    (
        HistoricalSettlementRecord,
        "obligation_id",
        reference(
            "Obligation",
            why="a database key to payment obligations, no record of its own",
        ),
    ),
    (
        HistoricalSettlementRecord,
        "source_settlement_id",
        reference("Source settlement", why="the number the history came with"),
    ),
    *(
        (
            SupplierVisit,
            _column,
            reference(_label, why=_why),
        )
        for _column, _label, _why in (
            ("visit_id", "Visit", "a visit is work orders'; its number stands beside"),
            ("bill_id", "Supplier bill", "the bill it is on, or none"),
            ("line_id", "Bill line", "the line of our own draft, or none"),
        )
    ),
    *(
        (
            SupplierVisitBill,
            _column,
            reference(_label, why=_why),
        )
        for _column, _label, _why in (
            ("bill_id", "Supplier bill", "the bill these facts are of"),
            ("difference_of", "Sheet bill", "the sheet the difference belongs to"),
            ("difference_credit", "Credit", "the credit that takes the sheet back"),
        )
    ),
):
    _model.__table__.c[_column].info.update(_word.column.info)


# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md).
_SERVICE = "dotmac_payables.service:"
_BILL_BOOKS = ("payables.supplier_bill.book", "payables.supplier_bill.approve")
#: A credit is taken off a bill: by the credit, by a bill's reversal, or by hand.
_CREDIT_TAKEN_OFF = (
    "payables.supplier_credit.book",
    "payables.supplier_bill.reverse",
    "payables.supplier_credit_use.apply",
)
_UNPAID_AND_PAID_HISTORY = (
    f"{_SERVICE}admit_historical_unpaid_invoice",
    f"{_SERVICE}admit_historical_settled_invoice",
)

# A booked line: the bill page's tax section says its tax, the tax register shows
# it while its tax is held, and the exceptions page the tax totals.
table_words.say(
    SupplierInvoiceLine,
    read=(
        "payables.supplier_bill.read",
        "tax.report.read",
        "tax.report.export",
        "accounting.exception.read",
    ),
    written_by=_BILL_BOOKS,
    sees=table_words.STAFF,
)
# The supplier's statement and its download, and the money exceptions page.
table_words.say(
    LiabilityEvent,
    read=(
        "payables.report.read",
        "payables.report.export",
        "accounting.exception.read",
    ),
    written_by=(
        *_BILL_BOOKS,
        "payables.supplier_bill.reverse",
        "payables.supplier_credit.book",
        "payables.supplier_credit.reverse",
        "payables.supplier_payment.pay",
        "payables.supplier_payment.reverse",
        "payables.supplier_advance_use.apply",
        "payables.supplier_advance_use.reverse",
        "payables.supplier_refund.record",
        "payables.supplier_refund.reverse",
        f"{_SERVICE}record_settlement",
        f"{_SERVICE}recognize_approved_invoice",
        *_UNPAID_AND_PAID_HISTORY,
        f"{_SERVICE}admit_historical_supplier_credit",
    ),
    sees=table_words.STAFF,
)
# What is left to pay: the ageing report, the bill list's "paid", and the money
# exceptions page.
table_words.say(
    PaymentObligation,
    read=(
        "payables.report.read",
        "payables.report.export",
        "payables.supplier_bill.read",
        "accounting.exception.read",
    ),
    written_by=(
        *_BILL_BOOKS,
        "payables.supplier_bill.reverse",
        "payables.supplier_credit.book",
        "payables.supplier_credit.reverse",
        "payables.supplier_credit_use.apply",
        "payables.supplier_credit_use.reverse",
        "payables.supplier_payment.pay",
        "payables.supplier_payment.reverse",
        "payables.supplier_advance_use.apply",
        "payables.supplier_advance_use.reverse",
        f"{_SERVICE}record_settlement",
        f"{_SERVICE}recognize_approved_invoice",
        *_UNPAID_AND_PAID_HISTORY,
    ),
    sees="a vendor's person only whether their own bill is paid",
)
# Shown on the money exceptions page (a record or a total) where a check or a
# control total finds the figures disagreeing.
for _model, _written_by in (
    (CreditApplication, _CREDIT_TAKEN_OFF),
    (CreditApplicationReversal, ("payables.supplier_credit_use.reverse",)),
    (CreditNoteReversal, ("payables.supplier_credit.reverse",)),
    (SupplierPaymentAllocation, ("payables.supplier_payment.approve",)),
    (SupplierPaymentWithholding, ("payables.supplier_payment.approve",)),
    (SupplierPaymentTaxRelease, ("payables.supplier_payment.pay",)),
    # a credit brought over is left out of the check of what is left of credits
    (HistoricalCreditReceipt, (f"{_SERVICE}admit_historical_supplier_credit",)),
):
    table_words.say(
        _model,
        read=("accounting.exception.read",),
        written_by=_written_by,
        sees=table_words.STAFF,
    )
# Also in the tax held on the tax register and its download.
for _model, _written_by in (
    (
        CreditNoteLine,
        ("payables.supplier_credit.book", "payables.supplier_bill.reverse"),
    ),
    (
        CreditNoteTaxSplit,
        ("payables.supplier_credit.book", "payables.supplier_bill.reverse"),
    ),
    (CreditApplicationTaxRelease, _CREDIT_TAKEN_OFF),
):
    table_words.say(
        _model,
        read=("accounting.exception.read", "tax.report.read", "tax.report.export"),
        written_by=_written_by,
        sees=table_words.STAFF,
    )
# The tax register's held tax leaves out what was released before it came over.
table_words.say(
    HistoricalTaxDeferralRecord,
    read=("tax.report.read", "tax.report.export"),
    written_by=(f"{_SERVICE}admit_historical_tax_deferral",),
    sees=table_words.STAFF,
)
for _model, _written_by in (
    (
        SettlementObservation,
        ("payables.supplier_payment.pay", f"{_SERVICE}record_settlement"),
    ),
    (HistoricalInvoiceReceipt, _UNPAID_AND_PAID_HISTORY),
    (HistoricalSettlementRecord, _UNPAID_AND_PAID_HISTORY),
    (
        HistoricalCreditSettlementRecord,
        (f"{_SERVICE}admit_historical_supplier_credit",),
    ),
    (InvoiceRecognition, (f"{_SERVICE}recognize_approved_invoice",)),
):
    table_words.say(_model, written_by=_written_by, shown=False)

# What another application reads of a contractor's invoice, and the answer to
# one. Each is rewritten from what is done here; a row is never removed.
for _model, _right, _writer in (
    (
        ContractorInvoiceShare,
        "payables.contractor_invoice.share",
        "dotmac_payables.contractor_invoice:publish",
    ),
    (
        InvoiceAnswerShare,
        "payables.contractor_invoice_answer.share",
        "dotmac_payables.invoice_offers:_answer_one",
    ),
):
    table_words.say(
        _model,
        read=(_right,),
        written_by=(_writer,),
        sees="only the application it was sent to",
    )
never_deleted("contractor_invoice_shares", "what was sent for payment is kept")
never_deleted("invoice_answer_shares", "what was answered is kept")

# ------------------------------------------------ a supplier's number, once


_HOLDING = ("draft", "waiting", "booked")


def starts_numbers_yearly(session: Session, tenant_id: UUID, supplier: str) -> bool:
    """Whether a person said this supplier starts its numbers again each year."""
    from dotmac_payables.records import SupplierTerms

    try:
        party = UUID(supplier)
    except ValueError:
        return False
    return bool(
        session.scalar(
            sa.select(SupplierTerms.number_restarts_yearly).where(
                SupplierTerms.tenant_id == tenant_id, SupplierTerms.supplier == party
            )
        )
    )


def _sent_to(
    session: Session, tenant_id: UUID, supplier: UUID, key: str, year: int
) -> str:
    """The application an approved contractor's invoice with this number went
    to and has not refused: it is billed there, not here."""
    from dotmac_payables.invoice_records import ContractorInvoice, InvoiceStatus
    from dotmac_payables.match import document_key

    for theirs, dated, application, answer in session.execute(
        sa.select(
            ContractorInvoice.their_number,
            ContractorInvoice.billed_on,
            ContractorInvoice.application,
            ContractorInvoice.answer,
        ).where(
            ContractorInvoice.tenant_id == tenant_id,
            ContractorInvoice.supplier == supplier,
            ContractorInvoice.status == InvoiceStatus.APPROVED,
            # an advance's number is no bill's number
            ContractorInvoice.what == "invoice",
        )
    ):
        if answer == "refused" or (year and dated.year != year):
            continue
        if document_key(theirs) == key:
            return str(application)
    return ""


def _reserve(
    session: Session,
    tenant_id: UUID,
    supplier: str,
    number: str,
    own: str,
    year: int,
) -> None:
    """One supplier number is on one bill, however it is typed and however the
    bill arrived: a draft, one waiting, a booked one, an imported invoice.
    Cancelling or reversing frees it. ``own`` is the bill being saved; ``year``
    is that of its date where the supplier's numbers start again, else 0."""
    # the matching imports these records
    from dotmac_payables.match import document_key

    key = document_key(number)
    if session.get_bind().dialect.name == "postgresql":
        # two saves of one number go one after the other
        session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"payables.supplier_number:{tenant_id}:{supplier}:{key}"},
        )
    try:
        party: UUID | None = UUID(supplier)
    except ValueError:
        party = None
    bills = (
        []
        if party is None
        else session.execute(
            sa.select(
                SupplierBill.id,
                SupplierBill.number,
                SupplierBill.supplier_number,
                SupplierBill.billed_on,
            ).where(
                SupplierBill.tenant_id == tenant_id,
                SupplierBill.supplier == party,
                SupplierBill.status.in_(_HOLDING),
            )
        ).all()
    )
    for bill_id, held_on, theirs, billed_on in bills:
        if year and billed_on.year != year:
            continue
        if str(bill_id) != own and document_key(theirs) == key:
            raise ConflictError(
                f"this supplier's number is already on a bill ({held_on}): open "
                "that one, or cancel it first"
            )
    if party is not None and (sent := _sent_to(session, tenant_id, party, key, year)):
        raise ConflictError(f"It was sent to {sent}.")
    invoices = session.execute(
        sa.select(
            SupplierInvoice.number,
            SupplierInvoice.supplier_document_number,
            SupplierInvoice.procurement_ref,
            SupplierInvoice.invoice_date,
        ).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.supplier_ref == supplier,
            SupplierInvoice.supplier_document_number.is_not(None),
            SupplierInvoice.status != InvoiceStatus.VOID,
            SupplierInvoice.reversed_at.is_(None),
        )
    ).all()
    for held_on, theirs, source, dated in invoices:
        if year and dated.year != year:
            continue
        if source != f"supplier_bill:{own}" and document_key(theirs) == key:
            raise ConflictError(
                f"this supplier's number is already on a bill ({held_on})"
            )


def _reserve_credit(
    session: Session,
    tenant_id: UUID,
    supplier: str,
    number: str,
    own: tuple[str, str],
    year: int,
) -> None:
    """A supplier's credit note number is typed once, asked at saving as for
    bills. ``own``: the id and number of the record being saved."""
    from dotmac_payables.match import document_key

    key = document_key(number)
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"payables.supplier_credit:{tenant_id}:{supplier}:{key}"},
        )
    try:
        party: UUID | None = UUID(supplier)
    except ValueError:
        party = None
    typed = (
        []
        if party is None
        else session.execute(
            sa.select(
                SupplierCredit.id,
                SupplierCredit.number,
                SupplierCredit.supplier_number,
                SupplierCredit.credited_on,
            ).where(
                SupplierCredit.tenant_id == tenant_id,
                SupplierCredit.supplier == party,
                SupplierCredit.status.in_(_HOLDING),
            )
        ).all()
    )
    booked = session.execute(
        sa.select(
            CreditNote.number,
            CreditNote.supplier_document_number,
            CreditNote.credit_date,
        ).where(
            CreditNote.tenant_id == tenant_id,
            CreditNote.supplier_ref == supplier,
            CreditNote.supplier_document_number.is_not(None),
        )
    ).all()
    held = [
        (record, theirs, dated)
        for found, record, theirs, dated in typed
        if str(found) != own[0]
    ]
    # its own booked note carries the record's number
    held += [x for x in booked if x[0] != own[1].upper()]
    for held_on, theirs, dated in held:
        if (not year or dated.year == year) and document_key(theirs) == key:
            raise ConflictError(
                f"this supplier's number is already on a credit note ({held_on})"
            )


@sa.event.listens_for(Session, "before_flush")
def _number_reserved(
    session: Session, flush_context: object, instances: object
) -> None:
    """On every road: typed, from a file, drafted, imported and booked."""
    saved: set[tuple[object, ...]] = set()
    with session.no_autoflush:
        for row in (*session.new, *session.dirty):
            if isinstance(row, CreditNote) and row in session.new:
                if row.credit_date is not None and starts_numbers_yearly(
                    session, row.tenant_id, row.supplier_ref
                ):
                    row.number_year = row.credit_date.year
                continue
            if isinstance(row, SupplierCredit):
                state = sa.inspect(row)
                if row not in session.new and not any(
                    state.attrs[name].history.has_changes()
                    for name in ("supplier", "supplier_number", "credited_on")
                ):
                    continue
                if str(row.status or "draft") not in _HOLDING:
                    continue
                if not row.supplier_number:
                    continue
                supplier = str(row.supplier)
                yearly = row.credited_on is not None and starts_numbers_yearly(
                    session, row.tenant_id, supplier
                )
                from dotmac_payables.match import document_key

                # two in one save are not yet in the database
                mine = (
                    "credit",
                    row.tenant_id,
                    supplier,
                    document_key(row.supplier_number),
                    row.credited_on.year if yearly else 0,
                )
                if mine in saved:
                    raise ConflictError(
                        "this supplier's number is already on a credit note"
                    )
                saved.add(mine)
                _reserve_credit(
                    session,
                    row.tenant_id,
                    supplier,
                    row.supplier_number,
                    (str(row.id), str(row.number or "")),
                    row.credited_on.year if yearly else 0,
                )
                continue
            if isinstance(row, SupplierBill):
                state = sa.inspect(row)
                if row not in session.new and not any(
                    state.attrs[name].history.has_changes()
                    for name in ("supplier", "supplier_number", "billed_on")
                ):
                    continue
                if str(row.status or "draft") not in _HOLDING:
                    continue
                supplier, number = str(row.supplier), row.supplier_number
                own = str(row.id)
                dated = row.billed_on
            elif isinstance(row, SupplierInvoice) and row in session.new:
                supplier, number = row.supplier_ref, row.supplier_document_number
                own = str(row.procurement_ref or "").removeprefix("supplier_bill:")
                dated = row.invoice_date
            else:
                continue
            if not number:
                continue
            yearly = dated is not None and starts_numbers_yearly(
                session, row.tenant_id, supplier
            )
            year = dated.year if yearly else 0
            if isinstance(row, SupplierInvoice):
                row.number_year = year
            # two in one save are not yet in the database
            if isinstance(row, SupplierBill):
                from dotmac_payables.match import document_key

                mine = (row.tenant_id, supplier, document_key(number), year)
                if mine in saved:
                    raise ConflictError("this supplier's number is already on a bill")
                saved.add(mine)
            _reserve(session, row.tenant_id, supplier, number, own, year)


__all__ = [
    "ALL_MODELS",
    "SUPPLIER_PAYMENT_EVIDENCE_CHECK",
    "SUPPLIER_PAYMENT_SOD_CHECK",
    "TABLES",
    "AccountingReceipt",
    "CreditApplication",
    "CreditApplicationReversal",
    "CreditApplicationTaxRelease",
    "CreditNote",
    "CreditNoteLine",
    "CreditNoteReversal",
    "CreditNoteTaxSplit",
    "HistoricalCreditReceipt",
    "HistoricalCreditSettlementRecord",
    "HistoricalInvoiceReceipt",
    "HistoricalSettlementRecord",
    "HistoricalTaxDeferralRecord",
    "InvoiceRecognition",
    "LiabilityEvent",
    "PaymentObligation",
    "SettlementObservation",
    "SupplierAdvanceTaxRelease",
    "SupplierInvoice",
    "SupplierInvoiceLine",
    "SupplierPayment",
    "SupplierPaymentAllocation",
    "SupplierPaymentTaxRelease",
    "SupplierPaymentWithholding",
    "TaxDeferralPolicy",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(
    CreditNote.supplier_ref,
    holds("supplier credit note in progress", "status IN ('DRAFT', 'SUBMITTED')"),
)
says(LiabilityEvent.supplier_ref, ignored("money, kept in the name it was made in"))
says(
    SupplierInvoice.supplier_ref,
    holds("supplier invoice in progress", "status IN ('DRAFT', 'SUBMITTED')"),
)
says(
    SupplierPayment.supplier_ref,
    holds("supplier payment not recorded", "status IN ('DRAFT', 'APPROVED')"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ContractorWorkShare,
        "contractor",
        reference(
            "Contractor",
            why=(
                "The contractor's id in the suppliers list published to that "
                "application."
            ),
        ),
    ),
    (
        ContractorWorkShare,
        "project",
        reference(
            "Project",
            why=("The project of the work, where projects are on; no database " "key."),
        ),
    ),
    (
        ContractorInvoiceShare,
        "contractor",
        reference(
            "Contractor",
            why=(
                "The contractor's id in the suppliers list published to that "
                "application."
            ),
        ),
    ),
    (
        ContractorInvoiceShare,
        "project",
        reference(
            "Project",
            why=(
                "The project of the invoice, where projects are on; no database " "key."
            ),
        ),
    ),
    (
        ContractorFormerRecipient,
        "record_id",
        reference(
            "Published record",
            why=(
                "The published line or invoice that moved to another "
                "application; no database key."
            ),
        ),
    ),
    (
        SupplierInvoiceLine,
        "tax_code_id",
        reference("Tax code", why="A tax code of the tax module; no database key."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
