"""A customer's contract, the services under it and its signed versions (tenant
plane). No price or invoice is kept here: those stay with the subscription."""

from __future__ import annotations

import enum
from datetime import date, datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Base, TimestampMixin, uuid_pk
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_numbers import numbered
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dotmac_commercial_agreements.signature_models import SCHEMA, _tenant_id


class ContractStatus(enum.StrEnum):
    #: Waits for its first signature, or runs: its signed versions say which.
    OPEN = "open"
    NOTICE = "notice"
    ENDED = "ended"
    CANCELLED = "cancelled"


class NoticeBy(enum.StrEnum):
    CUSTOMER = "customer"
    COMPANY = "company"


def _held(table: str, *more: sa.schema.SchemaItem) -> tuple[object, ...]:
    return (
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id"),
        *more,
        {"schema": SCHEMA},
    )


def _of_contract(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "contract_id"],
        [f"{SCHEMA}.customer_contracts.tenant_id", f"{SCHEMA}.customer_contracts.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_contract",
    )


def _of_wording(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "wording_id"],
        [f"{SCHEMA}.contract_wordings.tenant_id", f"{SCHEMA}.contract_wordings.id"],
        name=f"fk_{table}_wording",
    )


class WordingStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    #: No longer chosen for a new contract.
    WITHDRAWN = "withdrawn"


class ContractWording(Base, TimestampMixin):
    """One version of a reusable wording. Once published its text is fixed."""

    __tablename__ = "contract_wordings"
    __table_args__ = _held(
        "contract_wordings",
        sa.UniqueConstraint(
            "tenant_id", "name", "version", name="uq_contract_wordings_version"
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    #: Given when it is published.
    version: Mapped[int | None] = mapped_column(sa.Integer())
    body: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=WordingStatus.DRAFT.value
    )


class CustomerContract(Base, TimestampMixin):
    __tablename__ = "customer_contracts"
    __table_args__ = _held("customer_contracts", _of_wording("customer_contracts"))

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    number: Mapped[str] = numbered(
        "Number", series="customer_contract", prefix="CT", length=40
    )
    customer_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    title: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    starts_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: Empty: no end; it runs until notice.
    ends_on: Mapped[date | None] = mapped_column(sa.Date())
    #: 0: ends at ``ends_on``.
    renews_months: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    notice_days: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=ContractStatus.OPEN.value
    )
    notice_on: Mapped[date | None] = mapped_column(sa.Date())
    notice_by: Mapped[str | None] = mapped_column(sa.String(16))
    #: The letter or mail the notice came by.
    notice_ref: Mapped[str | None] = mapped_column(sa.String(300))
    last_day: Mapped[date | None] = mapped_column(sa.Date())
    #: The end or last day staff were already reminded of.
    reminded_for: Mapped[date | None] = mapped_column(sa.Date())
    #: The end the customer was told of in time; only such an end renews.
    told_for: Mapped[date | None] = mapped_column(sa.Date())
    #: The wording its versions are made from; none: written by hand.
    wording_id: Mapped[UUID | None] = mapped_column(sa.Uuid())

    services: Mapped[list[ContractService]] = relationship(
        "ContractService", cascade="all, delete-orphan"
    )
    versions: Mapped[list[ContractVersion]] = relationship(
        "ContractVersion", cascade="all, delete-orphan"
    )


class ContractService(Base, TimestampMixin):
    __tablename__ = "contract_services"
    __table_args__ = _held("contract_services", _of_contract("contract_services"))

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    contract_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: A subscription, where that module is on.
    subscription_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    description: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    removed_on: Mapped[date | None] = mapped_column(sa.Date())


class ContractVersion(Base, TimestampMixin):
    """The whole text as it is to be signed, and the terms it asks for. Only the
    signature is written later."""

    __tablename__ = "contract_versions"
    __table_args__ = _held(
        "contract_versions",
        _of_contract("contract_versions"),
        _of_wording("contract_versions"),
        sa.UniqueConstraint(
            "tenant_id", "contract_id", "version", name="uq_contract_versions_number"
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    contract_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    wording: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    body: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    ends_on: Mapped[date | None] = mapped_column(sa.Date())
    renews_months: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    notice_days: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    signed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    signed_name: Mapped[str | None] = mapped_column(sa.String(200))
    #: The wording version this text was made from, and whether it was changed
    #: for this contract.
    wording_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    changed_wording: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )


CONTRACT_TABLES = (
    "customer_contracts",
    "contract_services",
    "contract_versions",
    "contract_wordings",
)


# what a merge and a retiring do with each column that may name a person
says(
    CustomerContract.customer_id,
    ignored("a signed paper keeps the name it was made in"),
)
