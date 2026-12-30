"""An expense claim made and approved in one application and paid in another
(D-1364). Where it is made: who pays staff claims, what finance answered, and the
list finance reads. Where it is paid: what was received, the categories matched,
and the answers the sender reads."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    amount,
    choice,
    currency,
    day,
    flag,
    kept,
    kind,
    link,
    link_outside,
    moment,
    moved_by_facts,
    none,
    reference,
    text,
)
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.party_held import holds, ignored, says
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy import ForeignKey, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_expenses.models import SCHEMA

_LIST = Use.LIST


class ClaimMoney(Record):
    """Who pays staff claims: here while ``application`` is empty. One row for a
    company, made by the first switch and kept."""

    __tablename__ = "expense_claim_money"
    __kind__ = kind(
        "expense_claim_money",
        "Who pays staff claims",
        read="expenses.claim_money.read",
        change="expenses.claim_money.change",
        lifecycle=none("changed by its two presses"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="application",
        ends=kept("when the money moved is kept"),
        no_export="one line that says who pays claims",
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_expense_claim_money_one"),
        {"schema": SCHEMA},
    )

    application: Mapped[str | None] = text("Claims are paid by", 120, uses=_LIST)
    switched_at: Mapped[datetime | None] = moment("Switched", uses=_LIST)
    switched_by: Mapped[UUID | None] = mapped_column(Uuid())


# Made by claim_sending.approved and take_answer.
class ClaimSent(Record):
    """A claim approved here to be paid elsewhere, and what finance last said.
    ``id`` is the claim's own, also for a claim only finance still has (after a
    restore here). Read, never typed."""

    __tablename__ = "expense_claim_sent"
    __kind__ = kind(
        "expense_claim_sent",
        "Claim with finance",
        plural="Claims with finance",
        read="expenses.claim_sent.read",
        change="expenses.claim_sent.change",
        lifecycle=none("follows what finance says"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("what finance said is kept"),
        no_import="only finance's answers write these",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_claim_sent_tenant_id_id"),
        {"schema": SCHEMA},
    )

    application: Mapped[str] = text("Paid by", 120, uses=_LIST)
    number: Mapped[str] = text("Claim", 80, uses=_LIST | Use.SEARCH)
    #: Only finance has it: this database lost it (restore).
    only_there: Mapped[bool] = flag("Only finance has it", False, uses=_LIST)
    answer: Mapped[str | None] = text("Finance says", 12, uses=_LIST | Use.FILTER)
    why: Mapped[str | None] = text("Why", 300, uses=_LIST)
    currency_code: Mapped[str | None] = currency("Currency", uses=_LIST)
    owed: Mapped[Decimal | None] = amount(
        "Approved there", currency="currency_code", uses=_LIST
    )
    paid: Mapped[Decimal | None] = amount("Paid", currency="currency_code", uses=_LIST)
    open_amount: Mapped[Decimal | None] = amount(
        "Open", currency="currency_code", uses=_LIST
    )
    paid_on: Mapped[date | None] = day("Paid on", uses=_LIST)
    why_lower: Mapped[str | None] = text("Why lower", 500, uses=_LIST)
    #: A person said what became of it: finance's later answers only warn.
    said_here: Mapped[bool] = flag("Said here", False, uses=_LIST)


class ClaimToPayShare(Base):
    """An approved claim as the application that pays reads it; ``id`` is the
    claim's own. No name, address or bank account: the two people are that
    application's own staff ids."""

    __tablename__ = "expense_claim_to_pay_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expense_claim_to_pay_shares_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_expense_claim_to_pay_shares_tenant",
        ),
        nullable=False,
    )
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    number: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    claimant: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    approver: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    purpose: Mapped[str] = mapped_column(sa.String(500), nullable=False)
    claim_date: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    lines: Mapped[list[Any]] = mapped_column(sa.JSON(), nullable=False)
    answered: Mapped[str | None] = mapped_column(sa.String(12), nullable=True)
    #: ``answered`` is what a person said here, not what finance answered.
    said_here: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


# ------------------------------------------------------- where claims are paid


class ReceivedState(enum.StrEnum):
    WAITING = "waiting"
    HANDED_IN = "handed_in"
    #: Said by a person after a restore: paid, so no claim of ours is made.
    PAID_BEFORE = "paid_before"
    REFUSED = "refused"


class ClaimReceived(Record):
    """A claim another application approved, to be paid here. A job makes one
    claim of our own from it and hands it in; that claim is then an ordinary one,
    except that only its approvers change it."""

    __tablename__ = "expense_claims_received"
    __kind__ = kind(
        "expense_claim_received",
        "Claim from another application",
        plural="Claims from another application",
        read="expenses.claim_received.read",
        change="expenses.claim_received.change",
        lifecycle=moved_by_facts(
            "standing",
            "a person's press, or the job that hands it in",
            start="waiting",
            moves={"waiting": ("handed_in", "paid_before", "refused")},
            movers={
                "handed_in": ("dotmac_expenses.claim_received:_make",),
                "paid_before": ("dotmac_expenses.claim_received:was_paid",),
                "refused": (
                    "dotmac_expenses.claim_received:take",
                    "dotmac_expenses.claim_received:refuse",
                ),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=True,
        title="number",
        ends=kept("what another application sent is kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_expense_claims_received_sender",
        ),
        UniqueConstraint(
            "tenant_id", "claim_id", name="uq_expense_claims_received_claim"
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    application: Mapped[str] = text("Sent by", 120, uses=_LIST | Use.FILTER)
    other_id: Mapped[str] = mapped_column(sa.String(80))
    number: Mapped[str] = text("Their number", 80, uses=_LIST | Use.SEARCH)
    #: The two people by our own staff ids, as sent.
    claimant: Mapped[str] = mapped_column(sa.String(80))
    approver: Mapped[str] = mapped_column(sa.String(80))
    claimant_party: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Claimant",
        prerequisite="party_person_catalog.v1",
        uses=_LIST | Use.FILTER,
    )
    approved_by: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Approved there by",
        prerequisite="party_person_catalog.v1",
        uses=_LIST,
    )
    #: ``approved_by`` where that approval counts as the first of two, judged
    #: when the claim was handed in and kept.
    approver_there: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Counts as the first approver",
        prerequisite="party_person_catalog.v1",
    )
    approved_at: Mapped[datetime] = moment("Approved there", uses=_LIST)
    purpose: Mapped[str] = text("Purpose", 500, uses=_LIST)
    claim_day: Mapped[date] = day("Claim day", uses=_LIST | Use.FILTER)
    currency_code: Mapped[str] = currency("Currency", uses=_LIST)
    total: Mapped[Decimal] = amount("Amount", currency="currency_code", uses=_LIST)
    lines: Mapped[list[Any]] = mapped_column(sa.JSON(), default=list)
    #: The ids of the files the list names now, and ``{their id: our file id}``
    #: of those settled ("" for one refused for good).
    files_named: Mapped[list[str]] = mapped_column(sa.JSON(), default=list)
    files_taken: Mapped[dict[str, str]] = mapped_column(sa.JSON(), default=dict)
    file_note: Mapped[str | None] = text("Receipts", 300, uses=_LIST)
    standing: Mapped[ReceivedState] = choice(
        "Standing",
        ReceivedState,
        default=ReceivedState.WAITING,
        uses=_LIST | Use.FILTER,
    )
    why: Mapped[str | None] = text("Why refused", 300, uses=_LIST)
    #: Also "Paid twice: ... is not recorded yet", which the filter finds.
    waits: Mapped[str | None] = text("Waits", 300, uses=_LIST | Use.FILTER)
    note: Mapped[str | None] = text("Note", 300, uses=_LIST)
    claim_id: Mapped[UUID | None] = link("expense_claim", "Our claim", uses=_LIST)
    #: It may have been paid before a restore: a person compares first.
    held: Mapped[bool] = flag("Compare first", False, uses=_LIST | Use.FILTER)
    after_left_ok: Mapped[bool] = flag("Days after leaving are right", False)
    #: What the sender did on its own. "refused": nothing approves or pays it.
    #: "paid": it is approved and the payment made there recorded by hand; no
    #: bank file and no advance.
    ended_there: Mapped[str | None] = text("Ended there", 8, uses=_LIST | Use.FILTER)
    #: We have answered "paid" ourselves, so hearing it back is no news.
    said_paid: Mapped[bool] = flag("Answered paid", False)
    paid_before: Mapped[Decimal | None] = amount(
        "Paid before the restore", currency="currency_code"
    )
    paid_before_on: Mapped[date | None] = day("Paid before on")
    #: After the approval: the other claims that hold one of its receipts
    #: (D-1969), while they do.
    same_receipt: Mapped[str | None] = text(
        "Same receipt", 300, uses=_LIST | Use.FILTER
    )
    #: ``{claim:sha256: ""}`` of what was told, so nothing is told twice.
    same_receipt_seen: Mapped[dict[str, str] | None] = mapped_column(
        sa.JSON(none_as_null=True)
    )
    #: ``{claim:sha256: who, the day, why}``: said to be another expense.
    receipts_apart: Mapped[dict[str, str] | None] = mapped_column(
        sa.JSON(none_as_null=True)
    )


class ClaimCategoryMatch(Record):
    """What a category of another application is here. Several of theirs may be
    one of ours, which the integrator's one-to-one map can't say."""

    __tablename__ = "expense_claim_category_matches"
    __kind__ = kind(
        "expense_claim_category_match",
        "Category from another application",
        plural="Categories from another application",
        read="expenses.claim_category_match.read",
        change="expenses.claim_category_match.change",
        lifecycle=none("one press says which category it is"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="other_name",
        ends=kept("asked once and kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_expense_claim_category_matches_theirs",
        ),
        {"schema": SCHEMA},
    )

    application: Mapped[str] = text("From", 120, uses=_LIST | Use.FILTER)
    other_id: Mapped[str] = mapped_column(sa.String(80))
    other_name: Mapped[str] = text("Their category", 160, uses=_LIST | Use.SEARCH)
    category_id: Mapped[UUID | None] = link(
        "expense_category", "Our category", uses=_LIST
    )


def _own_table(name: str) -> tuple[Any, ...]:
    return (
        UniqueConstraint("tenant_id", "id", name=f"uq_{name}_id"),
        {"schema": SCHEMA},
    )


def _tenant(name: str) -> Any:
    return mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE", name=f"fk_{name}_tenant"),
        nullable=False,
    )


class ClaimReceiving(Base):
    """This database's restore mark when claims were first received, one row."""

    __tablename__ = "expense_claim_receiving"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_expense_claim_receiving_one"),
        *_own_table("expense_claim_receiving"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant("expense_claim_receiving")
    mark: Mapped[str] = mapped_column(sa.String(128), nullable=False)
    #: Claims approved there before this may have been paid before a restore.
    since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class ClaimAnswerShare(Base):
    """What the sender of a claim reads of it; ``id`` is the received claim's."""

    __tablename__ = "expense_claim_answer_shares"
    __table_args__ = _own_table("expense_claim_answer_shares")

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant("expense_claim_answer_shares")
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    claim: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    why: Mapped[str | None] = mapped_column(sa.String(300))
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    owed: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    paid: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    open_amount: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    paid_on: Mapped[date | None] = mapped_column(sa.Date())
    why_lower: Mapped[str | None] = mapped_column(sa.String(500))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


# What another application reads of a claim, the answer to one, and the mark
# under which claims are received. Rewritten from what is done here; a row is
# never removed.
table_words.say(
    ClaimToPayShare,
    read=("expenses.claim_to_pay.share",),
    written_by=(
        "dotmac_expenses.claim_sending:approved",
        "dotmac_expenses.claim_sending:take_answer",
        "dotmac_expenses.claim_sending:_answered",
    ),
    sees="only the application it was sent to",
)
table_words.say(
    ClaimAnswerShare,
    read=("expenses.claim_answer.share",),
    written_by=("dotmac_expenses.claim_received:answer_one",),
    sees="only the application that sent the claim",
)
table_words.say(
    ClaimReceiving,
    written_by=("dotmac_expenses.claim_received:_watch",),
    shown=False,
)
never_deleted("expense_claim_to_pay_shares", "what was sent for payment is kept")
never_deleted("expense_claim_answer_shares", "what was answered is kept")
never_deleted("expense_claim_receiving", "the mark that shows a restore is kept")

says(ClaimReceived.claimant_party, holds("claim waiting", "standing = 'waiting'"))
says(ClaimReceived.approved_by, holds("claim waiting", "standing = 'waiting'"))
says(ClaimReceived.approver_there, holds("claim waiting", "standing = 'waiting'"))
# our own staff id, as it was sent between the two applications
says(ClaimToPayShare.claimant, ignored("as it was sent for payment"))
says(ClaimReceived.claimant, ignored("as it was sent; the claimant's record holds"))

TABLES: tuple[str, ...] = (
    "expense_claim_money",
    "expense_claim_sent",
    "expense_claim_to_pay_shares",
    "expense_claim_category_matches",
    "expense_claim_receiving",
    "expense_claims_received",
    "expense_claim_answer_shares",
)

__all__ = [
    "TABLES",
    "ClaimAnswerShare",
    "ClaimCategoryMatch",
    "ClaimMoney",
    "ClaimReceived",
    "ClaimReceiving",
    "ClaimSent",
    "ClaimToPayShare",
    "ReceivedState",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ClaimMoney,
        "switched_by",
        reference(
            "Switched by",
            why=(
                "Who last switched where the money of claims leaves from, over "
                "or back."
            ),
        ),
    ),
    (
        ClaimReceived,
        "installation_id",
        reference(
            "Sent from",
            why=(
                "The connected application that sent the claim; only its files are "
                "taken for it."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
