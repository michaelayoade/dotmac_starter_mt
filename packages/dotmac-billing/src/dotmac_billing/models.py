"""Billing evidence on separate tenant and platform persistence planes.

Balances are absent by design. Posting effects are immutable source facts;
position facts are immutable rebuild attestations over those effects.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import described, reference
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Interval,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, MappedColumn, declared_attr, mapped_column

SCHEMA = module_schema("billing")
MONEY = Numeric(20, 6)
# jsonb on PostgreSQL (the migration's type), plain JSON on SQLite metadata builds
_JSONB = JSON().with_variant(JSONB(), "postgresql")


def money_column(
    *, nullable: bool = False, default: Decimal | None = None
) -> MappedColumn[Decimal]:
    return mapped_column(
        MONEY,
        nullable=nullable,
        default=default,
        info={"billing_money": True},
    )


class _EvidenceTime:
    @declared_attr
    def created_at(cls) -> Mapped[datetime]:
        return mapped_column(
            DateTime(timezone=True), nullable=False, server_default=func.now()
        )


class _TenantRow:
    @declared_attr
    def tenant_id(cls) -> Mapped[UUID]:
        return mapped_column(
            Uuid(),
            ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
            nullable=False,
        )


class _AccountColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    external_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)


class BillingAccount(Base, _TenantRow, _AccountColumns):
    __tablename__ = "billing_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_accounts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "external_account_ref",
            "currency",
            name="uq_billing_accounts_tenant_external_currency",
        ),
        # whose it is has one answer: a customer, or a name of its own
        CheckConstraint(
            "customer_id IS NULL OR holder_name IS NULL",
            name="ck_billing_accounts_one_owner",
        ),
        CheckConstraint(
            "holder_address IS NULL OR holder_name IS NOT NULL",
            name="ck_billing_accounts_holder_address",
        ),
        schema_table_args(SCHEMA),
    )

    #: The customer of this app the account is for (``customers.customer``);
    #: empty where the reference comes from another app. The key is added by
    #: bi_0025 where the customer catalogue is bound.
    customer_id: Mapped[UUID | None] = reference(
        "Customer",
        why="The customer, where customers is composed; there its key is added.",
    )
    #: Who the account is for where it names no customer (bi_0041).
    holder_name: Mapped[str | None] = mapped_column(String(255))
    holder_address: Mapped[str | None] = mapped_column(String(500))
    #: Empty while the account is open (bi_0040).
    closed_on: Mapped[date | None] = mapped_column(Date)
    closed_reason: Mapped[str | None] = mapped_column(String(500))


class PlatformBillingAccount(Base, _AccountColumns):
    __tablename__ = "platform_billing_accounts"
    __table_args__ = (
        UniqueConstraint(
            "external_account_ref",
            "currency",
            name="uq_platform_billing_accounts_external_currency",
        ),
        schema_table_args(SCHEMA),
    )


class _ObligationColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    natural_key_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_line_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    contract_version: Mapped[str] = mapped_column(String(120), nullable=False)
    charge_component: Mapped[str] = mapped_column(String(120), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fact_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_fact_version: Mapped[str] = mapped_column(String(120), nullable=False)
    subject_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    service_ref: Mapped[str | None] = mapped_column(String(255))
    service_period_status: Mapped[str] = mapped_column(String(32), nullable=False)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collection_timing: Mapped[str] = mapped_column(String(80), nullable=False)
    pre_tax_amount: Mapped[Decimal] = money_column()
    tax_amount: Mapped[Decimal] = money_column()
    total_amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    rated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    price_version_id: Mapped[str] = mapped_column(String(255), nullable=False)
    supersedes_obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    tax_evidence: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON(none_as_null=True)
    )


class RatedObligation(Base, _TenantRow, _ObligationColumns):
    __tablename__ = "rated_obligations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [f"{SCHEMA}.billing_accounts.tenant_id", f"{SCHEMA}.billing_accounts.id"],
            name="fk_rated_obligations_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supersedes_obligation_id"],
            [f"{SCHEMA}.rated_obligations.tenant_id", f"{SCHEMA}.rated_obligations.id"],
            name="fk_rated_obligations_supersedes",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_rated_obligations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "billing_account_id",
            name="uq_rated_obligations_tenant_id_account",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            "price_version_id",
            name="uq_rated_obligations_tenant_id_price_version",
        ),
        UniqueConstraint(
            "tenant_id",
            "supersedes_obligation_id",
            name="uq_rated_obligations_tenant_superseded_once",
        ),
        UniqueConstraint(
            "tenant_id",
            "natural_key_digest",
            name="uq_rated_obligations_tenant_natural_key",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformRatedObligation(Base, _ObligationColumns):
    __tablename__ = "platform_rated_obligations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["billing_account_id"],
            [f"{SCHEMA}.platform_billing_accounts.id"],
            name="fk_platform_rated_obligations_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["supersedes_obligation_id"],
            [f"{SCHEMA}.platform_rated_obligations.id"],
            name="fk_platform_rated_obligations_supersedes",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "billing_account_id",
            name="uq_platform_rated_obligations_id_account",
        ),
        UniqueConstraint(
            "id",
            "price_version_id",
            name="uq_platform_rated_obligations_id_price_version",
        ),
        UniqueConstraint(
            "supersedes_obligation_id",
            name="uq_platform_rated_obligations_superseded_once",
        ),
        UniqueConstraint(
            "natural_key_digest", name="uq_platform_rated_obligations_natural_key"
        ),
        schema_table_args(SCHEMA),
    )


class _DocumentColumns(_EvidenceTime):
    authoring_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'legacy_single'")
    )
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    document_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    credits_document_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The ticket a credit note came from; ticketing's id, unguarded.
    ticket_id: Mapped[UUID | None] = mapped_column(Uuid())
    lifecycle: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    #: Stamped by the database: the invoice may never be left open by a save
    #: while its account is prepaid (bi_0024). Empty on rows from before it.
    closing_rule: Mapped[int | None] = mapped_column(SmallInteger)
    series_code: Mapped[str | None] = mapped_column(String(80))
    document_number: Mapped[str | None] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal: Mapped[Decimal] = money_column(default=Decimal("0"))
    tax_total: Mapped[Decimal] = money_column(default=Decimal("0"))
    grand_total: Mapped[Decimal] = money_column(default=Decimal("0"))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_date_basis: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    document_profile_code: Mapped[str] = mapped_column(String(120), nullable=False)
    document_profile_version: Mapped[str] = mapped_column(String(120), nullable=False)
    seller_snapshot: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    customer_snapshot: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    payment_instructions: Mapped[dict[str, object]] = mapped_column(
        JSON, nullable=False
    )
    brand_asset: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    locale: Mapped[str] = mapped_column(String(40), nullable=False)
    timezone: Mapped[str] = mapped_column(String(80), nullable=False)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BillingDocument(Base, _TenantRow, _DocumentColumns):
    __tablename__ = "documents"
    #: After a restore: an invoice for something begun before it says it replaces
    #: any sent between these two, which the database no longer knows. The
    #: first is empty where the backup's time isn't known.
    replaces_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaces_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(
            "authoring_mode IN ('legacy_single', 'explicit_multiline', "
            "'imported_open_item', 'opening_late_item')",
            name="ck_documents_authoring_mode",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [f"{SCHEMA}.billing_accounts.tenant_id", f"{SCHEMA}.billing_accounts.id"],
            name="fk_documents_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id", "billing_account_id"],
            [
                f"{SCHEMA}.rated_obligations.tenant_id",
                f"{SCHEMA}.rated_obligations.id",
                f"{SCHEMA}.rated_obligations.billing_account_id",
            ],
            name="fk_documents_obligation_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "credits_document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_documents_credited_document_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "id", "billing_account_id", name="uq_documents_id_account"
        ),
        UniqueConstraint(
            "tenant_id", "id", "obligation_id", name="uq_documents_id_obligation"
        ),
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "document_number",
            name="uq_documents_tenant_number",
        ),
        Index(
            "ix_documents_open_by_account",
            "tenant_id",
            "billing_account_id",
            "issued_at",
            "id",
            postgresql_where=text(
                "document_kind = 'invoice' AND issued_at IS NOT NULL"
            ),
        ),
        schema_table_args(SCHEMA),
    )


class PlatformBillingDocument(Base, _DocumentColumns):
    __tablename__ = "platform_documents"
    __table_args__ = (
        CheckConstraint(
            "authoring_mode IN ('legacy_single', 'explicit_multiline', "
            "'imported_open_item')",
            name="ck_platform_documents_authoring_mode",
        ),
        ForeignKeyConstraint(
            ["billing_account_id"],
            [f"{SCHEMA}.platform_billing_accounts.id"],
            name="fk_platform_documents_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["obligation_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_rated_obligations.id",
                f"{SCHEMA}.platform_rated_obligations.billing_account_id",
            ],
            name="fk_platform_documents_obligation_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["credits_document_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_documents.id",
                f"{SCHEMA}.platform_documents.billing_account_id",
            ],
            name="fk_platform_documents_credited_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "billing_account_id", name="uq_platform_documents_id_account"
        ),
        UniqueConstraint(
            "id", "obligation_id", name="uq_platform_documents_id_obligation"
        ),
        UniqueConstraint(
            "series_code", "document_number", name="uq_platform_documents_number"
        ),
        Index(
            "ix_platform_documents_open_by_account",
            "billing_account_id",
            "issued_at",
            "id",
            postgresql_where=text(
                "document_kind = 'invoice' AND issued_at IS NOT NULL"
            ),
        ),
        schema_table_args(SCHEMA),
    )


class _DocumentLineColumns(_EvidenceTime):
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    id: Mapped[UUID] = uuid_pk()
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    unit_code: Mapped[str] = mapped_column(String(40), nullable=False)
    unit_amount: Mapped[Decimal] = money_column()
    pre_tax_amount: Mapped[Decimal] = money_column()
    tax_amount: Mapped[Decimal] = money_column()
    total_amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    price_source_version: Mapped[str] = mapped_column(String(255), nullable=False)
    #: On a credit note: the invoice line it takes off, where one was named.
    credits_line_id: Mapped[UUID | None] = mapped_column(Uuid())


class DocumentLine(Base, _TenantRow, _DocumentLineColumns):
    __tablename__ = "document_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_document_lines_document",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_document_lines_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id", "billing_account_id"],
            [
                f"{SCHEMA}.rated_obligations.tenant_id",
                f"{SCHEMA}.rated_obligations.id",
                f"{SCHEMA}.rated_obligations.billing_account_id",
            ],
            name="fk_document_lines_obligation_account",
            ondelete="RESTRICT",
        ),
        # B1: a rated line names the exact price version its obligation was rated
        # at. MATCH SIMPLE: credit-note and opening-import lines carry no
        # obligation_id and are therefore exempt. Added NOT VALID for history.
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id", "price_source_version"],
            [
                f"{SCHEMA}.rated_obligations.tenant_id",
                f"{SCHEMA}.rated_obligations.id",
                f"{SCHEMA}.rated_obligations.price_version_id",
            ],
            name="fk_document_lines_obligation_price",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_document_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "document_id",
            "billing_account_id",
            name="uq_document_lines_source_key",
        ),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "line_number",
            name="uq_document_lines_tenant_line",
        ),
        UniqueConstraint(
            "tenant_id", "obligation_id", name="uq_document_lines_tenant_obligation"
        ),
        # Target of the frozen withholding component's document-line key (bi_0016).
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "obligation_id",
            name="uq_document_lines_document_obligation",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformDocumentLine(Base, _DocumentLineColumns):
    __tablename__ = "platform_document_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_document_lines_document",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_documents.id",
                f"{SCHEMA}.platform_documents.billing_account_id",
            ],
            name="fk_platform_document_lines_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["obligation_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_rated_obligations.id",
                f"{SCHEMA}.platform_rated_obligations.billing_account_id",
            ],
            name="fk_platform_document_lines_obligation_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["obligation_id", "price_source_version"],
            [
                f"{SCHEMA}.platform_rated_obligations.id",
                f"{SCHEMA}.platform_rated_obligations.price_version_id",
            ],
            name="fk_platform_document_lines_obligation_price",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "document_id", "line_number", name="uq_platform_document_lines_line"
        ),
        UniqueConstraint("obligation_id", name="uq_platform_document_lines_obligation"),
        UniqueConstraint(
            "document_id",
            "obligation_id",
            name="uq_platform_document_lines_document_obligation",
        ),
        UniqueConstraint(
            "id",
            "document_id",
            "billing_account_id",
            name="uq_platform_document_lines_source_key",
        ),
        schema_table_args(SCHEMA),
    )


class _DocumentEventColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class DocumentEvent(Base, _TenantRow, _DocumentEventColumns):
    __tablename__ = "document_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_document_events_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_document_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "event_kind",
            name="uq_document_events_tenant_kind",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformDocumentEvent(Base, _DocumentEventColumns):
    __tablename__ = "platform_document_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_document_events_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "document_id", "event_kind", name="uq_platform_document_events_kind"
        ),
        schema_table_args(SCHEMA),
    )


class _SettlementColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_settlement_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(120), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    confirmation_evidence: Mapped[str] = mapped_column(String(120), nullable=False)
    funding_lane: Mapped[str] = mapped_column(String(32), nullable=False)


class ConfirmedSettlement(Base, _TenantRow, _SettlementColumns):
    __tablename__ = "confirmed_settlements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [f"{SCHEMA}.billing_accounts.tenant_id", f"{SCHEMA}.billing_accounts.id"],
            name="fk_settlements_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_settlements_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "id", "billing_account_id", name="uq_settlements_id_account"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_settlement_key",
            name="uq_settlements_tenant_source_key",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            "billing_account_id",
            "source_system",
            "source_settlement_key",
            "currency",
            "minor_units",
            name="uq_settlements_claim_binding",
        ),
        schema_table_args(SCHEMA),
    )
    #: Why this is not the money already in (``billing.paid_twice``).
    another_payment: Mapped[str | None] = mapped_column(Text)
    #: Why a typed payment after a bounce counts without its bank line.
    why_after_bounce: Mapped[str | None] = mapped_column(Text)
    #: Who paid, where it was not the customer; empty means payer not said.
    #: Empty means not known, never "the customer": nothing may send money back
    #: or take a payment for the customer's own on the strength of it.
    paid_by: Mapped[str | None] = mapped_column(String(16))
    paid_by_name: Mapped[str | None] = mapped_column(String(255))
    #: A part of another account's payment names it: money is never identified
    #: by a text.
    passed_from_settlement_id: Mapped[UUID | None] = mapped_column(Uuid())


class PlatformConfirmedSettlement(Base, _SettlementColumns):
    __tablename__ = "platform_confirmed_settlements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["billing_account_id"],
            [f"{SCHEMA}.platform_billing_accounts.id"],
            name="fk_platform_settlements_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "billing_account_id", name="uq_platform_settlements_id_account"
        ),
        UniqueConstraint(
            "source_system",
            "source_settlement_key",
            name="uq_platform_settlements_source_key",
        ),
        UniqueConstraint(
            "id",
            "billing_account_id",
            "source_system",
            "source_settlement_key",
            "currency",
            "minor_units",
            name="uq_platform_settlements_claim_binding",
        ),
        schema_table_args(SCHEMA),
    )


class _CashSourceClaimColumns:
    id: Mapped[UUID] = uuid_pk()
    settlement_id: Mapped[UUID | None] = mapped_column(Uuid())
    opening_cash_lot_id: Mapped[UUID | None] = mapped_column(Uuid())
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_settlement_key: Mapped[str] = mapped_column(String(255), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    # Recording time, never a replacement for settlement confirmation time.
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CashSourceClaim(Base, _TenantRow, _CashSourceClaimColumns):
    __tablename__ = "cash_source_claims"
    __table_args__ = (
        UniqueConstraint("tenant_id", "settlement_id", name="uq_cash_claim_settlement"),
        UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_settlement_key",
            name="uq_cash_claim_source",
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "settlement_id",
                "billing_account_id",
                "source_system",
                "source_settlement_key",
                "currency",
                "minor_units",
            ],
            [
                f"{SCHEMA}.confirmed_settlements.{column}"
                for column in (
                    "tenant_id",
                    "id",
                    "billing_account_id",
                    "source_system",
                    "source_settlement_key",
                    "currency",
                    "minor_units",
                )
            ],
            name="fk_cash_claim_settlement",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(settlement_id IS NULL) <> (opening_cash_lot_id IS NULL)",
            name="ck_cash_claim_owner",
        ),
        UniqueConstraint(
            "tenant_id", "opening_cash_lot_id", name="uq_cash_claim_opening_lot"
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "opening_cash_lot_id",
                "billing_account_id",
                "source_system",
                "source_settlement_key",
                "currency",
                "minor_units",
            ],
            [
                f"{SCHEMA}.opening_cash_lots.tenant_id",
                f"{SCHEMA}.opening_cash_lots.id",
                f"{SCHEMA}.opening_cash_lots.billing_account_id",
                f"{SCHEMA}.opening_cash_lots.source_system",
                f"{SCHEMA}.opening_cash_lots.source_settlement_key",
                f"{SCHEMA}.opening_cash_lots.currency",
                f"{SCHEMA}.opening_cash_lots.minor_units",
            ],
            name="fk_cash_claim_opening_lot",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformCashSourceClaim(Base, _CashSourceClaimColumns):
    __tablename__ = "platform_cash_source_claims"
    __table_args__ = (
        UniqueConstraint("settlement_id", name="uq_platform_cash_claim_settlement"),
        UniqueConstraint(
            "source_system",
            "source_settlement_key",
            name="uq_platform_cash_claim_source",
        ),
        ForeignKeyConstraint(
            [
                "settlement_id",
                "billing_account_id",
                "source_system",
                "source_settlement_key",
                "currency",
                "minor_units",
            ],
            [
                f"{SCHEMA}.platform_confirmed_settlements.{column}"
                for column in (
                    "id",
                    "billing_account_id",
                    "source_system",
                    "source_settlement_key",
                    "currency",
                    "minor_units",
                )
            ],
            name="fk_platform_cash_claim_settlement",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(settlement_id IS NULL) <> (opening_cash_lot_id IS NULL)",
            name="ck_platform_cash_claim_owner",
        ),
        UniqueConstraint(
            "opening_cash_lot_id", name="uq_platform_cash_claim_opening_lot"
        ),
        ForeignKeyConstraint(
            [
                "opening_cash_lot_id",
                "billing_account_id",
                "source_system",
                "source_settlement_key",
                "currency",
                "minor_units",
            ],
            [
                f"{SCHEMA}.platform_opening_cash_lots.id",
                f"{SCHEMA}.platform_opening_cash_lots.billing_account_id",
                f"{SCHEMA}.platform_opening_cash_lots.source_system",
                f"{SCHEMA}.platform_opening_cash_lots.source_settlement_key",
                f"{SCHEMA}.platform_opening_cash_lots.currency",
                f"{SCHEMA}.platform_opening_cash_lots.minor_units",
            ],
            name="fk_platform_cash_claim_opening_lot",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _PostingGroupColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    group_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reverses_group_id: Mapped[UUID | None] = mapped_column(Uuid())
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PostingGroup(Base, _TenantRow, _PostingGroupColumns):
    __tablename__ = "posting_groups"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [f"{SCHEMA}.billing_accounts.tenant_id", f"{SCHEMA}.billing_accounts.id"],
            name="fk_posting_groups_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reverses_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name="fk_posting_groups_reverses_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_posting_groups_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "id", "billing_account_id", name="uq_posting_groups_id_account"
        ),
        UniqueConstraint(
            "tenant_id",
            "billing_account_id",
            "source_version",
            name="uq_posting_groups_tenant_account_version",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformPostingGroup(Base, _PostingGroupColumns):
    __tablename__ = "platform_posting_groups"
    __table_args__ = (
        ForeignKeyConstraint(
            ["billing_account_id"],
            [f"{SCHEMA}.platform_billing_accounts.id"],
            name="fk_platform_posting_groups_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_posting_groups.id",
                f"{SCHEMA}.platform_posting_groups.billing_account_id",
            ],
            name="fk_platform_posting_groups_reverses_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "billing_account_id", name="uq_platform_posting_groups_id_account"
        ),
        UniqueConstraint(
            "billing_account_id",
            "source_version",
            name="uq_platform_posting_groups_account_version",
        ),
        schema_table_args(SCHEMA),
    )


class _PostingEffectColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    lane: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)


class PostingEffect(Base, _TenantRow, _PostingEffectColumns):
    __tablename__ = "posting_effects"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name="fk_posting_effects_group_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_posting_effects_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "posting_group_id",
            "lane",
            name="uq_posting_effects_tenant_lane",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformPostingEffect(Base, _PostingEffectColumns):
    __tablename__ = "platform_posting_effects"
    __table_args__ = (
        ForeignKeyConstraint(
            ["posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_posting_groups.id",
                f"{SCHEMA}.platform_posting_groups.billing_account_id",
            ],
            name="fk_platform_posting_effects_group_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "posting_group_id", "lane", name="uq_platform_posting_effects_lane"
        ),
        schema_table_args(SCHEMA),
    )


class _AllocationEffectColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    effect_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    offsets_allocation_id: Mapped[UUID | None] = mapped_column(Uuid())


class AllocationEffect(Base, _TenantRow, _AllocationEffectColumns):
    __tablename__ = "allocation_effects"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name="fk_allocation_effects_group_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "settlement_id", "billing_account_id"],
            [
                f"{SCHEMA}.confirmed_settlements.tenant_id",
                f"{SCHEMA}.confirmed_settlements.id",
                f"{SCHEMA}.confirmed_settlements.billing_account_id",
            ],
            name="fk_allocation_effects_settlement_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_allocation_effects_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "offsets_allocation_id", "billing_account_id"],
            [
                f"{SCHEMA}.allocation_effects.tenant_id",
                f"{SCHEMA}.allocation_effects.id",
                f"{SCHEMA}.allocation_effects.billing_account_id",
            ],
            name="fk_allocation_effects_offset_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_allocation_effects_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "billing_account_id",
            name="uq_allocation_effects_id_account",
        ),
        UniqueConstraint(
            "tenant_id",
            "posting_group_id",
            "settlement_id",
            "document_id",
            name="uq_allocation_effects_tenant_edge",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformAllocationEffect(Base, _AllocationEffectColumns):
    __tablename__ = "platform_allocation_effects"
    __table_args__ = (
        ForeignKeyConstraint(
            ["posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_posting_groups.id",
                f"{SCHEMA}.platform_posting_groups.billing_account_id",
            ],
            name="fk_platform_allocations_group_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["settlement_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_confirmed_settlements.id",
                f"{SCHEMA}.platform_confirmed_settlements.billing_account_id",
            ],
            name="fk_platform_allocations_settlement_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_documents.id",
                f"{SCHEMA}.platform_documents.billing_account_id",
            ],
            name="fk_platform_allocations_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["offsets_allocation_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_allocation_effects.id",
                f"{SCHEMA}.platform_allocation_effects.billing_account_id",
            ],
            name="fk_platform_allocations_offset_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "billing_account_id", name="uq_platform_allocations_id_account"
        ),
        UniqueConstraint(
            "posting_group_id",
            "settlement_id",
            "document_id",
            name="uq_platform_allocation_effects_edge",
        ),
        schema_table_args(SCHEMA),
    )


class _TaxSnapshotColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    treatment_code: Mapped[str] = mapped_column(String(120), nullable=False)
    jurisdiction_code: Mapped[str] = mapped_column(String(120), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(255), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(120), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    taxable_basis: Mapped[Decimal] = money_column()
    tax_amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)


class AppliedTaxSnapshot(Base, _TenantRow, _TaxSnapshotColumns):
    __tablename__ = "applied_tax_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [f"{SCHEMA}.rated_obligations.tenant_id", f"{SCHEMA}.rated_obligations.id"],
            name="fk_tax_snapshots_obligation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_tax_snapshots_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(obligation_id IS NULL) <> (document_id IS NULL)",
            name="ck_tax_snapshots_one_parent",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_tax_snapshots_tenant_id_id"),
        schema_table_args(SCHEMA),
    )


class PlatformAppliedTaxSnapshot(Base, _TaxSnapshotColumns):
    __tablename__ = "platform_applied_tax_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["obligation_id"],
            [f"{SCHEMA}.platform_rated_obligations.id"],
            name="fk_platform_tax_snapshots_obligation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_tax_snapshots_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(obligation_id IS NULL) <> (document_id IS NULL)",
            name="ck_platform_tax_snapshots_one_parent",
        ),
        schema_table_args(SCHEMA),
    )


class _FxSnapshotColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    observation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    observation_version: Mapped[str] = mapped_column(String(120), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    quote_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    rate_purpose: Mapped[str] = mapped_column(String(120), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rounding_policy: Mapped[str] = mapped_column(String(120), nullable=False)
    provenance: Mapped[str] = mapped_column(String(255), nullable=False)


class AppliedFxSnapshot(Base, _TenantRow, _FxSnapshotColumns):
    __tablename__ = "applied_fx_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [f"{SCHEMA}.rated_obligations.tenant_id", f"{SCHEMA}.rated_obligations.id"],
            name="fk_fx_snapshots_obligation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_fx_snapshots_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(obligation_id IS NULL) <> (document_id IS NULL)",
            name="ck_fx_snapshots_one_parent",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_fx_snapshots_tenant_id_id"),
        schema_table_args(SCHEMA),
    )


class PlatformAppliedFxSnapshot(Base, _FxSnapshotColumns):
    __tablename__ = "platform_applied_fx_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["obligation_id"],
            [f"{SCHEMA}.platform_rated_obligations.id"],
            name="fk_platform_fx_snapshots_obligation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_fx_snapshots_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(obligation_id IS NULL) <> (document_id IS NULL)",
            name="ck_platform_fx_snapshots_one_parent",
        ),
        schema_table_args(SCHEMA),
    )


class _PartyTaxColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    party_role: Mapped[str] = mapped_column(String(16), nullable=False)
    identity_type: Mapped[str] = mapped_column(String(120), nullable=False)
    identity_value: Mapped[str] = mapped_column(String(255), nullable=False)
    country_code: Mapped[str] = mapped_column(String(3), nullable=False)
    source_authority: Mapped[str] = mapped_column(String(120), nullable=False)
    source_version: Mapped[str] = mapped_column(String(120), nullable=False)


class PartyTaxIdentitySnapshot(Base, _TenantRow, _PartyTaxColumns):
    __tablename__ = "party_tax_identity_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_party_tax_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_party_tax_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "party_role",
            "identity_type",
            name="uq_party_tax_tenant_identity",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformPartyTaxIdentitySnapshot(Base, _PartyTaxColumns):
    __tablename__ = "platform_party_tax_identity_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_party_tax_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "document_id",
            "party_role",
            "identity_type",
            name="uq_platform_party_tax_identity",
        ),
        schema_table_args(SCHEMA),
    )


class _DocumentFactColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    contract_version: Mapped[str] = mapped_column(String(80), nullable=False)
    presentation_model_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    fact_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


class InvoiceDocumentFact(Base, _TenantRow, _DocumentFactColumns):
    __tablename__ = "invoice_document_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            [f"{SCHEMA}.documents.tenant_id", f"{SCHEMA}.documents.id"],
            name="fk_document_facts_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_document_facts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "document_id",
            "fact_version",
            name="uq_document_facts_artifact_parent",
        ),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "fact_version",
            name="uq_document_facts_tenant_version",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformInvoiceDocumentFact(Base, _DocumentFactColumns):
    __tablename__ = "platform_invoice_document_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id"],
            [f"{SCHEMA}.platform_documents.id"],
            name="fk_platform_document_facts_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "document_id",
            "fact_version",
            name="uq_platform_document_facts_artifact_parent",
        ),
        UniqueConstraint(
            "document_id", "fact_version", name="uq_platform_document_facts_version"
        ),
        schema_table_args(SCHEMA),
    )


class _ArtifactColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    document_fact_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_number: Mapped[str] = mapped_column(String(255), nullable=False)
    fact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_length: Mapped[int] = mapped_column(BigInteger, nullable=False)
    renderer_code: Mapped[str] = mapped_column(String(120), nullable=False)
    renderer_version: Mapped[str] = mapped_column(String(120), nullable=False)
    template_version: Mapped[str] = mapped_column(String(120), nullable=False)
    presentation_model_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    rendered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    correlation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    issued_by: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(512), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by_artifact_id: Mapped[UUID | None] = mapped_column(Uuid())
    supersession_reason: Mapped[str | None] = mapped_column(String(120))
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    withdrawal_reason: Mapped[str | None] = mapped_column(String(120))


class DocumentArtifact(Base, _TenantRow, _ArtifactColumns):
    __tablename__ = "document_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_fact_id", "document_id", "fact_version"],
            [
                f"{SCHEMA}.invoice_document_facts.tenant_id",
                f"{SCHEMA}.invoice_document_facts.id",
                f"{SCHEMA}.invoice_document_facts.document_id",
                f"{SCHEMA}.invoice_document_facts.fact_version",
            ],
            name="fk_artifacts_semantic_fact",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "superseded_by_artifact_id",
                "document_fact_id",
                "media_type",
            ],
            [
                f"{SCHEMA}.document_artifacts.tenant_id",
                f"{SCHEMA}.document_artifacts.id",
                f"{SCHEMA}.document_artifacts.document_fact_id",
                f"{SCHEMA}.document_artifacts.media_type",
            ],
            name="fk_artifacts_replacement_identity",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_artifacts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "document_fact_id",
            "media_type",
            name="uq_artifacts_replacement_parent",
        ),
        UniqueConstraint(
            "tenant_id",
            "document_fact_id",
            "media_type",
            "file_id",
            name="uq_artifacts_tenant_file",
        ),
        Index(
            "uq_artifacts_tenant_current",
            "tenant_id",
            "document_fact_id",
            "media_type",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )


class PlatformDocumentArtifact(Base, _ArtifactColumns):
    __tablename__ = "platform_document_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_fact_id", "document_id", "fact_version"],
            [
                f"{SCHEMA}.platform_invoice_document_facts.id",
                f"{SCHEMA}.platform_invoice_document_facts.document_id",
                f"{SCHEMA}.platform_invoice_document_facts.fact_version",
            ],
            name="fk_platform_artifacts_semantic_fact",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["superseded_by_artifact_id", "document_fact_id", "media_type"],
            [
                f"{SCHEMA}.platform_document_artifacts.id",
                f"{SCHEMA}.platform_document_artifacts.document_fact_id",
                f"{SCHEMA}.platform_document_artifacts.media_type",
            ],
            name="fk_platform_artifacts_replacement_identity",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint(
            "id",
            "document_fact_id",
            "media_type",
            name="uq_platform_artifacts_replacement_parent",
        ),
        UniqueConstraint(
            "document_fact_id",
            "media_type",
            "file_id",
            name="uq_platform_artifacts_file",
        ),
        Index(
            "uq_platform_artifacts_current",
            "document_fact_id",
            "media_type",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )


class _AccountingFactColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_authority: Mapped[str] = mapped_column(String(40), nullable=False)
    effect_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    fact_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    fact_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    reverses_fact_id: Mapped[UUID | None] = mapped_column(Uuid())
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class AccountingFact(Base, _TenantRow, _AccountingFactColumns):
    __tablename__ = "accounting_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_id"],
            [f"{SCHEMA}.posting_groups.tenant_id", f"{SCHEMA}.posting_groups.id"],
            name="fk_accounting_facts_posting_group",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reverses_fact_id"],
            [f"{SCHEMA}.accounting_facts.tenant_id", f"{SCHEMA}.accounting_facts.id"],
            name="fk_accounting_facts_reverses",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_accounting_facts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "posting_group_id",
            "fact_version",
            name="uq_accounting_facts_tenant_version",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformAccountingFact(Base, _AccountingFactColumns):
    __tablename__ = "platform_accounting_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["posting_group_id"],
            [f"{SCHEMA}.platform_posting_groups.id"],
            name="fk_platform_accounting_facts_group",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_fact_id"],
            [f"{SCHEMA}.platform_accounting_facts.id"],
            name="fk_platform_accounting_facts_reverses",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "posting_group_id",
            "fact_version",
            name="uq_platform_accounting_facts_version",
        ),
        schema_table_args(SCHEMA),
    )


class _PositionFactColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    posting_group_watermark: Mapped[UUID | None] = mapped_column(Uuid())
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    collectible_receivable: Mapped[Decimal] = money_column()
    available_credit: Mapped[Decimal] = money_column()
    prepaid_funding: Mapped[Decimal] = money_column()
    state_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    rebuild_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_authority: Mapped[str] = mapped_column(String(40), nullable=False)
    projection_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    derived_from: Mapped[str] = mapped_column(String(32), nullable=False)
    completeness: Mapped[str] = mapped_column(String(32), nullable=False)
    completeness_reason_code: Mapped[str | None] = mapped_column(String(120))
    financial_state: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ReceivablePositionFact(Base, _TenantRow, _PositionFactColumns):
    __tablename__ = "receivable_position_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [f"{SCHEMA}.billing_accounts.tenant_id", f"{SCHEMA}.billing_accounts.id"],
            name="fk_position_facts_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_watermark", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name="fk_position_facts_watermark_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_position_facts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "billing_account_id",
            "currency",
            "source_version",
            name="uq_position_tenant_identity_version",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformReceivablePositionFact(Base, _PositionFactColumns):
    __tablename__ = "platform_receivable_position_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["billing_account_id"],
            [f"{SCHEMA}.platform_billing_accounts.id"],
            name="fk_platform_position_facts_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["posting_group_watermark", "billing_account_id"],
            [
                f"{SCHEMA}.platform_posting_groups.id",
                f"{SCHEMA}.platform_posting_groups.billing_account_id",
            ],
            name="fk_platform_position_watermark_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "source_owner",
            "billing_account_id",
            "currency",
            "source_version",
            name="uq_platform_position_identity_version",
        ),
        schema_table_args(SCHEMA),
    )


class _ExposureFactColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    exposure_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    subject_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    service_ref: Mapped[str | None] = mapped_column(String(255))
    collection_timing: Mapped[str] = mapped_column(String(16), nullable=False)
    source_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    posting_group_watermark: Mapped[UUID | None] = mapped_column(Uuid())
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    collectible_receivable: Mapped[Decimal] = money_column()
    state_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_authority: Mapped[str] = mapped_column(String(40), nullable=False)
    projection_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    derived_from: Mapped[str] = mapped_column(String(32), nullable=False)
    completeness: Mapped[str] = mapped_column(String(32), nullable=False)
    completeness_reason_code: Mapped[str | None] = mapped_column(String(120))
    financial_state: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    service_period: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_date_basis: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


class ReceivableExposureFact(Base, _TenantRow, _ExposureFactColumns):
    __tablename__ = "receivable_exposure_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_exposure_facts_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_watermark", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name="fk_exposure_facts_watermark_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_exposure_facts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "exposure_ref",
            "source_version",
            name="uq_exposure_tenant_identity_version",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformReceivableExposureFact(Base, _ExposureFactColumns):
    __tablename__ = "platform_receivable_exposure_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_documents.id",
                f"{SCHEMA}.platform_documents.billing_account_id",
            ],
            name="fk_platform_exposure_document_account",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["posting_group_watermark", "billing_account_id"],
            [
                f"{SCHEMA}.platform_posting_groups.id",
                f"{SCHEMA}.platform_posting_groups.billing_account_id",
            ],
            name="fk_platform_exposure_watermark_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "source_owner",
            "exposure_ref",
            "source_version",
            name="uq_platform_exposure_identity_version",
        ),
        schema_table_args(SCHEMA),
    )


class _WithholdingDischargeColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    tax_source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    determination_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    component_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    claim_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    claimed_amount: Mapped[Decimal] = money_column()
    amount_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    settlement_id: Mapped[UUID | None] = mapped_column(Uuid())
    allocation_id: Mapped[UUID | None] = mapped_column(Uuid())
    reverses_discharge_id: Mapped[UUID | None] = mapped_column(Uuid())


def _withholding_constraints(*, tenant: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}withholding_discharges"
    scope = ["tenant_id"] if tenant else []
    constraints: list[object] = []
    for column, target in (
        ("posting_group_id", "posting_groups"),
        ("document_id", "documents"),
        ("settlement_id", "confirmed_settlements"),
        ("allocation_id", "allocation_effects"),
    ):
        target_table = f"{SCHEMA}.{prefix}{target}"
        constraints.append(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    *(f"{target_table}.{c}" for c in scope),
                    f"{target_table}.id",
                    f"{target_table}.billing_account_id",
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
        )
    constraints.extend(
        (
            UniqueConstraint(*scope, "id", name=f"uq_{table}_id"),
            UniqueConstraint(
                *scope, "id", "billing_account_id", name=f"uq_{table}_account"
            ),
            UniqueConstraint(
                *scope,
                "id",
                "billing_account_id",
                "document_id",
                name=f"uq_{table}_document",
            ),
            UniqueConstraint(*scope, "posting_group_id", name=f"uq_{table}_group"),
            UniqueConstraint(
                *scope, "source_owner", "source_ref", name=f"uq_{table}_source"
            ),
            UniqueConstraint(
                *scope, "reverses_discharge_id", name=f"uq_{table}_reversal"
            ),
            ForeignKeyConstraint(
                [*scope, "reverses_discharge_id", "billing_account_id", "document_id"],
                [
                    *(f"{SCHEMA}.{table}.{c}" for c in scope),
                    f"{SCHEMA}.{table}.id",
                    f"{SCHEMA}.{table}.billing_account_id",
                    f"{SCHEMA}.{table}.document_id",
                ],
                name=f"fk_{table}_correction",
                ondelete="RESTRICT",
            ),
            CheckConstraint(
                "claimed_amount > 0 AND amount_delta <> 0 "
                "AND abs(amount_delta) <= claimed_amount",
                name=f"ck_{table}_amount",
            ),
            CheckConstraint(
                "(reverses_discharge_id IS NULL AND amount_delta > 0) "
                "OR (reverses_discharge_id IS NOT NULL AND amount_delta < 0)",
                name=f"ck_{table}_direction",
            ),
            CheckConstraint(
                "minor_units BETWEEN 0 AND 6", name=f"ck_{table}_precision"
            ),
            Index(
                f"uq_{prefix}withholding_tax_component",
                *scope,
                "tax_source_owner",
                "determination_ref",
                "component_ref",
                unique=True,
                postgresql_where=text("reverses_discharge_id IS NULL"),
                sqlite_where=text("reverses_discharge_id IS NULL"),
            ),
            # B2: every discharge names a frozen withholding component of its
            # invoice (NOT VALID in the migration for pre-existing history).
            ForeignKeyConstraint(
                [
                    *scope,
                    "document_id",
                    "tax_source_owner",
                    "determination_ref",
                    "component_ref",
                ],
                [
                    *(
                        f"{SCHEMA}.{prefix}document_withholding_components.{c}"
                        for c in scope
                    ),
                    f"{SCHEMA}.{prefix}document_withholding_components.document_id",
                    f"{SCHEMA}.{prefix}document_withholding_components.tax_source_owner",
                    f"{SCHEMA}.{prefix}document_withholding_components.determination_ref",
                    f"{SCHEMA}.{prefix}document_withholding_components.component_ref",
                ],
                name=f"fk_{table}_frozen_component",
                ondelete="RESTRICT",
            ),
            schema_table_args(SCHEMA),
        )
    )
    return tuple(constraints)


class WithholdingDischarge(Base, _TenantRow, _WithholdingDischargeColumns):
    __tablename__ = "withholding_discharges"
    __table_args__ = _withholding_constraints(tenant=True)


class PlatformWithholdingDischarge(Base, _WithholdingDischargeColumns):
    __tablename__ = "platform_withholding_discharges"
    __table_args__ = _withholding_constraints(tenant=False)


class _WithholdingComponentColumns(_EvidenceTime):
    """One elected expected-withholding component frozen at invoice issue.

    The values are the dotmac-tax determination's, copied verbatim; Billing
    neither selects a rule nor computes a rate. ``party_classification_id`` is
    the Tax party classification that evidences the election.
    """

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID | None] = mapped_column(Uuid())
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    command_id: Mapped[str | None] = mapped_column(String(255))
    actor_ref: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(Text)
    tax_source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    determination_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    component_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    tax_code_id: Mapped[UUID] = reference(
        "Tax code",
        why="The tax module's code as it stood; billing holds no key into it.",
    )
    rule_id: Mapped[UUID] = reference(
        "Rule",
        why="The tax module's rule as it stood; billing holds no key into it.",
    )
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    treatment_code: Mapped[str] = mapped_column(String(64), nullable=False)
    party_category: Mapped[str | None] = mapped_column(String(255))
    party_classification_id: Mapped[UUID] = reference(
        "Party classification",
        why="The tax module's classification as it stood; no key into it.",
    )
    base_amount: Mapped[Decimal] = money_column()
    tax_amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)
    determined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


def _withholding_component_constraints(*, tenant: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}document_withholding_components"
    scope = ["tenant_id"] if tenant else []

    def reference(
        columns: list[str], target: str, remote: list[str], name: str
    ) -> object:
        return ForeignKeyConstraint(
            [*scope, *columns],
            [
                *(f"{SCHEMA}.{prefix}{target}.{c}" for c in scope),
                *(f"{SCHEMA}.{prefix}{target}.{c}" for c in remote),
            ],
            name=name,
            ondelete="RESTRICT",
        )

    return (
        reference(
            ["document_id", "billing_account_id"],
            "documents",
            ["id", "billing_account_id"],
            f"fk_{table}_document_account",
        ),
        reference(
            ["obligation_id", "billing_account_id"],
            "rated_obligations",
            ["id", "billing_account_id"],
            f"fk_{table}_obligation_account",
        ),
        reference(
            ["document_id", "obligation_id"],
            "document_lines",
            ["document_id", "obligation_id"],
            f"fk_{table}_document_line",
        ),
        UniqueConstraint(*scope, "id", name=f"uq_{table}_id"),
        UniqueConstraint(
            *scope,
            "id",
            "billing_account_id",
            "document_id",
            name=f"uq_{table}_document",
        ),
        UniqueConstraint(
            *scope,
            "document_id",
            "tax_source_owner",
            "determination_ref",
            "component_ref",
            name=f"uq_{table}_identity",
        ),
        CheckConstraint(
            "tax_source_owner = 'dotmac-tax'", name=f"ck_{table}_tax_owner"
        ),
        CheckConstraint(
            "tax_amount > 0 AND base_amount >= 0", name=f"ck_{table}_amount"
        ),
        CheckConstraint(
            "(origin = 'issue' AND obligation_id IS NOT NULL "
            "AND command_id IS NOT NULL AND actor_ref IS NULL AND reason IS NULL) "
            "OR (origin = 'late_freeze' AND command_id IS NOT NULL "
            "AND actor_ref IS NOT NULL AND reason IS NOT NULL)",
            name=f"ck_{table}_origin",
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3 "
            "AND minor_units BETWEEN 0 AND 6",
            name=f"ck_{table}_currency",
        ),
        schema_table_args(SCHEMA),
    )


class DocumentWithholdingComponent(Base, _TenantRow, _WithholdingComponentColumns):
    __tablename__ = "document_withholding_components"
    __table_args__ = _withholding_component_constraints(tenant=True)


class PlatformDocumentWithholdingComponent(Base, _WithholdingComponentColumns):
    __tablename__ = "platform_document_withholding_components"
    __table_args__ = _withholding_component_constraints(tenant=False)


class PaidTimeChange(Base, _TenantRow):
    """A refund shortened a paid period: until when it is still paid and what of
    the used time nothing pays. Append-only; money-flows reads it."""

    __tablename__ = "paid_time_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_paid_time_changes_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_paid_time_changes_id"),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "period_start",
            "period_end",
            "source_ref",
            name="uq_paid_time_changes_source",
        ),
        CheckConstraint("used_unpaid >= 0", name="ck_paid_time_changes_used"),
        CheckConstraint(
            "period_start <= paid_until AND period_start < period_end",
            name="ck_paid_time_changes_period",
        ),
        Index("ix_paid_time_changes_account", "tenant_id", "billing_account_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    paid_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_unpaid: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class CreditWait(Base, _TenantRow):
    """A credit note that is due and not written: the invoice's tax stands in
    the register and nothing keeps it. It ends once, when the note is written
    or nothing is left to credit."""

    __tablename__ = "credit_waits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_credit_waits_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_credit_waits_id"),
        UniqueConstraint(
            "tenant_id", "document_id", "source_ref", name="uq_credit_waits_source"
        ),
        CheckConstraint("amount > 0", name="ck_credit_waits_amount"),
        Index("ix_credit_waits_account", "tenant_id", "billing_account_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    held_because: Mapped[str] = mapped_column(String(300), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: None on an ended row: nothing was left to credit.
    credit_note_id: Mapped[UUID | None] = mapped_column(Uuid())


class PaidTimeWait(Base, _TenantRow):
    """A bounced payment whose invoice still has its paid days: whoever says
    from when the service was in use is switched off. It ends once, when the
    paid time is written."""

    __tablename__ = "paid_time_waits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_paid_time_waits_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_paid_time_waits_id"),
        UniqueConstraint(
            "tenant_id", "document_id", "source_ref", name="uq_paid_time_waits_source"
        ),
        Index("ix_paid_time_waits_account", "tenant_id", "billing_account_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: When the money went back.
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BouncedMoney(Base, _TenantRow):
    """A payment that never came in: bounced, or taken back by the provider.
    One row for each invoice it was taken off, with that invoice's part (one
    without an invoice, with the whole amount, where it paid none).
    Append-only."""

    __tablename__ = "bounced_money"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bounced_money_id"),
        Index("ix_bounced_money_account", "tenant_id", "billing_account_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    credit_note_id: Mapped[UUID | None] = mapped_column(Uuid())
    amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The entry that took the money; reversed, the row no longer counts. Empty
    #: on rows from before it was kept: they stand.
    posting_group_id: Mapped[UUID | None] = mapped_column(Uuid())


class PayoutBooking(Base, _TenantRow):
    """A provider's payout, as it is booked: into which bank, what the provider
    kept and what it netted off for money given back. The payout is Payments'."""

    __tablename__ = "payout_bookings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payout_bookings_id"),
        Index(
            "uq_payout_bookings_standing",
            "tenant_id",
            "payout_id",
            unique=True,
            postgresql_where=text("status = 'booked'"),
            sqlite_where=text("status = 'booked'"),
        ),
        CheckConstraint(
            "status IN ('booked','unbooked')", name="ck_payout_bookings_status"
        ),
        CheckConstraint(
            "net > 0 AND fee >= 0 AND taken_off >= 0 AND brought_back >= 0"
            " AND gross + brought_back = net + fee + taken_off",
            name="ck_payout_bookings_money",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    payout_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    gross: Mapped[Decimal] = money_column()
    net: Mapped[Decimal] = money_column()
    fee: Mapped[Decimal] = money_column()
    taken_off: Mapped[Decimal] = money_column()
    #: Paid back to us for refunds that failed (MF03).
    brought_back: Mapped[Decimal] = mapped_column(
        Numeric(20, 6), nullable=False, default=Decimal(0), server_default="0"
    )
    #: The entry's lines as booked, so that a daily total carries the same.
    lines: Mapped[list[object]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="booked", server_default="booked"
    )
    unbooked_on: Mapped[date | None] = mapped_column(Date)
    booked_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProviderLoss(Base, _TenantRow):
    """What a payment provider took beyond a payment's own: our loss, booked as
    a payout is. The return it is the loss of is Payments'."""

    __tablename__ = "provider_losses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_provider_losses_id"),
        Index(
            "uq_provider_losses_standing",
            "tenant_id",
            "return_id",
            unique=True,
            postgresql_where=text("status = 'booked'"),
            sqlite_where=text("status = 'booked'"),
        ),
        CheckConstraint(
            "status IN ('booked','unbooked')", name="ck_provider_losses_status"
        ),
        CheckConstraint("amount > 0", name="ck_provider_losses_money"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    return_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = money_column()
    lines: Mapped[list[object]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="booked", server_default="booked"
    )
    unbooked_on: Mapped[date | None] = mapped_column(Date)
    booked_by: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Set where the loss was booked with a return's own entry, which carries it
    #: in the books: this row is then its place in the list, sends nothing of its
    #: own and ends with that entry.
    posting_group_id: Mapped[UUID | None] = mapped_column(Uuid())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PaymentBankNaming(Base, _TenantRow):
    """Which bank account a recorded payment's money is booked to, named after
    it was recorded. Never changed: the newest row of a payment counts."""

    __tablename__ = "payment_bank_namings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_bank_namings_id"),
        UniqueConstraint(
            "tenant_id",
            "settlement_id",
            "number",
            name="uq_payment_bank_namings_number",
        ),
        CheckConstraint("from_ref <> to_ref", name="ck_payment_bank_namings_changes"),
        ForeignKeyConstraint(
            ["tenant_id", "settlement_id"],
            [
                f"{SCHEMA}.confirmed_settlements.tenant_id",
                f"{SCHEMA}.confirmed_settlements.id",
            ],
            name="fk_payment_bank_namings_settlement",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Bank account codes; "" is none named.
    from_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    to_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    booked_on: Mapped[date] = mapped_column(Date, nullable=False)
    lines: Mapped[list[object]] = mapped_column(JSON, nullable=False)
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    named_by: Mapped[str] = mapped_column(String(255), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DailyTotalMade(Base, _TenantRow):
    """One day's kept bookings as one total, for the accounting application.
    Append-only: what it names is marked sent in the same save."""

    __tablename__ = "daily_totals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_daily_totals_id"),
        UniqueConstraint(
            "tenant_id", "currency", "number", name="uq_daily_totals_number"
        ),
        CheckConstraint("number > 0", name="ck_daily_totals_number"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    content: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class PayBackPosting(Base, _TenantRow):
    """One step of paying credit back; written once."""

    __tablename__ = "pay_back_postings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_back_postings_id"),
        UniqueConstraint(
            "tenant_id", "posting_group_id", name="uq_pay_back_postings_group"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    what: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[Decimal] = money_column()
    request_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    cash_ref: Mapped[str | None] = mapped_column(String(240))
    asked_group_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: "owed" and "loss": the entry of the return they belong to.
    return_group_id: Mapped[UUID | None] = mapped_column(Uuid())


class FundingHold(Base, _TenantRow):
    """Unused money held for one named thing until its invoice draws it."""

    __tablename__ = "funding_holds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_funding_holds_id"),
        CheckConstraint("amount > 0", name="ck_funding_holds_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = money_column()
    why: Mapped[str] = mapped_column(String(16), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fact_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_fact_version: Mapped[str] = mapped_column(String(120), nullable=False)
    held_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_how: Mapped[str | None] = mapped_column(String(8))
    document_id: Mapped[UUID | None] = mapped_column(Uuid())


class GoodwillHold(Base, _TenantRow):
    """Unused goodwill kept for one paid charge until its invoice takes it."""

    __tablename__ = "goodwill_holds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_goodwill_holds_id"),
        CheckConstraint("amount > 0", name="ck_goodwill_holds_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = money_column()
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fact_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_fact_version: Mapped[str] = mapped_column(String(120), nullable=False)
    held_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_how: Mapped[str | None] = mapped_column(String(8))
    document_id: Mapped[UUID | None] = mapped_column(Uuid())


class ControlFigureMade(Base, _TenantRow):
    """What billing's documents say after a day's totals, for the accounting
    application to hold against its books. Append-only, its own running number."""

    __tablename__ = "control_figures"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_control_figures_id"),
        UniqueConstraint("tenant_id", "number", name="uq_control_figures_number"),
        CheckConstraint("number > 0", name="ck_control_figures_number"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    content: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


def _withholding_release_constraints() -> tuple[object, ...]:
    table = "withholding_releases"
    return (
        # Reversal-safe link: the row id of the frozen component, never a copy.
        ForeignKeyConstraint(
            ["tenant_id", "component_id", "billing_account_id", "document_id"],
            [
                f"{SCHEMA}.document_withholding_components.tenant_id",
                f"{SCHEMA}.document_withholding_components.id",
                f"{SCHEMA}.document_withholding_components.billing_account_id",
                f"{SCHEMA}.document_withholding_components.document_id",
            ],
            name=f"fk_{table}_component",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reverses_release_id", "component_id"],
            [
                f"{SCHEMA}.{table}.tenant_id",
                f"{SCHEMA}.{table}.id",
                f"{SCHEMA}.{table}.component_id",
            ],
            name=f"fk_{table}_reverses",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name=f"uq_{table}_id"),
        UniqueConstraint(
            "tenant_id", "id", "component_id", name=f"uq_{table}_component_row"
        ),
        UniqueConstraint("tenant_id", "command_id", name=f"uq_{table}_command"),
        UniqueConstraint(
            "tenant_id", "reverses_release_id", name=f"uq_{table}_reversal"
        ),
        CheckConstraint("amount_delta <> 0", name=f"ck_{table}_amount"),
        CheckConstraint(
            "(reverses_release_id IS NULL AND amount_delta > 0) "
            "OR (reverses_release_id IS NOT NULL AND amount_delta < 0)",
            name=f"ck_{table}_direction",
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3 "
            "AND minor_units BETWEEN 0 AND 6",
            name=f"ck_{table}_currency",
        ),
        CheckConstraint(
            "length(trim(command_id)) > 0 AND length(trim(actor_ref)) > 0 "
            "AND length(trim(reason)) > 0 "
            "AND (evidence_ref IS NULL OR length(trim(evidence_ref)) > 0)",
            name=f"ck_{table}_attribution",
        ),
        schema_table_args(SCHEMA),
    )


class WithholdingRelease(Base, _TenantRow):
    """A staff release of frozen expected withholding the customer did not deduct.

    Append-only and tenant-plane only. ``amount_delta`` is positive for a release
    and the exact negative for its undo (``reverses_release_id``). The row id of
    the frozen component is the link; ``recorded_at`` is stamped by the database
    clock. No posting group, accounting fact or position row accompanies it: the
    receivable was never booked net of the expectation.
    """

    __tablename__ = "withholding_releases"
    __table_args__ = _withholding_release_constraints()

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    component_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    command_id: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String(255))
    amount_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    reverses_release_id: Mapped[UUID | None] = mapped_column(Uuid())
    # Stamped by the database admission trigger; never a caller value.
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


def _opening_late_item_constraints() -> tuple[object, ...]:
    table = "opening_late_items"
    return (
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            name=f"fk_{table}_window",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name=f"fk_{table}_document",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.posting_groups.tenant_id",
                f"{SCHEMA}.posting_groups.id",
                f"{SCHEMA}.posting_groups.billing_account_id",
            ],
            name=f"fk_{table}_group",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reverses_item_id"],
            [f"{SCHEMA}.{table}.tenant_id", f"{SCHEMA}.{table}.id"],
            name=f"fk_{table}_reverses",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name=f"uq_{table}_id"),
        UniqueConstraint("tenant_id", "command_id", name=f"uq_{table}_command"),
        UniqueConstraint("tenant_id", "reverses_item_id", name=f"uq_{table}_reversal"),
        UniqueConstraint("tenant_id", "posting_group_id", name=f"uq_{table}_group"),
        Index(
            f"uq_{table}_debit_claim",
            "tenant_id",
            "source_installation_id",
            "source_system",
            "source_key",
            "generation",
            unique=True,
            postgresql_where=text("kind = 'debit'"),
        ),
        Index(f"ix_{table}_document", "tenant_id", "document_id"),
        Index(
            f"uq_{table}_debit_document",
            "tenant_id",
            "document_id",
            unique=True,
            postgresql_where=text("kind = 'debit'"),
        ),
        CheckConstraint(
            "kind IN ('debit', 'credit', 'reversal') AND receivable_delta <> 0 "
            "AND ((kind = 'debit' AND receivable_delta > 0 "
            "AND reverses_item_id IS NULL AND generation >= 1 "
            "AND source_total IS NULL AND source_number IS NULL "
            "AND collection IS NOT NULL AND collection_digest IS NOT NULL "
            "AND evidence_ref IS NOT NULL "
            "AND evidence_digest IS NOT NULL AND reason IS NULL) "
            "OR (kind = 'credit' AND receivable_delta < 0 "
            "AND reverses_item_id IS NULL AND generation IS NULL "
            "AND source_total > 0 AND -receivable_delta <= source_total "
            "AND source_number IS NOT NULL AND collection IS NULL "
            "AND collection_digest IS NULL "
            "AND evidence_ref IS NOT NULL AND evidence_digest IS NOT NULL "
            "AND reason IS NULL) "
            "OR (kind = 'reversal' AND reverses_item_id IS NOT NULL "
            "AND collection IS NULL AND collection_digest IS NULL "
            "AND evidence_ref IS NULL "
            "AND evidence_digest IS NULL AND reason IS NOT NULL))",
            name=f"ck_{table}_shape",
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3 "
            "AND minor_units BETWEEN 0 AND 6",
            name=f"ck_{table}_currency",
        ),
        CheckConstraint(
            "length(trim(command_id)) > 0 AND length(trim(actor_ref)) > 0 "
            "AND length(trim(source_installation_id)) > 0 "
            "AND length(trim(source_system)) > 0 AND length(trim(source_key)) > 0 "
            "AND (source_number IS NULL OR length(trim(source_number)) > 0) "
            "AND (evidence_ref IS NULL OR length(trim(evidence_ref)) > 0) "
            "AND (evidence_digest IS NULL OR length(evidence_digest) = 64) "
            "AND (collection_digest IS NULL OR length(collection_digest) = 64) "
            "AND (reason IS NULL OR length(trim(reason)) > 0)",
            name=f"ck_{table}_attribution",
        ),
        schema_table_args(SCHEMA),
    )


class OpeningLateItem(Base, _TenantRow):
    """A post-seal source item the opening did not carry (R8; tenant plane only).

    One typed, append-only row per recorded debit (a late source open invoice
    brought in as a receivable), credit (a source credit note applied to one open
    invoice) or exact reversal. ``receivable_delta`` is signed: a debit is
    positive, a credit negative, a reversal the exact negation of the row it
    reverses. Billing books no revenue and no tax for any of them. The unique
    claim indexes and the admission trigger bind the source identity to the sealed
    capture namespace; ``recorded_at`` is stamped by the database clock.
    """

    __tablename__ = "opening_late_items"
    __table_args__ = _opening_late_item_constraints()

    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_installation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source_number: Mapped[str | None] = mapped_column(String(255))
    generation: Mapped[int | None] = mapped_column(Integer)
    source_total: Mapped[Decimal | None] = money_column(nullable=True)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    receivable_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    reverses_item_id: Mapped[UUID | None] = mapped_column(Uuid())
    # SQL NULL (not JSON null) when absent: the shape CHECK tests IS NULL.
    collection: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    collection_digest: Mapped[str | None] = mapped_column(String(64))
    evidence_ref: Mapped[str | None] = mapped_column(String(255))
    evidence_digest: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    command_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # Stamped by the database admission trigger; never a caller value.
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class _TermsTail:
    @declared_attr
    def recorded_at(cls) -> Mapped[datetime]:
        # Stamped by the database admission trigger; never a caller value.
        return mapped_column(
            DateTime(timezone=True),
            nullable=False,
            server_default=func.clock_timestamp(),
        )


class _AccountTermsColumns(_TermsTail):
    """One dated version of a billing account's own terms (NULL = use default)."""

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    contract_type: Mapped[str | None] = mapped_column(String(16))
    period: Mapped[str | None] = mapped_column(String(16))
    postpaid_billing_timing: Mapped[str | None] = mapped_column(String(16))
    postpaid_grace: Mapped[timedelta | None] = mapped_column(Interval())
    #: Days from a postpaid invoice to its due day. ``postpaid_grace`` is another
    #: thing: days after that before a service may stop.
    payment_days: Mapped[int | None] = mapped_column(Integer())
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)


class _DefaultTermsColumns(_TermsTail):
    """One dated version of the tenant default terms (every term set)."""

    id: Mapped[UUID] = uuid_pk()
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    contract_type: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    postpaid_billing_timing: Mapped[str] = mapped_column(String(16), nullable=False)
    postpaid_grace: Mapped[timedelta] = mapped_column(Interval(), nullable=False)
    #: None: the company's setting says.
    payment_days: Mapped[int | None] = mapped_column(Integer())
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)


def _terms_checks(table: str, *, nullable: bool) -> tuple[object, ...]:
    def member(column: str, values: str) -> str:
        return (
            f"({column} IS NULL OR {column} IN ({values}))"
            if nullable
            else f"{column} IN ({values})"
        )

    grace = (
        "(postpaid_grace IS NULL OR postpaid_grace >= interval '0')"
        if nullable
        else "postpaid_grace >= interval '0'"
    )
    return (
        CheckConstraint(
            member("contract_type", "'prepaid', 'postpaid'"),
            name=f"ck_{table}_contract_type",
        ),
        CheckConstraint(
            member("period", "'daily', 'monthly', 'quarterly', 'annually'"),
            name=f"ck_{table}_period",
        ),
        CheckConstraint(
            member("postpaid_billing_timing", "'period_start', 'period_end'"),
            name=f"ck_{table}_timing",
        ),
        # `interval '0'` is PostgreSQL syntax; SQLite metadata builds skip it.
        CheckConstraint(grace, name=f"ck_{table}_grace").ddl_if(dialect="postgresql"),
        CheckConstraint(
            "length(trim(actor_ref)) > 0 AND length(trim(reason)) > 0",
            name=f"ck_{table}_attribution",
        ),
    )


def _account_terms_args(*, tenant: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}billing_account_terms_versions"
    scope = ["tenant_id"] if tenant else []
    return (
        ForeignKeyConstraint(
            [*scope, "billing_account_id"],
            [
                *(f"{SCHEMA}.{prefix}billing_accounts.{key}" for key in scope),
                f"{SCHEMA}.{prefix}billing_accounts.id",
            ],
            name=f"fk_{table}_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            *scope,
            "billing_account_id",
            "effective_from",
            "recorded_at",
            name=f"uq_{table}_effective",
        ),
        *_terms_checks(table, nullable=True),
        schema_table_args(SCHEMA),
    )


def _default_terms_args(*, tenant: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}billing_terms_defaults_versions"
    scope = ["tenant_id"] if tenant else []
    return (
        UniqueConstraint(
            *scope, "effective_from", "recorded_at", name=f"uq_{table}_effective"
        ),
        *_terms_checks(table, nullable=False),
        schema_table_args(SCHEMA),
    )


class BillingAccountTermsVersion(Base, _TenantRow, _AccountTermsColumns):
    __tablename__ = "billing_account_terms_versions"
    __table_args__ = _account_terms_args(tenant=True)


class PlatformBillingAccountTermsVersion(Base, _AccountTermsColumns):
    __tablename__ = "platform_billing_account_terms_versions"
    __table_args__ = _account_terms_args(tenant=False)


class BillingTermsDefaultsVersion(Base, _TenantRow, _DefaultTermsColumns):
    __tablename__ = "billing_terms_defaults_versions"
    __table_args__ = _default_terms_args(tenant=True)


class PlatformBillingTermsDefaultsVersion(Base, _DefaultTermsColumns):
    __tablename__ = "platform_billing_terms_defaults_versions"
    __table_args__ = _default_terms_args(tenant=False)


class _NonCashCreditGrantColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    restricted_document_id: Mapped[UUID | None] = mapped_column(Uuid())
    replaces_grant_id: Mapped[UUID | None] = mapped_column(Uuid())
    replaces_effect_id: Mapped[UUID | None] = mapped_column(Uuid())
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(255), nullable=False)
    original_amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    config_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    config_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    config_version: Mapped[str] = mapped_column(String(255), nullable=False)
    config_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    authorization_actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    authorization_evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


class _NonCashCreditEffectColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    grant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    original_application_id: Mapped[UUID | None] = mapped_column(Uuid())
    effect_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    availability_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    source_version: Mapped[str] = mapped_column(String(255), nullable=False)
    authorization_actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    authorization_evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)


def _non_cash_constraints(*, tenant: bool, effect: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}non_cash_credit_{'effects' if effect else 'grants'}"
    scope = ["tenant_id"] if tenant else []
    constraints: list[object] = [
        UniqueConstraint(*scope, "id", name=f"uq_{table}_id"),
        UniqueConstraint(
            *scope, "id", "billing_account_id", name=f"uq_{table}_account"
        ),
        UniqueConstraint(
            *scope, "source_owner", "source_ref", name=f"uq_{table}_source"
        ),
        CheckConstraint("minor_units BETWEEN 0 AND 6", name=f"ck_{table}_precision"),
    ]
    links = [("posting_group_id", "posting_groups")]
    if effect:
        links += [
            ("grant_id", "non_cash_credit_grants"),
            ("document_id", "documents"),
            ("original_application_id", "non_cash_credit_effects"),
        ]
        constraints += [
            CheckConstraint("availability_delta <> 0", name=f"ck_{table}_amount"),
            CheckConstraint(
                "(effect_kind = 'grant' AND availability_delta > 0 "
                "AND document_id IS NULL "
                "AND original_application_id IS NULL) OR "
                "(effect_kind = 'application' AND availability_delta < 0 "
                "AND document_id IS NOT NULL "
                "AND original_application_id IS NULL) OR "
                "(effect_kind = 'application_reversal' AND availability_delta > 0 "
                "AND document_id IS NOT NULL "
                "AND original_application_id IS NOT NULL) OR "
                "(effect_kind = 'unused_reduction' AND availability_delta < 0 "
                "AND document_id IS NULL "
                "AND original_application_id IS NULL)",
                name=f"ck_{table}_direction",
            ),
        ]
    else:
        links += [
            ("restricted_document_id", "documents"),
            ("replaces_grant_id", "non_cash_credit_grants"),
        ]
        constraints.append(
            CheckConstraint("original_amount > 0", name=f"ck_{table}_amount")
        )
        constraints.append(
            UniqueConstraint(*scope, "posting_group_id", name=f"uq_{table}_group")
        )
    if not effect:
        target = f"{SCHEMA}.{prefix}non_cash_credit_effects"
        constraints.extend(
            (
                ForeignKeyConstraint(
                    [*scope, "replaces_effect_id", "billing_account_id"],
                    [
                        *(f"{target}.{c}" for c in scope),
                        f"{target}.id",
                        f"{target}.billing_account_id",
                    ],
                    name=f"fk_{table}_replaces_effect_id",
                    ondelete="RESTRICT",
                    use_alter=True,
                ),
                CheckConstraint(
                    "(replaces_grant_id IS NULL) = (replaces_effect_id IS NULL)",
                    name=f"ck_{table}_replacement_pair",
                ),
            )
        )
    for column, target in links:
        target_table = f"{SCHEMA}.{prefix}{target}"
        constraints.append(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    *(f"{target_table}.{c}" for c in scope),
                    f"{target_table}.id",
                    f"{target_table}.billing_account_id",
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
        )
    constraints.append(schema_table_args(SCHEMA))
    return tuple(constraints)


class NonCashCreditGrant(Base, _TenantRow, _NonCashCreditGrantColumns):
    __tablename__ = "non_cash_credit_grants"
    __table_args__ = _non_cash_constraints(tenant=True, effect=False)


class PlatformNonCashCreditGrant(Base, _NonCashCreditGrantColumns):
    __tablename__ = "platform_non_cash_credit_grants"
    __table_args__ = _non_cash_constraints(tenant=False, effect=False)


class NonCashCreditEffect(Base, _TenantRow, _NonCashCreditEffectColumns):
    __tablename__ = "non_cash_credit_effects"
    __table_args__ = _non_cash_constraints(tenant=True, effect=True)


class PlatformNonCashCreditEffect(Base, _NonCashCreditEffectColumns):
    __tablename__ = "platform_non_cash_credit_effects"
    __table_args__ = _non_cash_constraints(tenant=False, effect=True)


class _PositionFactV2Columns(_PositionFactColumns):
    available_non_cash_credit: Mapped[Decimal] = money_column()


def _position_v2_constraints(*, tenant: bool) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    table = f"{prefix}receivable_position_facts_v2"
    scope = ["tenant_id"] if tenant else []
    target = f"{SCHEMA}.{prefix}posting_groups"
    return (
        UniqueConstraint(*scope, "id", name=f"uq_{table}_id"),
        UniqueConstraint(
            *scope,
            "source_owner",
            "billing_account_id",
            "currency",
            "source_version",
            name=f"uq_{table}_version",
        ),
        ForeignKeyConstraint(
            [*scope, "posting_group_watermark", "billing_account_id"],
            [
                *(f"{target}.{c}" for c in scope),
                f"{target}.id",
                f"{target}.billing_account_id",
            ],
            name=f"fk_{table}_watermark",
            ondelete="RESTRICT",
        ),
        CheckConstraint("available_non_cash_credit >= 0", name=f"ck_{table}_noncash"),
        schema_table_args(SCHEMA),
    )


class ReceivablePositionFactV2(Base, _TenantRow, _PositionFactV2Columns):
    __tablename__ = "receivable_position_facts_v2"
    __table_args__ = _position_v2_constraints(tenant=True)


class PlatformReceivablePositionFactV2(Base, _PositionFactV2Columns):
    __tablename__ = "platform_receivable_position_facts_v2"
    __table_args__ = _position_v2_constraints(tenant=False)


class _OpeningEvidenceColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class _OpeningImportReceiptColumns(_OpeningEvidenceColumns):
    receipt_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    original_receipt_id: Mapped[UUID | None] = mapped_column(Uuid())
    manifest_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    request_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    total_residual: Mapped[Decimal] = money_column()
    expected_target_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_target_watermark: Mapped[str] = mapped_column(String(255), nullable=False)
    migration_authority_ref: Mapped[str] = mapped_column(String(255), nullable=False)


class _OpeningCashLotColumns(_OpeningEvidenceColumns):
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_settlement_key: Mapped[str] = mapped_column(String(255), nullable=False)
    gross_amount: Mapped[Decimal] = money_column()
    historical_consumed: Mapped[Decimal] = money_column()
    residual_amount: Mapped[Decimal] = money_column()


class _OpeningCashEffectColumns(_OpeningEvidenceColumns):
    lot_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    effect_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_delta: Mapped[Decimal] = money_column()
    document_id: Mapped[UUID | None] = mapped_column(Uuid())
    original_effect_id: Mapped[UUID | None] = mapped_column(Uuid())
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    authorization_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)


def _opening_constraints(*, tenant: bool, kind: str) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    scope = ["tenant_id"] if tenant else []
    table = f"{prefix}opening_{kind}"
    constraints: list[object] = [
        CheckConstraint("minor_units BETWEEN 0 AND 6", name=f"ck_{table}_precision"),
        UniqueConstraint(
            *scope, "id", "billing_account_id", name=f"uq_{table}_account"
        ),
        ForeignKeyConstraint(
            [*scope, "posting_group_id", "billing_account_id"],
            [
                f"{SCHEMA}.{prefix}posting_groups.{key}"
                for key in (*scope, "id", "billing_account_id")
            ],
            name=f"fk_{table}_group",
            ondelete="RESTRICT",
        ),
    ]
    links = []
    if kind == "import_receipts":
        constraints.extend(
            (
                UniqueConstraint(
                    *scope,
                    "receipt_kind",
                    "request_identity",
                    name=f"uq_{table}_request",
                ),
                UniqueConstraint(
                    *scope, "original_receipt_id", name=f"uq_{table}_inverse"
                ),
            )
        )
        links.append(("original_receipt_id", "import_receipts"))
    elif kind == "cash_lots":
        constraints.extend(
            (
                UniqueConstraint(
                    *scope, "receipt_id", "sequence", name=f"uq_{table}_sequence"
                ),
                UniqueConstraint(
                    *scope,
                    "id",
                    "billing_account_id",
                    "source_system",
                    "source_settlement_key",
                    "currency",
                    "minor_units",
                    name=f"uq_{prefix}opening_lot_claim_binding",
                ),
            )
        )
        links.append(("receipt_id", "import_receipts"))
    else:
        constraints.extend(
            (
                Index(
                    f"{prefix}opening_refund_one_correction",
                    *scope,
                    "original_effect_id",
                    unique=True,
                    postgresql_where=text("effect_kind = 'refund_correction'"),
                ),
                Index(
                    f"{prefix}opening_lot_one_recognition",
                    *scope,
                    "lot_id",
                    unique=True,
                    postgresql_where=text("effect_kind = 'recognition'"),
                ),
            )
        )
        constraints.extend(
            (
                UniqueConstraint(
                    *scope, "posting_group_id", "sequence", name=f"uq_{table}_sequence"
                ),
                UniqueConstraint(
                    *scope, "id", "lot_id", "billing_account_id", name=f"uq_{table}_lot"
                ),
                ForeignKeyConstraint(
                    [*scope, "original_effect_id", "lot_id", "billing_account_id"],
                    [
                        f"{SCHEMA}.{table}.{key}"
                        for key in (*scope, "id", "lot_id", "billing_account_id")
                    ],
                    name=f"fk_{table}_original",
                    ondelete="RESTRICT",
                ),
            )
        )
        links.append(("lot_id", "cash_lots"))
        constraints.append(
            ForeignKeyConstraint(
                [*scope, "document_id", "billing_account_id"],
                [
                    f"{SCHEMA}.{prefix}documents.{key}"
                    for key in (*scope, "id", "billing_account_id")
                ],
                name=f"fk_{table}_document",
                ondelete="RESTRICT",
            )
        )
    for column, target in links:
        constraints.append(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    f"{SCHEMA}.{prefix}opening_{target}.{key}"
                    for key in (*scope, "id", "billing_account_id")
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
        )
    return (*constraints, schema_table_args(SCHEMA))


class OpeningImportReceipt(Base, _TenantRow, _OpeningImportReceiptColumns):
    __tablename__ = "opening_import_receipts"
    __table_args__ = _opening_constraints(tenant=True, kind="import_receipts")


class PlatformOpeningImportReceipt(Base, _OpeningImportReceiptColumns):
    __tablename__ = "platform_opening_import_receipts"
    __table_args__ = _opening_constraints(tenant=False, kind="import_receipts")


class OpeningCashLot(Base, _TenantRow, _OpeningCashLotColumns):
    __tablename__ = "opening_cash_lots"
    __table_args__ = _opening_constraints(tenant=True, kind="cash_lots")


class PlatformOpeningCashLot(Base, _OpeningCashLotColumns):
    __tablename__ = "platform_opening_cash_lots"
    __table_args__ = _opening_constraints(tenant=False, kind="cash_lots")


class OpeningCashEffect(Base, _TenantRow, _OpeningCashEffectColumns):
    __tablename__ = "opening_cash_effects"
    __table_args__ = _opening_constraints(tenant=True, kind="cash_effects")


class PlatformOpeningCashEffect(Base, _OpeningCashEffectColumns):
    __tablename__ = "platform_opening_cash_effects"
    __table_args__ = _opening_constraints(tenant=False, kind="cash_effects")


class _OpeningReceivableBasisColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    installation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_invoice_key: Mapped[str] = mapped_column(String(255), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    initial_receivable: Mapped[Decimal] = money_column()
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


def _receivable_basis_constraints(tenant: bool) -> tuple[object, ...]:
    scope = ["tenant_id"] if tenant else []
    prefix = "" if tenant else "platform_"
    table = f"{prefix}opening_receivable_bases"
    return (
        UniqueConstraint(
            *scope, "id", "billing_account_id", name=f"uq_{table}_account"
        ),
        UniqueConstraint(*scope, "document_id", name=f"uq_{table}_document"),
        UniqueConstraint(*scope, "receipt_id", "sequence", name=f"uq_{table}_sequence"),
        UniqueConstraint(
            *scope,
            "installation_id",
            "source_system",
            "source_invoice_key",
            name=f"uq_{table}_source",
        ),
        CheckConstraint(
            "initial_receivable > 0 AND minor_units BETWEEN 0 AND 6",
            name=f"ck_{table}_amount",
        ),
        *(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    f"{SCHEMA}.{prefix}{parent}.{key}"
                    for key in (*scope, "id", "billing_account_id")
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
            for column, parent in (
                ("receipt_id", "opening_import_receipts"),
                ("document_id", "documents"),
                ("posting_group_id", "posting_groups"),
            )
        ),
        schema_table_args(SCHEMA),
    )


class OpeningReceivableBasis(Base, _TenantRow, _OpeningReceivableBasisColumns):
    __tablename__ = "opening_receivable_bases"
    __table_args__ = _receivable_basis_constraints(True)


class PlatformOpeningReceivableBasis(Base, _OpeningReceivableBasisColumns):
    __tablename__ = "platform_opening_receivable_bases"
    __table_args__ = _receivable_basis_constraints(False)


class _OpeningHistoricalClaimColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    basis_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    operation: Mapped[str] = mapped_column(String(120), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    determination_ref: Mapped[str | None] = mapped_column(String(255))
    component_ref: Mapped[str | None] = mapped_column(String(255))


def _historical_claim_constraints(tenant: bool) -> tuple[object, ...]:
    scope = ["tenant_id"] if tenant else []
    prefix = "" if tenant else "platform_"
    table = f"{prefix}opening_historical_discharge_claims"
    return (
        UniqueConstraint(
            *scope, "id", "billing_account_id", name=f"uq_{table}_account"
        ),
        UniqueConstraint(
            *scope,
            "operation",
            "source_owner",
            "determination_ref",
            "component_ref",
            name=f"uq_{table}_taxcomponent",
        ),
        CheckConstraint(
            "(operation = 'billing.withholding.tax_component' AND "
            "determination_ref IS NOT NULL AND component_ref IS NOT NULL) OR "
            "(operation <> 'billing.withholding.tax_component' AND "
            "determination_ref IS NULL AND component_ref IS NULL)",
            name=f"ck_{table}_taxcomponent",
        ),
        Index(
            f"uq_{table}_source",
            *scope,
            "operation",
            "source_owner",
            "source_ref",
            unique=True,
            postgresql_where=text("operation <> 'billing.withholding.tax_component'"),
            sqlite_where=text("operation <> 'billing.withholding.tax_component'"),
        ),
        ForeignKeyConstraint(
            [*scope, "basis_id", "billing_account_id"],
            [
                f"{SCHEMA}.{prefix}opening_receivable_bases.{key}"
                for key in (*scope, "id", "billing_account_id")
            ],
            name=f"fk_{table}_basis",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class OpeningHistoricalDischargeClaim(Base, _TenantRow, _OpeningHistoricalClaimColumns):
    __tablename__ = "opening_historical_discharge_claims"
    __table_args__ = _historical_claim_constraints(True)


class PlatformOpeningHistoricalDischargeClaim(Base, _OpeningHistoricalClaimColumns):
    __tablename__ = "platform_opening_historical_discharge_claims"
    __table_args__ = _historical_claim_constraints(False)


class _ReceivableSourceClaimColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    namespace: Mapped[str] = mapped_column(String(80), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    key1: Mapped[str] = mapped_column(String(512), nullable=False)
    key2: Mapped[str] = mapped_column(String(255), nullable=False)
    historical_claim_id: Mapped[UUID | None] = mapped_column(Uuid())
    withholding_discharge_id: Mapped[UUID | None] = mapped_column(Uuid())
    non_cash_grant_id: Mapped[UUID | None] = mapped_column(Uuid())
    non_cash_effect_id: Mapped[UUID | None] = mapped_column(Uuid())
    credit_document_fact_id: Mapped[UUID | None] = mapped_column(Uuid())


def _receivable_source_claim_constraints(tenant: bool) -> tuple[object, ...]:
    scope = ["tenant_id"] if tenant else []
    prefix = "" if tenant else "platform_"
    table = f"{prefix}receivable_source_claims"
    owners = (
        ("historical_claim_id", "opening_historical_discharge_claims"),
        ("withholding_discharge_id", "withholding_discharges"),
        ("non_cash_grant_id", "non_cash_credit_grants"),
        ("non_cash_effect_id", "non_cash_credit_effects"),
        ("credit_document_fact_id", "invoice_document_facts"),
    )
    return (
        UniqueConstraint(
            *scope,
            "namespace",
            "source_owner",
            "key1",
            "key2",
            name=f"uq_{table}_identity",
        ),
        CheckConstraint(
            " + ".join(
                f"(CASE WHEN {column} IS NULL THEN 0 ELSE 1 END)"
                for column, _ in owners
            )
            + " = 1",
            name=f"ck_{table}_owner",
        ),
        ForeignKeyConstraint(
            [*scope, "billing_account_id"],
            [f"{SCHEMA}.{prefix}billing_accounts.{key}" for key in (*scope, "id")],
            name=f"fk_{table}_account",
            ondelete="RESTRICT",
        ),
        *(
            ForeignKeyConstraint(
                [
                    *scope,
                    column,
                    *(
                        ()
                        if parent == "invoice_document_facts"
                        else ("billing_account_id",)
                    ),
                ],
                [
                    f"{SCHEMA}.{prefix}{parent}.{key}"
                    for key in (
                        *scope,
                        "id",
                        *(
                            ()
                            if parent == "invoice_document_facts"
                            else ("billing_account_id",)
                        ),
                    )
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
            for column, parent in owners
        ),
        schema_table_args(SCHEMA),
    )


class ReceivableSourceClaim(Base, _TenantRow, _ReceivableSourceClaimColumns):
    __tablename__ = "receivable_source_claims"
    __table_args__ = _receivable_source_claim_constraints(True)


class PlatformReceivableSourceClaim(Base, _ReceivableSourceClaimColumns):
    __tablename__ = "platform_receivable_source_claims"
    __table_args__ = _receivable_source_claim_constraints(False)


class _OpeningExposureColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    basis_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    collectible_receivable: Mapped[Decimal] = money_column()
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


def _opening_exposure_constraints(tenant: bool) -> tuple[object, ...]:
    scope = ["tenant_id"] if tenant else []
    prefix = "" if tenant else "platform_"
    table = f"{prefix}receivable_exposure_facts_v2"
    return (
        UniqueConstraint(
            *scope, "basis_id", "source_version", name=f"uq_{table}_version"
        ),
        *(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    f"{SCHEMA}.{prefix}{parent}.{key}"
                    for key in (*scope, "id", "billing_account_id")
                ],
                name=f"fk_{table}_{column}",
                ondelete="RESTRICT",
            )
            for column, parent in (
                ("basis_id", "opening_receivable_bases"),
                ("document_id", "documents"),
                ("posting_group_id", "posting_groups"),
            )
        ),
        schema_table_args(SCHEMA),
    )


class ReceivableExposureFactV2(Base, _TenantRow, _OpeningExposureColumns):
    __tablename__ = "receivable_exposure_facts_v2"
    __table_args__ = _opening_exposure_constraints(True)


class PlatformReceivableExposureFactV2(Base, _OpeningExposureColumns):
    __tablename__ = "platform_receivable_exposure_facts_v2"
    __table_args__ = _opening_exposure_constraints(False)


class _WindowTenantRow:
    @declared_attr
    def tenant_id(cls) -> Mapped[UUID]:
        return mapped_column(
            Uuid(),
            ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"),
            nullable=False,
        )


class _WindowColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    epoch: Mapped[UUID] = reference(
        "Epoch",
        why="The turn of the opening window; names no record.",
    )
    manifest_version: Mapped[int] = mapped_column(Integer, nullable=False)
    manifest_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    principal_name: Mapped[str] = mapped_column(String(63), nullable=False)
    principal_oid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provision_authority_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningWindow(Base, _WindowTenantRow, _WindowColumns):
    __tablename__ = "opening_windows"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_opening_window_scope"),
        UniqueConstraint("tenant_id", "id", name="uq_opening_window_scoped_id"),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningWindow(Base, _WindowColumns):
    __tablename__ = "platform_opening_windows"
    __table_args__ = (
        Index("uq_platform_opening_window_singleton", text("(true)"), unique=True),
        schema_table_args(SCHEMA),
    )


class _AdmissionColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    request_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningWindowAdmission(Base, _WindowTenantRow, _AdmissionColumns):
    __tablename__ = "opening_window_admissions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "receipt_id", name="uq_window_admission_receipt"),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.opening_import_receipts.tenant_id",
                f"{SCHEMA}.opening_import_receipts.id",
                f"{SCHEMA}.opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningWindowAdmission(Base, _AdmissionColumns):
    __tablename__ = "platform_opening_window_admissions"
    __table_args__ = (
        UniqueConstraint("receipt_id", name="uq_platform_window_admission_receipt"),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_opening_import_receipts.id",
                f"{SCHEMA}.platform_opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _SealColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    population_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    population_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    coupled_watermark: Mapped[str] = mapped_column(Text, nullable=False)
    command_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningWindowSeal(Base, _WindowTenantRow, _SealColumns):
    __tablename__ = "opening_window_seals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "window_id", name="uq_window_seal"),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningWindowSeal(Base, _SealColumns):
    __tablename__ = "platform_opening_window_seals"
    __table_args__ = (
        UniqueConstraint("window_id", name="uq_platform_window_seal"),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _HoldAdmissionColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    disposition_digest: Mapped[str] = mapped_column(String(71), nullable=False)
    maker_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: NULL only when the window binds dual_control = "off" (bi_0019).
    approval_request_id: Mapped[UUID | None] = reference(
        "Approval request",
        why="A request of the approvals module; no key into it.",
    )
    approver_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningHoldAdmission(Base, _WindowTenantRow, _HoldAdmissionColumns):
    __tablename__ = "opening_hold_admissions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "billing_account_id", name="uq_hold_admission_account"
        ),
        UniqueConstraint("tenant_id", "receipt_id", name="uq_hold_admission_receipt"),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.opening_import_receipts.tenant_id",
                f"{SCHEMA}.opening_import_receipts.id",
                f"{SCHEMA}.opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningHoldAdmission(Base, _HoldAdmissionColumns):
    __tablename__ = "platform_opening_hold_admissions"
    __table_args__ = (
        UniqueConstraint(
            "billing_account_id", name="uq_platform_hold_admission_account"
        ),
        UniqueConstraint("receipt_id", name="uq_platform_hold_admission_receipt"),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_opening_import_receipts.id",
                f"{SCHEMA}.platform_opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _SwitchReceiptColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    participant_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    participant_version: Mapped[str] = mapped_column(String(255), nullable=False)
    switched_to: Mapped[str] = mapped_column(String(255), nullable=False)
    state_digest: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningAuthoritySwitchReceipt(Base, _WindowTenantRow, _SwitchReceiptColumns):
    __tablename__ = "opening_authority_switch_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "window_id", name="uq_switch_receipt"),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningAuthoritySwitchReceipt(Base, _SwitchReceiptColumns):
    __tablename__ = "platform_opening_authority_switch_receipts"
    __table_args__ = (
        UniqueConstraint("window_id", name="uq_platform_switch_receipt"),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _VarianceColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    scope_level: Mapped[str] = mapped_column(String(16), nullable=False)
    billing_account_id: Mapped[UUID | None] = mapped_column(Uuid())
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    lane: Mapped[str] = mapped_column(String(32), nullable=False)
    basis: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(96), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    import_receipt_id: Mapped[UUID | None] = mapped_column(Uuid())
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    rules_digest: Mapped[str] = mapped_column(String(64), nullable=False)


_VARIANCE_IDENTITY = (
    "window_id",
    "billing_account_id",
    "import_receipt_id",
    "currency",
    "lane",
    "basis",
    "reason_code",
    "source_kind",
    "source_ref",
)


class OpeningVariance(Base, _WindowTenantRow, _VarianceColumns):
    __tablename__ = "opening_variances"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            *_VARIANCE_IDENTITY,
            name="uq_opening_variances_identity",
            postgresql_nulls_not_distinct=True,
        ),
        UniqueConstraint("tenant_id", "id", name="uq_opening_variances_id"),
        UniqueConstraint(
            "tenant_id", "id", "billing_account_id", name="uq_opening_variances_account"
        ),
        CheckConstraint("amount_minor <> 0", name="ck_opening_variances_nonzero"),
        CheckConstraint(
            "lane IN ('receivable','customer_credit','prepaid_funding') AND basis IN "
            "('ledger_lane','document_residual','stored_balance','rebuild') AND "
            "source_kind IN ('invoice','settlement','lane','ledger_entry',"
            "'credit_note','payment','control_row','rebuild_account','partition_remainder')",
            name="ck_opening_variances_closed",
        ),
        CheckConstraint(
            "(scope_level = 'partition' AND billing_account_id IS NOT NULL "
            "AND import_receipt_id IS NOT NULL) OR (scope_level = 'batch' "
            "AND billing_account_id IS NULL AND import_receipt_id IS NULL)",
            name="ck_opening_variances_scope",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_opening_variances_precision"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "import_receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.opening_import_receipts.tenant_id",
                f"{SCHEMA}.opening_import_receipts.id",
                f"{SCHEMA}.opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningVariance(Base, _VarianceColumns):
    __tablename__ = "platform_opening_variances"
    __table_args__ = (
        UniqueConstraint(
            *_VARIANCE_IDENTITY,
            name="uq_platform_opening_variances_identity",
            postgresql_nulls_not_distinct=True,
        ),
        UniqueConstraint("id", name="uq_platform_opening_variances_id"),
        UniqueConstraint(
            "id", "billing_account_id", name="uq_platform_opening_variances_account"
        ),
        CheckConstraint(
            "amount_minor <> 0", name="ck_platform_opening_variances_nonzero"
        ),
        CheckConstraint(
            "lane IN ('receivable','customer_credit','prepaid_funding') AND basis IN "
            "('ledger_lane','document_residual','stored_balance','rebuild') AND "
            "source_kind IN ('invoice','settlement','lane','ledger_entry',"
            "'credit_note','payment','control_row','rebuild_account','partition_remainder')",
            name="ck_platform_opening_variances_closed",
        ),
        CheckConstraint(
            "(scope_level = 'partition' AND billing_account_id IS NOT NULL "
            "AND import_receipt_id IS NOT NULL) OR (scope_level = 'batch' "
            "AND billing_account_id IS NULL AND import_receipt_id IS NULL)",
            name="ck_platform_opening_variances_scope",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6",
            name="ck_platform_opening_variances_precision",
        ),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["import_receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_opening_import_receipts.id",
                f"{SCHEMA}.platform_opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _VarianceEventColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    variance_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID | None] = reference(
        "Billing account",
        why="The account the fact was about; history, kept without a key.",
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution_kind: Mapped[str | None] = mapped_column(String(32))
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    posting_group_id: Mapped[UUID | None] = reference(
        "Posting group",
        why="The posting the fact was made from; history, kept without a key.",
    )
    gl_target_class: Mapped[str | None] = mapped_column(String(32))
    evidence_ref: Mapped[str | None] = mapped_column(String(255))
    maker_ref: Mapped[str | None] = mapped_column(String(255))
    approver_refs: Mapped[list[str] | None] = mapped_column(_JSONB)
    approval_request_id: Mapped[UUID | None] = reference(
        "Approval request",
        why="A request of the approvals module; no key into it.",
    )
    fact_posting_group_id: Mapped[UUID | None] = reference(
        "Fact posting group",
        why="The posting the fact was made from; history, kept without a key.",
    )
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


_EVENT_KIND_CHECK = (
    "kind IN ('recorded','resolving','partially_resolved','resolved',"
    "'voided_by_import_reversal')"
)
_RESOLUTION_CHECK = (
    "resolution_kind IS NULL OR resolution_kind IN "
    "('position_corrected','recognised','evidence_confirmed')"
)


class OpeningVarianceEvent(Base, _WindowTenantRow, _VarianceEventColumns):
    __tablename__ = "opening_variance_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "seq", name="uq_opening_variance_events_seq"),
        UniqueConstraint(
            "tenant_id",
            "posting_group_id",
            name="uq_opening_variance_events_posting_group",
        ),
        UniqueConstraint(
            "tenant_id",
            "fact_posting_group_id",
            name="uq_opening_variance_events_fact_group",
        ),
        CheckConstraint(_EVENT_KIND_CHECK, name="ck_opening_variance_events_kind"),
        CheckConstraint(
            _RESOLUTION_CHECK, name="ck_opening_variance_events_resolution"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "variance_id"],
            [f"{SCHEMA}.opening_variances.tenant_id", f"{SCHEMA}.opening_variances.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningVarianceEvent(Base, _VarianceEventColumns):
    __tablename__ = "platform_opening_variance_events"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_platform_opening_variance_events_seq"),
        UniqueConstraint(
            "posting_group_id", name="uq_platform_opening_variance_events_posting_group"
        ),
        UniqueConstraint(
            "fact_posting_group_id",
            name="uq_platform_opening_variance_events_fact_group",
        ),
        CheckConstraint(
            _EVENT_KIND_CHECK, name="ck_platform_opening_variance_events_kind"
        ),
        CheckConstraint(
            _RESOLUTION_CHECK, name="ck_platform_opening_variance_events_resolution"
        ),
        ForeignKeyConstraint(
            ["variance_id"],
            [f"{SCHEMA}.platform_opening_variances.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _ControlGapColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    basis: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(96), nullable=False)
    import_receipt_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningControlGap(Base, _WindowTenantRow, _ControlGapColumns):
    __tablename__ = "opening_control_gaps"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "window_id",
            "billing_account_id",
            "import_receipt_id",
            "basis",
            name="uq_opening_control_gaps_identity",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_opening_control_gaps_id"),
        CheckConstraint("basis = 'rebuild'", name="ck_opening_control_gaps_basis"),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "import_receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.opening_import_receipts.tenant_id",
                f"{SCHEMA}.opening_import_receipts.id",
                f"{SCHEMA}.opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningControlGap(Base, _ControlGapColumns):
    __tablename__ = "platform_opening_control_gaps"
    __table_args__ = (
        UniqueConstraint(
            "window_id",
            "billing_account_id",
            "import_receipt_id",
            "basis",
            name="uq_platform_opening_control_gaps_identity",
        ),
        UniqueConstraint("id", name="uq_platform_opening_control_gaps_id"),
        CheckConstraint(
            "basis = 'rebuild'", name="ck_platform_opening_control_gaps_basis"
        ),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["import_receipt_id", "billing_account_id"],
            [
                f"{SCHEMA}.platform_opening_import_receipts.id",
                f"{SCHEMA}.platform_opening_import_receipts.billing_account_id",
            ],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _ControlGapEventColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    window_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    gap_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    billing_account_id: Mapped[UUID] = reference(
        "Billing account",
        why="The account the fact was about; history, kept without a key.",
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String(255))
    maker_ref: Mapped[str | None] = mapped_column(String(255))
    approver_refs: Mapped[list[str] | None] = mapped_column(_JSONB)
    approval_request_id: Mapped[UUID | None] = reference(
        "Approval request",
        why="A request of the approvals module; no key into it.",
    )
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class OpeningControlGapEvent(Base, _WindowTenantRow, _ControlGapEventColumns):
    __tablename__ = "opening_control_gap_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "gap_id", "kind", name="uq_opening_control_gap_events_once"
        ),
        UniqueConstraint("tenant_id", "seq", name="uq_opening_control_gap_events_seq"),
        CheckConstraint(
            "kind IN ('recorded','resolved','voided_by_import_reversal')",
            name="ck_opening_control_gap_events_kind",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "gap_id"],
            [
                f"{SCHEMA}.opening_control_gaps.tenant_id",
                f"{SCHEMA}.opening_control_gaps.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "window_id"],
            [f"{SCHEMA}.opening_windows.tenant_id", f"{SCHEMA}.opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class PlatformOpeningControlGapEvent(Base, _ControlGapEventColumns):
    __tablename__ = "platform_opening_control_gap_events"
    __table_args__ = (
        UniqueConstraint(
            "gap_id", "kind", name="uq_platform_opening_control_gap_events_once"
        ),
        UniqueConstraint("seq", name="uq_platform_opening_control_gap_events_seq"),
        CheckConstraint(
            "kind IN ('recorded','resolved','voided_by_import_reversal')",
            name="ck_platform_opening_control_gap_events_kind",
        ),
        ForeignKeyConstraint(
            ["gap_id"],
            [f"{SCHEMA}.platform_opening_control_gaps.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["window_id"],
            [f"{SCHEMA}.platform_opening_windows.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )


class _SettlementEarmarkColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    producer_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class _SettlementEarmarkTargetColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    earmark_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_fact_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_fact_version: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)


class _SettlementEarmarkEffectColumns(_EvidenceTime):
    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    earmark_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID | None] = mapped_column(Uuid())
    allocation_id: Mapped[UUID | None] = mapped_column(Uuid())
    original_effect_id: Mapped[UUID | None] = mapped_column(Uuid())
    effect_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    held_delta: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


def _earmark_constraints(*, tenant: bool, kind: str) -> tuple[object, ...]:
    prefix = "" if tenant else "platform_"
    scope = ["tenant_id"] if tenant else []
    table = (
        prefix
        + "settlement_earmark"
        + {"claim": "s", "target": "_targets", "effect": "_effects"}[kind]
    )
    constraints: list[object] = [
        UniqueConstraint(
            *scope, "id", "billing_account_id", name=f"uq_{table}_account"
        ),
        ForeignKeyConstraint(
            [*scope, "billing_account_id"],
            [f"{SCHEMA}.{prefix}billing_accounts.{key}" for key in (*scope, "id")],
            ondelete="RESTRICT",
        ),
        CheckConstraint("minor_units BETWEEN 0 AND 6"),
    ]
    links = (
        [("settlement_id", "confirmed_settlements")]
        if kind == "claim"
        else [("earmark_id", "settlement_earmarks")]
    )
    if kind == "effect":
        links += [
            ("posting_group_id", "posting_groups"),
            ("allocation_id", "allocation_effects"),
            ("original_effect_id", "settlement_earmark_effects"),
        ]
        constraints += [
            CheckConstraint("held_delta <> 0"),
            CheckConstraint(
                "effect_kind IN ('consumption','restore','release','release_inverse',"
                "'refund','refund_inverse','backing','backing_inverse')"
            ),
        ]
    else:
        constraints.append(CheckConstraint("amount > 0"))
    if kind == "claim":
        constraints.append(
            UniqueConstraint(
                *scope,
                "id",
                "billing_account_id",
                "settlement_id",
                name=f"uq_{table}_settlement_binding",
            )
        )
        constraints.append(
            UniqueConstraint(*scope, "settlement_id", name=f"uq_{table}_settlement")
        )
    if kind == "target":
        constraints.append(
            UniqueConstraint(
                *scope,
                "earmark_id",
                "source_system",
                "source_kind",
                "source_fact_id",
                "source_fact_version",
                name=f"uq_{table}_source",
            )
        )
    for column, target in links:
        constraints.append(
            ForeignKeyConstraint(
                [*scope, column, "billing_account_id"],
                [
                    f"{SCHEMA}.{prefix}{target}.{key}"
                    for key in (*scope, "id", "billing_account_id")
                ],
                ondelete="RESTRICT",
            )
        )
    return (*constraints, schema_table_args(SCHEMA))


class SettlementEarmark(Base, _WindowTenantRow, _SettlementEarmarkColumns):
    __tablename__ = "settlement_earmarks"
    __table_args__ = _earmark_constraints(tenant=True, kind="claim")


class PlatformSettlementEarmark(Base, _SettlementEarmarkColumns):
    __tablename__ = "platform_settlement_earmarks"
    __table_args__ = _earmark_constraints(tenant=False, kind="claim")


class SettlementEarmarkTarget(Base, _WindowTenantRow, _SettlementEarmarkTargetColumns):
    __tablename__ = "settlement_earmark_targets"
    __table_args__ = _earmark_constraints(tenant=True, kind="target")


class PlatformSettlementEarmarkTarget(Base, _SettlementEarmarkTargetColumns):
    __tablename__ = "platform_settlement_earmark_targets"
    __table_args__ = _earmark_constraints(tenant=False, kind="target")


class SettlementEarmarkEffect(Base, _WindowTenantRow, _SettlementEarmarkEffectColumns):
    __tablename__ = "settlement_earmark_effects"
    __table_args__ = _earmark_constraints(tenant=True, kind="effect")


class PlatformSettlementEarmarkEffect(Base, _SettlementEarmarkEffectColumns):
    __tablename__ = "platform_settlement_earmark_effects"
    __table_args__ = _earmark_constraints(tenant=False, kind="effect")


class PostingConsequence(Base, _TenantRow):
    """The account-free posting consequence of one accounting fact (bi_0022).

    Append-only and tenant plane only. Exactly one row per accounting fact
    (``uq_posting_consequences_fact``), written in the same transaction as the
    fact; ``payload`` is the wire message with its digest. Nothing is updated.
    """

    __tablename__ = "posting_consequences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "accounting_fact_id"],
            [f"{SCHEMA}.accounting_facts.tenant_id", f"{SCHEMA}.accounting_facts.id"],
            name="fk_posting_consequences_fact",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_posting_consequences_id"),
        UniqueConstraint(
            "tenant_id", "accounting_fact_id", name="uq_posting_consequences_fact"
        ),
        CheckConstraint(
            "disposition IN ('post', 'no_posting', 'opening') "
            "AND length(consequence_digest) = 64",
            name="ck_posting_consequences_shape",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    accounting_fact_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = reference(
        "Posting group",
        why="The posting the fact was made from; history, kept without a key.",
    )
    billing_account_id: Mapped[UUID] = reference(
        "Billing account",
        why="The account the fact was about; history, kept without a key.",
    )
    #: The day it is booked on, set when the command ran; empty on rows written
    #: before bi_0026, which are booked on the company's day of the posting.
    booking_day: Mapped[date | None] = mapped_column(Date)
    fact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    effect_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    disposition: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64))
    consequence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    #: The account an asset sale's line books to, as named when it was posted.
    asset_sale_account_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PostingTaxPosition(Base, _TenantRow):
    """One (document, tax key) settled-tax position, ``D`` deferred (bi_0022)."""

    __tablename__ = "posting_tax_positions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{SCHEMA}.documents.tenant_id",
                f"{SCHEMA}.documents.id",
                f"{SCHEMA}.documents.billing_account_id",
            ],
            name="fk_posting_tax_positions_document",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_posting_tax_positions_id"),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "key_name",
            "key_value",
            name="uq_posting_tax_positions_key",
        ),
        CheckConstraint(
            "key_name IN ('tax_code_id', 'treatment_code', 'unkeyed_reason') "
            "AND deferred > 0 "
            "AND basis > 0 AND total >= basis AND open_initial >= 0 "
            "AND open_initial <= basis",
            name="ck_posting_tax_positions_shape",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    billing_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    key_name: Mapped[str] = mapped_column(String(32), nullable=False)
    key_value: Mapped[str] = mapped_column(String(255), nullable=False)
    treatment_code: Mapped[str | None] = mapped_column(String(120))
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)
    deferred: Mapped[Decimal] = money_column()
    total: Mapped[Decimal] = money_column()
    basis: Mapped[Decimal] = money_column()
    open_initial: Mapped[Decimal] = money_column()
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PostingTaxMovement(Base, _TenantRow):
    """One append-only movement of a settled-tax position (bi_0022).

    ``deferral_delta`` moves the unsettled share ``R``; ``current_delta`` the
    settled share; ``open_delta`` the document's open amount (carrier row only).
    A trigger keeps ``0 <= R <= D``.
    """

    __tablename__ = "posting_tax_movements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [
                f"{SCHEMA}.posting_tax_positions.tenant_id",
                f"{SCHEMA}.posting_tax_positions.id",
            ],
            name="fk_posting_tax_movements_position",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "posting_group_id"],
            [f"{SCHEMA}.posting_groups.tenant_id", f"{SCHEMA}.posting_groups.id"],
            name="fk_posting_tax_movements_group",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_posting_tax_movements_id"),
        CheckConstraint(
            "kind IN ('defer', 'opening', 'release', 'unrelease', 'credit_reduce', "
            "'credit_current', 'closeout', 'uncloseout', 'reverse')",
            name="ck_posting_tax_movements_kind",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    position_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    posting_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    deferral_delta: Mapped[Decimal] = money_column()
    current_delta: Mapped[Decimal] = money_column()
    open_delta: Mapped[Decimal] = money_column()
    carrier: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allocation_ref: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default=""
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SettlementCashDestination(Base, _TenantRow):
    """The structural cash destination a settlement was received on (bi_0022).

    Written by ``AcceptSettlementV2`` only; a settlement accepted by the V1 command
    has no row and its consequence carries the settlement's source system instead.
    """

    __tablename__ = "settlement_cash_destinations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "settlement_id"],
            [
                f"{SCHEMA}.confirmed_settlements.tenant_id",
                f"{SCHEMA}.confirmed_settlements.id",
            ],
            name="fk_settlement_cash_destinations_settlement",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "settlement_id",
            name="uq_settlement_cash_destinations_settlement",
        ),
        CheckConstraint(
            "length(trim(cash_destination_ref)) > 0",
            name="ck_settlement_cash_destinations_ref",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    cash_destination_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OpeningCheckQueue(Base, _TenantRow):
    """Commit-time check queue (bi_0023): one row per (transaction, kind, group).

    Written only by the SECURITY DEFINER row-trigger functions and drained by the
    deferred constraint trigger that runs the full opening check once per group.
    No application role has any privilege on it.
    """

    __tablename__ = "opening_check_queue"
    __table_args__ = (schema_table_args(SCHEMA),)

    txid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    group_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)


class PlatformOpeningCheckQueue(Base):
    __tablename__ = "platform_opening_check_queue"
    __table_args__ = (schema_table_args(SCHEMA),)

    txid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    group_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)


TENANT_TABLES = (
    "opening_check_queue",
    "posting_consequences",
    "posting_tax_positions",
    "posting_tax_movements",
    "settlement_cash_destinations",
    "settlement_earmarks",
    "settlement_earmark_targets",
    "settlement_earmark_effects",
    "opening_windows",
    "opening_window_admissions",
    "opening_window_seals",
    "opening_hold_admissions",
    "opening_authority_switch_receipts",
    "receivable_source_claims",
    "opening_receivable_bases",
    "opening_historical_discharge_claims",
    "receivable_exposure_facts_v2",
    "opening_import_receipts",
    "opening_cash_lots",
    "opening_cash_effects",
    "opening_variances",
    "opening_variance_events",
    "opening_control_gaps",
    "opening_control_gap_events",
    "cash_source_claims",
    "non_cash_credit_grants",
    "non_cash_credit_effects",
    "receivable_position_facts_v2",
    "withholding_discharges",
    "document_withholding_components",
    "withholding_releases",
    "paid_time_changes",
    "credit_waits",
    "daily_totals",
    "payout_bookings",
    "provider_losses",
    "payment_bank_namings",
    "control_figures",
    "funding_holds",
    "goodwill_holds",
    "pay_back_postings",
    "opening_late_items",
    "billing_account_terms_versions",
    "billing_terms_defaults_versions",
    "billing_accounts",
    "rated_obligations",
    "documents",
    "document_lines",
    "document_events",
    "confirmed_settlements",
    "posting_groups",
    "posting_effects",
    "allocation_effects",
    "applied_tax_snapshots",
    "applied_fx_snapshots",
    "party_tax_identity_snapshots",
    "invoice_document_facts",
    "document_artifacts",
    "accounting_facts",
    "receivable_position_facts",
    "receivable_exposure_facts",
    "bounced_money",
    "paid_time_waits",
)

PLATFORM_TABLES = (
    "platform_opening_check_queue",
    "platform_settlement_earmarks",
    "platform_settlement_earmark_targets",
    "platform_settlement_earmark_effects",
    "platform_opening_windows",
    "platform_opening_window_admissions",
    "platform_opening_window_seals",
    "platform_opening_hold_admissions",
    "platform_opening_authority_switch_receipts",
    "platform_receivable_source_claims",
    "platform_opening_receivable_bases",
    "platform_opening_historical_discharge_claims",
    "platform_receivable_exposure_facts_v2",
    "platform_opening_import_receipts",
    "platform_opening_cash_lots",
    "platform_opening_cash_effects",
    "platform_opening_variances",
    "platform_opening_variance_events",
    "platform_opening_control_gaps",
    "platform_opening_control_gap_events",
    "platform_cash_source_claims",
    "platform_non_cash_credit_grants",
    "platform_non_cash_credit_effects",
    "platform_receivable_position_facts_v2",
    "platform_withholding_discharges",
    "platform_document_withholding_components",
    "platform_billing_account_terms_versions",
    "platform_billing_terms_defaults_versions",
    "platform_billing_accounts",
    "platform_rated_obligations",
    "platform_documents",
    "platform_document_lines",
    "platform_document_events",
    "platform_confirmed_settlements",
    "platform_posting_groups",
    "platform_posting_effects",
    "platform_allocation_effects",
    "platform_applied_tax_snapshots",
    "platform_applied_fx_snapshots",
    "platform_party_tax_identity_snapshots",
    "platform_invoice_document_facts",
    "platform_document_artifacts",
    "platform_accounting_facts",
    "platform_receivable_position_facts",
    "platform_receivable_exposure_facts",
)

# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md). Most are written inside the one road every
# posting takes, so their writers are every command that posts.
_POSTS = (
    "billing.invoice.issue",
    "billing.invoice.post",
    "billing.invoice.void",
    "billing.invoice.credit",
    "billing.invoice.write_off",
    "billing.write_off.take_back",
    "billing.payment.receive",
    "billing.payment.spread",
    "billing.payment.take_back",
    "billing.payment.bounce",
    "billing.payment.give_back",
    "billing.pay_back.ask",
    "billing.pay_back.paid",
    "billing.pay_back.returned",
    "billing.pay_back.cancel",
    "billing.refund.reverse",
    "billing.earmark.use",
    "billing.earmark.release",
    "billing.goodwill.give",
    "billing.goodwill.use",
    "billing.goodwill.take_back",
    "billing.goodwill.reduce",
    "billing.tax.record",
    "billing.tax.take_back",
)
#: A credit note: asked for, or by money given back.
_CREDITS = (
    "billing.invoice.credit",
    "billing.pay_back.ask",
    "billing.payment.bounce",
    "billing.payment.give_back",
)
_SERVICE = "dotmac_billing.service:"
_LANE = "dotmac_billing.opening_lane:"
_VARIANCE = "dotmac_billing.opening_variance:"
_LATE = "dotmac_billing.opening_late_items:"
_OPENING_IMPORTS = (
    f"{_SERVICE}import_opening_account",
    f"{_SERVICE}import_opening_account_v2",
    f"{_LANE}import_opening_lane_partition",
    f"{_LANE}admit_held_opening_lane_partition",
)
_LATE_ITEMS = (
    f"{_LATE}record_opening_late_debit",
    f"{_LATE}record_opening_late_credit",
    f"{_LATE}reverse_opening_late_item",
)
#: Posting groups the brought-over history makes, which no command names.
_OPENING_POSTS = (
    *_OPENING_IMPORTS,
    *_LATE_ITEMS,
    f"{_SERVICE}reverse_opening_account_import",
    f"{_SERVICE}reverse_opening_account_import_v2",
    f"{_SERVICE}record_opening_cash_refund",
    f"{_SERVICE}correct_opening_cash_refund",
    f"{_SERVICE}recognise_opening_variance",
)

# The account list's and the customer's accounts' "Terms" column. A sale opens
# an account with its terms without the command.
table_words.say(
    BillingAccountTermsVersion,
    # the exceptions page: a check leaves prepaid customers out by it
    read=("billing.account.read", "accounting.exception.read"),
    written_by=("billing.terms.record", "dotmac_sales.billed:_after_accept"),
    sees=table_words.STAFF,
)
# Money received for a sale, as a total on the order's payments and on a
# campaign's money.
table_words.say(
    SettlementEarmarkEffect,
    read=("billing.invoice.read", "sales.order_payment.read"),
    written_by=_POSTS,
    sees=table_words.STAFF,
)
table_words.say(
    SettlementEarmarkTarget,
    read=("billing.invoice.read", "sales.order_payment.read"),
    written_by=("billing.earmark.hold",),
    sees=table_words.STAFF,
)
# A money check names these rows, shown where its totals disagree.
table_words.say(
    SettlementCashDestination,
    read=("accounting.exception.read",),
    written_by=("billing.payment.receive",),
    sees=table_words.STAFF,
)
# The tax totals in the control figures accounting compares, on its money
# exceptions page where they disagree.
table_words.say(
    AppliedTaxSnapshot,
    read=("accounting.exception.read",),
    written_by=(
        "billing.invoice.issue",
        *_CREDITS,
        f"{_LATE}record_opening_late_debit",
    ),
    sees=table_words.STAFF,
)
for _model, _written_by in (
    (AccountingFact, (*_POSTS, *_OPENING_POSTS)),
    (ReceivablePositionFact, (*_POSTS, *_OPENING_POSTS)),
    (PostingTaxMovement, _POSTS),
    (AppliedFxSnapshot, ("billing.invoice.issue", *_CREDITS)),
    (
        PartyTaxIdentitySnapshot,
        ("billing.invoice.draft", "billing.invoice.issue", *_CREDITS),
    ),
    (
        InvoiceDocumentFact,
        (
            "billing.invoice.issue",
            "billing.invoice.post",
            "billing.invoice.void",
            *_CREDITS,
        ),
    ),
    # a database trigger claims the source of a withholding, a goodwill credit
    # and its use, a credit note and a brought-over discharge
    (
        ReceivableSourceClaim,
        (
            "billing.tax.record",
            "billing.tax.take_back",
            "billing.goodwill.give",
            "billing.goodwill.use",
            "billing.goodwill.take_back",
            "billing.goodwill.reduce",
            "billing.invoice.write_off",
            "billing.write_off.take_back",
            *_CREDITS,
            *_OPENING_IMPORTS,
        ),
    ),
    # a database trigger admits each import's receipt into the open window
    (OpeningWindowAdmission, _OPENING_IMPORTS),
    (
        OpeningVariance,
        (
            f"{_VARIANCE}record_partition_variances",
            f"{_VARIANCE}record_batch_variances",
        ),
    ),
    (OpeningControlGap, (f"{_VARIANCE}record_partition_variances",)),
    (OpeningLateItem, _LATE_ITEMS),
):
    table_words.say(_model, written_by=_written_by, shown=False)

__all__ = [
    "PostingConsequence",
    "PostingTaxPosition",
    "PostingTaxMovement",
    "SettlementCashDestination",
    "SettlementEarmark",
    "PlatformSettlementEarmark",
    "SettlementEarmarkTarget",
    "PlatformSettlementEarmarkTarget",
    "SettlementEarmarkEffect",
    "PlatformSettlementEarmarkEffect",
    "OpeningWindow",
    "PlatformOpeningWindow",
    "OpeningWindowAdmission",
    "PlatformOpeningWindowAdmission",
    "OpeningWindowSeal",
    "PlatformOpeningWindowSeal",
    "OpeningImportReceipt",
    "PlatformOpeningImportReceipt",
    "OpeningCashLot",
    "PlatformOpeningCashLot",
    "OpeningCashEffect",
    "PlatformOpeningCashEffect",
    "CashSourceClaim",
    "PlatformCashSourceClaim",
    "NonCashCreditGrant",
    "PlatformNonCashCreditGrant",
    "NonCashCreditEffect",
    "PlatformNonCashCreditEffect",
    "ReceivablePositionFactV2",
    "PlatformReceivablePositionFactV2",
    "WithholdingDischarge",
    "PlatformWithholdingDischarge",
    "DocumentWithholdingComponent",
    "PlatformDocumentWithholdingComponent",
    "WithholdingRelease",
    "OpeningLateItem",
    "BillingAccountTermsVersion",
    "PlatformBillingAccountTermsVersion",
    "BillingTermsDefaultsVersion",
    "PlatformBillingTermsDefaultsVersion",
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "AccountingFact",
    "AllocationEffect",
    "AppliedFxSnapshot",
    "AppliedTaxSnapshot",
    "Base",
    "BillingAccount",
    "BillingDocument",
    "ConfirmedSettlement",
    "DocumentArtifact",
    "DocumentEvent",
    "DocumentLine",
    "InvoiceDocumentFact",
    "PartyTaxIdentitySnapshot",
    "PlatformAccountingFact",
    "PlatformAllocationEffect",
    "PlatformAppliedFxSnapshot",
    "PlatformAppliedTaxSnapshot",
    "PlatformBillingAccount",
    "PlatformBillingDocument",
    "PlatformConfirmedSettlement",
    "PlatformDocumentArtifact",
    "PlatformDocumentEvent",
    "PlatformDocumentLine",
    "PlatformInvoiceDocumentFact",
    "PlatformPartyTaxIdentitySnapshot",
    "PlatformPostingEffect",
    "PlatformPostingGroup",
    "PlatformRatedObligation",
    "PlatformReceivablePositionFact",
    "PlatformReceivableExposureFact",
    "PostingEffect",
    "PostingGroup",
    "RatedObligation",
    "ReceivablePositionFact",
    "ReceivableExposureFact",
]


# Money tables are described only: the draft never touches one, and a table
# added above is covered without saying so again.
for _table in Base.metadata.tables.values():
    if _table.schema == SCHEMA:
        described()(_table)


# what a merge and a retiring do with each column that may name a person
says(RatedObligation.subject_ref, ignored("money, kept in the name it was made in"))
says(
    ReceivableExposureFact.subject_ref,
    ignored("money, kept in the name it was made in"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        BouncedMoney,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        BouncedMoney,
        "settlement_id",
        reference(
            "Payment", why="A confirmed payment of this module; no database key."
        ),
    ),
    (
        BouncedMoney,
        "document_id",
        reference(
            "Invoice",
            why=(
                "The invoice the money was taken off; charging it again and the words "
                "on it go by this."
            ),
        ),
    ),
    (
        BouncedMoney,
        "credit_note_id",
        reference(
            "Credit note",
            why=(
                "The credit note made for it; a note made for money that never came "
                "in is told apart by this."
            ),
        ),
    ),
    (
        ConfirmedSettlement,
        "passed_from_settlement_id",
        reference(
            "Passed from",
            why=(
                "The payment of another account this one is a part of; no database key."
            ),
        ),
    ),
    (
        CreditWait,
        "credit_note_id",
        reference(
            "Credit note", why="The credit note that ended the wait; no database key."
        ),
    ),
    (
        DocumentArtifact,
        "file_id",
        reference(
            "File", why="The stored file of the issued document; no database key."
        ),
    ),
    (
        DocumentLine,
        "credits_line_id",
        reference(
            "Credits line",
            why="The invoice line a credit note takes off; no database key.",
        ),
    ),
    (
        FundingHold,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        FundingHold,
        "document_id",
        reference("Invoice", why="The invoice the held money paid; no database key."),
    ),
    (
        GoodwillHold,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        GoodwillHold,
        "document_id",
        reference(
            "Invoice", why="The invoice the set-aside goodwill paid; no database key."
        ),
    ),
    (
        OpeningCheckQueue,
        "group_id",
        reference(
            "Posting group",
            why=(
                "The posting group to be checked before the save ends; the row "
                "does not outlive it."
            ),
        ),
    ),
    (
        PayBackPosting,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        PayBackPosting,
        "posting_group_id",
        reference(
            "Posting group",
            why=(
                "A posting group booked for a pay-back; a refund named here is not "
                "reversed as an ordinary refund."
            ),
        ),
    ),
    (
        PayBackPosting,
        "settlement_id",
        reference(
            "Payment", why="A confirmed payment of this module; no database key."
        ),
    ),
    (
        PayBackPosting,
        "asked_group_id",
        reference(
            "Asked step",
            why=("The posting group that asked the money back; no database key."),
        ),
    ),
    (
        PayBackPosting,
        "return_group_id",
        reference(
            "Return",
            why=(
                "The entry of the return that an owed or lost amount belongs to; "
                "no database key."
            ),
        ),
    ),
    (
        PaymentBankNaming,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        ProviderLoss,
        "return_id",
        reference(
            "Return",
            why=(
                "A return of the payment provider, kept by the module that was "
                "told of it; no database key."
            ),
        ),
    ),
    (
        PayoutBooking,
        "payout_id",
        reference(
            "Payout",
            why=(
                "A payout of the payment provider, kept by the module that sent "
                "it; no database key."
            ),
        ),
    ),
    (
        PostingConsequence,
        "asset_sale_account_id",
        reference(
            "Sale account",
            why=(
                "The account the sale was booked to; what takes the sale back is "
                "booked off the same one."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
