"""Requests to pay a customer's unused money back: who asked, to which account,
and how it was sent. How far one is, is read from its dates."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_secrets import Secret, SecretValue
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_money_flows.models import SCHEMA


def _tenant() -> Mapped[UUID]:
    return mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


def _moment() -> Mapped[datetime | None]:
    return mapped_column(sa.DateTime(timezone=True))


@audited(private=("number_secret_sealed", "bank_code", "number_end"))
class CreditPayBack(Base):
    __tablename__ = "credit_pay_backs"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_credit_pay_backs_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = _tenant()
    billing_account_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    customer_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    #: The payer on record, whose name the account is compared with.
    payer_name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    #: "payer not known" where nothing was noted on the payments.
    payer_note: Mapped[str] = mapped_column(sa.String(40), nullable=False, default="")
    amount: Mapped[Decimal] = mapped_column(
        sa.Numeric(20, 6), nullable=False, info={"amount": "asked"}
    )
    currency: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    reason: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    bank_code: Mapped[str] = mapped_column(sa.String(20), nullable=False, default="")
    number_secret_sealed: Mapped[SecretValue | None] = mapped_column(Secret())
    number_end: Mapped[str] = mapped_column(sa.String(4), nullable=False, default="")
    asked_by: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    needs_second: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    #: Who typed the account.
    account_set_by: Mapped[str | None] = mapped_column(sa.String(160))
    #: A payment it was asked from bounced while the money was on its way.
    bounced_at: Mapped[datetime | None] = _moment()
    approved_by: Mapped[str | None] = mapped_column(sa.String(160))
    approved_at: Mapped[datetime | None] = _moment()
    name_confirmed_why: Mapped[str | None] = mapped_column(sa.String(200))
    name_confirmed_by: Mapped[str | None] = mapped_column(sa.String(160))
    cancelled_at: Mapped[datetime | None] = _moment()
    cancelled_why: Mapped[str | None] = mapped_column(sa.String(200))
    sent_on: Mapped[date | None] = mapped_column(sa.Date())


class CreditPayBackLine(Base):
    """What of one payment is asked back, and billing's "asked" step for it."""

    __tablename__ = "credit_pay_back_lines"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_credit_pay_back_lines_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = _tenant()
    pay_back_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    settlement_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(
        sa.Numeric(20, 6), nullable=False, info={"copy_of": "asked_group_id"}
    )
    asked_group_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: This payment bounced while the money was on its way. What is lost is
    #: these lines added up; telling the same bounce again changes nothing.
    bounced_at: Mapped[datetime | None] = _moment()


class CreditPayBackSend(Base):
    """Each time it was sent. A reference is used once, returned or not."""

    __tablename__ = "credit_pay_back_sends"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_credit_pay_back_sends_id"),
        sa.UniqueConstraint(
            "tenant_id", "reference", name="uq_credit_pay_back_sends_reference"
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = _tenant()
    pay_back_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    attempt: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    reference: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    sent_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: The ledger account of the bank account that paid.
    paid_from: Mapped[str] = mapped_column(sa.String(240), nullable=False)
    sent_by: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    returned_why: Mapped[str | None] = mapped_column(sa.String(200))


TABLES = ("credit_pay_backs", "credit_pay_back_lines", "credit_pay_back_sends")

__all__ = ["TABLES", "CreditPayBack", "CreditPayBackLine", "CreditPayBackSend"]


# what a merge and a retiring do with each column that may name a person
says(
    CreditPayBack.customer_id,
    ignored("a customer account, which a merge never changes"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        CreditPayBack,
        "customer_id",
        reference(
            "Customer",
            why=(
                "The customer of the account when it was asked; they are told of "
                "it, and what is not sent yet is named when they leave. No "
                "database key."
            ),
        ),
    ),
    (
        CreditPayBackLine,
        "pay_back_id",
        reference(
            "Pay back", why="The pay back this line belongs to; no database key."
        ),
    ),
    (
        CreditPayBackLine,
        "settlement_id",
        reference(
            "Payment",
            why=(
                "The payment in billing that money is asked back from; no key "
                "into billing."
            ),
        ),
    ),
    (
        CreditPayBackLine,
        "asked_group_id",
        reference(
            "Asked step",
            why=(
                "Billing's posting group that asked the money back; no key into "
                "billing."
            ),
        ),
    ),
    (
        CreditPayBackSend,
        "pay_back_id",
        reference("Pay back", why="The pay back that was sent; no database key."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
