"""Tenant-scoped tax policy data, determinations and filing evidence."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Use,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    link,
    moment,
    must,
    none,
    quantity,
    reference,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, says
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
    false,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("tax")
MONEY = Numeric(20, 6)
RATE = Numeric(12, 8)


class ReturnStatus(enum.StrEnum):
    DRAFT = "draft"
    PREPARED = "prepared"
    APPROVED = "approved"
    FILED = "filed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class FilingEvery(enum.StrEnum):
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


class ValueSource(enum.StrEnum):
    BASE = "base_amount"
    TAX = "tax_amount"
    RECOVERABLE = "recoverable_amount"
    NON_RECOVERABLE = "non_recoverable_amount"


class BoxSide(enum.StrEnum):
    """Which side of a tax a box counts; none said: both."""

    OUTPUT = "output"
    INPUT = "input"


class PaymentState(enum.StrEnum):
    RECORDED = "recorded"
    REVERSED = "reversed"


class LayoutState(enum.StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"


class PeriodState(enum.StrEnum):
    OPEN = "open"
    FILED = "filed"
    ACCEPTED = "accepted"
    CLOSED = "closed"


class TaxAuthority(Base, TimestampMixin):
    __tablename__ = "tax_authorities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_authorities_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_tax_authorities_code"),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_tax_authorities_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    authority_level_code: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class TaxJurisdiction(Base, TimestampMixin):
    __tablename__ = "tax_jurisdictions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_jurisdictions_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_tax_jurisdictions_code"),
        ForeignKeyConstraint(
            ["tenant_id", "authority_id"],
            [f"{SCHEMA}.tax_authorities.tenant_id", f"{SCHEMA}.tax_authorities.id"],
            ondelete="RESTRICT",
            name="fk_tax_jurisdictions_authority",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_tax_jurisdictions_minor_units"
        ),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_tax_jurisdictions_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    authority_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    subdivision_code: Mapped[str | None] = mapped_column(String(80))
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class TaxCode(Base, TimestampMixin):
    __tablename__ = "tax_codes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_codes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "jurisdiction_id", "code", name="uq_tax_codes_code"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            [
                f"{SCHEMA}.tax_jurisdictions.tenant_id",
                f"{SCHEMA}.tax_jurisdictions.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_codes_jurisdiction",
        ),
        CheckConstraint("status IN ('active','retired')", name="ck_tax_codes_status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    jurisdiction_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    tax_kind_code: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    #: The last day the tax applies. A document takes the rate of its own date.
    ends_on: Mapped[date | None] = mapped_column(Date)


class TaxCategoryCode(Base, TimestampMixin):
    """Which taxes a category of goods or services carries, from a date. The
    rows with the latest date not after the invoice's apply together. Rows are
    added, never changed: a correction is a new date."""

    __tablename__ = "tax_category_codes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_category_codes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "category",
            "starts_on",
            "tax_code_id",
            name="uq_tax_category_codes_row",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_tax_category_codes_code",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TaxRule(Base):
    __tablename__ = "tax_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_rules_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "tax_code_id", "version", name="uq_tax_rules_version"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_tax_rules_code",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_tax_rules_effective_dates",
        ),
        CheckConstraint("version > 0", name="ck_tax_rules_version"),
        CheckConstraint(
            "transaction_side IN "
            "('input','output','withholding','withheld_from_us','liability')",
            name="ck_tax_rules_side",
        ),
        CheckConstraint(
            "calculation_method IN ('percentage','fixed','progressive')",
            name="ck_tax_rules_method",
        ),
        CheckConstraint(
            "recoverable_rate BETWEEN 0 AND 1", name="ck_tax_rules_recovery"
        ),
        CheckConstraint("rate IS NULL OR rate >= 0", name="ck_tax_rules_rate"),
        CheckConstraint(
            "fixed_amount IS NULL OR fixed_amount >= 0",
            name="ck_tax_rules_fixed_amount",
        ),
        CheckConstraint(
            "treatment_code IN ('standard_rated','zero_rated','exempt','out_of_scope')",
            name="ck_tax_rules_treatment",
        ),
        CheckConstraint(
            "calculation_sequence > 0", name="ck_tax_rules_calculation_sequence"
        ),
        CheckConstraint(
            "calculation_base_code IN "
            "('source_amount','source_plus_prior_tax','source_plus_dependency_tax')",
            name="ck_tax_rules_calculation_base",
        ),
        Index(
            "ix_tax_rules_selection",
            "tenant_id",
            "fact_kind",
            "recognition_basis_code",
            "effective_from",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    is_published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    fact_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    recognition_basis_code: Mapped[str] = mapped_column(String(100), nullable=False)
    transaction_side: Mapped[str] = mapped_column(String(20), nullable=False)
    calculation_method: Mapped[str] = mapped_column(String(24), nullable=False)
    rate: Mapped[Decimal | None] = mapped_column(RATE)
    fixed_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    inclusive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    recoverable_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    party_category: Mapped[str | None] = mapped_column(String(100))
    supply_category: Mapped[str | None] = mapped_column(String(100))
    place_code: Mapped[str | None] = mapped_column(String(100))
    treatment_code: Mapped[str] = mapped_column(String(24), nullable=False)
    calculation_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    calculation_base_code: Mapped[str] = mapped_column(String(32), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    dependency_jurisdiction_id: Mapped[UUID | None] = mapped_column(Uuid())
    dependency_fact_kind: Mapped[str | None] = mapped_column(String(100))
    dependency_recognition_basis_code: Mapped[str | None] = mapped_column(String(100))
    dependency_transaction_side: Mapped[str | None] = mapped_column(String(20))
    dependency_selection: Mapped[str | None] = mapped_column(String(24))
    dependency_codes: Mapped[list[TaxRuleDependencyCode]] = relationship(
        cascade="all, delete-orphan", order_by="TaxRuleDependencyCode.tax_code_id"
    )

    bands: Mapped[list[TaxRuleBand]] = relationship(
        back_populates="rule",
        cascade="all, delete-orphan",
        order_by="TaxRuleBand.sequence",
    )


class TaxRuleBand(Base):
    __tablename__ = "tax_rule_bands"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_rule_bands_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "rule_id", "sequence", name="uq_tax_rule_bands_sequence"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="CASCADE",
            name="fk_tax_rule_bands_rule",
        ),
        CheckConstraint("sequence > 0", name="ck_tax_rule_bands_sequence"),
        CheckConstraint("lower_bound >= 0", name="ck_tax_rule_bands_lower"),
        CheckConstraint(
            "upper_bound IS NULL OR upper_bound > lower_bound",
            name="ck_tax_rule_bands_upper",
        ),
        CheckConstraint("rate BETWEEN 0 AND 1", name="ck_tax_rule_bands_rate"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    lower_bound: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    upper_bound: Mapped[Decimal | None] = mapped_column(MONEY)
    rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)

    rule: Mapped[TaxRule] = relationship(back_populates="bands")


class TaxRuleSupersession(Base):
    """Append-only edge; published rules and historical facts remain intact."""

    __tablename__ = "tax_rule_supersessions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_rule_supersessions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "predecessor_rule_id",
            name="uq_tax_rule_supersessions_predecessor",
        ),
        UniqueConstraint(
            "tenant_id",
            "replacement_rule_id",
            name="uq_tax_rule_supersessions_replacement",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "source_version",
            name="uq_tax_rule_supersessions_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "predecessor_rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="RESTRICT",
            name="fk_tax_rule_supersessions_predecessor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "replacement_rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="RESTRICT",
            name="fk_tax_rule_supersessions_replacement",
        ),
        CheckConstraint(
            "replacement_version > predecessor_version AND predecessor_version > 0",
            name="ck_tax_rule_supersessions_versions",
        ),
        Index(
            "ix_tax_rule_supersessions_selection",
            "tenant_id",
            "effective_from",
            "predecessor_rule_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    predecessor_rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    predecessor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    replacement_rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    replacement_version: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    published_by_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


#: How a classification written from a customer's tax treatment names its source.
FROM_TREATMENT = "customer_tax_treatment:"


class TaxSubjectClassification(Base):
    __tablename__ = "tax_subject_classifications"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_subject_classifications_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "tax_code_id",
            "subject_kind",
            "subject_ref",
            "version",
            name="uq_tax_subject_classifications_version",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "source_version",
            name="uq_tax_subject_classifications_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_tax_subject_classifications_code",
        ),
        CheckConstraint(
            "subject_kind IN ('party','supply','place')",
            name="ck_tax_subject_classifications_kind",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_tax_subject_classifications_dates",
        ),
        CheckConstraint("version > 0", name="ck_tax_subject_classifications_version"),
        Index(
            "ix_tax_subject_classifications_selection",
            "tenant_id",
            "tax_code_id",
            "subject_kind",
            "subject_ref",
            "effective_from",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    subject_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    subject_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    category_code: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    basis_code: Mapped[str] = mapped_column(String(100), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    published_by_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class TaxDeterminationSet(Base):
    __tablename__ = "tax_determination_sets"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_determination_sets_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "source_version",
            name="uq_tax_determination_sets_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            [
                f"{SCHEMA}.tax_jurisdictions.tenant_id",
                f"{SCHEMA}.tax_jurisdictions.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determination_sets_jurisdiction",
        ),
        CheckConstraint(
            "source_amount >= 0 AND net_amount >= 0 AND tax_amount >= 0 "
            "AND gross_amount >= 0",
            name="ck_tax_determination_sets_amounts",
        ),
        CheckConstraint(
            "gross_amount = net_amount + tax_amount",
            name="ck_tax_determination_sets_total",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6",
            name="ck_tax_determination_sets_minor_units",
        ),
        CheckConstraint(
            "(result_seal_state IS NULL AND result_fingerprint IS NULL) OR "
            "(result_seal_state = 'building' AND result_fingerprint IS NULL) OR "
            "(result_seal_state = 'sealed' "
            "AND length(result_fingerprint) = 68 "
            "AND ((contract_version = 1 AND substr(result_fingerprint, 1, 4) = 'rv1:') "
            "OR (contract_version = 2 AND substr(result_fingerprint, 1, 4) = 'rv2:')))",
            name="ck_tax_determination_sets_result_seal",
        ),
        Index(
            "ix_tax_determination_sets_period",
            "tenant_id",
            "jurisdiction_id",
            "occurred_on",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    jurisdiction_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    fact_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    recognition_basis_code: Mapped[str] = mapped_column(String(100), nullable=False)
    transaction_side: Mapped[str] = mapped_column(String(20), nullable=False)
    source_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    # Both columns remain nullable only to preserve immutable a2 rows. tx_0003
    # gives new rows one transaction-local building -> sealed transition; its
    # deferred trigger prevents a building row from surviving commit.
    result_seal_state: Mapped[str | None] = mapped_column(String(16))
    result_fingerprint: Mapped[str | None] = mapped_column(String(68))
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    counterparty_ref: Mapped[str | None] = mapped_column(String(240))
    supply_ref: Mapped[str | None] = mapped_column(String(240))
    place_ref: Mapped[str | None] = mapped_column(String(240))
    determined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The entry this one takes back: its figures count the other way.
    takes_back_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: When the row was written, by the database's clock. ``determined_at`` is
    #: the invoice's typed time, which may be earlier. None: a row from before.
    written_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    #: Arrived in a daily total as something taken back: it has no entry here
    #: to point to, and counts the other way all the same.
    sent_back: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    contract_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    commercial_source_ref: Mapped[str | None] = mapped_column(String(240))
    commercial_source_version: Mapped[str | None] = mapped_column(String(100))
    prior_sets: Mapped[list[TaxDeterminationPriorSet]] = relationship(
        foreign_keys=(
            "[TaxDeterminationPriorSet.tenant_id, "
            "TaxDeterminationPriorSet.determination_set_id]"
        ),
        cascade="all, delete-orphan",
        order_by="TaxDeterminationPriorSet.prior_set_id",
    )

    components: Mapped[list[TaxDetermination]] = relationship(
        back_populates="determination_set",
        cascade="all, delete-orphan",
        order_by="TaxDetermination.component_sequence",
    )


class TaxDetermination(Base):
    __tablename__ = "tax_determinations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_determinations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "determination_set_id",
            "component_sequence",
            name="uq_tax_determinations_set_sequence",
        ),
        UniqueConstraint(
            "tenant_id",
            "determination_set_id",
            "tax_code_id",
            name="uq_tax_determinations_set_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="CASCADE",
            name="fk_tax_determinations_set",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            [
                f"{SCHEMA}.tax_jurisdictions.tenant_id",
                f"{SCHEMA}.tax_jurisdictions.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determinations_jurisdiction",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_tax_determinations_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="RESTRICT",
            name="fk_tax_determinations_rule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_classification_id"],
            [
                f"{SCHEMA}.tax_subject_classifications.tenant_id",
                f"{SCHEMA}.tax_subject_classifications.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determinations_party_classification",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supply_classification_id"],
            [
                f"{SCHEMA}.tax_subject_classifications.tenant_id",
                f"{SCHEMA}.tax_subject_classifications.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determinations_supply_classification",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "place_classification_id"],
            [
                f"{SCHEMA}.tax_subject_classifications.tenant_id",
                f"{SCHEMA}.tax_subject_classifications.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determinations_place_classification",
        ),
        CheckConstraint(
            "base_amount >= 0 AND tax_amount >= 0", name="ck_tax_determinations_amounts"
        ),
        CheckConstraint(
            "recoverable_amount >= 0 AND non_recoverable_amount >= 0 AND "
            "recoverable_amount + non_recoverable_amount = tax_amount",
            name="ck_tax_determinations_recovery",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_tax_determinations_minor_units"
        ),
        CheckConstraint(
            "treatment_code IN ('standard_rated','zero_rated','exempt','out_of_scope')",
            name="ck_tax_determinations_treatment",
        ),
        CheckConstraint(
            "calculation_base_code IN "
            "('source_amount','source_plus_prior_tax','source_plus_dependency_tax')",
            name="ck_tax_determinations_calculation_base",
        ),
        Index(
            "ix_tax_determinations_period",
            "tenant_id",
            "jurisdiction_id",
            "occurred_on",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    determination_set_id: Mapped[UUID | None] = mapped_column(Uuid())
    component_sequence: Mapped[int | None] = mapped_column(Integer)
    jurisdiction_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    fact_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    recognition_basis_code: Mapped[str] = mapped_column(String(100), nullable=False)
    transaction_side: Mapped[str] = mapped_column(String(20), nullable=False)
    treatment_code: Mapped[str | None] = mapped_column(String(24))
    calculation_base_code: Mapped[str | None] = mapped_column(String(32))
    inclusive: Mapped[bool | None] = mapped_column(Boolean)
    party_category: Mapped[str | None] = mapped_column(String(100))
    supply_category: Mapped[str | None] = mapped_column(String(100))
    place_code: Mapped[str | None] = mapped_column(String(100))
    party_classification_id: Mapped[UUID | None] = mapped_column(Uuid())
    supply_classification_id: Mapped[UUID | None] = mapped_column(Uuid())
    place_classification_id: Mapped[UUID | None] = mapped_column(Uuid())
    base_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    recoverable_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    non_recoverable_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    counterparty_ref: Mapped[str | None] = mapped_column(String(240))
    determined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    selected_dependency_policy: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    dependency_components: Mapped[list[TaxDeterminationDependency]] = relationship(
        foreign_keys=(
            "[TaxDeterminationDependency.tenant_id, "
            "TaxDeterminationDependency.determination_id]"
        ),
        cascade="all, delete-orphan",
        order_by="TaxDeterminationDependency.component_sequence",
    )

    determination_set: Mapped[TaxDeterminationSet | None] = relationship(
        back_populates="components"
    )
    lines: Mapped[list[TaxDeterminationLine]] = relationship(
        back_populates="determination",
        cascade="all, delete-orphan",
        order_by="TaxDeterminationLine.sequence",
    )


class TaxDeterminationLine(Base):
    __tablename__ = "tax_determination_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_determination_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "determination_id",
            "sequence",
            name="uq_tax_determination_lines_sequence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "determination_id"],
            [
                f"{SCHEMA}.tax_determinations.tenant_id",
                f"{SCHEMA}.tax_determinations.id",
            ],
            ondelete="CASCADE",
            name="fk_tax_determination_lines_determination",
        ),
        CheckConstraint(
            "taxable_amount >= 0 AND tax_amount >= 0",
            name="ck_tax_determination_lines_amounts",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    determination_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    taxable_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    rate: Mapped[Decimal | None] = mapped_column(RATE)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)

    determination: Mapped[TaxDetermination] = relationship(back_populates="lines")


class StatutoryReportDefinition(Base, TimestampMixin):
    __tablename__ = "statutory_report_definitions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_statutory_report_definitions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "jurisdiction_id", "code", name="uq_statutory_report_defs_code"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            [
                f"{SCHEMA}.tax_jurisdictions.tenant_id",
                f"{SCHEMA}.tax_jurisdictions.id",
            ],
            ondelete="RESTRICT",
            name="fk_statutory_report_defs_jurisdiction",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_statutory_report_defs_minor_units"
        ),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_statutory_report_defs_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    jurisdiction_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    payable_box_code: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    #: How often a return is due, the days to pay and from when its periods
    #: are made. Empty until somebody who knows says; no periods till then.
    filing_every: Mapped[str | None] = mapped_column(String(10), nullable=True)
    due_after_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taxpayer_ref: Mapped[str] = mapped_column(
        String(240), nullable=False, default="", server_default=""
    )
    periods_from: Mapped[date | None] = mapped_column(Date, nullable=True)

    boxes: Mapped[list[StatutoryReportBox]] = relationship(
        back_populates="definition",
        cascade="all, delete-orphan",
        order_by="StatutoryReportBox.sequence",
    )


class StatutoryReportBox(Base):
    __tablename__ = "statutory_report_boxes"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_statutory_report_boxes_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "definition_id",
            "box_code",
            name="uq_statutory_report_boxes_code",
        ),
        UniqueConstraint(
            "tenant_id",
            "definition_id",
            "sequence",
            name="uq_statutory_report_boxes_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "definition_id"],
            [
                f"{SCHEMA}.statutory_report_definitions.tenant_id",
                f"{SCHEMA}.statutory_report_definitions.id",
            ],
            ondelete="CASCADE",
            name="fk_statutory_report_boxes_definition",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_statutory_report_boxes_code",
        ),
        CheckConstraint(
            "value_source IN ('base_amount','tax_amount','recoverable_amount',"
            "'non_recoverable_amount')",
            name="ck_statutory_report_boxes_source",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    definition_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    box_code: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(240), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    # none: a box worked out from the boxes above it
    tax_code_id: Mapped[UUID | None] = mapped_column(Uuid())
    side: Mapped[str | None] = mapped_column(String(10))
    adds: Mapped[str | None] = mapped_column(String(200))
    takes_off: Mapped[str | None] = mapped_column(String(200))
    value_source: Mapped[str] = mapped_column(String(40), nullable=False)
    multiplier: Mapped[Decimal] = mapped_column(RATE, nullable=False)

    definition: Mapped[StatutoryReportDefinition] = relationship(back_populates="boxes")


class TaxFilingObligation(Base, TimestampMixin):
    __tablename__ = "tax_filing_obligations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_tax_filing_obligations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "obligation_ref", name="uq_tax_filing_obligations_ref"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "definition_id"],
            [
                f"{SCHEMA}.statutory_report_definitions.tenant_id",
                f"{SCHEMA}.statutory_report_definitions.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_filing_obligations_definition",
        ),
        CheckConstraint(
            "period_end >= period_start", name="ck_tax_filing_obligations_period"
        ),
        CheckConstraint(
            "status IN ('open','filed','accepted','closed')",
            name="ck_tax_filing_obligations_status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    definition_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_ref: Mapped[str] = mapped_column(String(180), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    due_on: Mapped[date] = mapped_column(Date, nullable=False)
    taxpayer_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class StatutoryReport(Base):
    __tablename__ = "statutory_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_statutory_reports_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "obligation_id",
            "version",
            name="uq_statutory_reports_obligation_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "definition_id"],
            [
                f"{SCHEMA}.statutory_report_definitions.tenant_id",
                f"{SCHEMA}.statutory_report_definitions.id",
            ],
            ondelete="RESTRICT",
            name="fk_statutory_reports_definition",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.tax_filing_obligations.tenant_id",
                f"{SCHEMA}.tax_filing_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_statutory_reports_obligation",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_statutory_reports_minor_units"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    definition_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    total_payable: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    generated_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    values: Mapped[list[StatutoryReportValue]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="StatutoryReportValue.sequence",
    )


class StatutoryReportValue(Base):
    __tablename__ = "statutory_report_values"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_statutory_report_values_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "report_id", "box_code", name="uq_statutory_report_values_box"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            [f"{SCHEMA}.statutory_reports.tenant_id", f"{SCHEMA}.statutory_reports.id"],
            ondelete="CASCADE",
            name="fk_statutory_report_values_report",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    report_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    box_code: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(240), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)

    report: Mapped[StatutoryReport] = relationship(back_populates="values")


class TaxReturn(Base):
    __tablename__ = "tax_returns"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_returns_tenant_id_id"),
        UniqueConstraint("tenant_id", "report_id", name="uq_tax_returns_report"),
        ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            [f"{SCHEMA}.statutory_reports.tenant_id", f"{SCHEMA}.statutory_reports.id"],
            ondelete="RESTRICT",
            name="fk_tax_returns_report",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.tax_filing_obligations.tenant_id",
                f"{SCHEMA}.tax_filing_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_returns_obligation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "original_return_id"],
            [f"{SCHEMA}.tax_returns.tenant_id", f"{SCHEMA}.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_returns_original",
        ),
        CheckConstraint(
            "status IN ('draft','prepared','approved','filed','accepted',"
            "'rejected','superseded')",
            name="ck_tax_returns_status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    report_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    report_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    adjustment_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    payable_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    prepared_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    filed_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    filed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    filing_reference: Mapped[str | None] = mapped_column(String(240))
    authority_reference: Mapped[str | None] = mapped_column(String(240))
    original_return_id: Mapped[UUID | None] = mapped_column(Uuid())
    amendment_reason: Mapped[str | None] = mapped_column(String(500))


class TaxReturnEvent(Base):
    __tablename__ = "tax_return_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_return_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "return_id", "sequence", name="uq_tax_return_events_sequence"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            [f"{SCHEMA}.tax_returns.tenant_id", f"{SCHEMA}.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_return_events_return",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    return_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    authority_reference: Mapped[str | None] = mapped_column(String(240))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class StatutoryReportLine(Base):
    """One tax of one determination, as counted in one report."""

    __tablename__ = "statutory_report_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_statutory_report_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "report_id",
            "determination_set_id",
            "tax_code_id",
            name="uq_statutory_report_lines_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            [f"{SCHEMA}.statutory_reports.tenant_id", f"{SCHEMA}.statutory_reports.id"],
            ondelete="RESTRICT",
            name="fk_statutory_report_lines_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
            name="fk_statutory_report_lines_set",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    report_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    determination_set_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TaxReturnLine(Base):
    """One tax of one determination, filed: it is in exactly one return."""

    __tablename__ = "tax_return_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_return_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "determination_set_id",
            "tax_code_id",
            name="uq_tax_return_lines_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            [f"{SCHEMA}.tax_returns.tenant_id", f"{SCHEMA}.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_return_lines_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_return_lines_set",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    return_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    determination_set_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TaxRuleDependencyCode(Base):
    __tablename__ = "tax_rule_dependency_codes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), primary_key=True
    )
    rule_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)


class TaxDeterminationPriorSet(Base):
    __tablename__ = "tax_determination_prior_sets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "prior_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "determination_set_id <> prior_set_id", name="ck_tax_prior_sets_distinct"
        ),
        schema_table_args(SCHEMA),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), primary_key=True
    )
    determination_set_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    prior_set_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result_fingerprint: Mapped[str] = mapped_column(String(68), nullable=False)


class TaxDeterminationDependency(Base):
    __tablename__ = "tax_determination_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "determination_id"],
            [
                f"{SCHEMA}.tax_determinations.tenant_id",
                f"{SCHEMA}.tax_determinations.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "prior_determination_id"],
            [
                f"{SCHEMA}.tax_determinations.tenant_id",
                f"{SCHEMA}.tax_determinations.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "prior_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            [f"{SCHEMA}.tax_codes.tenant_id", f"{SCHEMA}.tax_codes.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.tax_rules.tenant_id", f"{SCHEMA}.tax_rules.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "determination_id",
            "component_sequence",
            name="uq_tax_dependency_sequence",
        ),
        CheckConstraint(
            "tax_amount >= 0 AND rule_version > 0 AND component_sequence > 0",
            name="ck_tax_dependency_amount_version",
        ),
        schema_table_args(SCHEMA),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), primary_key=True
    )
    determination_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    prior_determination_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    prior_set_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    tax_code_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    component_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)


class TaxPayment(Base):
    """Money paid to the tax office against one filing period."""

    __tablename__ = "tax_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_payments_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            [f"{SCHEMA}.tax_returns.tenant_id", f"{SCHEMA}.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_payments_return",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{SCHEMA}.tax_filing_obligations.tenant_id",
                f"{SCHEMA}.tax_filing_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_payments_period",
        ),
        CheckConstraint(
            "tax_amount >= 0 AND penalty_amount >= 0 AND interest_amount >= 0 "
            "AND tax_amount + penalty_amount + interest_amount > 0",
            name="ck_tax_payments_amounts",
        ),
        CheckConstraint(
            "status IN ('recorded','reversed')", name="ck_tax_payments_status"
        ),
        #: A reversed payment no longer blocks its reference.
        Index(
            "uq_tax_payments_live_ref",
            "tenant_id",
            "obligation_id",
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
    return_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    obligation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    bank_account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    penalty_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    interest_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reversed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    recorded_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class TaxReturnFileReplacement(Base):
    """A file of a filed return said to be wrong: what replaces it and why.
    Written once; both files stay."""

    __tablename__ = "tax_return_file_replacements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_return_file_replacements_id"),
        UniqueConstraint(
            "tenant_id",
            "return_id",
            "file_id",
            name="uq_tax_return_file_replacements_file",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            [f"{SCHEMA}.tax_returns.tenant_id", f"{SCHEMA}.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_return_file_replacements_return",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    return_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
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


class TaxDeterminationSent(Base):
    """An entry of the register whose figures went in a daily total: once."""

    __tablename__ = "tax_determinations_sent"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tax_determinations_sent_id"),
        UniqueConstraint(
            "tenant_id",
            "determination_set_id",
            name="uq_tax_determinations_sent_set",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{SCHEMA}.tax_determination_sets.tenant_id",
                f"{SCHEMA}.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_determinations_sent_set",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    determination_set_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


TENANT_MODELS = (
    TaxAuthority,
    TaxJurisdiction,
    TaxCode,
    TaxRule,
    TaxRuleBand,
    TaxRuleDependencyCode,
    TaxDeterminationPriorSet,
    TaxDeterminationDependency,
    TaxRuleSupersession,
    TaxSubjectClassification,
    TaxDeterminationSet,
    TaxDetermination,
    TaxDeterminationLine,
    StatutoryReportDefinition,
    StatutoryReportBox,
    TaxFilingObligation,
    StatutoryReport,
    StatutoryReportValue,
    TaxReturn,
    TaxReturnEvent,
    StatutoryReportLine,
    TaxReturnLine,
    TaxCategoryCode,
    TaxPayment,
    TaxReturnFileReplacement,
    TaxDeterminationSent,
)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)

# ── what these records are ──────────────────────────────────────────────────
#
# Said on the tables that are already there, so pages, lists and history come
# from here. Where ``forms`` is on, the forms go by the functions of ``service``
# (``forms.py``); everywhere else those functions are the only road.

_SHOWN = Use.LIST
_FOUND = Use.LIST | Use.SEARCH | Use.FILE
_PICKED = Use.LIST | Use.FILTER | Use.FILE
_PAGE = Use.PAGE


def _step(
    code: str,
    label: str,
    right: str,
    from_states: tuple[str, ...],
    to: str,
    **more: Any,
) -> Any:
    return action(
        code,
        label,
        right=f"tax.return.{right}",
        from_states=from_states,
        to=to,
        **more,
    )


def _said(code: str, name: str, plural: str = "", **more: Any) -> Any:
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    more.setdefault("lifecycle", none("active or retired"))
    return declare_kind(
        code,
        name,
        plural=plural or None,
        read=f"tax.{code.removeprefix('tax_')}.read",
        change=f"tax.{code.removeprefix('tax_')}.change",
        **more,
    )


existing(
    TaxAuthority,
    _said(
        "tax_authority",
        "Tax authority",
        "Tax authorities",
        ends=kept("Returns and payments point to it."),
    ),
    forms=True,
    code=text("Code", 80, uses=_FOUND | Use.FORM),
    name=text("Name", 240, uses=_FOUND | Use.FORM),
    authority_level_code=text("Level", 80, uses=_PAGE | Use.FORM),
    status=text("Status", 20, uses=_PICKED),
)

existing(
    TaxJurisdiction,
    _said(
        "tax_jurisdiction",
        "Tax jurisdiction",
        ends=kept("Tax codes point to it."),
    ),
    forms=True,
    authority_id=link("tax_authority", "Authority", uses=_SHOWN | Use.FORM),
    code=text("Code", 80, uses=_FOUND | Use.FORM),
    name=text("Name", 240, uses=_FOUND | Use.FORM),
    country_code=text("Country", 2, uses=_PICKED | Use.FORM),
    subdivision_code=text("Region", 80, uses=_PAGE | Use.FORM),
    currency_code=currency("Currency", uses=_SHOWN | Use.FORM),
    minor_units=whole("Decimals", uses=_PAGE),
    status=text("Status", 20, uses=_PICKED),
)

existing(
    TaxCategoryCode,
    _said(
        "tax_category_code",
        "Tax of a category",
        "Taxes of categories",
        title="category",
        ends=kept("Tax lines point to it."),
    ),
    forms=True,
    category=text("Category", 80, uses=_FOUND | Use.FORM),
    starts_on=day("From", uses=_SHOWN | Use.FORM),
    tax_code_id=link("tax_code", "Tax", uses=_SHOWN | Use.FORM),
)

existing(
    TaxCode,
    _said(
        "tax_code",
        "Tax code",
        ends=kept("Tax lines point to it."),
    ),
    forms=True,
    jurisdiction_id=link("tax_jurisdiction", "Jurisdiction", uses=_SHOWN | Use.CREATE),
    code=text("Code", 80, uses=_FOUND | Use.CREATE),
    name=text("Name", 240, uses=_FOUND | Use.FORM),
    tax_kind_code=text("Kind", 100, uses=_PICKED | Use.CREATE),
    description=text("Description", uses=_PAGE | Use.FORM),
    status=text("Status", 20, uses=_PICKED),
    ends_on=day("Last day", uses=_SHOWN | Use.FORM),
)

existing(
    TaxRule,
    _said(
        "tax_rule",
        "Tax rate",
        lifecycle=none("published and never changed"),
        title="fact_kind",
        ends=kept("Past tax was worked out by it."),
        never_from_file="A tax rate is published at once and never changed.",
        must=(
            must(
                "rate",
                when=(("calculation_method", "is", "percentage"),),
                checked_in_code=True,
            ),
            must(
                "fixed_amount",
                when=(("calculation_method", "is", "fixed"),),
                checked_in_code=True,
            ),
        ),
    ),
    forms=True,
    private=(
        "dependency_jurisdiction_id",
        "dependency_fact_kind",
        "dependency_recognition_basis_code",
        "dependency_transaction_side",
        "dependency_selection",
    ),
    is_published=flag("Published", False, uses=_SHOWN),
    tax_code_id=link("tax_code", "Tax", uses=_PICKED | Use.FORM),
    version=whole("Version", uses=_SHOWN | Use.FORM),
    effective_from=day("From", uses=_SHOWN | Use.FORM),
    effective_to=day("Until", uses=_SHOWN | Use.FORM),
    priority=whole("Priority", uses=_PAGE | Use.FORM),
    fact_kind=text("Applies to", 100, uses=_PICKED | Use.FORM),
    recognition_basis_code=text("Recognised on", 100, uses=_PAGE | Use.FORM),
    transaction_side=text("Direction", 20, uses=_PICKED | Use.FORM),
    calculation_method=text("Method", 24, uses=_SHOWN | Use.FORM),
    rate=quantity("Rate", uses=_SHOWN | Use.FORM),
    fixed_amount=quantity("Fixed amount", uses=_PAGE | Use.FORM),
    inclusive=flag("In the price", False, uses=_PAGE | Use.FORM),
    recoverable_rate=quantity("Recoverable share", uses=_PAGE | Use.FORM),
    party_category=text("Party category", 100, uses=_PAGE | Use.FORM),
    supply_category=text("Supply category", 100, uses=_PAGE | Use.FORM),
    place_code=text("Place", 100, uses=_PAGE | Use.FORM),
    treatment_code=text("Treatment", 24, uses=_PICKED | Use.FORM),
    calculation_sequence=whole("Order", uses=_PAGE | Use.FORM),
    calculation_base_code=text("Calculated on", 32, uses=_PAGE | Use.FORM),
    published_at=moment("Published at", uses=_PAGE),
)

existing(
    StatutoryReportDefinition,
    declare_kind(
        "return_layout",
        "Return layout",
        from_file="Set up: it moves nothing.",
        read="tax.return_layout.read",
        change="tax.return_layout.change",
        lifecycle=steps(
            "status",
            start="active",
            running=("active",),
            actions=(
                action(
                    "retire",
                    "Retire",
                    right="tax.return_layout.change",
                    from_states=("active",),
                    to="retired",
                    undone_by="use_again",
                    warns="No new periods are made for it. Tax filed late on its "
                    "periods goes into the layout that shows the same tax.",
                ),
                action(
                    "use_again",
                    "Use again",
                    right="tax.return_layout.change",
                    from_states=("retired",),
                    to="active",
                    undone_by="retire",
                    warns="Every period since “Periods from” is opened at once. "
                    "Set that day first.",
                ),
            ),
        ),
        ends=kept("Returns and reports point to it: retired, never removed."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        must=(
            must("due_after_days", when=(("filing_every", "not_empty", ""),)),
            must("periods_from", when=(("filing_every", "not_empty", ""),)),
            must("taxpayer_ref", when=(("filing_every", "not_empty", ""),)),
        ),
    ),
    forms=True,
    jurisdiction_id=link("tax_jurisdiction", "Jurisdiction", uses=_SHOWN | Use.CREATE),
    code=text("Code", 100, uses=_FOUND | Use.CREATE),
    name=text("Name", 240, uses=_FOUND | Use.FORM),
    currency_code=currency("Currency", uses=_PAGE),
    minor_units=whole("Decimals", uses=_PAGE),
    payable_box_code=text("Box that is paid", 100, uses=_PAGE | Use.FORM),
    filing_every=choice("A return each", FilingEvery, uses=_PICKED | Use.FORM),
    due_after_days=whole("Days to pay after it ends", uses=_PAGE | Use.FORM),
    taxpayer_ref=text("Our taxpayer number", 240, uses=_PAGE | Use.FORM),
    periods_from=day("Periods from", uses=_PAGE | Use.FORM),
    status=choice("Status", LayoutState, uses=_PICKED),
)

existing(
    StatutoryReportBox,
    declare_kind(
        "return_box",
        "Box",
        plural="Boxes",
        read="tax.return_layout.read",
        change="tax.return_layout.change",
        lifecycle=none("its layout's"),
        sees=THROUGH_PARENT,
        parent="definition_id",
        numbered=True,
        line="sequence",
        title="box_code",
        must=(must("tax_code_id", "adds", "takes_off"),),
        ends=removed_only("when its return layout is changed"),
    ),
    forms=True,
    definition_id=link("return_layout", "Layout", uses=_SHOWN | Use.CREATE),
    sequence=whole("Order", uses=_SHOWN),
    box_code=text("Box", 100, uses=_FOUND | Use.FORM),
    label=text("Says", 240, uses=_SHOWN | Use.FORM),
    tax_code_id=link("tax_code", "Tax", uses=_SHOWN | Use.FORM),
    side=choice("Which side", BoxSide, uses=_SHOWN | Use.FORM),
    adds=text("Add boxes", 200, uses=_PAGE | Use.FORM),
    takes_off=text("Take off boxes", 200, uses=_PAGE | Use.FORM),
    value_source=choice("Figure", ValueSource, uses=_SHOWN | Use.FORM),
    multiplier=quantity("Times", uses=_PAGE | Use.FORM),
)

existing(
    TaxFilingObligation,
    declare_kind(
        "filing_period",
        "Filing period",
        read="tax.filing_period.read",
        change="tax.filing_period.change",
        lifecycle=none("open until its return is filed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="obligation_ref",
        files=True,
        ends=kept("Returns stand on it."),
    ),
    definition_id=link("return_layout", "Layout", uses=_SHOWN),
    obligation_ref=text("Period", 180, uses=_FOUND),
    period_start=day("From", uses=_SHOWN),
    period_end=day("Until", uses=_SHOWN),
    due_on=day("Due", uses=_PICKED),
    taxpayer_ref=text("Our taxpayer number", 240, uses=_PAGE),
    status=choice("Status", PeriodState, uses=_PICKED),
)

existing(
    TaxPayment,
    declare_kind(
        "payment",
        "Tax payment",
        read="tax.payment.read",
        change="tax.payment.change",
        lifecycle=none("recorded or reversed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        # the receipt, also of a payment since reversed
        files=True,
        ends=kept("Money paid to an authority."),
    ),
    obligation_id=link("filing_period", "Period", uses=_SHOWN),
    paid_on=day("Paid on", uses=_PICKED),
    reference=text("Reference", 160, uses=_FOUND),
    currency_code=currency("Currency", uses=_PAGE),
    tax_amount=amount("Tax", currency="currency_code", uses=_SHOWN),
    penalty_amount=amount("Penalty", currency="currency_code", uses=_SHOWN),
    interest_amount=amount("Interest", currency="currency_code", uses=_SHOWN),
    status=choice("Status", PaymentState, uses=_PICKED),
    reversed_on=day("Reversed on", uses=_PAGE),
)

existing(
    TaxReturn,
    _said(
        "tax_return",
        "Tax return",
        lifecycle=steps(
            "status",
            start="draft",
            running=("draft", "prepared", "approved"),
            actions=(
                _step(
                    "prepare",
                    "Prepare",
                    "change",
                    ("draft",),
                    "prepared",
                    undone_by="back_to_draft",
                ),
                _step(
                    "back_to_draft",
                    "Back to draft",
                    "change",
                    ("prepared",),
                    "draft",
                    reason=True,
                    undone_by="prepare",
                ),
                _step(
                    "approve",
                    "Approve",
                    "approve",
                    ("prepared",),
                    "approved",
                    undone_by="withdraw_approval",
                ),
                _step(
                    "withdraw_approval",
                    "Take back approval",
                    "approve",
                    ("approved",),
                    "prepared",
                    reason=True,
                    undone_by="approve",
                ),
                _step(
                    "file",
                    "File",
                    "file",
                    ("prepared", "approved"),
                    "filed",
                    sets=("filing_reference",),
                    ask={"filed_on": day("Filed on")},
                    optional=("filed_on",),
                    undone_by="can't be undone, because it has gone to the authority",
                ),
                _step(
                    "accept",
                    "Accepted by the authority",
                    "file",
                    ("filed",),
                    "accepted",
                    sets=("authority_reference",),
                    undone_by="can't be undone, because the authority has accepted it",
                ),
                _step(
                    "reject",
                    "Rejected by the authority",
                    "file",
                    ("filed",),
                    "rejected",
                    sets=("authority_reference",),
                    undone_by="amend",
                ),
                _step(
                    "amend",
                    "Make again",
                    "change",
                    ("rejected",),
                    "superseded",
                    sets=("adjustment_amount",),
                    optional=("adjustment_amount",),
                    reason=True,
                    undone_by=(
                        "can't be undone, because the replaced return stays as it was"
                    ),
                ),
            ),
        ),
        title="status",
        # a return made again keeps its evidence and takes no more
        files=("draft", "prepared", "approved", "filed", "accepted", "rejected"),
        ends=kept("What was told to an authority."),
    ),
    private=(
        "report_id",
        "created_by_id",
        "prepared_by_id",
        "approved_by_id",
        "filed_by_id",
        "original_return_id",
    ),
    obligation_id=link("filing_period", "Period", uses=_SHOWN),
    status=choice("Status", ReturnStatus, uses=_PICKED),
    currency_code=currency("Currency", uses=_PAGE),
    minor_units=whole("Decimals", uses=_PAGE),
    report_amount=amount("From the books", currency="currency_code", uses=_SHOWN),
    adjustment_amount=amount("Adjustment", currency="currency_code", uses=_SHOWN),
    payable_amount=amount("To pay", currency="currency_code", uses=_SHOWN),
    created_at=moment("Made at", uses=_SHOWN),
    prepared_at=moment("Prepared at", uses=_PAGE),
    approved_at=moment("Approved at", uses=_PAGE),
    filed_at=moment("Filed at", uses=_SHOWN),
    filing_reference=text("Filing reference", 240, uses=_FOUND),
    authority_reference=text("Authority reference", 240, uses=_PAGE),
    amendment_reason=text("Made again because", 500, uses=_PAGE),
)

# who reads and writes the tables that are no record (stage 12.6)
# Which VAT has gone: a mark the sender and the return ask, shown nowhere.
table_words.say(
    TaxDeterminationSent,
    written_by=("dotmac_tax.sent:take",),
    shown=False,
)
table_words.say(
    TaxDeterminationLine,
    written_by=(
        "dotmac_tax.charged:record_charged",
        "dotmac_tax.charged:_mirror",
        "dotmac_tax.service:_build_tax_policy_result",
    ),
    shown=False,
)
table_words.say(
    TaxDetermination,
    read=("tax.report.read",),
    written_by=(
        "dotmac_tax.charged:record_charged",
        "dotmac_tax.charged:_mirror",
        "dotmac_tax.service:_build_tax_policy_result",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    TaxDeterminationSet,
    read=("accounting.exception.read",),
    written_by=(
        "dotmac_tax.charged:record_charged",
        "dotmac_tax.charged:_mirror",
        "dotmac_tax.charged:_seal",
        "dotmac_tax.service:_build_tax_policy_result",
        "dotmac_tax.service:_determine_tax_set_row",
        "dotmac_tax.service:determine_tax_set_v2",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    TaxDeterminationDependency,
    written_by=("dotmac_tax._dependencies:attach_dependency_components",),
    shown=False,
)
table_words.say(
    TaxDeterminationPriorSet,
    written_by=("dotmac_tax._dependencies:attach_prior_results",),
    shown=False,
)
table_words.say(
    TaxReturnEvent,
    written_by=(
        "tax.tax_return.accept",
        "tax.tax_return.amend",
        "tax.tax_return.approve",
        "tax.tax_return.back_to_draft",
        "tax.tax_return.file",
        "tax.tax_return.prepare",
        "tax.tax_return.reject",
        "tax.tax_return.withdraw_approval",
        "dotmac_tax.service:_event",
    ),
    shown=False,
)
table_words.say(
    TaxReturnFileReplacement,
    read=("tax.return.read",),
    written_by=("dotmac_tax.evidence:replaced",),
    sees=table_words.STAFF,
)
table_words.say(
    TaxReturnLine,
    read=("tax.report.read", "accounting.exception.read"),
    written_by=(
        "tax.tax_return.file",
        "tax.tax_return.reject",
        "dotmac_tax.service:_claim_lines",
        "dotmac_tax.service:reject_tax_return",
    ),
    sees=table_words.STAFF,
)

__all__ = [
    "StatutoryReport",
    "StatutoryReportBox",
    "StatutoryReportDefinition",
    "StatutoryReportValue",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "TaxAuthority",
    "TaxReturnFileReplacement",
    "TaxCategoryCode",
    "TaxCode",
    "TaxDetermination",
    "TaxDeterminationSent",
    "TaxDeterminationSet",
    "TaxDeterminationLine",
    "TaxFilingObligation",
    "TaxJurisdiction",
    "TaxReturn",
    "TaxReturnEvent",
    "TaxRule",
    "TaxRuleBand",
    "TaxRuleDependencyCode",
    "TaxDeterminationPriorSet",
    "TaxDeterminationDependency",
    "TaxRuleSupersession",
    "TaxSubjectClassification",
]
table_words.say(
    StatutoryReportValue,
    written_by=(
        "dotmac_tax.service:generate_statutory_report",
        "tax.tax_return.amend",
    ),
    shown=False,
)
table_words.say(
    StatutoryReportLine,
    written_by=(
        "dotmac_tax.service:generate_statutory_report",
        "tax.tax_return.amend",
    ),
    shown=False,
)
table_words.say(
    TaxRuleBand,
    written_by=("dotmac_tax.service:publish_tax_rule",),
    shown=False,
)
table_words.say(
    TaxRuleDependencyCode,
    written_by=("dotmac_tax.service:publish_tax_rule",),
    shown=False,
)
table_words.say(
    TaxRuleSupersession,
    written_by=("dotmac_tax.service:supersede_tax_rule",),
    shown=False,
)


# what a merge and a retiring do with each column that may name a person
says(
    TaxDeterminationSet.counterparty_ref,
    ignored("money, kept in the name it was made in"),
)
says(
    TaxDetermination.counterparty_ref, ignored("money, kept in the name it was made in")
)
says(
    TaxSubjectClassification.subject_ref,
    holds("tax classification", "false", merge_any=True),
)


# Ids that are no key in the database, and what each one is.
for _id_model, _id_column, _id_said in (
    (
        StatutoryReportLine,
        "tax_code_id",
        reference(
            "Tax code",
            why="A tax code of this module, as the report was made; no database key.",
        ),
    ),
    (
        StatutoryReport,
        "generated_by_id",
        reference("Made by", why="Who made the report."),
    ),
    (
        TaxDeterminationSet,
        "takes_back_id",
        reference(
            "Takes back",
            why=(
                "The earlier entry this one counts the other way; no database " "key."
            ),
        ),
    ),
    (
        TaxPayment,
        "bank_account_id",
        reference(
            "Bank account",
            why=(
                "The bank account the tax was paid from, of whoever keeps the "
                "cash; no database key."
            ),
        ),
    ),
    (
        TaxPayment,
        "recorded_by_id",
        reference(
            "Recorded by",
            why=(
                "Who noted the payment; for one paid by reference, who asked for the "
                "reference."
            ),
        ),
    ),
    (
        TaxReturnEvent,
        "actor_id",
        reference("Done by", why="Who took the step."),
    ),
    (
        TaxReturnFileReplacement,
        "file_id",
        reference(
            "File",
            why=(
                "The stored file of a return that was replaced; it carries a note of "
                "the replacement."
            ),
        ),
    ),
    (
        TaxReturnFileReplacement,
        "by_file_id",
        reference("Replaced by", why="The stored file that took its place."),
    ),
    (
        TaxReturnFileReplacement,
        "replaced_by_id",
        reference(
            "Replaced by whom",
            why="Who replaced the file, named in the note on the old one.",
        ),
    ),
    (
        TaxReturnLine,
        "tax_code_id",
        reference(
            "Tax code",
            why=(
                "A tax code of this module; which entries of the register are in the "
                "return is told by this."
            ),
        ),
    ),
    (
        TaxReturn,
        "created_by_id",
        reference("Made by", why="Who made the return."),
    ),
    (
        TaxReturn,
        "prepared_by_id",
        reference(
            "Prepared by",
            why=(
                "Who prepared the return; where a second person is asked for, they "
                "cannot approve it."
            ),
        ),
    ),
    (
        TaxReturn,
        "approved_by_id",
        reference(
            "Approved by",
            why="Who approved the return; emptied when the approval is withdrawn.",
        ),
    ),
    (
        TaxReturn,
        "filed_by_id",
        reference("Filed by", why="Who filed the return."),
    ),
    (
        TaxRuleSupersession,
        "actor_id",
        reference(
            "Done by",
            why=(
                "Who replaced the rule; the same replacement asked again by somebody "
                "else is refused."
            ),
        ),
    ),
    (
        TaxRule,
        "dependency_jurisdiction_id",
        reference(
            "Depends on",
            why=(
                "The jurisdiction of this module whose earlier result the rule "
                "needs; no database key."
            ),
        ),
    ),
):
    _id_model.__table__.c[_id_column].info.update(_id_said.column.info)
