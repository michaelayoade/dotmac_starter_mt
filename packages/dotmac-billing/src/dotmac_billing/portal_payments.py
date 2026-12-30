"""What a signed-in customer does about money on their own records in the
portal: pay an invoice, pay several chosen ones, add money, or say that they
paid by bank transfer, with their proof.

Billing declares the actions and their questions; the money side is asked at
``billing.portal_payments`` (money-flows). With no giver, or with the company's
switch off, nothing is offered. Whose a record is was settled by the kernel
before any of this runs, and no id from a form is taken on trust."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.access_links import LinkDone, LinkRefused
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import REPEAT, Answer, Key
from dotmac_kernel.contributions import partner
from dotmac_kernel.doctype import (
    a_file,
    amount,
    day,
    kind_of,
    outsider_action,
    text,
)
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import IdempotencyConflict, execute_once
from dotmac_kernel.lists import REQUEST_MEMO, ActionRefused, ListContext, Worked
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import ShownOnce, give, outside_page
from dotmac_kernel.suggestions import some_of
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import holds, models
from dotmac_billing.account_gift import invoices_kept_from_customer
from dotmac_billing.carried import answered
from dotmac_billing.declared import PORTAL_PAYMENTS_POINT
from dotmac_billing.document_queries import (
    list_open_receivable_documents,
    still_to_pay,
)
from dotmac_billing.errors import BillingError
from dotmac_billing.spread_chosen import chosen_works, unused_money, use_on_chosen

#: The most invoices chosen for one payment, and the most offered to tick.
MOST_CHOSEN: Final = 50
#: Under this a press of "I paid by transfer" is known again.
_TRANSFER_ONCE: Final = "billing.portal.transfer"


@dataclass(frozen=True, slots=True)
class PortalOfferV1:
    """What the company offers its customers now, for one currency."""

    online: bool = False
    by_transfer: bool = False
    add_online: bool = False
    add_by_transfer: bool = False
    #: their own unused money, on their own invoices; nothing leaves or comes in
    use_unused: bool = False


class PortalPayments(Protocol):
    def shown(self, db: Session, tenant_id: UUID) -> bool:
        """The company lets customers pay here."""

    def offer(self, db: Session, tenant_id: UUID, code: str) -> PortalOfferV1: ...

    def held(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> Mapping[UUID, str]:
        """Those not to be paid now, with why: the payment is being checked or
        is with the provider."""

    def started(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> frozenset[UUID]:
        """Those a payment was started for a moment ago."""

    def received(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> Mapping[UUID, Sequence[tuple[Money, Money, tuple[UUID, ...]]]]:
        """``(received, asked, chosen)`` of the confirmed payments for each
        invoice; ``chosen`` are the invoices of a payment for several."""

    def beside(self, db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
        """A booked payment for this invoice that paid no part of it."""

    def note(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
    ) -> str:
        """What the customer reads of a payment not confirmed yet; empty: none."""

    def how_to_transfer(self, db: Session, tenant_id: UUID, code: str) -> str: ...

    def transfer_to(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        code: str,
        reference: str,
    ) -> str:
        """The company's accounts and the reference to use; while a payment may
        still arrive, that instead."""

    def pay(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        address: str,
    ) -> LinkDone: ...

    def add_money(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        amount: Money,
        address: str,
    ) -> LinkDone: ...

    def transfer(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        amount: Money,
        reference: str,
        proof: str,
        sent_on: date,
        sent_from: str,
    ) -> None: ...


def _payments() -> PortalPayments | None:
    found: PortalPayments | None = partner(PORTAL_PAYMENTS_POINT)
    return found


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.portal.{code}", english)


_NOT_OFFERED: Final = _word("not_offered", "Paying here is not offered")
_NOTHING_OPEN: Final = _word("nothing_open", "Nothing is left to pay")
_SENT_OTHERWISE: Final = _word(
    "sent_otherwise",
    "This form was already sent with other answers. Open the page again.",
)
_HELD: Final = _word(
    "held",
    "We're checking this payment. Please don't pay again until we know.",
)
_NO_ADDRESS: Final = _word(
    "no_address", "Paying online needs an e-mail address on your sign-in"
)
_NOTHING_UNUSED: Final = _word("nothing_unused", "You have no unused money")
_AMOUNT: Final = _word("amount", "That amount is not possible here")
_STARTED: Final = _word(
    "started", "A payment was started a moment ago. Try again later."
)
_SHORT: Final = _word(
    "short",
    "We received less than this invoice; the money is on your account",
)
_SHORT_CHOSEN: Final = _word(
    "short_chosen", "We received less than the total you chose"
)
_TWICE: Final = _word(
    "twice",
    "More than one payment came for this invoice; money of yours is unused on"
    " your account",
)
_PAID_LIST: Final = _word("paid_list", "Paid")
_STILL_OPEN: Final = _word("still_open", "Still open")
_WITHDRAWN: Final = _word("withdrawn", "Withdrawn or credited")
_UNUSED_NOW: Final = _word("unused_now", "Unused on your account")
_PREPARING: Final = _word("preparing", "Being prepared")
_PRESS_AGAIN: Final = _word("press_again", "Press Pay again in a moment.")


# --------------------------------------------------------------------------
# What is read
# --------------------------------------------------------------------------
def _account(db: Session, tenant_id: UUID, account_id: UUID) -> Any:
    account = models.BillingAccount
    return db.scalar(
        select(account).where(account.tenant_id == tenant_id, account.id == account_id)
    )


def _invoice(db: Session, tenant_id: UUID, invoice_id: UUID) -> Any:
    document = models.BillingDocument
    return db.scalar(
        select(document).where(
            document.tenant_id == tenant_id, document.id == invoice_id
        )
    )


#: How many of the latest invoices the account page looks at again.
_LATEST: Final = 5


def _open_of(db: Session, tenant_id: UUID, invoice_id: UUID) -> Money | None:
    """What is left to pay on an issued invoice; None where nothing is."""
    found = _invoice(db, tenant_id, invoice_id)
    if found is None or found.document_kind != "invoice" or found.lifecycle != "issued":
        return None
    try:
        left = still_to_pay(db, scope=TenantScope(tenant_id), document_id=invoice_id)
    except BillingError:
        return None
    return left if left.is_positive else None


def _open_invoices(db: Session, tenant_id: UUID, account_id: UUID) -> list[UUID]:
    """The account's open invoices, oldest due first."""
    account = _account(db, tenant_id, account_id)
    if account is None:
        return []
    found: list[Any] = []
    cursor = None
    try:
        while True:
            page = list_open_receivable_documents(
                db,
                scope=TenantScope(tenant_id),
                account=account_id,
                currency=currency(account.currency),
                cursor=cursor,
            )
            found.extend(page.entries)
            cursor = page.next_cursor
            if cursor is None:
                break
    except BillingError:
        return []
    found.sort(
        key=lambda d: (d.due_at is None, d.due_at or d.issued_at, str(d.document_id))
    )
    hidden = invoices_kept_from_customer(db, tenant_id, account_id)
    return [d.document_id for d in found if d.document_id not in hidden]


def shown_owed(db: Session, tenant_id: UUID, account_id: UUID) -> Decimal:
    """What is still owed on the invoices the customer is shown."""
    total = Decimal(0)
    for each in _open_invoices(db, tenant_id, account_id):
        left = _open_of(db, tenant_id, each)
        if left is not None:
            total += left.amount
    return total


def _payable(ctx: ListContext, account_id: UUID) -> list[UUID]:
    """Those the customer may tick: open and not waiting to be confirmed. Worked
    out once per request: every button of the page asks."""
    info = getattr(ctx.db, "info", None)
    if info is None:
        return _work_out_payable(ctx, account_id)
    memo = info.setdefault(REQUEST_MEMO, {})
    key = ("billing.payable", ctx.db.get_transaction(), ctx.tenant_id, account_id)
    if key not in memo:
        memo[key] = _work_out_payable(ctx, account_id)
    found: list[UUID] = memo[key]
    return found


def _work_out_payable(ctx: ListContext, account_id: UUID) -> list[UUID]:
    payments = _payments()
    if payments is None:
        return []
    opened = _open_invoices(ctx.db, ctx.tenant_id, account_id)
    held = payments.held(ctx.db, ctx.tenant_id, opened)
    return [each for each in opened if each not in held][:MOST_CHOSEN]


def _free(ctx: ListContext, account_id: UUID) -> list[UUID]:
    """Those unused money may go on: not one somebody may be paying right now."""
    payments = _payments()
    if payments is None:
        return []
    found = _payable(ctx, account_id)
    started = payments.started(ctx.db, ctx.tenant_id, found)
    return [each for each in found if each not in started]


def _open_words(ctx: ListContext, invoice_id: UUID) -> str:
    left = _open_of(ctx.db, ctx.tenant_id, invoice_id)
    if left is None:
        return ""
    return f"{left.currency.code} {left.amount:,.{left.currency.minor_units}f}"


def _offer(ctx: ListContext, code: str) -> PortalOfferV1:
    payments = _payments()
    if payments is None:
        return PortalOfferV1()
    return payments.offer(ctx.db, ctx.tenant_id, code)


def invoice_pay_to(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The company's accounts to transfer to, on what a customer still owes."""
    if viewer.audience != CUSTOMER or (payments := _payments()) is None:
        return {}
    said: dict[Any, str] = {}
    for each in ids:
        left = _open_of(db, scope.tenant_id, each)
        if left is None:
            continue
        if not payments.offer(db, scope.tenant_id, left.currency.code).by_transfer:
            continue
        invoice = _invoice(db, scope.tenant_id, each)
        if text := payments.transfer_to(
            db,
            scope.tenant_id,
            invoice.billing_account_id,
            (each,),
            left.currency.code,
            str(invoice.document_number),
        ):
            said[each] = text
    return said


def _short(
    db: Any, tenant_id: UUID, account_id: UUID, invoice_ids: Sequence[UUID]
) -> str:
    """Why money of theirs lies unused beside these invoices: less came than was
    asked. Empty: nothing of the kind."""
    payments = _payments()
    if payments is None or not invoice_ids:
        return ""
    received = payments.received(db, tenant_id, invoice_ids)
    if not received:
        return ""
    free = holds.free_money(db, scope=TenantScope(tenant_id), account_id=account_id)
    if free <= 0:
        return ""
    for invoice_id, payments_of in received.items():
        left = _open_of(db, tenant_id, invoice_id)
        if left is None:
            continue
        for came, asked, chosen in payments_of:
            if came.currency != left.currency:
                continue
            # several: an invoice of it is still open and money is unused; the
            # asked amount may be what was typed for a transfer
            if chosen:
                return _of_chosen(db, tenant_id, chosen, Money.of(free, left.currency))
            if not chosen and came < left and came.amount <= free:
                return _SHORT.default
    return ""


def _of_chosen(db: Any, tenant_id: UUID, chosen: Sequence[UUID], unused: Money) -> str:
    """Which of the chosen are paid, which aren't and what is left on them."""
    paid, still, gone = [], [], []
    for each in chosen:
        found = _invoice(db, tenant_id, each)
        if found is None:
            continue
        number = str(found.document_number)
        left = _open_of(db, tenant_id, each)
        if left is None:
            if found.lifecycle == "issued" and not _credited(db, tenant_id, found):
                paid.append(number)
            else:
                gone.append(number)
        else:
            still.append(f"{number} ({_amount_said(left)})")
    said = [f"{_SHORT_CHOSEN.default}."]
    if paid:
        said.append(f"{_PAID_LIST.default}: {', '.join(sorted(paid))}.")
    if gone:
        said.append(f"{_WITHDRAWN.default}: {', '.join(sorted(gone))}.")
    said.append(f"{_STILL_OPEN.default}: {', '.join(sorted(still))}.")
    said.append(f"{_UNUSED_NOW.default}: {_amount_said(unused)}.")
    return " ".join(said)


def _credited(db: Any, tenant_id: UUID, invoice: Any) -> bool:
    """Whether credit notes take back all of it."""
    document = models.BillingDocument
    credited = db.scalar(
        select(func.coalesce(func.sum(document.grand_total), 0)).where(
            document.tenant_id == tenant_id,
            document.credits_document_id == invoice.id,
            document.lifecycle == "issued",
        )
    )
    return abs(Decimal(credited or 0)) >= Decimal(invoice.grand_total)


def _latest_paid(db: Any, tenant_id: UUID, account_id: UUID) -> list[UUID]:
    """The account's latest issued invoices with nothing left to pay."""
    document = models.BillingDocument
    found = db.scalars(
        select(document.id)
        .where(
            document.tenant_id == tenant_id,
            document.billing_account_id == account_id,
            document.document_kind == "invoice",
            document.lifecycle == "issued",
        )
        .order_by(document.issued_at.desc(), document.id)
        .limit(_LATEST)
    ).all()
    return [each for each in found if _open_of(db, tenant_id, each) is None]


def _amount_said(money: Money) -> str:
    return f"{money.currency.code} {money.amount:,.{money.currency.minor_units}f}"


def _twice(db: Any, tenant_id: UUID, account_id: UUID, invoice_id: UUID) -> str:
    """A paid invoice that more was received for than paid it: a provider's page
    left open was paid too, after a second payment or after unused money paid the
    invoice. It can't be closed there; the money stays theirs, unused."""
    payments = _payments()
    if payments is None or _open_of(db, tenant_id, invoice_id) is not None:
        return ""
    found = payments.received(db, tenant_id, (invoice_id,)).get(invoice_id, ())
    if not found:
        return ""
    free = holds.free_money(db, scope=TenantScope(tenant_id), account_id=account_id)
    # any of it still unused is said: a part may have gone elsewhere already
    if free <= 0:
        return ""
    if len(found) < 2 and not payments.beside(db, tenant_id, invoice_id):
        return ""
    return _TWICE.default


def invoice_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    if viewer.audience != CUSTOMER or (payments := _payments()) is None:
        return {}
    said: dict[Any, str] = {}
    for each in ids:
        found = _invoice(db, scope.tenant_id, each)
        if found is None:
            continue
        account = found.billing_account_id
        note = payments.note(db, scope.tenant_id, account, (each,))
        note = note or _short(db, scope.tenant_id, account, (each,))
        if note := note or _twice(db, scope.tenant_id, account, each):
            said[each] = note
    return said


def account_pay_to(
    numbers: Callable[[Any, UUID, Any], Mapping[Any, str]],
) -> Callable[[Any, Any, Any, Any], dict[Any, str]]:
    """The company's accounts to transfer to, where paying by transfer is on.
    ``numbers`` says the reference to use: the customer's number."""

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        if viewer.audience != CUSTOMER or (payments := _payments()) is None:
            return {}
        said: dict[Any, str] = {}
        references = numbers(db, scope.tenant_id, ids)
        for each in ids:
            account = _account(db, scope.tenant_id, each)
            if account is None:
                continue
            offer = payments.offer(db, scope.tenant_id, account.currency)
            if not (offer.by_transfer or offer.add_by_transfer):
                continue
            if text := payments.transfer_to(
                db,
                scope.tenant_id,
                each,
                _open_invoices(db, scope.tenant_id, each),
                account.currency,
                references.get(each, ""),
            ):
                said[each] = text
        return said

    return read


def account_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    if viewer.audience != CUSTOMER or (payments := _payments()) is None:
        return {}
    said: dict[Any, str] = {}
    for each in ids:
        opened = _open_invoices(db, scope.tenant_id, each)
        note = payments.note(db, scope.tenant_id, each, opened)
        note = note or _short(db, scope.tenant_id, each, opened)
        if not note:
            # a late second payment of a paid invoice, told here as well
            for paid in _latest_paid(db, scope.tenant_id, each):
                if note := _twice(db, scope.tenant_id, each, paid):
                    break
        if note:
            said[each] = note
    return said


# --------------------------------------------------------------------------
# Why a button is not there
# --------------------------------------------------------------------------
def _invoice_why_not(ctx: ListContext, invoice_id: UUID, transfer: bool) -> str | None:
    left = _open_of(ctx.db, ctx.tenant_id, invoice_id)
    if left is None:
        return _NOTHING_OPEN.default
    offer = _offer(ctx, left.currency.code)
    payments = _payments()
    if payments is None or not (offer.by_transfer if transfer else offer.online):
        return _NOT_OFFERED.default
    if payments.held(ctx.db, ctx.tenant_id, (invoice_id,)):
        return _HELD.default
    return None


def why_not_pay_invoice(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    return plain() or _invoice_why_not(ctx, record_id, False)


def why_not_transfer_invoice(
    ctx: ListContext, record_id: UUID, plain: Any
) -> str | None:
    return plain() or _invoice_why_not(ctx, record_id, True)


def _account_offer(ctx: ListContext, account_id: UUID) -> PortalOfferV1:
    account = _account(ctx.db, ctx.tenant_id, account_id)
    return PortalOfferV1() if account is None else _offer(ctx, account.currency)


def why_not_pay_chosen(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    if said := plain():
        return str(said)
    if not _account_offer(ctx, record_id).online:
        return _NOT_OFFERED.default
    return None if _payable(ctx, record_id) else _NOTHING_OPEN.default


def why_not_add_money(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    if said := plain():
        return str(said)
    return None if _account_offer(ctx, record_id).add_online else _NOT_OFFERED.default


def why_not_use_unused(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    if said := plain():
        return str(said)
    if not _account_offer(ctx, record_id).use_unused:
        return _NOT_OFFERED.default
    if not _payable(ctx, record_id):
        return _NOTHING_OPEN.default
    if not _free(ctx, record_id):
        return _STARTED.default
    if unused_money(ctx, record_id) <= 0:
        return _NOTHING_UNUSED.default
    return None


def why_not_transfer(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    if said := plain():
        return str(said)
    offer = _account_offer(ctx, record_id)
    if offer.add_by_transfer or (offer.by_transfer and _payable(ctx, record_id)):
        return None
    return _NOT_OFFERED.default


# --------------------------------------------------------------------------
# What is done
# --------------------------------------------------------------------------
def _giver() -> PortalPayments:
    payments = _payments()
    if payments is None:
        raise ActionRefused(_NOT_OFFERED)
    return payments


def _address(ctx: ListContext) -> str:
    """The signed-in person's own; never one from the form."""
    person: Any = signed_in_person(ctx.db)
    address = str(getattr(person, "email", "") or "").strip().lower()
    if not address:
        raise ActionRefused(_NO_ADDRESS)
    return address


def _answer(ctx: ListContext, code: str, done: LinkDone) -> None:
    if done.go_to:
        give(
            code,
            lambda: outside_page(ctx.db, ctx.tenant_id, done.go_to, done.delivery_id),
        )
    elif done.again:
        give(code, lambda: ShownOnce(_PREPARING.default, _PRESS_AGAIN.default))


def _money(value: object, code: str) -> Money:
    given = Decimal(str(value))
    said = Money.of(given, currency(code))
    if said.amount != given or not said.is_positive:
        raise ActionRefused(_AMOUNT)
    return said


def _ticked(values: Any, name: str) -> tuple[UUID, ...]:
    # the kernel has held each against what may be ticked for this account
    return tuple(dict.fromkeys(UUID(str(one)) for one in values.get(name) or ()))


def _theirs_account(ctx: ListContext, account_id: UUID) -> Any:
    account = _account(ctx.db, ctx.tenant_id, account_id)
    if account is None:
        raise ActionRefused(_NOT_OFFERED)
    return account


def _invoice_of(ctx: ListContext, invoice_id: UUID) -> tuple[Any, Money]:
    left = _open_of(ctx.db, ctx.tenant_id, invoice_id)
    if left is None:
        raise ActionRefused(_NOTHING_OPEN)
    return _invoice(ctx.db, ctx.tenant_id, invoice_id), left


def pay_invoice(ctx: ListContext, invoice_id: UUID, **_: Any) -> Answer:
    found, _left = _invoice_of(ctx, invoice_id)
    try:
        done = _giver().pay(
            ctx.db,
            ctx.tenant_id,
            found.billing_account_id,
            (invoice_id,),
            _address(ctx),
        )
    except LinkRefused as refusal:
        raise ActionRefused(refusal.words) from None
    _answer(ctx, "pay", done)
    return answered(ctx, models.BillingDocument, invoice_id)


def _day(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _sent_once(
    ctx: ListContext,
    key: Key,
    model: type,
    record_id: UUID,
    invoice_ids: Sequence[UUID],
    code: str,
    values: Mapping[str, Any],
) -> Answer:
    """Their word and proof of a transfer, kept once for one press: the same
    form sent again keeps no second proof and says when the first came in. The
    file is not compared: each sending stores its own."""
    account_id = (
        record_id
        if model is models.BillingAccount
        else _invoice(ctx.db, ctx.tenant_id, record_id).billing_account_id
    )
    money = _money(values["amount_sent"], code)
    sent = [str(values[name]) for name in ("reference", "sent_on", "sent_from")]

    def keep(db: Session) -> dict[str, object]:
        try:
            _giver().transfer(
                db,
                ctx.tenant_id,
                account_id,
                invoice_ids,
                money,
                str(values["reference"]),
                str(values["proof"]),
                _day(values["sent_on"]),
                str(values["sent_from"]),
            )
        except LinkRefused as refusal:
            raise ActionRefused(refusal.words) from None
        return {"at": ctx.now.isoformat()}

    try:
        kept = execute_once(
            ctx.db,
            tenant_id=ctx.tenant_id,
            scope=_TRANSFER_ONCE,
            key=key.value,
            operation=keep,
            fingerprint=fingerprint_of(
                [
                    str(record_id),
                    sorted(map(str, invoice_ids)),
                    str(money.amount),
                    *sent,
                ]
            ),
        )
    except IdempotencyConflict:
        raise ActionRefused(_SENT_OTHERWISE) from None
    answer = answered(ctx, model, record_id)
    if not kept.replayed:
        return answer
    return replace(
        answer, outcome=REPEAT, at=datetime.fromisoformat(str(kept.result["at"]))
    )


def transfer_invoice(
    ctx: ListContext, invoice_id: UUID, *, key: Key, values: Any, **_: Any
) -> Answer:
    _, left = _invoice_of(ctx, invoice_id)
    chosen = (invoice_id,)
    code = left.currency.code
    return _sent_once(
        ctx, key, models.BillingDocument, invoice_id, chosen, code, values
    )


def pay_chosen(ctx: ListContext, account_id: UUID, *, values: Any, **_: Any) -> Answer:
    chosen = _ticked(values, "invoices")
    if not chosen:
        raise ActionRefused(_NOTHING_OPEN)
    try:
        done = _giver().pay(ctx.db, ctx.tenant_id, account_id, chosen, _address(ctx))
    except LinkRefused as refusal:
        raise ActionRefused(refusal.words) from None
    _answer(ctx, "pay", done)
    return answered(ctx, models.BillingAccount, account_id)


def add_money(ctx: ListContext, account_id: UUID, *, values: Any, **_: Any) -> Answer:
    account = _theirs_account(ctx, account_id)
    try:
        done = _giver().add_money(
            ctx.db,
            ctx.tenant_id,
            account_id,
            _money(values["amount"], account.currency),
            _address(ctx),
        )
    except LinkRefused as refusal:
        raise ActionRefused(refusal.words) from None
    _answer(ctx, "add_money", done)
    return answered(ctx, models.BillingAccount, account_id)


def transfer_account(
    ctx: ListContext, account_id: UUID, *, key: Key, values: Any, **_: Any
) -> Answer:
    """With invoices ticked, the money is for those; with none, it is added."""
    account = _theirs_account(ctx, account_id)
    chosen = _ticked(values, "for_invoices")
    code = account.currency
    return _sent_once(ctx, key, models.BillingAccount, account_id, chosen, code, values)


def use_unused(
    ctx: ListContext, account_id: UUID, *, key: Any, values: Any, **_: Any
) -> Answer:
    """Their unused money on their invoices, as staff's command does it, under
    the right of this action."""
    _theirs_account(ctx, account_id)
    if not _account_offer(ctx, account_id).use_unused:
        raise ActionRefused(_NOT_OFFERED)
    chosen = _ticked(values, "invoices")
    if not chosen:
        raise ActionRefused(_NOTHING_OPEN)
    if _giver().held(ctx.db, ctx.tenant_id, chosen):
        raise ActionRefused(_HELD)
    if _giver().started(ctx.db, ctx.tenant_id, chosen):
        raise ActionRefused(_STARTED)
    kind = kind_of(models.BillingAccount.__table__)
    assert kind is not None
    use_on_chosen(
        ctx,
        account_id,
        chosen,
        right=kind.audience_right(ctx.audience, "use_unused"),
        press=key.value,
    )
    return answered(ctx, models.BillingAccount, account_id)


def _use_unused_works(
    ctx: ListContext, account_id: Any, values: Mapping[str, Any]
) -> Worked:
    """What it would come to, shown before the press."""
    given = values.get("invoices") or ()
    if isinstance(given, str):
        given = json.loads(given)
    return chosen_works(
        ctx, UUID(str(account_id)), tuple(UUID(str(one)) for one in given)
    )


# --------------------------------------------------------------------------
# What is declared
# --------------------------------------------------------------------------
def _transfer_questions() -> dict[str, Any]:
    return {
        "amount_sent": amount("Amount you sent", currency="currency"),
        "sent_on": day("Day you paid"),
        "sent_from": text("Bank you paid from", 100),
        "reference": text("Reference on your transfer", 100),
        "proof": a_file("Proof of your transfer"),
    }


def _choice(label: str, least: int, where: Any = _payable) -> Any:
    return some_of(
        label,
        "billing_invoice",
        where=where,
        shows=("document_number", "due_at", _open_words),
        least=least,
        most=MOST_CHOSEN,
    )


INVOICE_ACTS: Final = (
    outsider_action("pay", "Pay online"),
    outsider_action("pay_by_transfer", "I paid by transfer", ask=_transfer_questions()),
)
ACCOUNT_ACTS: Final = (
    outsider_action(
        "pay", "Pay chosen invoices online", ask={"invoices": _choice("Invoices", 1)}
    ),
    replace(
        outsider_action(
            "use_unused",
            "Pay with my unused money",
            ask={"invoices": _choice("Invoices", 1, _free)},
        ),
        works_out=_use_unused_works,
    ),
    outsider_action(
        "add_money",
        "Add money online",
        ask={"amount": amount("Amount", currency="currency")},
    ),
    outsider_action(
        "pay_by_transfer",
        "I paid by transfer",
        ask={
            "for_invoices": _choice("For these invoices (none: add money)", 0),
            **_transfer_questions(),
        },
        optional=("for_invoices",),
    ),
)

#: The commands the actions run as, for the manifest of billing with customers.
PORTAL_COMMANDS: Final = {
    **{
        f"billing.billing_invoice.{a.code}": f"Customer: {a.label.lower()}"
        for a in INVOICE_ACTS
    },
    **{
        f"billing.billing_account.{a.code}": f"Customer: {a.label.lower()}"
        for a in ACCOUNT_ACTS
    },
}

__all__ = [
    "ACCOUNT_ACTS",
    "INVOICE_ACTS",
    "MOST_CHOSEN",
    "PORTAL_COMMANDS",
    "PORTAL_PAYMENTS_POINT",
    "PortalOfferV1",
    "PortalPayments",
]
