"""Tenant-only reseller persistence in ``mod_reseller``."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_customers import module as customers
from dotmac_kernel import table_words
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, says
from dotmac_kernel.record_numbers import numbered
from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column, relationship

SCHEMA = module_schema("reseller")
# the key as text; importing the front door declares the table
_ACCOUNTS = f"{module_schema(customers.code)}.customer_accounts"


def tenant_id_column() -> MappedColumn[UUID]:
    return mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class ResellerAccount(Base, TimestampMixin):
    __tablename__ = "reseller_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reseller_accounts_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_reseller_accounts_tenant_code"),
        UniqueConstraint(
            "tenant_id",
            "party_role_ref",
            name="uq_reseller_accounts_tenant_party_role",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="RESTRICT",
            name="fk_reseller_accounts_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "current_authority_revision_id"],
            [
                f"{SCHEMA}.reseller_authority_revisions.tenant_id",
                f"{SCHEMA}.reseller_authority_revisions.id",
            ],
            name="fk_reseller_accounts_current_authority",
            use_alter=True,
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    party_role_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    parent_account_id: Mapped[UUID | None] = mapped_column(nullable=True)
    current_authority_revision_id: Mapped[UUID | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    #: Loaded and deleted by the program, so the history sees what goes.
    members: Mapped[list[ResellerMemberBinding]] = relationship(
        cascade="all, delete-orphan"
    )
    bindings: Mapped[list[ResellerCustomerAccountBinding]] = relationship(
        "ResellerCustomerAccountBinding", cascade="all, delete-orphan"
    )
    lead_sight: Mapped[list[ResellerLeadSight]] = relationship(
        "ResellerLeadSight", cascade="all, delete-orphan"
    )


class ResellerAuthorityRevision(Base):
    __tablename__ = "reseller_authority_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_reseller_authority_revisions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "account_id",
            "version_number",
            name="uq_reseller_authority_revisions_tenant_account_version",
        ),
        UniqueConstraint(
            "tenant_id",
            "account_id",
            "evidence_ref",
            name="uq_reseller_authority_revisions_tenant_account_evidence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="CASCADE",
            name="fk_reseller_authority_revisions_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    account_id: Mapped[UUID] = mapped_column(nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    authority_codes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResellerMemberBinding(Base):
    __tablename__ = "reseller_member_bindings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_reseller_member_bindings_tenant_id_id"
        ),
        # one reseller at a time; an ended binding stays as history
        Index(
            "uq_reseller_member_bindings_tenant_ref",
            "tenant_id",
            "member_ref",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="CASCADE",
            name="fk_reseller_member_bindings_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    account_id: Mapped[UUID] = mapped_column(nullable=False)
    member_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_evidence_ref: Mapped[str | None] = mapped_column(String(255))


class ResellerCustomerAccountBinding(Base):
    __tablename__ = "reseller_customer_account_bindings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_reseller_customer_account_bindings_tenant_id_id",
        ),
        # one reseller at a time; an ended binding stays as history
        Index(
            "uq_reseller_customer_account_bindings_tenant_ref",
            "tenant_id",
            "customer_account_ref",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="CASCADE",
            name="fk_reseller_customer_account_bindings_account",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [f"{_ACCOUNTS}.tenant_id", f"{_ACCOUNTS}.id"],
            ondelete="RESTRICT",
            name="fk_reseller_customer_account_bindings_customer",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    account_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_account_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The same account as a link; empty where the reference names none here.
    customer_id: Mapped[UUID | None] = mapped_column()
    evidence_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_evidence_ref: Mapped[str | None] = mapped_column(String(255))


class RequestStatus(enum.StrEnum):
    NEW = "new"
    REVIEWING = "reviewing"
    SCHEDULED = "scheduled"
    COMPLETED = "completed"
    REJECTED = "rejected"
    #: Ended by itself: the customer moved. No step leads out of it.
    ENDED = "ended"


class RequestKind(enum.StrEnum):
    """What a reseller asks of a customer's service; staff review each."""

    NEW = "new"
    CHANGE = "change"
    PAUSE = "pause"
    END = "end"


class CoverageAnswer(enum.StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class LeadSight(enum.StrEnum):
    YES = "yes"
    NO = "no"


def _choice(values: type[enum.StrEnum]) -> Enum:
    """Kept as text in the database."""
    return Enum(
        values,
        native_enum=False,
        length=24,
        values_callable=lambda cls: [member.value for member in cls],
    )


class ResellerRequest(Base, TimestampMixin):
    """A reseller asks for a new connection. No status makes a customer, an
    order or an invoice; it is never deleted."""

    __tablename__ = "reseller_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reseller_requests_tenant_id_id"),
        UniqueConstraint("tenant_id", "number", name="uq_reseller_requests_number"),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="RESTRICT",
            name="fk_reseller_requests_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    number: Mapped[str] = numbered(
        "Number", series="reseller_request", prefix="RR", length=40
    )
    account_id: Mapped[UUID] = mapped_column(nullable=False)
    sent_by_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    customer_account_ref: Mapped[str | None] = mapped_column(String(255))
    #: The number the reseller named, when the request is for a customer.
    customer_number: Mapped[str | None] = mapped_column(String(40))
    contact_name: Mapped[str | None] = mapped_column(String(200))
    contact_phone: Mapped[str | None] = mapped_column(String(60))
    contact_email: Mapped[str | None] = mapped_column(String(320))
    address: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    reseller_note: Mapped[str | None] = mapped_column(Text)
    #: Typed by staff; the reseller sees it.
    staff_note: Mapped[str | None] = mapped_column(Text)
    reseller_answer: Mapped[str | None] = mapped_column(Text)
    ended_on: Mapped[date | None] = mapped_column(Date())
    ended_why: Mapped[str | None] = mapped_column(String(200))
    asks_for: Mapped[str] = mapped_column(
        _choice(RequestKind), nullable=False, default="new", server_default="new"
    )
    status: Mapped[str] = mapped_column(
        _choice(RequestStatus), nullable=False, default=RequestStatus.NEW
    )
    coverage: Mapped[str] = mapped_column(
        _choice(CoverageAnswer), nullable=False, default=CoverageAnswer.UNKNOWN
    )


class ResellerLeadSight(Base, TimestampMixin):
    """Whether the list in force lets a reseller see the leads they brought:
    the row other modules match on. Written only where a list is published."""

    __tablename__ = "reseller_lead_sight"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reseller_lead_sight_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_id", name="uq_reseller_lead_sight_account"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{SCHEMA}.reseller_accounts.tenant_id",
                f"{SCHEMA}.reseller_accounts.id",
            ],
            ondelete="CASCADE",
            name="fk_reseller_lead_sight_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    account_id: Mapped[UUID] = mapped_column(nullable=False)
    sees: Mapped[str] = mapped_column(_choice(LeadSight), nullable=False)


ALL_MODELS = (
    ResellerAccount,
    ResellerAuthorityRevision,
    ResellerMemberBinding,
    ResellerCustomerAccountBinding,
    ResellerRequest,
    ResellerLeadSight,
)
TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

# The account's page shows what it may do now.
table_words.say(
    ResellerAuthorityRevision,
    read=("reseller_management.account.read",),
    written_by=("dotmac_reseller_management.service:publish_authority",),
    sees=table_words.STAFF,
)

__all__ = [
    "ALL_MODELS",
    "TABLES",
    "ResellerAccount",
    "ResellerAuthorityRevision",
    "ResellerCustomerAccountBinding",
    "ResellerMemberBinding",
]

# who these name when two are put together or one is retired (party_held)
# it lets them into the reseller's portal: given again by a person, never moved
says(ResellerMemberBinding.member_ref, holds("place at a reseller", "ended_at IS NULL"))
