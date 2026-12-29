"""Payment intent persistence contract.

Money is `Numeric`, never float, and every amount column travels with its own
ISO-4217 code and authoritative minor-unit scale — the module refuses to compare
or add amounts across currencies rather than assuming a tenant default (ADR-0003).
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    amount,
    choice,
    currency,
    day,
    described,
    existing,
    kept,
    moment,
    none,
    reference,
)
from dotmac_kernel.doctype import kind as declare_kind

# some records have a column called ``reference``
from dotmac_kernel.doctype import reference as refers_to
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy import (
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
    event,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_payments.contracts import (
    REFUND_OUTCOME_KINDS,
    AdminCorrectionDirection,
    AttentionReason,
    CashOutcomeKind,
    CashOutcomeState,
    ConfirmationSource,
    Conflict,
    PaymentIntentStatus,
    TransferProofState,
)

SCHEMA = module_schema("payments")

MONEY = Numeric(20, 6)


def _enum(python_type: type[enum.StrEnum], name: str) -> sa.Enum:
    return sa.Enum(
        python_type,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


class PaymentIntent(Base, TimestampMixin):
    __tablename__ = "payment_intents"
    __table_args__ = (
        # The PostgreSQL migration additionally rejects POSIX whitespace-only
        # targets. The portable metadata check serves the SQLite unit adapter;
        # the public command rejects all Python whitespace before persistence.
        CheckConstraint(
            "purpose != 'PURCHASE_FUNDING' OR "
            "(target_reference IS NOT NULL AND length(trim(target_reference)) > 0)",
            name="ck_payment_intents_purchase_target",
        ),
        # PostgreSQL checks the form of the word; this is the portable part.
        CheckConstraint(
            "length(purpose) BETWEEN 3 AND 30", name="ck_payment_intents_purpose"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_payment_intents_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "reference", name="uq_payment_intents_tenant_reference"
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_payment_intents_currency"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_payment_intents_minor_units"
        ),
        CheckConstraint(
            "requested_amount > 0", name="ck_payment_intents_requested_positive"
        ),
        Index("ix_payment_intents_tenant_payer", "tenant_id", "payer_reference"),
        Index("ix_payment_intents_tenant_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(120), nullable=False)
    payer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    target_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    #: a code of ``payments.purposes``; fixed once the row is made
    purpose: Mapped[str] = mapped_column(String(30), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    confirmed_amount: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    status: Mapped[PaymentIntentStatus] = mapped_column(
        _enum(PaymentIntentStatus, "payment_intent_status"), nullable=False
    )
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The connection that started it: the one asked about it, ever after.
    connection_id: Mapped[UUID | None] = refers_to(
        "Connection", why="The integrator's connection that started the payment."
    )
    #: Live money or a provider's test money, as that connection was.
    live: Mapped[bool | None] = mapped_column(Boolean)
    #: Which account that connection spoke for then: the provider's "not there"
    #: ends nothing once it speaks for another.
    account_mark: Mapped[str | None] = mapped_column(String(64))
    last_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When the provider last gave an answer about it, whatever it said.
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What the provider last said of it: "under_way", "paid" or "failed".
    provider_state: Mapped[str | None] = mapped_column(String(16))
    #: When the provider first said it doesn't know a reference in doubt, or a
    #: person said it was not taken: it is asked about the usual days from then.
    not_there_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: A pay link's ask: the typed e-mail address as a hash, never the address.
    payer_mark: Mapped[str | None] = mapped_column(String(64))
    #: That address was none of the customer's.
    another_payer: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    #: Slips are on screen and so recorded: they are deleted here, where each
    #: is seen, not by the database behind the record.
    proofs: Mapped[list[PaymentTransferProof]] = relationship(
        cascade="all, delete-orphan"
    )


class PaymentTransferProof(Base, TimestampMixin):
    __tablename__ = "payment_transfer_proofs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_transfer_proofs_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "submitted_reference",
            name="uq_transfer_proofs_tenant_submitted_reference",
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_transfer_proofs_currency"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_transfer_proofs_minor_units"
        ),
        CheckConstraint(
            "declared_amount > 0", name="ck_transfer_proofs_declared_positive"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "intent_id"],
            [f"{SCHEMA}.payment_intents.tenant_id", f"{SCHEMA}.payment_intents.id"],
            ondelete="CASCADE",
            name="fk_transfer_proofs_tenant_intent",
        ),
        Index("ix_transfer_proofs_tenant_intent", "tenant_id", "intent_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    intent_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    submitted_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    document_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    declared_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    state: Mapped[TransferProofState] = mapped_column(
        _enum(TransferProofState, "transfer_proof_state"), nullable=False
    )
    declared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sent_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    sent_from: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewer: Mapped[str | None] = mapped_column(String(160), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class PaymentConfirmation(Base, TimestampMixin):
    """Append-only correlation between an intent and an external settlement fact."""

    __tablename__ = "payment_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payment_confirmations_tenant_id_id"
        ),
        # Unconditional, unlike Sub's partial index on `provider_id IS NOT NULL`
        # — which left CRM-originated payments outside it and needed a second
        # index to close the double-record window. One rule, no gap class.
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "external_reference",
            name="uq_payment_confirmations_tenant_provider_external",
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_payment_confirmations_currency"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_payment_confirmations_minor_units"
        ),
        CheckConstraint(
            "confirmed_amount > 0", name="ck_payment_confirmations_amount_positive"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "intent_id"],
            [f"{SCHEMA}.payment_intents.tenant_id", f"{SCHEMA}.payment_intents.id"],
            ondelete="CASCADE",
            name="fk_payment_confirmations_tenant_intent",
        ),
        Index(
            "ix_payment_confirmations_tenant_intent_observed",
            "tenant_id",
            "intent_id",
            "observed_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    intent_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source: Mapped[ConfirmationSource] = mapped_column(
        _enum(ConfirmationSource, "payment_confirmation_source"), nullable=False
    )
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    external_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmed_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PaymentConfirmationImmutableError(RuntimeError):
    """Raised when append-only confirmation correlation is updated or deleted."""


@event.listens_for(PaymentConfirmation, "before_update")
@event.listens_for(PaymentConfirmation, "before_delete")
def _reject_confirmation_mutation(*_args: object) -> None:
    raise PaymentConfirmationImmutableError("payment confirmations are append-only")


class MerchantContext(Base):
    """Immutable human-reviewed configuration authority, not qualified cash."""

    __tablename__ = "merchant_contexts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_merchant_contexts_tenant_id"),
        UniqueConstraint(
            "tenant_id", "command_id", name="uq_merchant_contexts_command"
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until > effective_from",
            name="ck_merchant_contexts_interval",
        ),
        Index(
            "ix_merchant_contexts_transport",
            "tenant_id",
            "installation_reference",
            "capability_reference",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    environment: Mapped[str] = mapped_column(String(40), nullable=False)
    physical_merchant_id: Mapped[str] = mapped_column(String(160), nullable=False)
    installation_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    capability_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    config_revision_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    config_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(512), nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MerchantContextEnd(Base):
    """Append-only revocation/supersession; original reviewed facts survive."""

    __tablename__ = "merchant_context_ends"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_merchant_context_ends_tenant_id"),
        UniqueConstraint(
            "tenant_id", "command_id", name="uq_merchant_context_ends_command"
        ),
        UniqueConstraint(
            "tenant_id", "context_id", name="uq_merchant_context_ends_context"
        ),
        CheckConstraint(
            "(operation = 'REVOKE' AND replacement_context_id IS NULL) OR "
            "(operation = 'ACCEPT' AND replacement_context_id IS NOT NULL "
            "AND replacement_context_id <> context_id)",
            name="ck_merchant_context_ends_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "context_id"],
            [f"{SCHEMA}.merchant_contexts.tenant_id", f"{SCHEMA}.merchant_contexts.id"],
            ondelete="RESTRICT",
            name="fk_merchant_context_ends_context",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "replacement_context_id"],
            [f"{SCHEMA}.merchant_contexts.tenant_id", f"{SCHEMA}.merchant_contexts.id"],
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
            name="fk_merchant_context_ends_replacement",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    context_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    replacement_context_id: Mapped[UUID | None] = mapped_column(Uuid())
    evidence_reference: Mapped[str] = mapped_column(String(512), nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@event.listens_for(MerchantContext, "before_update")
@event.listens_for(MerchantContext, "before_delete")
@event.listens_for(MerchantContextEnd, "before_update")
@event.listens_for(MerchantContextEnd, "before_delete")
def _reject_merchant_context_mutation(*_args: object) -> None:
    raise Conflict("merchant review history is append-only")


class ProviderCashQualification(Base):
    """Append-only original provider cash qualification, never a ledger."""

    __tablename__ = "provider_cash_qualifications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_cash_tenant_id"),
        UniqueConstraint("tenant_id", "command_id", name="uq_provider_cash_command"),
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "environment",
            "physical_merchant_id",
            "transaction_kind",
            "transaction_id",
            name="uq_provider_cash_physical_transaction",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "context_id"],
            [f"{SCHEMA}.merchant_contexts.tenant_id", f"{SCHEMA}.merchant_contexts.id"],
            ondelete="RESTRICT",
            name="fk_provider_cash_context",
        ),
        CheckConstraint(
            "amount > 0 AND minor_units BETWEEN 0 AND 6 "
            "AND amount = round(amount,minor_units)",
            name="ck_provider_cash_money",
        ),
        CheckConstraint("status = 'succeeded'", name="ck_provider_cash_status"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    command_id: Mapped[UUID] = reference(
        "Command",
        why="The id the asker gave its command; kept as history.",
    )
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(512), nullable=False)
    evidence_schema_version: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    context_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    environment: Mapped[str] = mapped_column(String(40), nullable=False)
    physical_merchant_id: Mapped[str] = mapped_column(String(160), nullable=False)
    installation_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    capability_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    config_revision_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    config_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    transaction_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(160), nullable=False)
    checkout_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    source_namespace: Mapped[str] = mapped_column(String(80), nullable=False)
    source_key: Mapped[str] = mapped_column(String(160), nullable=False)
    source_version: Mapped[str] = mapped_column(String(80), nullable=False)
    provenance_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


@event.listens_for(ProviderCashQualification, "before_update")
@event.listens_for(ProviderCashQualification, "before_delete")
def _reject_provider_cash_mutation(*_args: object) -> None:
    raise Conflict("provider cash qualifications are append-only")


class RefundInstruction(Base):
    """Append-only instruction to return confirmed cash; never the provider call.

    Whether it still holds cash back is derived: an instruction releases its
    amount only once a `REFUND_FAILED` outcome has been observed for it. Nothing
    here is updated, so there is no status to drift.
    """

    __tablename__ = "refund_instructions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_refund_instructions_tenant_id"),
        UniqueConstraint(
            "tenant_id", "request_id", name="uq_refund_instructions_request"
        ),
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "provider_reference",
            name="uq_refund_instructions_provider_reference",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{SCHEMA}.payment_confirmations.tenant_id",
                f"{SCHEMA}.payment_confirmations.id",
            ],
            ondelete="RESTRICT",
            name="fk_refund_instructions_confirmation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "intent_id"],
            [f"{SCHEMA}.payment_intents.tenant_id", f"{SCHEMA}.payment_intents.id"],
            ondelete="RESTRICT",
            name="fk_refund_instructions_intent",
        ),
        CheckConstraint(
            "length(currency_code) = 3", name="ck_refund_instructions_currency"
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_refund_instructions_minor_units"
        ),
        CheckConstraint("amount > 0", name="ck_refund_instructions_amount_positive"),
        Index(
            "ix_refund_instructions_tenant_confirmation",
            "tenant_id",
            "confirmation_id",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    request_id: Mapped[UUID] = reference(
        "Request",
        why="The request this answers; history, kept without a key.",
    )
    confirmation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    intent_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    provider_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    instructed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


_REFUND_KIND_VALUES = ", ".join(
    f"'{value}'" for value in sorted(kind.value for kind in REFUND_OUTCOME_KINDS)
)


class PaymentCashOutcome(Base):
    """Append-only outcome observed after confirmation, matched or parked."""

    __tablename__ = "payment_cash_outcomes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_cash_outcomes_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "outcome_reference",
            name="uq_cash_outcomes_provider_reference",
        ),
        UniqueConstraint(
            "tenant_id", "correction_id", name="uq_cash_outcomes_correction"
        ),
        # One applied terminal outcome per instruction, enforced by the index so
        # that a completed and a failed observation cannot both be applied.
        Index(
            "uq_cash_outcomes_one_terminal",
            "tenant_id",
            "instruction_id",
            unique=True,
            postgresql_where=text(
                "state = 'OBSERVED' AND kind IN ('REFUND_COMPLETED', 'REFUND_FAILED')"
            ),
            sqlite_where=text(
                "state = 'OBSERVED' AND kind IN ('REFUND_COMPLETED', 'REFUND_FAILED')"
            ),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{SCHEMA}.payment_confirmations.tenant_id",
                f"{SCHEMA}.payment_confirmations.id",
            ],
            ondelete="RESTRICT",
            name="fk_cash_outcomes_confirmation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "instruction_id"],
            [
                f"{SCHEMA}.refund_instructions.tenant_id",
                f"{SCHEMA}.refund_instructions.id",
            ],
            ondelete="RESTRICT",
            name="fk_cash_outcomes_instruction",
        ),
        CheckConstraint("length(currency_code) = 3", name="ck_cash_outcomes_currency"),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_cash_outcomes_minor_units"
        ),
        CheckConstraint("amount > 0", name="ck_cash_outcomes_amount_positive"),
        CheckConstraint(
            "(kind = 'ADMIN_CORRECTION' AND correction_id IS NOT NULL "
            "AND direction IS NOT NULL AND approval_ref IS NOT NULL "
            "AND provider_type IS NULL AND outcome_reference IS NULL "
            "AND refund_reference IS NULL) OR "
            "(kind <> 'ADMIN_CORRECTION' AND correction_id IS NULL "
            "AND direction IS NULL AND approval_ref IS NULL "
            "AND provider_type IS NOT NULL AND outcome_reference IS NOT NULL "
            f"AND ((kind IN ({_REFUND_KIND_VALUES})) "
            "= (refund_reference IS NOT NULL)))",
            name="ck_cash_outcomes_identity",
        ),
        CheckConstraint(
            "(state = 'OBSERVED' AND attention_reason IS NULL "
            "AND confirmation_id IS NOT NULL "
            "AND confirmation_id = claimed_confirmation_id "
            f"AND ((kind IN ({_REFUND_KIND_VALUES})) "
            "= (instruction_id IS NOT NULL))) OR "
            "(state = 'ATTENTION_REQUIRED' AND attention_reason IS NOT NULL)",
            name="ck_cash_outcomes_state",
        ),
        Index(
            "ix_cash_outcomes_tenant_confirmation",
            "tenant_id",
            "claimed_confirmation_id",
        ),
        Index("ix_cash_outcomes_tenant_state", "tenant_id", "state"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[CashOutcomeKind] = mapped_column(
        _enum(CashOutcomeKind, "cash_outcome_kind"), nullable=False
    )
    state: Mapped[CashOutcomeState] = mapped_column(
        _enum(CashOutcomeState, "cash_outcome_state"), nullable=False
    )
    attention_reason: Mapped[AttentionReason | None] = mapped_column(
        _enum(AttentionReason, "cash_outcome_attention_reason"), nullable=True
    )
    # What the observer claimed, always kept; `confirmation_id` is set only when
    # that claim resolved to a confirmation in this tenant.
    claimed_confirmation_id: Mapped[UUID] = reference(
        "Claimed confirmation",
        why="The confirmation that was claimed; it need not exist.",
    )
    confirmation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    instruction_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    provider_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    outcome_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    correction_id: Mapped[UUID | None] = reference(
        "Correction",
        why="The correction that led here; history.",
    )
    refund_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    direction: Mapped[AdminCorrectionDirection | None] = mapped_column(
        _enum(AdminCorrectionDirection, "cash_outcome_direction"), nullable=True
    )
    approval_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@event.listens_for(RefundInstruction, "before_update")
@event.listens_for(RefundInstruction, "before_delete")
@event.listens_for(PaymentCashOutcome, "before_update")
@event.listens_for(PaymentCashOutcome, "before_delete")
def _reject_refund_outcome_mutation(*_args: object) -> None:
    raise Conflict("refund instructions and cash outcomes are append-only")


class ProviderPayout(Base):
    """What a provider paid out in one sum, as it said it. Never changed; one
    typed wrongly is taken back, which only marks it."""

    __tablename__ = "provider_payouts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_payouts_tenant_id"),
        Index(
            "uq_provider_payouts_reference",
            "tenant_id",
            "provider_type",
            "payout_reference",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
        CheckConstraint("net_amount > 0", name="ck_provider_payouts_net"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    payout_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    withdrawn_by: Mapped[UUID | None] = mapped_column(Uuid())
    withdrawn_why: Mapped[str | None] = mapped_column(String(400))
    #: Money given back that the provider netted off what it paid.
    taken_off: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal(0), server_default="0"
    )
    #: Paid back to the company for refunds that failed after an earlier payout
    #: had taken them off: the sum of the returns picked as brought back.
    brought_back: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal(0), server_default="0"
    )
    #: Why it is not in the books; empty once it is, or where nothing books it.
    not_booked_why: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )


class ProviderPayoutLine(Base):
    """One payment in a payout, at what the customer paid. What the provider
    kept is what these come to less the sum it paid; it is not stored."""

    __tablename__ = "provider_payout_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payout_lines_tenant_id"),
        # a payment is paid out once
        Index(
            "uq_payout_lines_payment",
            "tenant_id",
            "provider_type",
            "external_reference",
            unique=True,
            postgresql_where=text("NOT withdrawn"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payout_id"],
            [f"{SCHEMA}.provider_payouts.tenant_id", f"{SCHEMA}.provider_payouts.id"],
            ondelete="RESTRICT",
            name="fk_payout_lines_payout",
        ),
        CheckConstraint("gross_amount > 0", name="ck_payout_lines_money"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    payout_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    external_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: Its payout was taken back.
    withdrawn: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class ProviderReport(Base):
    """Something a provider said about money that a person has to look at: an
    unknown reference, another amount than asked, a dispute. It moves nothing."""

    __tablename__ = "provider_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_reports_tenant_id"),
        UniqueConstraint("tenant_id", "said_key", name="uq_provider_reports_said"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    #: The same thing said twice is one report.
    said_key: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    external_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[str | None] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(Text)
    #: How it ended: booked_to_customer, sent_back, not_ours, separate or done.
    outcome: Mapped[str | None] = mapped_column(String(30))
    #: The account the money is on, once it is on one.
    billing_account_id: Mapped[UUID | None] = refers_to(
        "Billing account", why="Billing's account, which Payments does not depend on."
    )
    #: The other side of it: the second reference of a "paid twice?", the
    #: confirmation that could not be settled, how a dispute ended.
    other_reference: Mapped[str | None] = mapped_column(String(160))
    #: The connection it came from: a reference never asked here is asked there.
    connection_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The word about money given back that this report is of, where the word
    #: is kept against a payment.
    outcome_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The provider's own id of what it speaks of: "refund:{provider}:{id}" or
    #: "dispute:{provider}:{id}" of the one merchant account; with a connection
    #: in the provider's place where it was kept so, or where the connection is
    #: not said to be the account. Empty where it says none.
    provider_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)


class ProviderReturn(Base):
    """One time money left the provider's hands for one payment, as a person
    recorded it. Added once; afterwards only linked to what booked or netted it,
    and ended."""

    __tablename__ = "provider_returns"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_returns_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{SCHEMA}.payment_confirmations.tenant_id",
                f"{SCHEMA}.payment_confirmations.id",
            ],
            ondelete="RESTRICT",
            name="fk_provider_returns_confirmation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "taken_off_in"],
            [f"{SCHEMA}.provider_payouts.tenant_id", f"{SCHEMA}.provider_payouts.id"],
            ondelete="RESTRICT",
            name="fk_provider_returns_taken_off",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "brought_back_in"],
            [f"{SCHEMA}.provider_payouts.tenant_id", f"{SCHEMA}.provider_payouts.id"],
            ondelete="RESTRICT",
            name="fk_provider_returns_brought_back",
        ),
        CheckConstraint(
            "how IN ('gave_back', 'bank_took')", name="ck_provider_returns_how"
        ),
        CheckConstraint(
            "amount >= 0 AND loss >= 0 AND amount + loss > 0",
            name="ck_provider_returns_money",
        ),
        CheckConstraint(
            "confirmation_id IS NOT NULL OR amount = 0",
            name="ck_provider_returns_payment",
        ),
        CheckConstraint(
            "amount > 0 OR correction_id IS NULL",
            name="ck_provider_returns_correction",
        ),
        CheckConstraint(
            "(ended_at IS NULL) = (ended_as IS NULL) AND "
            "(ended_as IS NULL OR ended_as IN ('wrong', 'failed'))",
            name="ck_provider_returns_ended",
        ),
        CheckConstraint(
            "brought_back_in IS NULL OR (ended_as IS NOT NULL AND "
            "ended_as = 'failed' AND taken_off_in IS NOT NULL "
            "AND brought_back_in <> taken_off_in)",
            name="ck_provider_returns_brought_back",
        ),
        CheckConstraint(
            "undone_at IS NULL OR (ended_as IS NOT NULL AND ended_as = 'failed' "
            "AND taken_off_in IS NULL AND brought_back_in IS NULL "
            "AND undone_by IS NOT NULL AND undone_why IS NOT NULL)",
            name="ck_provider_returns_undone",
        ),
        Index("ix_provider_returns_payment", "tenant_id", "confirmation_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    confirmation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    connection_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    #: "gave_back" or "bank_took".
    how: Mapped[str] = mapped_column(String(20), nullable=False)
    #: The customer's part.
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: What is above the payment, and is the company's loss.
    loss: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: The correction of the payment's cash; none with no customer's part.
    correction_id: Mapped[UUID | None] = reference(
        "Correction",
        why="The correction made with it; history.",
    )
    #: Billing's entry and Billing's loss, once booked.
    refund_id: Mapped[UUID | None] = reference(
        "Billing entry", why="Billing's posting group."
    )
    loss_ref: Mapped[UUID | None] = reference("Loss", why="Billing's loss entry.")
    taken_off_in: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    brought_back_in: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Whom a message told of it, and what amount.
    told: Mapped[str | None] = mapped_column(Text, nullable=True)
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    said_by: Mapped[str] = mapped_column(String(160), nullable=False)
    why: Mapped[str] = mapped_column(String(400), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_as: Mapped[str | None] = mapped_column(String(10))
    ended_by: Mapped[str | None] = mapped_column(String(160))
    ended_why: Mapped[str | None] = mapped_column(String(400))
    #: "It did not go through" was a wrong press: taken back once. ``ended_as``
    #: and ``ended_at`` stay, which months already closed read.
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_by: Mapped[str | None] = mapped_column(String(160))
    undone_why: Mapped[str | None] = mapped_column(String(400))


class ProviderReportAnswer(Base):
    """Every answer a person gave to a report, and every taking back of one.
    Only added to: the newest stands, a month's end reads the newest before it."""

    __tablename__ = "provider_report_answers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_provider_report_answers_tenant_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            [f"{SCHEMA}.provider_reports.tenant_id", f"{SCHEMA}.provider_reports.id"],
            ondelete="RESTRICT",
            name="fk_report_answers_report",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            [f"{SCHEMA}.provider_returns.tenant_id", f"{SCHEMA}.provider_returns.id"],
            ondelete="RESTRICT",
            name="fk_report_answers_return",
        ),
        Index("ix_report_answers_report", "tenant_id", "report_id", "answered_at"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    report_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    answer: Mapped[str] = mapped_column(String(30), nullable=False)
    return_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    answered_by: Mapped[str] = mapped_column(String(160), nullable=False)
    why: Mapped[str] = mapped_column(Text, nullable=False)


class ProviderAccount(Base):
    """Whether one connection, with the keys it has, is the provider's one
    merchant account: the question, and the answer that stands. Kept per
    connection and mark."""

    __tablename__ = "provider_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_accounts_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "connection_id",
            "account_mark",
            name="uq_provider_accounts_connection",
        ),
        CheckConstraint(
            "answer IS NULL OR answer IN ('same', 'another')",
            name="ck_provider_accounts_answer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    connection_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The connection's name and kind when it was first seen.
    connection_name: Mapped[str] = mapped_column(String(200), nullable=False)
    account_mark: Mapped[str] = mapped_column(String(64), nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    answer: Mapped[str | None] = mapped_column(String(10))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answered_by: Mapped[str | None] = mapped_column(String(160))


class ProviderAccountAnswer(Base):
    """Every answer to that question. Only added to."""

    __tablename__ = "provider_account_answers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_provider_account_answers_tenant_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.provider_accounts.tenant_id", f"{SCHEMA}.provider_accounts.id"],
            ondelete="RESTRICT",
            name="fk_account_answers_account",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    answer: Mapped[str] = mapped_column(String(10), nullable=False)
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    answered_by: Mapped[str] = mapped_column(String(160), nullable=False)
    why: Mapped[str] = mapped_column(Text, nullable=False)


class ProviderPaymentId(Base):
    """The provider's own id of the payment a confirmation stands for, never
    our reference in its place: one per provider. Added with the confirmation
    and never changed; confirmations kept before have none."""

    __tablename__ = "provider_payment_ids"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_payment_ids_tenant_id"),
        UniqueConstraint(
            "tenant_id", "confirmation_id", name="uq_provider_payment_ids_confirmation"
        ),
        UniqueConstraint(
            "tenant_id",
            "provider_type",
            "provider_payment_id",
            name="uq_provider_payment_ids_payment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{SCHEMA}.payment_confirmations.tenant_id",
                f"{SCHEMA}.payment_confirmations.id",
            ],
            ondelete="CASCADE",
            name="fk_provider_payment_ids_confirmation",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    confirmation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    provider_payment_id: Mapped[str] = mapped_column(String(160), nullable=False)


class PaymentAsk(Base):
    """A person's ask that a payer pays one invoice, and the page to pay on."""

    __tablename__ = "payment_asks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_asks_tenant_id"),
        UniqueConstraint("tenant_id", "reference", name="uq_payment_asks_reference"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(120), nullable=False)
    invoice_id: Mapped[UUID] = refers_to(
        "Invoice", why="Billing's invoice, which Payments does not depend on."
    )
    payer_contact: Mapped[str] = mapped_column(String(254), nullable=False)
    delivery_id: Mapped[UUID] = refers_to(
        "Delivery", why="The integrator's delivery that asked the provider."
    )
    checkout_url: Mapped[str | None] = mapped_column(Text)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


@described()
class PaymentChoice(Base):
    """One invoice of those a payer chose to pay by one payment: the ask's
    target names the choice, this says which invoices it holds."""

    __tablename__ = "payment_choices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_choices_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "target_reference",
            "document_id",
            name="uq_payment_choices_document",
        ),
        Index("ix_payment_choices_of_document", "tenant_id", "document_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    target_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    document_id: Mapped[UUID] = refers_to(
        "Invoice", why="Billing's invoice, which Payments does not depend on."
    )


class PaymentReference(Base):
    """A provider's reference to pay one thing by, and whether it was paid."""

    __tablename__ = "payment_references"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_references_tenant_id_id"),
        UniqueConstraint("tenant_id", "order_id", name="uq_payment_references_order"),
        CheckConstraint("amount > 0", name="ck_payment_references_amount"),
        CheckConstraint(
            "status IN ('waiting','paid','cancelled','expired','failed')",
            name="ck_payment_references_status",
        ),
        Index(
            "ix_payment_references_subject", "tenant_id", "subject_kind", "subject_id"
        ),
        # one reference is one payment, also where two tie it at once
        Index(
            "uq_payment_references_number",
            "tenant_id",
            "number",
            unique=True,
            postgresql_where=sa.text("number IS NOT NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    #: What it pays: the kind, the record and, for a page, its name.
    subject_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    subject_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: What the subject's module needs to book it once paid.
    detail: Mapped[dict[str, str]] = mapped_column(sa.JSON, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    order_id: Mapped[str] = mapped_column(String(100), nullable=False)
    #: The connection that gave the reference (or was chosen for references
    #: when one got outside was entered), and the one asked about it, ever
    #: after. A provider may have one for each. None of the second: nobody is
    #: asked until a connection of the same account is chosen for asking.
    issued_by_connection_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    connection_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Live money or a demo, as that connection was.
    live: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    #: The account the asking connection spoke for, when it was chosen.
    account_mark: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: None: the reference was got outside, nothing was sent for one.
    delivery_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    check_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    last_asked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Paid is what happened; booked is whether the books say so.
    booked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    not_booked: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The provider names another sum than the one asked for.
    amount_differs: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False
    )
    cancel_asked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: Why a person said it was paid; empty when the provider said so.
    paid_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    asked_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: What staff should know about how it was booked.
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class PaymentServiceType(Base):
    """One of the provider's numbers for a receiver of money, as one connection
    knows it: a demo and a live connection have other numbers. The provider
    names no receiver for a number, so it counts once somebody has confirmed it
    against the provider's own page or letter."""

    __tablename__ = "payment_service_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_service_types_tenant_id"),
        CheckConstraint(
            "status IN ('active','stopped')", name="ck_payment_service_types_status"
        ),
        Index(
            "uq_payment_service_types_active",
            "tenant_id",
            "connection_id",
            "number",
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    #: The integrator's connection the number belongs to.
    connection_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: "live" or "demo", as the connection said when entered or confirmed.
    money: Mapped[str] = mapped_column(String(10), nullable=False)
    biller: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    number: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Which tax or deduction it takes, in the organisation's words.
    pays: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    #: Who confirmed the number, when, and against what; empty: not confirmed.
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    confirmed_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    confirmed_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    compared_with: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: Connection, live or demo, biller and number, as they were confirmed.
    confirmed_for: Mapped[str | None] = mapped_column(String(400), nullable=True)


class ServiceTypeState(enum.StrEnum):
    ACTIVE = "active"
    STOPPED = "stopped"


class ReferenceState(enum.StrEnum):
    WAITING = "waiting"
    PAID = "paid"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    FAILED = "failed"


_SHOWN = Use.LIST
_FOUND = Use.LIST | Use.SEARCH | Use.FILE
_PICKED = Use.LIST | Use.FILTER | Use.FILE
_PAGE = Use.PAGE

existing(
    PaymentReference,
    declare_kind(
        "payment_reference",
        "Payment reference",
        read="payments.reference.read",
        change="payments.reference.change",
        no_own_fields="a payment",
        lifecycle=none("waiting, then paid, cancelled, expired or failed"),
        ends=kept("A reference a payer was given stays, however it ended."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        plural="Payments to the government",
        never_from_file="A payment to the government: money is never made by a file.",
    ),
    forms=True,
    subject_kind=text_field("Pays", 80, uses=_PICKED),
    title=text_field("For", 200, uses=_FOUND),
    number=text_field("Reference", 64, uses=_FOUND),
    amount=amount("Amount", currency="currency_code", uses=_SHOWN),
    currency_code=currency("Currency", uses=_PAGE),
    status=choice("Status", ReferenceState, uses=_PICKED),
    paid_on=day("Paid on", uses=_PICKED),
    paid_reason=text_field("Why said paid", 500, uses=_PAGE),
    not_booked=text_field("Not booked, because", 500, uses=_SHOWN),
    booked_at=moment("Booked at", uses=_PAGE),
    asked_at=moment("Asked at", uses=_SHOWN),
    note=text_field("Note", 500, uses=_SHOWN),
)

existing(
    PaymentServiceType,
    declare_kind(
        "payment_service_type",
        "Service type",
        read="payments.service_type.change",
        change="payments.service_type.change",
        lifecycle=none("Used until it is stopped."),
        ends=kept("A service type is stopped, not removed."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        no_import="A wrong number sends money elsewhere: each is entered alone.",
    ),
    forms=True,
    biller=text_field("Biller", 120, uses=_FOUND | Use.CREATE | Use.CHANGE),
    name=text_field("Name", 160, uses=_FOUND | Use.CREATE | Use.CHANGE),
    number=text_field("Service type id", 64, uses=_FOUND | Use.CREATE | Use.CHANGE),
    pays=text_field("Tax or deduction", 160, uses=_FOUND | Use.CREATE | Use.CHANGE),
    money=text_field("Money", 10, uses=_SHOWN),
    status=choice("State", ServiceTypeState, uses=_PICKED),
    confirmed_at=moment("Confirmed", uses=_SHOWN),
    confirmed_by=text_field("Confirmed by", 200, uses=_SHOWN),
    compared_with=text_field("Compared with", 200, uses=_SHOWN),
)


TENANT_TABLES = (
    "payment_intents",
    "payment_references",
    "payment_service_types",
    "payment_transfer_proofs",
    "payment_confirmations",
    "merchant_contexts",
    "merchant_context_ends",
    "provider_cash_qualifications",
    "refund_instructions",
    "payment_cash_outcomes",
    "provider_payouts",
    "provider_payout_lines",
    "provider_reports",
    "provider_returns",
    "provider_report_answers",
    "provider_accounts",
    "provider_account_answers",
    "provider_payment_ids",
    "payment_asks",
    "payment_choices",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        PaymentIntent,
        PaymentTransferProof,
        PaymentConfirmation,
        MerchantContext,
        MerchantContextEnd,
        ProviderCashQualification,
        RefundInstruction,
        PaymentCashOutcome,
        ProviderPayout,
        ProviderPayoutLine,
        ProviderReport,
        ProviderReturn,
        ProviderReportAnswer,
        ProviderAccount,
        ProviderAccountAnswer,
        ProviderPaymentId,
        PaymentAsk,
        PaymentChoice,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md). Money Flows asks the provider and takes its
# signed calls, so it is named as the writer.
_PROVIDER = "dotmac_money_flows.provider_money:"

# The report of confirmed payments, and the money exceptions page.
table_words.say(
    PaymentConfirmation,
    read=(
        "payments.report.read",
        "accounting.exception.read",
    ),
    written_by=(
        "money_flows.provider_payment",
        "money_flows.book_report",
        "money_flows.ask_again",
        "money_flows.ask_unreported_payments",
        "dotmac_payments.desk:_approve",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    PaymentCashOutcome,
    read=("accounting.exception.read",),
    written_by=(f"{_PROVIDER}apply_notice",),
    sees=table_words.STAFF,
)
# Shown as a total on the money exceptions page, where the figures disagree.
table_words.say(
    ProviderPayoutLine,
    read=("accounting.exception.read",),
    written_by=(
        "dotmac_payments.desk:_record_payout",
        "dotmac_payments.desk:_take_back_payout",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    ProviderCashQualification,
    written_by=("dotmac_payments.cash_qualification:qualify_provider_cash",),
    shown=False,
)
table_words.say(
    MerchantContextEnd,
    written_by=(
        "dotmac_payments.service:accept_merchant_context",
        "dotmac_payments.service:revoke_merchant_context",
    ),
    shown=False,
)

__all__ = [
    "MONEY",
    "SCHEMA",
    "TENANT_TABLES",
    "MerchantContext",
    "MerchantContextEnd",
    "PaymentAsk",
    "PaymentCashOutcome",
    "PaymentChoice",
    "PaymentConfirmation",
    "PaymentConfirmationImmutableError",
    "PaymentIntent",
    "PaymentTransferProof",
    "ProviderAccount",
    "ProviderAccountAnswer",
    "ProviderCashQualification",
    "ProviderPaymentId",
    "ProviderPayout",
    "ProviderPayoutLine",
    "ProviderReport",
    "ProviderReportAnswer",
    "ProviderReturn",
    "RefundInstruction",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(PaymentReference.subject_id, ignored("another record, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PaymentReference,
        "subject_id",
        reference(
            "Paid record",
            why=(
                "The record paid, of the kind named beside it, in whichever "
                "module asked; no database key."
            ),
        ),
    ),
    (
        PaymentReference,
        "issued_by_connection_id",
        reference(
            "Given by connection",
            why=(
                "The connection that gave the reference, or was chosen for one got "
                "outside; it counts as in use while the reference is open. No "
                "database key."
            ),
        ),
    ),
    (
        PaymentReference,
        "connection_id",
        reference(
            "Asked at connection",
            why=(
                "The connection that is asked about the reference, always the same "
                "one; only its answer counts. No database key."
            ),
        ),
    ),
    (
        PaymentReference,
        "delivery_id",
        reference(
            "Delivery",
            why=(
                "The integrator's delivery that asked for the reference; no "
                "database key."
            ),
        ),
    ),
    (
        PaymentReference,
        "check_id",
        reference(
            "Check",
            why=("The integrator's latest check of the reference; no database key."),
        ),
    ),
    (
        PaymentReference,
        "asked_by_id",
        reference(
            "Asked by",
            why="Who asked for the reference; a tax paid by it is noted in their name.",
        ),
    ),
    (
        PaymentServiceType,
        "connection_id",
        reference("Connection", why="A connection of the integrator; no database key."),
    ),
    (
        PaymentServiceType,
        "confirmed_by_id",
        reference(
            "Confirmed by", why="Who confirmed the number; emptied when it is changed."
        ),
    ),
    (
        ProviderPayout,
        "withdrawn_by",
        reference("Withdrawn by", why="Who withdrew the payout."),
    ),
    (
        ProviderReport,
        "connection_id",
        reference("Connection", why="A connection of the integrator; no database key."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
never_deleted(
    "merchant_contexts",
    "a merchant review is kept: the database refuses a change",
)
