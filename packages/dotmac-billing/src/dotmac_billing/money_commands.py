"""Every change to billing's money, as commands on the one money road.

A command that changes an account's money names the billing account as its root:
it is locked first, and no other change to that account works on figures this one
is changing. The work itself is the owner's function, which also knows a repeat.

What a command posts is booked in the same save, one entry for each posting
group, from the posting consequence that function already wrote. Without
accounting the consequences are billing's kept orders (`kept_orders`).

Company (tenant) plane only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

from dotmac_kernel.audit_record import running_job, signed_in_person
from dotmac_kernel.booking import (
    Booking,
    Entry,
    KeptOrder,
    LedgerRefusal,
    Line,
    bound_ledger,
    keeps_own,
    rewords,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Because, Command, Locked, Move, NoRoot
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
from dotmac_kernel.models import BookingOrderSent, Tenant
from dotmac_kernel.money import Money
from dotmac_posting_contracts import ASSET_SALE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import (
    account_closing,
    account_gift,
    account_holder,
    earmarks,
    goodwill_holds,
    holds,
    models,
    money_back,
    passing,
    pay_back,
    payment_banks,
    payout_bookings,
    provider_losses,
    service,
    withholding_release,
    write_off,
)
from dotmac_billing.account_terms import (
    RecordAccountTermsV1,
    RecordDefaultTermsV1,
    record_account_terms,
    record_default_terms,
)
from dotmac_billing.by_hand import IssueByHand, issue_by_hand
from dotmac_billing.commands import (
    ActorPermissionReader,
    CreateDraftDocument,
    IssueDocument,
    NumberingProvider,
    ReleaseWithholdingComponent,
    ReverseNonCashCreditApplication,
    ReversePostingGroupCommand,
)
from dotmac_billing.contracts import (
    AcceptSettlementV1,
    ObligationSourceRegistry,
)
from dotmac_billing.declared import core as module
from dotmac_billing.earmark_authority import (
    CorrectSettlementEarmarkV1,
    EarmarkCorrectionVerifier,
    ReleaseEarmarkV1,
)
from dotmac_billing.earmark_contracts import EarmarkSettlementV1
from dotmac_billing.earmarks import claim_on, targets_of_claim
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.paid_twice import refuse_paid_twice, refuse_reference_in
from dotmac_billing.payment_banks import NameBank
from dotmac_billing.payout_bookings import BookPayout, UnbookPayout
from dotmac_billing.provider_losses import BookProviderLoss, TakeBackProviderLoss
from dotmac_billing.vat_sent import named_taxes


@dataclass(frozen=True, slots=True)
class OpenAccount:
    external_account_ref: str
    currency: str
    minor_units: int
    customer_id: UUID | None = None
    holder_name: str | None = None
    holder_address: str | None = None


@dataclass(frozen=True, slots=True)
class VoidDocument:
    document_id: UUID
    actor_ref: str
    occurred_at: datetime
    source_ref: str
    #: Every period of the invoice was answered "bill it again".
    billed_again: bool = False


@dataclass(frozen=True, slots=True)
class GiveCustomer:
    billing_account_id: UUID
    customer_id: UUID
    reason: str
    #: Whether the customer also sees what was on the account before.
    sees_earlier: bool = False
    #: The person who gave it.
    by: UUID | None = None


@dataclass(frozen=True, slots=True)
class ChangeGift:
    """Narrow what the customer sees of a given account, or take them off it."""

    billing_account_id: UUID
    reason: str
    by: UUID | None = None


@dataclass(frozen=True, slots=True)
class CorrectHolder:
    billing_account_id: UUID
    holder_name: str
    holder_address: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class CloseAccount:
    billing_account_id: UUID
    day: date
    reason: str


@dataclass(frozen=True, slots=True)
class ReopenAccount:
    billing_account_id: UUID
    reason: str


@dataclass(frozen=True, slots=True)
class ClaimWithholding:
    """The claim for what the customer elected to withhold on one invoice,
    without a certificate yet. The figures are the invoice's."""

    billing_account_id: UUID
    document_id: UUID
    occurred_at: datetime
    source_ref: str
    actor_ref: str


@dataclass(frozen=True, slots=True)
class CreditInvoice:
    invoice_id: UUID
    total: Money
    occurred_at: datetime
    source_ref: str
    reason: str
    actor_ref: str
    #: One line of the invoice; none: the invoice as a whole.
    line_id: UUID | None = None
    ticket_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class WriteOffInvoice:
    invoice_id: UUID
    occurred_at: datetime
    source_ref: str
    reason: str
    actor_ref: str


@dataclass(frozen=True, slots=True)
class TakeBackWriteOff:
    grant_id: UUID
    occurred_at: datetime
    source_ref: str
    reason: str
    actor_ref: str


@dataclass(frozen=True, slots=True)
class GiveMoneyBack:
    settlement_id: UUID
    amount: Money
    occurred_at: datetime
    source_ref: str
    reason: str
    actor_ref: str
    divided: Mapping[UUID, Money] | None = None
    #: A payment that bounced or the provider took back.
    never_came_in: bool = False
    #: (system, kind, id) of the order whose own money goes back.
    of_order: tuple[str, str, str] | None = None
    #: Only money no invoice uses; nothing is taken back from an invoice.
    unused_only: bool = False
    #: The money left the provider's hands already: "bank_took" (a bounce) or
    #: "gave_back".
    already_gone: str = ""
    #: The ids of the earlier entries of this payment the person saw.
    beside: tuple[UUID, ...] = ()
    #: The person's tick: what is taken although paid back already is our loss.
    our_loss: bool = False
    #: The payment provider's return this is, where the caller knows one: a loss
    #: is booked once for it, here or by ``billing.provider_loss.book``.
    movement_id: UUID | None = None
    #: Left out of the request's fingerprint while at their default, so a key
    #: kept before these fields existed still answers the same.
    at_default_left_out: ClassVar[tuple[str, ...]] = (
        "already_gone",
        "beside",
        "our_loss",
        "movement_id",
    )


@dataclass(frozen=True, slots=True)
class BillingPorts:
    """What the application supplies; a command that needs one it lacks fails."""

    numbering: NumberingProvider | None = None
    obligation_sources: ObligationSourceRegistry | None = None
    #: The confirmation evidence a payment is accepted on.
    confirmation_evidence: frozenset[str] = frozenset()
    #: Says whether a person may release expected withholding.
    permissions: ActorPermissionReader | None = None
    #: Verifies a change to money that is set aside.
    earmark_verifier: EarmarkCorrectionVerifier | None = None


@dataclass(frozen=True, slots=True)
class PassOnEarmarkV1:
    """Free money that is set aside for one thing only, so that it pays what
    that thing asks. Only its owner can say when: the verifier it installs."""

    scope: TenantScope
    earmark_id: UUID
    amount: Money
    source_system: str
    source_kind: str
    source_fact_id: str
    source_ref: str
    occurred_at: datetime


_NOT_MONEY_OF_AN_ACCOUNT = {
    "billing_accounts",
    "billing_account_terms_versions",
    "billing_terms_defaults_versions",
    # what approval was asked for: no amount (manifest, ASK_TABLES)
    "document_approval_asks",
    # whose an account was: written by the holder commands only (D-902)
    "account_gifts",
    # a provider's payout is of no account; only its own two commands write it
    "payout_bookings",
    # our own loss at a provider is of no account either
    "provider_losses",
    # which account an invoice is paid into: a person's choice, no money
    "invoice_payment_choices",
}
#: Every company table a change to an account's money may write.
MONEY_MODELS: tuple[type, ...] = tuple(
    sorted(
        (
            mapper.class_
            for mapper in models.BillingAccount.registry.mappers
            if mapper.local_table.schema == models.SCHEMA
            and mapper.local_table.name in module.tables
            and mapper.local_table.name not in _NOT_MONEY_OF_AN_ACCOUNT
        ),
        key=lambda model: model.__name__,
    )
)


def _one(db: Session, model: Any, tenant_id: UUID, record_id: UUID) -> Any:
    found = db.scalars(
        select(model).where(model.tenant_id == tenant_id, model.id == record_id)
    ).one_or_none()
    if found is None:
        raise NotFoundError("The record is not there.")
    return found


def _account(account_id: UUID) -> dict[type, list[UUID]]:
    return {models.BillingAccount: [account_id]}


def _bounced(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
    """A payment that did not come in: what it paid for others is locked with the
    payer's account, in the order of their ids, ahead of the account itself."""
    passing.lock_for_bounce(db, TenantScope(tenant_id), value.settlement_id)
    return _by(models.ConfirmedSettlement, "settlement_id")(db, tenant_id, value)


def _given_back(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
    if value.never_came_in or value.already_gone:
        return _bounced(db, tenant_id, value)
    return _by(models.ConfirmedSettlement, "settlement_id")(db, tenant_id, value)


def _reversed(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
    """What a reversal may record again touches the accounts a bounce does."""
    record = _one(db, models.PostingGroup, tenant_id, value.posting_group_id)
    scope = TenantScope(tenant_id)
    settlement_id = money_back.settlement_of(db, scope, record.id)
    if settlement_id is not None:
        passing.lock_for_bounce(db, scope, settlement_id)
    return _account(record.billing_account_id)


def _by(model: Any, attribute: str) -> Callable[..., Mapping[type, list[UUID]]]:
    """The account of the record the input names."""

    def find(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
        record = _one(db, model, tenant_id, getattr(value, attribute))
        return _account(record.billing_account_id)

    return find


def _named(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
    return _account(value.billing_account_id)


def _nothing(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, list[UUID]]:
    return {}


# ── Booking what was posted ──────────────────────────────────────────────────


def _name_bank(locked: Locked, value: NameBank, now: datetime) -> list[Any]:
    """Naming a bank where none is named goes with recording payments; moving
    money that is booked to one also asks the right to take a payment back."""
    db, tenant_id = locked.session(), locked.tenant_id
    if payment_banks.changes_a_bank(db, tenant_id, value) and not _person_may(
        db, tenant_id, "billing.payment.bounce"
    ):
        raise ForbiddenError(
            "changing a payment's bank also asks the right to take a payment back"
        )
    payment_banks.refuse_naming_booked_from_line(db, tenant_id, value)
    return [payment_banks.name_bank(db, TenantScope(tenant_id), value)]


def _posted(locked: Locked, value: Any, record: Any) -> list[Any]:
    return [group for group, _ in locked.session().info.get(service.POSTED, ())]


def entry_of(
    said: Mapping[str, Any], day: date, sale_account: UUID | None = None
) -> Entry | None:
    """A posting consequence as role lines, on the day kept with it; None when
    it moves nothing. An asset sale's line books to ``sale_account`` where the
    application has it; without one it stays the role, for a ledger elsewhere."""
    if not said["lines"]:
        return None
    unit = Decimal(1).scaleb(-said["minor_units"])
    return Entry(
        day=day,
        currency=said["currency"],
        lines=tuple(_line_of(line, unit, sale_account) for line in said["lines"]),
    )


def _line_of(said: Mapping[str, Any], unit: Decimal, sale_account: UUID | None) -> Line:
    debit = max(said["amount"], 0) * unit
    credit = max(-said["amount"], 0) * unit
    if said["role"] == ASSET_SALE and sale_account is not None:
        return Line(account_id=sale_account, debit=debit, credit=credit)
    return Line(
        role=said["role"],
        keys=tuple((name, value) for name, value in said["keys"]),
        debit=debit,
        credit=credit,
    )


def split_settled(entry: Entry, parts: Mapping[UUID, Decimal]) -> Entry:
    """The receivable line said once per invoice it pays off, so the ledger can
    compare that invoice's rate. ``parts``: the booking of each invoice (its
    posting group) and how much the receivable falls for it. Left as it is
    unless the parts are the whole line."""
    receivable = [line for line in entry.lines if line.role == "receivable"]
    if len(receivable) != 1 or not parts:
        return entry
    line = receivable[0]
    fall = line.credit - line.debit
    if sum(parts.values(), Decimal(0)) != fall or any(
        (amount > 0) != (fall > 0) for amount in parts.values()
    ):
        return entry
    said = tuple(
        replace(
            line,
            debit=max(-amount, Decimal(0)),
            credit=max(amount, Decimal(0)),
            settles=("billing", "posting", booked),
        )
        for booked, amount in sorted(parts.items(), key=lambda p: str(p[0]))
    )
    others = tuple(item for item in entry.lines if item is not line)
    return replace(entry, lines=(*others, *said))


def _paid_off(db: Session, tenant_id: UUID, group_id: UUID) -> dict[UUID, Decimal]:
    """By the booking of each invoice, what a posting takes off what it owes:
    money put on it or taken back off it, or a credit note."""
    group = _one(db, models.PostingGroup, tenant_id, group_id)
    of_invoice: dict[UUID, Decimal] = {}
    allocation = models.AllocationEffect
    for document_id, amount in db.execute(
        select(allocation.document_id, allocation.amount_delta).where(
            allocation.tenant_id == tenant_id,
            allocation.posting_group_id == group_id,
            allocation.document_id.is_not(None),
        )
    ):
        of_invoice[document_id] = of_invoice.get(document_id, Decimal(0)) + amount
    if group.group_kind == "credit_note_issued":
        note = _one(
            db,
            models.BillingDocument,
            tenant_id,
            UUID(group.source_ref.split(":")[1]),
        )
        if note.credits_document_id is not None:
            of_invoice[note.credits_document_id] = note.grand_total
    found: dict[UUID, Decimal] = {}
    for invoice_id, amount in of_invoice.items():
        booked = db.scalar(
            select(models.PostingGroup.id).where(
                models.PostingGroup.tenant_id == tenant_id,
                models.PostingGroup.source_ref == f"document:{invoice_id}:issue",
                models.PostingGroup.group_kind == "invoice_issued",
            )
        )
        if booked is None:
            return {}  # not all of it is booked here by that name
        if amount:
            found[booked] = amount
    return found


def _with_settles(
    db: Session, tenant_id: UUID, group_id: UUID, entry: Entry | None
) -> Entry | None:
    """A foreign entry says which invoices it pays off."""
    if entry is None or entry.currency == company_currency(db, tenant_id):
        return entry
    return split_settled(entry, _paid_off(db, tenant_id, group_id))


def _day_of(db: Session, tenant_id: UUID, posting_group_id: UUID) -> date:
    row = models.PostingConsequence
    kept = db.execute(
        select(row.booking_day, row.payload).where(
            row.tenant_id == tenant_id, row.posting_group_id == posting_group_id
        )
    ).first()
    assert kept is not None
    return _kept_day(db, tenant_id, kept.booking_day, kept.payload)


def _kept_day(
    db: Session, tenant_id: UUID, day: date | None, said: Mapping[str, Any]
) -> date:
    """The day kept with a consequence; a row from before it was kept is booked
    on the company's day of its posting."""
    if day is not None:
        return day
    return company_day(db, tenant_id, datetime.fromisoformat(said["occurred_at"]))


def _entry(locked: Locked, value: Any, group: Any) -> Entry | None:
    """The consequence the owner wrote for ``group``."""
    for posted, said in locked.session().info.get(service.POSTED, ()):
        if posted.id == group.id and said is not None:
            db, tenant_id = locked.session(), locked.tenant_id
            row = models.PostingConsequence
            named = db.scalar(
                select(row.asset_sale_account_id).where(
                    row.tenant_id == tenant_id, row.posting_group_id == group.id
                )
            )
            entry = named_taxes(
                db, tenant_id, entry_of(said, _day_of(db, tenant_id, group.id), named)
            )
            if entry is not None and any(
                other.group_kind == "invoice_issued"
                for other, _ in locked.session().info.get(service.POSTED, ())
            ):
                # a sale is not refused for its date: its whole save posts later
                entry = replace(entry, may_post_later=True)
            entry = _with_settles(db, tenant_id, group.id, entry)
            if entry is not None and _stands(db, tenant_id, group.id)[0] == "opening":
                return replace(entry, takes_back_opening=True)
            return entry
    return None


def _books(*, may_wait: bool = False) -> tuple[Booking, ...]:
    """One booking for each posting group. ``may_wait``: the fact has already
    happened outside, so it is saved and stays visible as not booked."""
    return (Booking("posting", _entry, may_wait=may_wait, of=_posted),)


# ── Without accounting ───────────────────────────────────────────────────────


def _said(entry: Entry) -> dict[str, Any]:
    """The text form of the kernel's kept orders (`booking._as_said`)."""

    def number(value: Decimal) -> str:
        return format(value.normalize(), "f")

    return {
        "day": entry.day.isoformat(),
        "currency": entry.currency,
        "rate": None,
        "lines": sorted(
            [
                f"role:{line.role}",
                number(line.debit),
                number(line.credit),
                [],
                sorted([name, value] for name, value in line.keys),
                *([] if line.settles is None else [[str(x) for x in line.settles]]),
            ]
            for line in entry.lines
        ),
    }


def _booked_here(db: Session, tenant_id: UUID, posting_group_id: UUID) -> bool:
    """Whether this application's ledger already holds the entry."""
    try:
        ledger = bound_ledger()
    except LedgerRefusal:
        return False  # no ledger: nothing is booked here
    number = ledger.booked(
        db,
        tenant_id=tenant_id,
        owner="billing",
        kind="posting",
        document_id=posting_group_id,
    )
    return number is not None


def _taken_back(db: Session, tenant_id: UUID, group_id: UUID) -> UUID | None:
    """The posting a posting takes back: what it reverses, or for a credit note
    the invoice it credits."""
    group = _one(db, models.PostingGroup, tenant_id, group_id)
    if group.reverses_group_id is not None:
        return group.reverses_group_id
    if group.group_kind != "credit_note_issued":
        return None
    note = _one(
        db,
        models.BillingDocument,
        tenant_id,
        UUID(group.source_ref.split(":")[1]),
    )
    if note.credits_document_id is None:
        return None
    return db.scalar(
        select(models.PostingGroup.id).where(
            models.PostingGroup.tenant_id == tenant_id,
            models.PostingGroup.source_ref
            == f"document:{note.credits_document_id}:issue",
            models.PostingGroup.group_kind == "invoice_issued",
        )
    )


def _stands(
    db: Session, tenant_id: UUID, group_id: UUID
) -> tuple[str, tuple[UUID, ...]]:
    """Where what a posting takes back stands, however many steps back (a credit
    note taken back takes back what its invoice does): "books" (an entry here),
    "opening" (left to the opening balance) or "" (neither, so far); and the ids
    those postings are kept under. It goes the same way, never into a total."""
    row = models.PostingConsequence
    mark = BookingOrderSent
    kept_under: list[UUID] = []
    seen = {group_id}
    target = _taken_back(db, tenant_id, group_id)
    while target is not None and target not in seen:
        seen.add(target)
        consequences = db.scalars(
            select(row.id).where(
                row.tenant_id == tenant_id, row.posting_group_id == target
            )
        ).all()
        kept_under.extend(consequences)
        parts = set(
            db.scalars(
                select(mark.part).where(
                    mark.tenant_id == tenant_id,
                    mark.owner == "billing",
                    mark.part.in_(("here", "open")),
                    mark.order_id.in_([target, *consequences]),
                )
            )
        )
        if "here" in parts or _booked_here(db, tenant_id, target):
            return "books", tuple(kept_under)
        if parts:
            return "opening", tuple(kept_under)
        target = _taken_back(db, tenant_id, target)
    return "", tuple(kept_under)


def _part_of_a_sale(db: Session, tenant_id: UUID, group_id: UUID, entry: Entry) -> bool:
    """The issue of an invoice, or money put on one issued the same day: it
    posts as the sale does where the month is closed."""
    if _one(db, models.PostingGroup, tenant_id, group_id).group_kind == (
        "invoice_issued"
    ):
        return True
    return any(
        line.settles is not None
        and line.settles[1] == "posting"
        and _day_of(db, tenant_id, line.settles[2]) == entry.day
        for line in entry.lines
    )


def kept_orders(db: Session, tenant_id: UUID, sent: Any) -> list[KeptOrder]:
    """Billing's consequences that post, were never booked here and have not
    been sent."""
    row = models.PostingConsequence
    mark = BookingOrderSent
    # said by the ledger as it books: it holds when the ledger can't be asked
    booked = select(mark.order_id).where(
        mark.tenant_id == tenant_id, mark.owner == "billing", mark.part == "here"
    )
    rows = db.scalars(
        select(row)
        .where(
            row.tenant_id == tenant_id,
            row.disposition == "post",
            row.id.not_in(sent),
            row.posting_group_id.not_in(booked),
        )
        .order_by(row.id)
    )
    found = []
    for consequence in rows:
        if _booked_here(db, tenant_id, consequence.posting_group_id):
            continue
        entry = entry_of(
            consequence.payload,
            _kept_day(db, tenant_id, consequence.booking_day, consequence.payload),
            consequence.asset_sale_account_id,
        )
        entry = named_taxes(db, tenant_id, entry)
        entry = _with_settles(db, tenant_id, consequence.posting_group_id, entry)
        if entry is not None:
            stands, kept_under = _stands(db, tenant_id, consequence.posting_group_id)
            found.append(
                KeptOrder(
                    "billing",
                    consequence.id,
                    "posting",
                    consequence.posting_group_id,
                    _said(entry),
                    here=bool(stands),
                    opening=stands == "opening",
                    takes_back=kept_under,
                    may_post_later=_part_of_a_sale(
                        db, tenant_id, consequence.posting_group_id, entry
                    ),
                    entered_at=consequence.created_at,
                )
            )
    return found


def _all_kept(db: Session, tenant_id: UUID, sent: Any) -> list[KeptOrder]:
    return [
        *kept_orders(db, tenant_id, sent),
        *payout_bookings.kept(db, tenant_id, sent),
        *provider_losses.kept(db, tenant_id, sent),
        *payment_banks.kept(db, tenant_id, sent),
    ]


def _ended(db: Session, tenant_id: UUID) -> list[KeptOrder]:
    """A posting is taken back by a posting of its own; these two are not."""
    return [
        *payout_bookings.ended(db, tenant_id),
        *provider_losses.ended(db, tenant_id),
    ]


keeps_own("billing", _all_kept, _ended)


def _worded_again(db: Session, tenant_id: UUID, entry: Entry) -> Entry:
    """A refused entry, kept while tax was off, names its tax by id (D-1465)."""
    return named_taxes(db, tenant_id, entry) or entry


rewords("billing", _worded_again)


# ── The commands ─────────────────────────────────────────────────────────────


def _person_may(db: Session, tenant_id: UUID, code: str) -> bool:
    """The signed-in person holds the right. A job never does: what only a
    person may do is not done through another command."""
    person: Any = signed_in_person(db)
    tenant = db.get(Tenant, tenant_id)
    if running_job() is not None or person is None or tenant is None:
        return False
    return authorize_party(db, tenant=tenant, party=person, code=code)


def _stamp(row: Any) -> tuple[str | None, datetime | None]:
    return None, getattr(row, "created_at", None)


def _credit_follows(locked: Locked, value: Any, because: Because) -> bool:
    """The invoice was paid with money set aside by that module, and no more
    than that is credited."""
    db, scope = locked.session(), TenantScope(locked.tenant_id)
    paid = Decimal(0)
    for row, left in money_back._paying(db, scope, document_id=value.invoice_id):
        claim_id = claim_on(db, scope, row.settlement_id)
        if claim_id is None:
            continue
        targets = targets_of_claim(db, scope, claim_id)
        if targets and all(t.source_system == because.module for t in targets):
            paid += left
    return value.total.amount <= paid


def _pay_back_follows(locked: Locked, value: Any, because: Because) -> bool:
    """Only the money of that module's own order, all of it set aside for it."""
    order = value.of_order
    if order is None or order[0] != because.module:
        return False
    db, scope = locked.session(), TenantScope(locked.tenant_id)
    found = db.scalar(
        select(models.ConfirmedSettlement.billing_account_id).where(
            models.ConfirmedSettlement.tenant_id == scope.tenant_id,
            models.ConfirmedSettlement.id == value.settlement_id,
        )
    )
    claim_id = claim_on(db, scope, value.settlement_id)
    return (
        found == value.billing_account_id
        and claim_id is not None
        and money_back._all_for(db, scope, claim_id, order)
    )


def _command(
    name: str,
    *,
    record: type,
    find: Callable[..., Mapping[type, Any]],
    do: Callable[[Session, TenantScope, Any], Any],
    writes: tuple[type, ...] = MONEY_MODELS,
    books: tuple[Booking, ...] = (),
    no_root: NoRoot | None = None,
    needs_reason: bool = False,
    person_only: bool = False,
    consequence: Callable[[Locked, Any, Because], bool] | None = None,
) -> Command:
    def rule(locked: Locked, value: Any, now: datetime) -> list[Any]:
        scope = TenantScope(locked.tenant_id)
        db = locked.session()
        db.info[service.POSTED] = []
        db.info[service.DOCUMENT_DATE] = getattr(value, "reference_date", None)
        try:
            return [do(db, scope, value)]
        finally:
            del db.info[service.DOCUMENT_DATE]

    return Command(
        name=name,
        module=module,
        permission=name,
        action=name,
        record=record,
        find=find,
        rule=rule,
        writes=writes,
        stamp=_stamp,
        owner_repeats=True,
        more_bookings=books,
        root=models.BillingAccount if no_root is None else None,
        no_root=no_root,
        needs_reason=needs_reason,
        person_only=person_only,
        consequence=consequence,
    )


def billing_commands(ports: BillingPorts) -> dict[str, Command]:
    """All of billing's commands, by name, for the application's ``ports``."""

    def need(value: Any, what: str) -> Any:
        if value is None:
            raise BillingRuleViolation("port_missing", f"{what} is not installed")
        return value

    def numbering() -> Any:
        return need(ports.numbering, "numbering")

    def open_account(db: Session, scope: TenantScope, value: OpenAccount) -> Any:
        # an account is someone's: a customer's, or under a name of its own
        if (value.customer_id is None) == (value.holder_name is None):
            raise BillingRuleViolation(
                "account_owner", "a customer or a name, one of the two"
            )
        return service.create_billing_account(
            db,
            scope=scope,
            external_account_ref=value.external_account_ref,
            currency=value.currency,
            minor_units=value.minor_units,
            customer_id=value.customer_id,
            holder_name=value.holder_name,
            holder_address=value.holder_address,
        )

    def terms(db: Session, scope: TenantScope, value: RecordAccountTermsV1) -> Any:
        said = record_account_terms(db, command=value)
        return _one(db, models.BillingAccountTermsVersion, scope.tenant_id, said.id)

    def draft(db: Session, scope: TenantScope, value: Any) -> Any:
        if isinstance(value, CreateDraftDocument):
            return service.create_draft_document(db, scope=scope, command=value)
        return service.create_multi_line_draft_document(db, scope=scope, command=value)

    def hold(db: Session, scope: TenantScope, value: EarmarkSettlementV1) -> Any:
        held = earmarks.earmark_settlement(db, scope=scope, command=value)
        return _one(db, models.SettlementEarmark, scope.tenant_id, held.earmark_id)

    def release(db: Session, scope: TenantScope, value: Any) -> Any:
        done = earmarks.correct_settlement_earmark(
            db,
            scope=scope,
            command=CorrectSettlementEarmarkV1(scope, (value.earmark_id,), value),
            verifier=need(ports.earmark_verifier, "the earmark verifier"),
        )
        return _one(db, models.SettlementEarmarkEffect, scope.tenant_id, done)

    def pass_on(db: Session, scope: TenantScope, value: Any) -> Any:
        named = (value.source_system, value.source_kind, value.source_fact_id)
        targets = earmarks.targets_of_claim(db, scope, value.earmark_id)
        if not targets or any(
            (t.source_system, t.source_kind, t.source_fact_id) != named for t in targets
        ):
            raise BillingRuleViolation(
                "earmark_target_mismatch", "this money is set aside for something else"
            )
        freed = ReleaseEarmarkV1(
            scope, value.earmark_id, value.amount, value.source_ref, value.occurred_at
        )
        return release(db, scope, freed)

    def tax_record(db: Session, scope: TenantScope, value: Any) -> Any:
        if not isinstance(value, ClaimWithholding):
            return service.accept_withholding_discharge(db, scope=scope, command=value)
        claims = service.claim_expected_withholding(
            db,
            scope=scope,
            document_id=value.document_id,
            actor_ref=value.actor_ref,
            occurred_at=value.occurred_at,
        )
        if not claims:
            raise BillingRuleViolation(
                "nothing_to_claim", "no withholding is waiting on this invoice"
            )
        return claims[0]

    def tax_release(db: Session, scope: TenantScope, value: Any) -> Any:
        change = (
            withholding_release.release_withholding_component
            if isinstance(value, ReleaseWithholdingComponent)
            else withholding_release.reverse_withholding_release
        )
        done = change(
            db,
            scope=scope,
            command=value,
            permissions=need(ports.permissions, "the permission reader"),
        )
        return _one(db, models.WithholdingRelease, scope.tenant_id, done.release_id)

    def find_new_draft(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, Any]:
        if isinstance(value, CreateDraftDocument):
            obligation = _one(
                db, models.RatedObligation, tenant_id, value.obligation_id
            )
            return _account(obligation.billing_account_id)
        return _account(value.billing_account_id)

    def find_release(db: Session, tenant_id: UUID, value: Any) -> Mapping[type, Any]:
        earmark = _one(db, models.SettlementEarmark, tenant_id, value.earmark_id)
        return _account(earmark.billing_account_id)

    def find_tax_release(
        db: Session, tenant_id: UUID, value: Any
    ) -> Mapping[type, Any]:
        if isinstance(value, ReleaseWithholdingComponent):
            return _account(value.billing_account_id)
        done = _one(db, models.WithholdingRelease, tenant_id, value.release_id)
        return _account(done.billing_account_id)

    def default_terms(
        db: Session, scope: TenantScope, value: RecordDefaultTermsV1
    ) -> Any:
        said = record_default_terms(db, command=value)
        return _one(db, models.BillingTermsDefaultsVersion, scope.tenant_id, said.id)

    def issue(db: Session, scope: TenantScope, value: Any) -> Any:
        if isinstance(value, IssueByHand):
            return issue_by_hand(db, scope=scope, value=value, numbering=numbering())
        issued = service.issue_rated_invoice(
            db,
            scope=scope,
            command=value,
            obligation_sources=need(ports.obligation_sources, "the charge sources"),
            numbering=numbering(),
        )
        return _one(db, models.BillingDocument, scope.tenant_id, issued.invoice_id)

    def post(db: Session, scope: TenantScope, value: IssueDocument) -> Any:
        return service.issue_document(
            db, scope=scope, command=value, numbering=numbering()
        )

    def void(db: Session, scope: TenantScope, value: VoidDocument) -> Any:
        return money_back.void_invoice(
            db,
            scope=scope,
            document_id=value.document_id,
            actor_ref=value.actor_ref,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            verifier=ports.earmark_verifier,
            billed_again=value.billed_again,
        )

    def credit(db: Session, scope: TenantScope, value: CreditInvoice) -> Any:
        note = money_back.credit_invoice(
            db,
            scope=scope,
            invoice_id=value.invoice_id,
            total=value.total,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            reason=value.reason,
            actor_ref=value.actor_ref,
            numbering=numbering(),
            verifier=ports.earmark_verifier,
            line_id=value.line_id,
            ticket_id=value.ticket_id,
        )
        return _one(db, models.BillingDocument, scope.tenant_id, note)

    def write_off_invoice(
        db: Session, scope: TenantScope, value: WriteOffInvoice
    ) -> Any:
        grant = write_off.write_off(
            db,
            scope=scope,
            invoice_id=value.invoice_id,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            actor_ref=value.actor_ref,
        )
        return _one(db, models.NonCashCreditGrant, scope.tenant_id, grant)

    def take_back_write_off(
        db: Session, scope: TenantScope, value: TakeBackWriteOff
    ) -> Any:
        effect = write_off.take_write_off_back(
            db,
            scope=scope,
            grant_id=value.grant_id,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            actor_ref=value.actor_ref,
        )
        return _one(db, models.NonCashCreditEffect, scope.tenant_id, effect)

    def _money_back(db: Session, scope: TenantScope, value: GiveMoneyBack) -> Any:
        group = money_back.give_money_back(
            db,
            scope=scope,
            settlement_id=value.settlement_id,
            amount=value.amount,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            reason=value.reason,
            actor_ref=value.actor_ref,
            numbering=numbering(),
            divided=value.divided,
            never_came_in=value.never_came_in,
            verifier=ports.earmark_verifier,
            of_order=value.of_order,
            unused_only=value.unused_only,
            may_free_set_aside=_person_may(
                db, scope.tenant_id, "billing.earmark.release"
            ),
            already_gone=value.already_gone,
            our_loss=value.our_loss,
            movement_id=value.movement_id,
            # a loss is booked under the right of a payout's loss
            may_book_loss=_person_may(db, scope.tenant_id, "billing.payout.book"),
            # a bounce, and money gone already, are answered against what stands
            beside=value.beside if value.never_came_in or value.already_gone else None,
        )
        return _one(db, models.PostingGroup, scope.tenant_id, group)

    def give_back(db: Session, scope: TenantScope, value: GiveMoneyBack) -> Any:
        if value.never_came_in or value.already_gone == money_back.BANK_TOOK:
            raise BillingRuleViolation(
                "already_gone_wrong", "what did not come in is a bounce"
            )
        return _money_back(db, scope, value)

    def ask_pay_back(
        db: Session, scope: TenantScope, value: pay_back.AskPayBack
    ) -> Any:
        return pay_back.ask(
            db,
            scope,
            value,
            numbering=ports.numbering,
            verifier=ports.earmark_verifier,
        )

    def bounce(db: Session, scope: TenantScope, value: GiveMoneyBack) -> Any:
        if (
            not value.never_came_in
            or value.of_order
            or value.unused_only
            or value.already_gone == money_back.GAVE_BACK
        ):
            raise BillingRuleViolation(
                "not_a_bounce", "only money that did not come in is recorded here"
            )
        return _money_back(db, scope, value)

    def receive(db: Session, scope: TenantScope, value: AcceptSettlementV1) -> Any:
        # first: it names the payment that has the reference
        refuse_reference_in(db, tenant_id=scope.tenant_id, command=value)
        refuse_paid_twice(db, tenant_id=scope.tenant_id, command=value)
        payment_banks.refuse_receipt_booked_from_line(db, scope.tenant_id, value)
        money_back.refuse_without_reason_after_bounce(db, scope.tenant_id, value)
        return service.accept_settlement(
            db,
            scope=scope,
            command=value,
            accepted_confirmation_evidence=ports.confirmation_evidence,
        )

    def reverse_refund(
        db: Session, scope: TenantScope, value: ReversePostingGroupCommand
    ) -> Any:
        original = _one(
            db, models.PostingGroup, scope.tenant_id, value.posting_group_id
        )
        step = db.scalar(
            select(models.PayBackPosting).where(
                models.PayBackPosting.tenant_id == scope.tenant_id,
                models.PayBackPosting.posting_group_id == original.id,
            )
        )
        # a return with nothing of the customer's own: its first owed or lost
        if step is None or step.return_group_id != original.id:
            if original.group_kind != "refund":
                raise BillingRuleViolation(
                    "not_a_refund", "only a refund is reversed here"
                )
            if step is not None:
                raise BillingRuleViolation(
                    "refund_is_pay_back",
                    "cancel the request to pay credit back instead",
                )
        return money_back.return_failed(
            db,
            scope,
            original.id,
            occurred_at=value.occurred_at,
            source_ref=value.source_ref,
            reason="An entry of this payment was reversed.",
            actor_ref="money_back",
            numbering=numbering(),
            may_book_loss=_person_may(db, scope.tenant_id, "billing.payout.book"),
            may_unbook_loss=_person_may(db, scope.tenant_id, "billing.payout.unbook"),
            verifier=ports.earmark_verifier,
        )

    def with_scope(change: Callable[..., Any]) -> Callable[..., Any]:
        def do(db: Session, scope: TenantScope, value: Any) -> Any:
            return change(db, scope=scope, command=value)

        return do

    def give_goodwill(db: Session, scope: TenantScope, value: Any) -> Any:
        if value.classification.category == write_off.WRITE_OFF:
            raise BillingRuleViolation(
                "write_off_not_goodwill", "a write-off has its own action"
            )
        grant = service.grant_non_cash_credit(db, scope=scope, command=value)
        return _one(db, models.NonCashCreditGrant, scope.tenant_id, grant.grant_id)

    def goodwill(change: Callable[..., Any]) -> Callable[..., Any]:
        def do(db: Session, scope: TenantScope, value: Any) -> Any:
            if isinstance(value, ReverseNonCashCreditApplication):
                applied = _one(
                    db,
                    models.NonCashCreditEffect,
                    scope.tenant_id,
                    value.application_id,
                )
                grant_id = applied.grant_id
            else:
                grant_id = value.grant_id
            write_off.refuse_write_off(db, scope.tenant_id, grant_id)
            effect = change(db, scope=scope, command=value)
            return _one(
                db, models.NonCashCreditEffect, scope.tenant_id, effect.effect_id
            )

        return do

    def find_issue(
        db: Session, tenant_id: UUID, value: Any
    ) -> Mapping[type, list[UUID]]:
        if isinstance(value, IssueByHand):
            return _account(value.billing_account_id)
        return _account(value.obligation.billing_account_id)

    def find_draft(
        db: Session, tenant_id: UUID, value: IssueDocument
    ) -> Mapping[type, list[UUID]]:
        """Posting changes the draft, so it is locked too."""
        document = _one(db, models.BillingDocument, tenant_id, value.document_id)
        return {
            **_account(document.billing_account_id),
            models.BillingDocument: [document.id],
        }

    def find_application(
        db: Session, tenant_id: UUID, value: ReverseNonCashCreditApplication
    ) -> Mapping[type, list[UUID]]:
        effect = _one(db, models.NonCashCreditEffect, tenant_id, value.application_id)
        return _account(effect.billing_account_id)

    built = (
        # Under no account yet, or under none: they post nothing.
        _command(
            "billing.account.create",
            record=models.BillingAccount,
            find=_nothing,
            do=open_account,
            writes=(models.BillingAccount,),
            no_root=NoRoot(
                "there is no account yet to lock, and whether the reference has one"
                " is read first",
                keys=lambda v: (
                    f"billing.account:{v.external_account_ref}:{v.currency}",
                ),
            ),
        ),
        _command(
            "billing.terms.record_default",
            record=models.BillingTermsDefaultsVersion,
            find=_nothing,
            do=default_terms,
            writes=(models.BillingTermsDefaultsVersion,),
            no_root=NoRoot(
                "the company's default terms are under no account, and the latest"
                " version is read first",
                keys=lambda v: ("billing.terms.default",),
            ),
        ),
        _command(
            "billing.terms.record",
            record=models.BillingAccountTermsVersion,
            find=_named,
            do=terms,
            writes=(models.BillingAccountTermsVersion,),
        ),
        _command(
            "billing.invoice.issue",
            record=models.BillingDocument,
            find=find_issue,
            do=issue,
            books=_books(),
        ),
        _command(
            "billing.invoice.draft",
            record=models.BillingDocument,
            find=find_new_draft,
            do=draft,
        ),
        _command(
            "billing.invoice.post",
            record=models.BillingDocument,
            find=find_draft,
            do=post,
            books=_books(),
        ),
        _command(
            "billing.invoice.void",
            record=models.PostingGroup,
            find=_by(models.BillingDocument, "document_id"),
            do=void,
            books=_books(),
        ),
        _command(
            "billing.invoice.credit",
            record=models.BillingDocument,
            find=_by(models.BillingDocument, "invoice_id"),
            do=credit,
            books=_books(),
            needs_reason=True,
            consequence=_credit_follows,
        ),
        _command(
            "billing.invoice.write_off",
            record=models.NonCashCreditGrant,
            find=_by(models.BillingDocument, "invoice_id"),
            do=write_off_invoice,
            books=_books(),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.write_off.take_back",
            record=models.NonCashCreditEffect,
            find=_by(models.NonCashCreditGrant, "grant_id"),
            do=take_back_write_off,
            books=_books(),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.payment.receive",
            record=models.ConfirmedSettlement,
            find=_named,
            do=receive,
            books=_books(may_wait=True),
        ),
        _command(
            "billing.payment.pass_on",
            record=models.PostingGroup,
            find=_named,
            do=passing.pass_on,
            books=_books(),
        ),
        _command(
            "billing.payment.take_part_back",
            record=models.PostingGroup,
            find=_named,
            do=passing.take_part_back,
            books=_books(),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.payment.give_part_back",
            record=models.PostingGroup,
            # one root: the payer's. The rule locks both accounts, as
            # `give_part_back` did before the command (`passing.lock_accounts`)
            find=_named,
            do=passing.give_back,
            books=_books(),
        ),
        _command(
            "billing.payment.spread",
            record=models.PostingGroup,
            find=_named,
            do=with_scope(service.apply_available_credit),
            books=_books(),
        ),
        _command(
            "billing.pay_back.ask",
            record=models.PostingGroup,
            find=_named,
            do=ask_pay_back,
            books=_books(may_wait=True),
            consequence=_pay_back_follows,
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.pay_back.paid",
            record=models.PostingGroup,
            find=_named,
            do=pay_back.paid,
            books=_books(may_wait=True),
            person_only=True,
        ),
        _command(
            "billing.pay_back.returned",
            record=models.PostingGroup,
            find=_named,
            do=pay_back.returned,
            books=_books(may_wait=True),
            person_only=True,
        ),
        _command(
            "billing.pay_back.cancel",
            record=models.PostingGroup,
            find=_named,
            do=pay_back.cancel,
            books=_books(may_wait=True),
            person_only=True,
        ),
        _command(
            "billing.account.close",
            record=models.BillingAccount,
            find=_named,
            do=account_closing.close_account,
            writes=(models.BillingAccount,),
            needs_reason=True,
            person_only=True,
        ),
        *(
            _command(
                name,
                record=models.BillingAccount,
                find=_named,
                do=do,
                writes=(models.BillingAccount, account_gift.AccountGift),
                needs_reason=True,
                person_only=True,
            )
            for name, do in (
                ("billing.account.give_customer", account_holder.give_customer),
                ("billing.account.take_back_customer", account_gift.take_back),
                ("billing.account.show_from_gift", account_gift.narrow),
                ("billing.account.correct_holder", account_holder.correct_holder),
            )
        ),
        _command(
            "billing.account.reopen",
            record=models.BillingAccount,
            find=_named,
            do=account_closing.reopen_account,
            writes=(models.BillingAccount,),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.funding.hold",
            record=models.FundingHold,
            find=_named,
            do=holds.hold_money,
        ),
        _command(
            "billing.funding.use",
            record=models.FundingHold,
            find=_named,
            do=holds.use_hold,
        ),
        _command(
            "billing.funding.release",
            record=models.FundingHold,
            find=_named,
            do=holds.release_hold,
        ),
        *(
            _command(name, record=models.GoodwillHold, find=_named, do=do)
            for name, do in (
                ("billing.goodwill.set_aside", goodwill_holds.hold_goodwill),
                ("billing.goodwill.use_set_aside", goodwill_holds.use_held_goodwill),
                (
                    "billing.goodwill.release_set_aside",
                    goodwill_holds.release_held_goodwill,
                ),
            )
        ),
        _command(
            "billing.earmark.hold",
            record=models.SettlementEarmark,
            find=_named,
            do=hold,
        ),
        _command(
            "billing.earmark.use",
            record=models.PostingGroup,
            find=_by(models.ConfirmedSettlement, "settlement_id"),
            do=with_scope(service.allocate_settlement),
            books=_books(),
        ),
        _command(
            "billing.earmark.release",
            record=models.SettlementEarmarkEffect,
            find=find_release,
            do=release,
            needs_reason=False,
            person_only=True,
        ),
        _command(
            "billing.earmark.pass_on",
            record=models.SettlementEarmarkEffect,
            find=find_release,
            do=pass_on,
        ),
        _command(
            "billing.payment.take_back",
            record=models.PostingGroup,
            find=_by(models.AllocationEffect, "allocation_id"),
            do=with_scope(service.deallocate_settlement),
            books=_books(may_wait=True),
        ),
        _command(
            "billing.payment.bounce",
            record=models.PostingGroup,
            find=_bounced,
            do=bounce,
            books=_books(may_wait=True),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.payment.give_back",
            record=models.PostingGroup,
            find=_given_back,
            do=give_back,
            books=_books(may_wait=True),
            needs_reason=True,
            person_only=True,
        ),
        _command(
            "billing.refund.reverse",
            record=models.PostingGroup,
            find=_reversed,
            do=reverse_refund,
            books=_books(),
            person_only=True,
        ),
        _command(
            "billing.goodwill.give",
            record=models.NonCashCreditGrant,
            find=_named,
            do=give_goodwill,
            books=_books(),
        ),
        _command(
            "billing.goodwill.use",
            record=models.NonCashCreditEffect,
            find=_by(models.NonCashCreditGrant, "grant_id"),
            do=goodwill(service.apply_non_cash_credit),
            books=_books(),
        ),
        _command(
            "billing.goodwill.take_back",
            record=models.NonCashCreditEffect,
            find=find_application,
            do=goodwill(service.reverse_non_cash_credit_application),
            books=_books(),
        ),
        _command(
            "billing.goodwill.reduce",
            record=models.NonCashCreditEffect,
            find=_by(models.NonCashCreditGrant, "grant_id"),
            do=goodwill(service.reduce_non_cash_credit_grant),
            books=_books(),
        ),
        _command(
            "billing.tax.record",
            record=models.WithholdingDischarge,
            find=_named,
            do=tax_record,
            books=_books(may_wait=True),
        ),
        _command(
            "billing.tax.take_back",
            record=models.WithholdingDischarge,
            find=_by(models.WithholdingDischarge, "discharge_id"),
            do=with_scope(service.reverse_withholding_discharge),
            books=_books(),
        ),
        _command(
            "billing.tax.release",
            record=models.WithholdingRelease,
            find=find_tax_release,
            do=tax_release,
            person_only=True,
        ),
    )
    # a payout is booked about its own row, with no account to lock
    built = (
        *built,
        Command(
            name="billing.payment.name_bank",
            module=module,
            # who may record a payment says which bank it came into
            permission="billing.payment.receive",
            action="billing.payment.name_bank",
            record=models.PaymentBankNaming,
            find=_named,
            rule=_name_bank,
            writes=(models.PaymentBankNaming,),
            stamp=_stamp,
            owner_repeats=True,
            root=models.BillingAccount,
            booking=Booking(
                payment_banks.KIND, payment_banks.book_entry, may_wait=True
            ),
        ),
        Command(
            name="billing.payout.book",
            module=module,
            permission="billing.payout.book",
            action="billing.payout.book",
            record=models.PayoutBooking,
            find=_nothing,
            rule=lambda locked, value, now: [
                payout_bookings.book(
                    locked.session(), TenantScope(locked.tenant_id), value
                )
            ],
            writes=(models.PayoutBooking,),
            stamp=_stamp,
            owner_repeats=True,
            no_root=NoRoot(
                "a payout is of no account; its payments and whether it stands in"
                " the books are read first",
                keys=lambda v: (f"billing.payout:{v.payout_id}",),
            ),
            booking=Booking(
                payout_bookings.KIND, payout_bookings.book_entry, may_wait=True
            ),
        ),
        Command(
            name="billing.payout.unbook",
            module=module,
            permission="billing.payout.unbook",
            action="billing.payout.unbook",
            record=models.PayoutBooking,
            find=lambda db, tenant_id, value: {models.PayoutBooking: [value.record_id]},
            rule=lambda locked, value, now: [
                payout_bookings.unbook(
                    locked.session(), TenantScope(locked.tenant_id), value
                )
            ],
            writes=(models.PayoutBooking,),
            stamp=_stamp,
            move=Move(
                record_id=lambda v: v.record_id,
                end="unbooked",
                from_states=("booked",),
            ),
            no_root=NoRoot("a payout is of no account", rows=True),
            booking=Booking(payout_bookings.KIND, reverses=True),
            needs_reason=True,
            person_only=True,
        ),
        # a payout's loss is booked under the payout's own rights, by a person
        Command(
            name="billing.provider_loss.book",
            module=module,
            permission="billing.payout.book",
            action="billing.provider_loss.book",
            record=models.ProviderLoss,
            find=_nothing,
            rule=lambda locked, value, now: [
                provider_losses.book(
                    locked.session(), TenantScope(locked.tenant_id), value, now
                )
            ],
            writes=(models.ProviderLoss,),
            stamp=_stamp,
            owner_repeats=True,
            no_root=NoRoot(
                "a loss at a provider is of no account; whether it stands already"
                " is read first",
                keys=lambda v: (f"billing.provider_loss:{v.return_id}",),
            ),
            booking=Booking(
                provider_losses.KIND, provider_losses.book_entry, may_wait=True
            ),
            person_only=True,
        ),
        Command(
            name="billing.provider_loss.take_back",
            module=module,
            permission="billing.payout.unbook",
            action="billing.provider_loss.take_back",
            record=models.ProviderLoss,
            find=lambda db, tenant_id, value: {models.ProviderLoss: [value.record_id]},
            rule=lambda locked, value, now: [
                provider_losses.take_back(
                    locked.session(), TenantScope(locked.tenant_id), value, now
                )
            ],
            writes=(models.ProviderLoss,),
            stamp=_stamp,
            no_root=NoRoot(
                "a loss at a provider is of no account; its own row is the lock",
                rows=True,
            ),
            move=Move(
                record_id=lambda v: v.record_id,
                end="unbooked",
                from_states=("booked",),
            ),
            booking=Booking(provider_losses.KIND, reverses=True),
            needs_reason=True,
            person_only=True,
        ),
    )
    return {command.name: command for command in built}


__all__ = [
    "MONEY_MODELS",
    "BillingPorts",
    "BookPayout",
    "BookProviderLoss",
    "ClaimWithholding",
    "CreditInvoice",
    "GiveMoneyBack",
    "NameBank",
    "OpenAccount",
    "TakeBackProviderLoss",
    "TakeBackWriteOff",
    "UnbookPayout",
    "VoidDocument",
    "WriteOffInvoice",
    "billing_commands",
    "entry_of",
    "kept_orders",
]
