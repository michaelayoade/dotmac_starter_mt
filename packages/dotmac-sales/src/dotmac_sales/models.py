"""Tenant-plane persistence for sales through accepted Quote handoff."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import module as customers
from dotmac_kernel import table_words
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    day,
    kind,
    none,
    reference,
    text,
)
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, moves, says
from dotmac_kernel.record_numbers import numbered
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_sales.contracts import ChoiceOutcome, LeadStatus, QuoteStatus

SCHEMA = module_schema("sales")
# the key as text; importing the front door declares the table
_ACCOUNTS = f"{module_schema(customers.code)}.customer_accounts"
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _choice(values: type[enum.StrEnum]) -> sa.Enum:
    """Kept as text; the database column is the released one."""
    return sa.Enum(
        values,
        native_enum=False,
        length=30,
        values_callable=lambda cls: [member.value for member in cls],
    )


class OrderStatus(enum.StrEnum):
    #: Accepted; nothing is told as sold until enough is paid.
    WAITING_PAYMENT = "waiting_payment"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class LineStatus(enum.StrEnum):
    OPEN = "open"
    CANCELLED = "cancelled"


def _tenant_id() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class Pipeline(Base, TimestampMixin):
    __tablename__ = "pipelines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_pipelines_tenant_id_id"),
        UniqueConstraint("tenant_id", "name", name="uq_sales_pipelines_tenant_name"),
        Index("ix_sales_pipelines_tenant", "tenant_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text())
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    stages: Mapped[list[PipelineStage]] = relationship(
        back_populates="pipeline",
        cascade="all, delete-orphan",
        order_by="PipelineStage.order_index",
    )


class PipelineStage(Base, TimestampMixin):
    __tablename__ = "pipeline_stages"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_sales_pipeline_stages_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "pipeline_id",
            "id",
            name="uq_sales_pipeline_stages_tenant_pipeline_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "pipeline_id",
            "name",
            name="uq_sales_pipeline_stages_tenant_pipeline_name",
        ),
        UniqueConstraint(
            "tenant_id",
            "pipeline_id",
            "order_index",
            name="uq_sales_pipeline_stages_tenant_pipeline_order",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "pipeline_id"],
            [f"{SCHEMA}.pipelines.tenant_id", f"{SCHEMA}.pipelines.id"],
            ondelete="CASCADE",
            name="fk_sales_pipeline_stages_pipeline",
        ),
        Index("ix_sales_pipeline_stages_tenant_pipeline", "tenant_id", "pipeline_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer(), nullable=False)
    default_probability: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0
    )
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    pipeline: Mapped[Pipeline] = relationship(back_populates="stages")


class LeadSource(Record):
    """One way leads come, as the organisation names it."""

    __tablename__ = "lead_sources"
    __kind__ = kind(
        "lead_source",
        "Lead source",
        read="sales.lead_source.read",
        change="sales.lead_source.change",
        lifecycle=none("offered until the day it ends"),
        ends="ends_on",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    )
    __table_args__ = ({"schema": SCHEMA},)

    name: Mapped[str] = text(
        "Name", 80, uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.SEARCH
    )
    ends_on: Mapped[date | None] = day(
        "Not offered from", uses=Use.LIST | Use.CREATE | Use.CHANGE, ends=True
    )
    #: What a visitor sees. Empty: a stranger never reads this source.
    public_label: Mapped[str | None] = text(
        "Show on public forms as", 80, uses=Use.LIST | Use.CREATE | Use.CHANGE
    )


class Lead(Base, TimestampMixin):
    __tablename__ = "leads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "installation_place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="RESTRICT",
            name="fk_sales_leads_place",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_sales_leads_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "pipeline_id"],
            [f"{SCHEMA}.pipelines.tenant_id", f"{SCHEMA}.pipelines.id"],
            ondelete="RESTRICT",
            name="fk_sales_leads_pipeline",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_id"],
            [f"{SCHEMA}.lead_sources.tenant_id", f"{SCHEMA}.lead_sources.id"],
            ondelete="RESTRICT",
            name="fk_leads_source_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "pipeline_id", "stage_id"],
            [
                f"{SCHEMA}.pipeline_stages.tenant_id",
                f"{SCHEMA}.pipeline_stages.pipeline_id",
                f"{SCHEMA}.pipeline_stages.id",
            ],
            ondelete="RESTRICT",
            name="fk_sales_leads_stage",
        ),
        *(
            ForeignKeyConstraint(
                ["tenant_id", column],
                ["parties.tenant_id", "parties.id"],
                ondelete="RESTRICT",
                name=f"fk_sales_leads_{column}",
            )
            for column in ("party_id", "owner_id")
        ),
        Index("ix_sales_leads_tenant_status", "tenant_id", "status"),
        Index("ix_sales_leads_tenant_pipeline", "tenant_id", "pipeline_id"),
        Index(
            "ix_sales_leads_tenant_subject",
            "tenant_id",
            "subject_kind",
            "subject_opaque_id",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    subject_kind: Mapped[str] = mapped_column(String(60), nullable=False)
    subject_opaque_id: Mapped[str] = mapped_column(String(200), nullable=False)
    subject_version: Mapped[str | None] = mapped_column(String(120))
    subject_label: Mapped[str] = mapped_column(String(240), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    pipeline_id: Mapped[UUID | None] = mapped_column(Uuid())
    stage_id: Mapped[UUID | None] = mapped_column(Uuid())
    status: Mapped[str] = mapped_column(_choice(LeadStatus), nullable=False)
    #: Empty takes the stage's chance.
    probability: Mapped[int | None] = mapped_column(Integer())
    #: The person or company; the subject_* columns say the same for handoffs.
    party_id: Mapped[UUID | None] = mapped_column(Uuid())
    owner_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The chosen source's name, or the road an enquiry arrived by.
    source: Mapped[str | None] = mapped_column(String(80))
    source_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The reseller who brought it; an id of ``reseller_management.reseller``.
    brought_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    reason_lost: Mapped[str | None] = mapped_column(String(500))
    area_id: Mapped[UUID | None] = mapped_column(Uuid())
    installation_place: Mapped[str | None] = mapped_column(String(500))
    installation_place_id: Mapped[UUID | None] = mapped_column(Uuid())
    installation_latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    installation_longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    coverage_answer: Mapped[str | None] = mapped_column(String(8))
    coverage_asked_on: Mapped[date | None] = mapped_column(Date())
    tell_when_served_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    tell_when_served_words: Mapped[str | None] = mapped_column(String(500))
    tell_when_served_told_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    expected_close_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text())
    won_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Every order of the lead was cancelled before its service began. Set and
    #: taken back by ``stands.note_cancelled`` alone.
    cancelled_before_service: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    lost_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The quote last sent for the lead, read for what is expected of it.
    open_quote_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The follow-up, a task of Projects.
    follow_up_task_id: Mapped[UUID | None] = mapped_column(Uuid())
    origins: Mapped[list[LeadOrigin]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    quotes: Mapped[list[Quote]] = relationship(back_populates="lead")


class LeadOrigin(Base):
    __tablename__ = "lead_origins"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_lead_origins_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "lead_id",
            "capture_method",
            "source_kind",
            "source_ref",
            name="uq_sales_lead_origins_source_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{SCHEMA}.leads.tenant_id", f"{SCHEMA}.leads.id"],
            ondelete="CASCADE",
            name="fk_sales_lead_origins_lead",
        ),
        Index("ix_sales_lead_origins_tenant_lead", "tenant_id", "lead_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    lead_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    capture_method: Mapped[str] = mapped_column(String(60), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_interaction_id: Mapped[str | None] = mapped_column(String(240))
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    evidence: Mapped[dict[str, object]] = mapped_column(
        _JSON, nullable=False, default=dict
    )
    lead: Mapped[Lead] = relationship(back_populates="origins")


table_words.say(
    LeadOrigin,
    written_by=("dotmac_sales.service:capture_lead_origin",),
    shown=False,
)


class LeadMoment(Base):
    """When a lead was taken up, handed over, contacted or given a follow-up,
    and by whom. Added to, never changed (`dotmac_sales.moments`)."""

    __tablename__ = "lead_moments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{SCHEMA}.leads.tenant_id", f"{SCHEMA}.leads.id"],
            ondelete="CASCADE",
            name="fk_sales_lead_moments_lead",
        ),
        Index("ix_sales_lead_moments_lead", "tenant_id", "lead_id", "at"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    lead_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    moment: Mapped[str] = mapped_column(String(20), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Who did it; empty when it happened by itself.
    by_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Who has the lead from then on, or whose follow-up it is.
    person_id: Mapped[UUID | None] = mapped_column(Uuid())
    about_id: Mapped[UUID | None] = mapped_column(Uuid())
    due_on: Mapped[date | None] = mapped_column(Date())
    #: The first time a person was in touch, or the first time this person took
    #: the lead up: each is counted once. Earlier rows are not marked, so what
    #: happened before is not measured.
    is_first: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    #: On a first contact: when the lead's first enquiry came.
    since_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Lead figures and follow-ups due; a campaign's results.
table_words.say(
    LeadMoment,
    read=("sales.lead.read", "campaigns.marketing_campaign.read"),
    written_by=("dotmac_sales.moments:note",),
    sees=(
        "a person the steps that count for them, all with sales.staff_figures; "
        "a campaign page only counts leads taken up"
    ),
)


class Quote(Base, TimestampMixin):
    __tablename__ = "quotes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_quotes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "accepted_event_id",
            name="uq_sales_quotes_tenant_accepted_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{SCHEMA}.leads.tenant_id", f"{SCHEMA}.leads.id"],
            ondelete="RESTRICT",
            name="fk_sales_quotes_lead",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="RESTRICT",
            name="fk_sales_quotes_owner_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="RESTRICT",
            name="fk_sales_quotes_place",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [f"{_ACCOUNTS}.tenant_id", f"{_ACCOUNTS}.id"],
            ondelete="RESTRICT",
            name="fk_sales_quotes_customer",
        ),
        sa.CheckConstraint(
            "lead_id IS NOT NULL OR customer_id IS NOT NULL",
            name="ck_sales_quotes_for_whom",
        ),
        Index("ix_sales_quotes_tenant_status", "tenant_id", "status"),
        Index("ix_sales_quotes_tenant_lead", "tenant_id", "lead_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    #: One of lead and customer; the customer is filled at accepting.
    lead_id: Mapped[UUID | None] = mapped_column(Uuid())
    customer_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Empty only on a quote made before quotes were numbered.
    number: Mapped[str | None] = numbered(
        "Number", series="sales_quote", prefix="Q", length=40
    )
    status: Mapped[str] = mapped_column(_choice(QuoteStatus), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    discount_type: Mapped[str | None] = mapped_column(String(30))
    discount_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    discount_revision: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(9, 4), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text())
    owner_id: Mapped[UUID | None] = mapped_column(Uuid())
    place_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Why the price is provisional, when coverage is the reason.
    provisional_reason: Mapped[str | None] = mapped_column(String(200))
    how_agreed: Mapped[str | None] = mapped_column(String(16))
    agreed_on: Mapped[date | None] = mapped_column(Date())
    #: Billing periods the agreed discount holds for on what runs on; None: always.
    discount_periods: Mapped[int | None] = mapped_column(Integer())
    tax_by_hand: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    price_provisional: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    authored_by_kind: Mapped[str] = mapped_column(String(60), nullable=False)
    authored_by_opaque_id: Mapped[str] = mapped_column(String(200), nullable=False)
    authored_by_label: Mapped[str] = mapped_column(String(240), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Who sent it last.
    sent_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: When the customer first opened it in the portal.
    viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by_kind: Mapped[str | None] = mapped_column(String(60))
    accepted_by_opaque_id: Mapped[str | None] = mapped_column(String(200))
    accepted_by_label: Mapped[str | None] = mapped_column(String(240))
    #: Accepted by link: the name the visitor typed. It proves nothing by itself.
    accepted_typed_name: Mapped[str | None] = mapped_column(String(200))
    accepted_event_id: Mapped[UUID | None] = mapped_column(Uuid())
    accepted_snapshot_sha256: Mapped[str | None] = mapped_column(String(64))
    accepted_handoff: Mapped[dict[str, object] | None] = mapped_column(_JSON)
    lead: Mapped[Lead | None] = relationship(back_populates="quotes")
    lines: Mapped[list[QuoteLine]] = relationship(
        back_populates="quote",
        cascade="all, delete-orphan",
        order_by="QuoteLine.position",
    )
    discount_revisions: Mapped[list[QuoteDiscountRevision]] = relationship(
        back_populates="quote",
        cascade="all, delete-orphan",
        order_by="QuoteDiscountRevision.revision",
    )


class QuoteLine(Base, TimestampMixin):
    __tablename__ = "quote_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_quote_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "quote_id",
            "position",
            name="uq_sales_quote_lines_tenant_quote_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            [f"{SCHEMA}.quotes.tenant_id", f"{SCHEMA}.quotes.id"],
            ondelete="CASCADE",
            name="fk_sales_quote_lines_quote",
        ),
        Index("ix_sales_quote_lines_tenant_quote", "tenant_id", "quote_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    quote_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(Integer(), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    catalogue_ref: Mapped[str | None] = mapped_column(String(240))
    pricing_snapshot_ref: Mapped[str | None] = mapped_column(String(240))
    #: Empty: not recorded.
    line_kind: Mapped[str | None] = mapped_column(String(20))
    #: For an installation: the line number of the plan it installs.
    for_line: Mapped[int | None] = mapped_column(Integer())
    quote: Mapped[Quote] = relationship(back_populates="lines")


class QuoteDiscountRevision(Base):
    __tablename__ = "quote_discount_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_sales_discount_revisions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "quote_id",
            "revision",
            name="uq_sales_discount_revisions_tenant_quote_revision",
        ),
        UniqueConstraint(
            "tenant_id",
            "quote_id",
            "command_id",
            name="uq_sales_discount_revisions_tenant_quote_command",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            [f"{SCHEMA}.quotes.tenant_id", f"{SCHEMA}.quotes.id"],
            ondelete="CASCADE",
            name="fk_sales_discount_revisions_quote",
        ),
        Index("ix_sales_discount_revisions_tenant_quote", "tenant_id", "quote_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    quote_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    command_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    revision: Mapped[int] = mapped_column(Integer(), nullable=False)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    discount_type: Mapped[str | None] = mapped_column(String(30))
    discount_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(60), nullable=False)
    actor_opaque_id: Mapped[str] = mapped_column(String(200), nullable=False)
    actor_label: Mapped[str] = mapped_column(String(240), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    quote: Mapped[Quote] = relationship(back_populates="discount_revisions")


table_words.say(
    QuoteDiscountRevision,
    written_by=(
        "dotmac_sales.service:author_quote",
        "dotmac_sales.service:change_quote_discount",
    ),
    shown=False,
)


class SalesOrder(Base, TimestampMixin):
    """What the customer agreed to buy: made once, by accepting a quote. What
    was paid is worked out by billing and never stored here."""

    __tablename__ = "sales_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_orders_tenant_id_id"),
        UniqueConstraint("tenant_id", "quote_id", name="uq_sales_orders_quote"),
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            [f"{SCHEMA}.quotes.tenant_id", f"{SCHEMA}.quotes.id"],
            ondelete="RESTRICT",
            name="fk_sales_orders_quote",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{SCHEMA}.leads.tenant_id", f"{SCHEMA}.leads.id"],
            ondelete="RESTRICT",
            name="fk_sales_orders_lead",
        ),
        sa.CheckConstraint(
            "status IN ('waiting_payment', 'confirmed', 'cancelled')",
            name="ck_sales_orders_status",
        ),
        Index("ix_sales_orders_tenant_customer", "tenant_id", "customer_ref"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    number: Mapped[str] = numbered(
        "Number", series="sales_order", prefix="SO", length=40
    )
    #: Whose the quote was when it was accepted; stays when work is handed on.
    sold_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    quote_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    lead_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The customer account, when the lead is for a person or company.
    customer_ref: Mapped[UUID | None] = mapped_column(Uuid())
    #: The billing account it was paid or agreed on; its charges use this one.
    billing_account_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The last payment taken back that was looked at; set, the lines were told
    #: as sold before the order waited again.
    held_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: True while the lines are still to be told as sold.
    lines_pending: Mapped[bool | None] = mapped_column(Boolean())
    #: Sending its pay link failed: the minute job tries again.
    pay_link_unsent: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: What the hourly check found: "raised" or "treatment"; empty: as agreed.
    tax_waits: Mapped[str | None] = mapped_column(String(20))
    #: What had to be paid when the payment confirmed it.
    asked_amount: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    #: Set on an order a visitor's choice of a plan made: the whole of it is
    #: paid first, and unpaid it ends after this many days.
    choice_unpaid_days: Mapped[int | None] = mapped_column(Integer())
    #: The customer account that choice opened, and when the job looked at
    #: closing it after the order ended.
    choice_account_id: Mapped[UUID | None] = mapped_column(Uuid())
    choice_account_looked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: When the job first saw that order ended: the days to closing count from
    #: here.
    choice_ended_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: When every line was first handed over; said once, never worked out again.
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: A person confirmed it without its payment: money never holds it again.
    unpaid_by_choice: Mapped[bool | None] = mapped_column(Boolean())
    #: Set and taken back by ``stands.note_cancelled`` alone.
    cancelled_before_service: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    status: Mapped[str] = mapped_column(_choice(OrderStatus), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    lines: Mapped[list[SalesOrderLine]] = relationship(
        cascade="all, delete-orphan", order_by="SalesOrderLine.position"
    )
    quote: Mapped[Quote] = relationship(viewonly=True)


class SalesOrderLine(Base, TimestampMixin):
    __tablename__ = "sales_order_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_order_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "order_id",
            "position",
            name="uq_sales_order_lines_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            [f"{SCHEMA}.sales_orders.tenant_id", f"{SCHEMA}.sales_orders.id"],
            ondelete="CASCADE",
            name="fk_sales_order_lines_order",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(Integer(), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    catalogue_ref: Mapped[str | None] = mapped_column(String(240))
    line_kind: Mapped[str | None] = mapped_column(String(20))
    #: For an installation: the line number of the plan it installs.
    for_line: Mapped[int | None] = mapped_column(Integer())
    status: Mapped[str] = mapped_column(
        _choice(LineStatus), nullable=False, default="open", server_default="open"
    )
    #: The day what runs on the line was ended when the order was cancelled.
    end_service_on: Mapped[date | None] = mapped_column(Date())


class OrderPayment(Base, TimestampMixin):
    """What was asked of billing for one order: money taken as a deposit, used
    on an invoice, or given back. Billing holds the money; this row remembers
    which of its records the order's steps made. Written only where Sales is
    composed with billing (``dotmac_sales.billed``)."""

    __tablename__ = "order_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_order_payments_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            [f"{SCHEMA}.sales_orders.tenant_id", f"{SCHEMA}.sales_orders.id"],
            ondelete="RESTRICT",
            name="fk_sales_order_payments_order",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "deposit_id"],
            [f"{SCHEMA}.order_payments.tenant_id", f"{SCHEMA}.order_payments.id"],
            ondelete="RESTRICT",
            name="fk_sales_order_payments_deposit",
        ),
        sa.CheckConstraint("amount > 0", name="ck_sales_order_payments_amount"),
        sa.CheckConstraint(
            "step IN ('deposit', 'use', 'refund')", name="ck_sales_order_payments_step"
        ),
        Index("ix_sales_order_payments_order", "tenant_id", "order_id"),
        # one receipt is taken once
        Index(
            "uq_sales_order_payments_receipt",
            "tenant_id",
            "received_reference",
            unique=True,
            postgresql_where=sa.text("step = 'deposit'"),
            sqlite_where=sa.text("step = 'deposit'"),
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    step: Mapped[str] = mapped_column(String(10), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    deposit_id: Mapped[UUID | None] = mapped_column(Uuid())
    settlement_ref: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    invoice_ref: Mapped[UUID | None] = mapped_column(Uuid())
    received_reference: Mapped[str | None] = mapped_column(String(120))
    refund_reason: Mapped[str | None] = mapped_column(String(500))


class LeadEnquiry(Base, TimestampMixin):
    """One thing somebody outside asked, as it came: its source, what they
    agreed to, and the lead it belongs to."""

    __tablename__ = "lead_enquiries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sales_lead_enquiries_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{SCHEMA}.leads.tenant_id", f"{SCHEMA}.leads.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_enquiries_lead",
        ),
        # the same submission twice is one enquiry
        UniqueConstraint(
            "tenant_id",
            "method",
            "source_kind",
            "source_ref",
            name="uq_sales_lead_enquiries_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_enquiries_place",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "heard_source_id"],
            [f"{SCHEMA}.lead_sources.tenant_id", f"{SCHEMA}.lead_sources.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_enquiries_heard",
        ),
        Index("ix_sales_lead_enquiries_heard", "tenant_id", "heard_source_id"),
        Index("ix_sales_lead_enquiries_lead", "tenant_id", "lead_id"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [f"{_ACCOUNTS}.tenant_id", f"{_ACCOUNTS}.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_enquiries_customer",
        ),
        Index("ix_sales_lead_enquiries_asked", "tenant_id", "yes_asked_at"),
        Index("ix_sales_lead_enquiries_customer", "tenant_id", "customer_id"),
        Index(
            "ix_sales_lead_enquiries_choice",
            "tenant_id",
            "choice_outcome",
            "choice_at",
        ),
        Index(
            "ix_sales_lead_enquiries_waiting",
            "tenant_id",
            "received_at",
            postgresql_where=sa.text("yes_waiting IS NOT NULL"),
        ),
        Index(
            "ix_sales_lead_enquiries_campaign",
            "tenant_id",
            "campaign_id",
            "received_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    lead_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(60))
    message: Mapped[str | None] = mapped_column(sa.Text())
    method: Mapped[str] = mapped_column(String(60), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    #: How they agreed to marketing; empty when they did not.
    consent_how: Mapped[str | None] = mapped_column(String(120))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The address it gave, the point if allowed, and what coverage answered.
    place_id: Mapped[UUID | None] = mapped_column(Uuid())
    street: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    coverage_answer: Mapped[str | None] = mapped_column(String(8))
    #: A plan chosen through the link of this enquiry: what was shown and
    #: pressed (plan, currency, price, VAT, version), and what became of it.
    choice_value: Mapped[str | None] = mapped_column(String(300))
    choice_version_id: Mapped[UUID | None] = mapped_column(Uuid())
    choice_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    choice_quote_id: Mapped[UUID | None] = mapped_column(Uuid())
    choice_outcome: Mapped[str | None] = mapped_column(_choice(ChoiceOutcome))
    choice_reason: Mapped[str | None] = mapped_column(String(60))
    #: The inbox conversation it was made from, where there is one.
    conversation_ref: Mapped[str | None] = mapped_column(String(36))
    #: Where it came from, said once: the one origin of a lead. The code stays
    #: as it came; the id only where a campaign answers to it.
    campaign_code: Mapped[str | None] = mapped_column(String(80))
    campaign_id: Mapped[UUID | None] = mapped_column(Uuid())
    advert_ref: Mapped[str | None] = mapped_column(String(240))
    page_ref: Mapped[str | None] = mapped_column(String(500))
    #: A lead form of a platform: which form, by which connection (its name as it
    #: was then), and the platform's own campaign.
    form_ref: Mapped[str | None] = mapped_column(String(120))
    form_name: Mapped[str | None] = mapped_column(String(200))
    connection_id: Mapped[UUID | None] = mapped_column(Uuid())
    connection_name: Mapped[str | None] = mapped_column(String(200))
    platform_campaign_ref: Mapped[str | None] = mapped_column(String(120))
    #: The addresses a link to confirm the yes was sent to, and when.
    yes_asked_email: Mapped[str | None] = mapped_column(String(320))
    yes_asked_phone: Mapped[str | None] = mapped_column(String(60))
    yes_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: the channels the number was asked about, one message each
    yes_asked_channel: Mapped[str | None] = mapped_column(String(40))
    #: The customer who asked from their portal, and the area in the words they
    #: chose it by; empty by every other road.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid())
    area_said: Mapped[str | None] = mapped_column(String(500))
    #: Channels still to be asked, the day's number having been used.
    yes_waiting: Mapped[str | None] = mapped_column(String(20))
    yes_not_asked: Mapped[str | None] = mapped_column(String(20))
    #: What somebody said about how they heard of us, beside what a link said.
    heard_source_id: Mapped[UUID | None] = mapped_column()
    heard_campaign_id: Mapped[UUID | None] = mapped_column()
    referral_code: Mapped[str | None] = mapped_column(String(40))


class FormSaid(enum.StrEnum):
    ANSWER = "answer"
    CONSENT = "consent"


class YesNotAsked(enum.StrEnum):
    """Why a yes was not asked to be confirmed."""

    DAY_LIMIT = "day_limit"
    VISITOR_LIMIT = "visitor_limit"


class MatchedField(enum.StrEnum):
    """What of ours a lead form's own field is."""

    NAME = "name"
    FIRST_NAME = "first_name"
    LAST_NAME = "last_name"
    EMAIL = "email"
    PHONE = "phone"
    MESSAGE = "message"
    STREET = "street"
    MARKETING_EMAIL = "marketing_email"
    MARKETING_PHONE = "marketing_phone"
    MARKETING_SMS = "marketing_sms"
    MARKETING_WHATSAPP = "marketing_whatsapp"
    HEARD = "heard"
    IGNORE = "ignore"


class LeadFormAnswer(Base, TimestampMixin):
    """One thing a lead form handed over, as it came: an answer under the form's
    own field name, or a consent with its text and time."""

    __tablename__ = "lead_form_answers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "enquiry_id",
            "position",
            name="uq_sales_lead_form_answers_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "enquiry_id"],
            [
                f"{SCHEMA}.lead_enquiries.tenant_id",
                f"{SCHEMA}.lead_enquiries.id",
            ],
            ondelete="RESTRICT",
            name="fk_sales_lead_form_answers_enquiry",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    enquiry_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(Integer(), nullable=False)
    sort: Mapped[str] = mapped_column(_choice(FormSaid), nullable=False)
    field_name: Mapped[str] = mapped_column(String(200), nullable=False)
    label: Mapped[str] = mapped_column(String(500), nullable=False)
    said: Mapped[str | None] = mapped_column(sa.Text())
    #: A consent only: whether it was given, and when.
    given: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=false()
    )
    said_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LeadFieldMatch(Base, TimestampMixin):
    """An administrator's say: a lead form's own field name is this of ours.
    Without a form id it holds for every form."""

    __tablename__ = "lead_field_matches"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_sales_lead_field_matches_tenant_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "form_ref",
            "field_name",
            name="uq_sales_lead_field_matches_field",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    form_ref: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    field_name: Mapped[str] = mapped_column(String(200), nullable=False)
    ours: Mapped[str] = mapped_column(_choice(MatchedField), nullable=False)


TENANT_TABLES = (
    "lead_sources",
    "pipelines",
    "pipeline_stages",
    "leads",
    "lead_origins",
    "quotes",
    "quote_lines",
    "quote_discount_revisions",
    "sales_orders",
    "sales_order_lines",
    "order_payments",
    "lead_enquiries",
    "lead_moments",
    "lead_form_answers",
    "lead_field_matches",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        LeadEnquiry,
        "choice_version_id",
        reference(
            "Version chosen",
            why="The version of the plan that was shown and pressed.",
        ),
    ),
    (
        LeadEnquiry,
        "choice_quote_id",
        reference(
            "Quote made",
            why="The quote made from that choice.",
        ),
    ),
    (
        LeadEnquiry,
        "connection_id",
        reference(
            "Connection",
            why="The connection the enquiry came in by.",
        ),
    ),
    (
        LeadMoment,
        "by_id",
        reference(
            "Done by",
            why=(
                "Who did it, empty when it happened by itself; a person's own lead "
                "figures count it."
            ),
        ),
    ),
    (
        LeadMoment,
        "person_id",
        reference(
            "Whose",
            why=(
                "Who has the lead from then on, or whose follow-up it is; it is "
                "what counts as their own."
            ),
        ),
    ),
    (
        LeadMoment,
        "about_id",
        reference(
            "About",
            why="The other record the moment is about, such as a follow-up task.",
        ),
    ),
    (
        Lead,
        "area_id",
        reference(
            "Area",
            why="Not used any more; the place of installation says where.",
        ),
    ),
    (
        Lead,
        "open_quote_id",
        reference(
            "Open quote",
            why="The quote last sent for the lead.",
        ),
    ),
    (
        QuoteDiscountRevision,
        "command_id",
        reference(
            "Change asked",
            why="The mark of the request that made this change, so it is made once.",
        ),
    ),
    (
        Quote,
        "sent_by_id",
        reference(
            "Sent by",
            why="Who sent it last; their own quote figures count it.",
        ),
    ),
    (
        Quote,
        "accepted_event_id",
        reference(
            "Acceptance told",
            why="The number of the event that told of the acceptance.",
        ),
    ),
    (
        SalesOrder,
        "sold_by_id",
        reference(
            "Sold by",
            why=(
                "Whose the quote was when accepted; it decides whose own sales "
                "figures hold it."
            ),
        ),
    ),
    (
        SalesOrder,
        "customer_ref",
        reference(
            "Customer account",
            why=(
                "The customer account the order is for: the one the quote names, "
                "else that of the lead's person or company. The order is billed to "
                "it."
            ),
        ),
    ),
    (
        SalesOrder,
        "billing_account_id",
        reference(
            "Billing account",
            why=(
                "The billing account it was paid or agreed on, or the customer's "
                "only open one in its currency; its lines are billed there while it "
                "is open."
            ),
        ),
    ),
    (
        SalesOrder,
        "held_by",
        reference(
            "Payment taken back",
            why="The last payment taken back that was looked at for this order.",
        ),
    ),
    (
        SalesOrder,
        "choice_account_id",
        reference(
            "Account opened",
            why="The customer account the choice opened.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "FormSaid",
    "Lead",
    "LeadEnquiry",
    "LeadFieldMatch",
    "LeadFormAnswer",
    "LeadMoment",
    "LeadOrigin",
    "LeadSource",
    "MatchedField",
    "OrderPayment",
    "Pipeline",
    "PipelineStage",
    "Quote",
    "QuoteDiscountRevision",
    "QuoteLine",
    "SalesOrder",
    "SalesOrderLine",
]


# who these name when two are put together or one is retired (party_held)
says(Lead.party_id, moves("lead", "status NOT IN ('won', 'lost')"))
says(LeadMoment.person_id, ignored("who it was, kept as it was"))


# what a merge and a retiring do with each column that may name a person
says(LeadMoment.about_id, ignored("another record, not a person"))
says(
    Lead.owner_id,
    moves(
        "open lead they own",
        "status NOT IN ('won', 'lost')",
        in_merge="status NOT IN ('won', 'lost')",
    ),
)
says(
    Quote.owner_id,
    moves(
        "open quote they own",
        "status IN ('draft', 'sent')",
        in_merge="status IN ('draft', 'sent')",
    ),
)
says(
    SalesOrder.customer_ref, ignored("a customer account, which a merge never changes")
)
# a lead says who it is about twice: both go together
says(
    Lead.subject_opaque_id,
    moves(
        "lead's subject",
        "subject_kind = 'party' AND status NOT IN ('won', 'lost')",
        in_merge="subject_kind = 'party'",
    ),
)
