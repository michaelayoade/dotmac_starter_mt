"""Book, pay, take off, cancel and reverse: the actions of bills and advances.

Carry them out with ``record_actions.carry_out``. Booking is part of the same
save: a closed month or a missing account refuses the whole action.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any
from uuid import NAMESPACE_OID, UUID, uuid5

from dotmac_approvals import DecisionAction
from dotmac_kernel.booking import Booking, Entry, LedgerRefusal, Line, bound_ledger
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer, Command, Key, Locked, run_command
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import DEFAULT_ROUNDING, Money, currency
from dotmac_kernel.rates import day_rate, document_rate
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_payables import (
    approving,
    capitalise,
    grounds,
    match,
    price_credits,
    references,
    service,
    tax_on_bills,
    tax_release,
    visit_actions,
    visits,
    withholding,
)
from dotmac_payables.bank_questions import ADVANCE_PAID, said_left
from dotmac_payables.bills import (
    apply_to_bill,
    approve_bill,
    book_credit,
    cancel_bill,
    reverse_credit,
    take_back_use,
)
from dotmac_payables.contracts import (
    CreateCreditNote,
    CreateSupplierInvoice,
    ObligationSchedule,
    ObligationStatus,
    PayableLineInput,
    Refused,
    RefusedAmount,
    RefusedConflict,
)
from dotmac_payables.manifest import module
from dotmac_payables.models import (
    CreditNote,
    LiabilityEvent,
    PaymentObligation,
    SupplierAdvanceTaxRelease,
    SupplierInvoice,
    SupplierPayment,
    SupplierPaymentAllocation,
)
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
    advance_left,
)
from dotmac_payables.with_bank import bank

WITHOUT_ORDER = "payables.supplier_bill.without_order"
_WAITING = ("DRAFT", "APPROVED")


def _account(value: str | None, what: str) -> UUID:
    try:
        return UUID(value or "")
    except ValueError:
        raise LedgerRefusal(f"Choose the account {what}.") from None


# --------------------------------------------------------------------- bills


def _bill_lines(db: Session, tenant_id: UUID, bill_id: UUID) -> list[SupplierBillLine]:
    return list(
        db.scalars(
            select(SupplierBillLine)
            .where(
                SupplierBillLine.tenant_id == tenant_id,
                SupplierBillLine.bill == bill_id,
            )
            .order_by(SupplierBillLine.line)
        )
    )


def _bill_also(
    db: Session, tenant_id: UUID, bill_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {SupplierBillLine: [x.id for x in _bill_lines(db, tenant_id, bill_id)]}


def _accounts_today(
    locked: Locked, bill: SupplierBill, value: Any, now: datetime
) -> list[Any]:
    """Booked on the account as set today, whatever the draft was saved with."""
    db = object_session(bill)
    assert db is not None
    for line in locked.all(SupplierBillLine):
        account = match.line_account(
            db, bill.tenant_id, line.order_line, line.asset_category_id
        )
        if account:
            line.expense_account = account
    return []


def _answered(locked: Locked, bill: SupplierBill) -> str | None:
    """While the approval is open, the answer is given there."""
    db = object_session(bill)
    assert db is not None
    if bill.approval_run and approving.still_open(
        db, bill.tenant_id, bill.approval_run
    ):
        return "Send it back in approvals."
    return None


def _complete(locked: Locked, bill: SupplierBill) -> str | None:
    if not locked.all(SupplierBillLine):
        return "Add what is billed."
    db = object_session(bill)
    assert db is not None
    return visits.why_not_booked(db, bill)


def _complete_to_book(locked: Locked, bill: SupplierBill) -> str | None:
    """Booked without approval: also not above the approved visit amounts."""
    if said := _complete(locked, bill):
        return said
    db = object_session(bill)
    assert db is not None
    return visits.over_approved(db, bill)


BILL_ACTIONS = actions_of(
    SupplierBill,
    module=module,
    steps={
        "book": Step(
            writes=(SupplierBillLine,),
            also=_bill_also,
            blocked=_complete_to_book,
            rule=_accounts_today,
            person_only=True,
            then=True,
        ),
        "ask": Step(also=_bill_also, blocked=_complete, person_only=True),
        "approve": Step(
            writes=(SupplierBillLine,),
            also=_bill_also,
            blocked=_complete,
            rule=_accounts_today,
            person_only=True,
            then=True,
        ),
        "send_back": Step(blocked=_answered, person_only=True),
        "cancel": Step(),
        "reverse": Step(person_only=True, then=True),
    },
)


def _invoice_of(db: Session, tenant_id: UUID, bill_id: UUID) -> SupplierInvoice | None:
    return db.scalar(
        select(SupplierInvoice).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.procurement_ref == f"supplier_bill:{bill_id}",
        )
    )


def _content(db: Session, tenant_id: UUID, bill_id: UUID) -> str:
    """What an approver decides: the bill and every line of it."""
    bill = db.get(SupplierBill, bill_id)
    assert bill is not None
    said = [
        bill.supplier,
        bill.supplier_number,
        bill.currency_code,
        *(
            [
                x.line,
                x.billed,
                x.unit_price,
                x.tax,
                x.tax_code,
                x.tax_not_deductible,
                x.order_line,
                x.receipt,
            ]
            for x in _bill_lines(db, tenant_id, bill_id)
        ),
    ]
    held = json.dumps(said, default=str)
    return f"sha256:{hashlib.sha256(held.encode()).hexdigest()}"


def _ask(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, BILL_ACTIONS["ask"], Act(record_id), key)
        if answer.outcome == DONE:
            bill = ctx.db.get(SupplierBill, record_id)
            assert bill is not None
            # asked of whoever hands the bill in: the voter only has the vote
            lines = _bill_lines(ctx.db, ctx.tenant_id, record_id)
            _need_without_order(ctx, lines)
            # asked before anybody votes on a bill that can't be booked
            if why := match.why_not_billed(ctx.db, ctx.tenant_id, _ordered(lines)):
                raise Refused(why)
            match.check_above_order(
                ctx.db,
                ctx.tenant_id,
                [
                    (UUID(str(x.order_line)), x.billed, x.unit_price)
                    for x in lines
                    if x.order_line
                ],
                bill.explanation or "",
                bill.currency_code,
            )
            tax_on_bills.refuse_unsaid(ctx.db, ctx.tenant_id, lines)
            tax_on_bills.check_hand_in(ctx, bill, lines)
            price_credits.gate(ctx, "bill_ask", bill, lines)
            bill.order_prices = json.dumps(
                match.order_prices(ctx.db, ctx.tenant_id, _ordered(lines))
            )
            bill.approval_run = approving.ask(
                ctx,
                record_id,
                _content(ctx.db, ctx.tenant_id, record_id),
                after=bill.approval_run or "",
            )
            ctx.db.flush()
    return answer


def _approve_and_book(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    bill = ctx.db.get(SupplierBill, record_id)
    if bill is None or bill.tenant_id != ctx.tenant_id:
        raise Refused("the bill was not found")
    # the run, then the bill. The order is only looked at here: stock is taken
    # before order lines (accepting goods does so), and what is booked asks
    # again under the lock
    if bill.approval_run:
        approving.hold(ctx, bill.approval_run)
    bill = _held_bill(ctx, record_id)
    lines = _bill_lines(ctx.db, ctx.tenant_id, record_id)
    why = ""
    if bill.status == "waiting":
        why = match.why_not_billed(ctx.db, ctx.tenant_id, _ordered(lines), seen=True)
    if not why and (moved := _no_longer_agrees(ctx, bill, lines, seen=True)):
        why = f"The order's price changed: {moved}."
    if why:
        return _goes_back(ctx, bill, why, key)
    with conflict_savepoint(ctx.db):
        complete, voted = approving.approved(
            ctx,
            record_id,
            bill.approval_run,
            _content(ctx.db, ctx.tenant_id, record_id),
        )
        if not complete:
            # the vote is kept; others are still to decide
            return Answer(DONE, record_id, None, None, "waiting")
        # a voter is asked nothing of stock or assets: whoever handed it in was
        if not voted:
            price_credits.gate(
                ctx, "bill", bill, _bill_lines(ctx.db, ctx.tenant_id, record_id)
            )
        # the ground stands for whoever just decided; anybody else needs the right
        on_ground = voted or ctx.can(_APPROVED.permission)
        answer = _with_stock(
            ctx,
            partial(_bill_stock, ctx, record_id),
            lambda drafted: run_command(
                ctx,
                _APPROVED,
                Act(record_id),
                key,
                ground=approving.ground(str(bill.approval_run)) if on_ground else None,
                first=drafted.calls,
                then=partial(
                    _make_invoice,
                    ctx,
                    record_id,
                    key.value,
                    drafted,
                    excess_approved=True,
                ),
            ),
        )
    return answer


def _held_bill(ctx: ListContext, record_id: UUID) -> SupplierBill:
    return ctx.db.scalars(
        select(SupplierBill)
        .where(SupplierBill.tenant_id == ctx.tenant_id, SupplierBill.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def _goes_back(ctx: ListContext, bill: Any, reason: str, key: Key) -> Answer:
    """Whoever said yes sends it back instead, saying why."""
    if approving.still_open(ctx.db, ctx.tenant_id, str(bill.approval_run)):
        refuse_by_vote(ctx, bill.id, DecisionAction.SEND_BACK, reason, key)
    else:
        run_command(ctx, BILL_ACTIONS["send_back"], Act(bill.id, reason=reason), key)
    return Answer(DONE, bill.id, None, None, "draft")


def _ground_content(locked: Locked, value: Any) -> str:
    bill = locked.one(SupplierBill)
    assert bill is not None
    db = object_session(bill)
    assert db is not None
    return _content(db, bill.tenant_id, bill.id)


def _by_vote(code: str, **said: Any) -> Command:
    """The declared step, which may also run on the finished approval."""
    return replace(
        BILL_ACTIONS[code],
        grounds=(approving.CLEARANCE,),
        ground_content=_ground_content,
        ground_for=approving.PROCESS.commands[0],
        **said,
    )


_APPROVED = _by_vote("approve")
_REFUSED = {
    "rejected": _by_vote("cancel", ground_refused="rejected"),
    "sent_back": _by_vote("send_back", ground_refused="sent_back"),
}


def refuse_by_vote(
    ctx: ListContext,
    record_id: UUID,
    vote: Any,
    reason: str,
    key: Key,
) -> None:
    """A voter's no is kept. Where it ends the run, a rejected bill is cancelled
    and one sent back is a draft again."""
    bill = ctx.db.get(SupplierBill, record_id)
    if bill is None or bill.tenant_id != ctx.tenant_id or not bill.approval_run:
        raise Refused("the bill was not found")
    with conflict_savepoint(ctx.db):
        ended = approving.refused(
            ctx,
            record_id,
            bill.approval_run,
            _content(ctx.db, ctx.tenant_id, record_id),
            vote,
            reason,
        )
        if ended:
            run_command(
                ctx,
                _REFUSED[ended],
                Act(record_id, reason=reason),
                key,
                ground=approving.ground(bill.approval_run),
            )


def _ordered(lines: Sequence[Any]) -> list[UUID]:
    return [UUID(str(x.order_line)) for x in lines if x.order_line]


def _no_longer_agrees(
    ctx: ListContext, bill: Any, lines: Sequence[Any], seen: bool = False
) -> str:
    """The lines whose order price changed under the vote."""
    moved = match.moved_from_order(
        ctx.db,
        ctx.tenant_id,
        json.loads(bill.order_prices or "{}"),
        [(UUID(str(x.order_line)), x.unit_price) for x in lines if x.order_line],
        seen,
    )
    return "; ".join(
        f"billed at {billed:f}, the order now says {order}" for billed, order in moved
    )


def _need_without_order(ctx: ListContext, lines: Sequence[Any]) -> None:
    if any(not x.order_line for x in lines) and not ctx.can(WITHOUT_ORDER):
        raise ForbiddenError("A bill without an order needs its own right.")


def _make_invoice(
    ctx: ListContext,
    bill_id: UUID,
    key: str,
    drafted: match.Drafted,
    *,
    excess_approved: bool = False,
) -> None:
    bill = ctx.db.get(SupplierBill, bill_id)
    assert bill is not None
    lines = _bill_lines(ctx.db, ctx.tenant_id, bill_id)
    # an approval's road, asked again now that stock is held: a price changed
    # since the look takes the vote back with it, and the next press sends the
    # bill back. The order's state is asked again in the match
    if excess_approved and (moved := _no_longer_agrees(ctx, bill, lines)):
        raise Refused(f"The order's price changed: {moved}. Try again.")
    try:
        ordered = [UUID(str(x.order_line)) for x in lines if x.order_line]
        received = {x.id: UUID(str(x.receipt)) for x in lines if x.receipt}
    except ValueError:
        raise RefusedAmount("a line names no order line or receipt") from None
    orders = match.orders_of(ctx.db, ctx.tenant_id, ordered)
    tax_on_bills.refuse_unsaid(ctx.db, ctx.tenant_id, lines)
    said = []
    for line in lines:
        order_line = UUID(str(line.order_line)) if line.order_line else None
        said.append(
            PayableLineInput(
                description=line.description,
                quantity=line.billed,
                unit_price=line.unit_price,
                posting_account_ref=line.expense_account,
                tax_amount=line.tax or Decimal(0),
                **tax_on_bills.said_on_line(
                    ctx, line, bill.billed_on, bill.currency_code
                ),
                order_id=orders.get(order_line) if order_line else None,
                order_line_id=order_line,
                receipt_id=received.get(line.id),
            )
        )
    total = sum((x.total_amount for x in said), Decimal(0))
    name = ctx.db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id == bill.supplier
        )
    )
    if name is None:
        raise Refused("the supplier was not found")
    _keep_rate(ctx, bill, "supplier_bill", bill.billed_on)
    scope = TenantScope(ctx.tenant_id)
    invoice = service.create_invoice(
        ctx.db,
        scope=scope,
        command=CreateSupplierInvoice(
            number=bill.number,
            supplier_ref=str(bill.supplier),
            supplier_name_snapshot=name,
            supplier_document_number=bill.supplier_number,
            invoice_date=bill.billed_on,
            received_date=bill.received_on,
            currency_code=bill.currency_code,
            exchange_rate=bill.rate or Decimal(1),
            liability_account_ref=bill.liability_account,
            lines=tuple(said),
            schedule=(ObligationSchedule(due_date=bill.due_on, amount=total),),
            procurement_ref=f"supplier_bill:{bill.id}",
        ),
        idempotency_key=f"{key}:create",
        idempotency_expires_at=None,
        recorded_at=ctx.now,
    )
    if invoice.procurement_ref != f"supplier_bill:{bill.id}":
        raise RefusedConflict("this supplier's number is already on a bill")
    service.submit_invoice(
        ctx.db,
        scope=scope,
        invoice_id=invoice.id,
        submitted_by=ctx.actor_id,
        submitted_at=ctx.now,
    )
    approve_bill(
        ctx,
        invoice.id,
        approval_reference=bill.number,
        key=f"{key}:approve",
        explanation=bill.explanation or "",
        excess_approved=excess_approved,
    )
    rate_part = capitalise.on_booking(ctx, bill, lines, invoice.id)
    _settle_prices(ctx, bill, lines, invoice.id, rate_part, drafted)
    visit_actions.after_booking(ctx, bill.id, invoice, key)


def _keep_rate(ctx: ListContext, document: Any, kind: str, day: date) -> None:
    """Asked once, when it is booked, and kept on the document."""
    rate = document_rate(
        ctx.db,
        ctx.tenant_id,
        document.currency_code,
        day,
        actor_id=ctx.actor_id,
        document=(kind, document.id),
        given=document.rate,
        reason=document.rate_reason or "",
    )
    if rate is not None:
        document.rate = rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)
        ctx.db.flush()
    elif document.rate is None and document.currency_code != company_currency(
        ctx.db, ctx.tenant_id
    ):
        raise Refused(f"say the exchange rate of {document.currency_code}")


def _billed_lines(
    ctx: ListContext,
    lines: Sequence[Any],
    invoice_id: UUID,
    rate: Decimal,
) -> list[match.BilledLine]:
    said: list[match.BilledLine] = []
    seen: dict[UUID, Decimal] = {}
    for line in lines:
        if not line.order_line:
            continue
        order_line = UUID(str(line.order_line))
        earlier = seen.get(order_line)
        if earlier is None:
            earlier = match.billed_before(ctx.db, ctx.tenant_id, order_line, invoice_id)
        seen[order_line] = earlier + line.billed
        said.append(
            match.BilledLine(
                order_line,
                Decimal(line.unit_price),
                Decimal(line.billed),
                earlier,
                UUID(str(line.receipt)) if line.receipt else None,
                rate,
            )
        )
    return said


def _rate_to_be(ctx: ListContext, document: Any, day: date) -> Decimal:
    """The rate `_keep_rate` will give, read without writing anything."""
    rate = document.rate
    if rate is None:
        found = day_rate(ctx.db, ctx.tenant_id, document.currency_code, day)
        rate = Decimal(1) if found is None else found.rate
    return rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)


def _bill_stock(ctx: ListContext, record_id: UUID) -> match.Drafted:
    books = match.price_books()
    bill = ctx.db.get(SupplierBill, record_id)
    if books is None or bill is None or bill.tenant_id != ctx.tenant_id:
        return match.Drafted()
    said = _billed_lines(
        ctx,
        _bill_lines(ctx.db, ctx.tenant_id, record_id),
        uuid5(NAMESPACE_OID, "not billed yet"),
        _rate_to_be(ctx, bill, bill.billed_on),
    )
    return books.prepare(ctx, bill.billed_on, said) if said else match.Drafted()


class _NothingDone(Exception):
    def __init__(self, answer: Answer) -> None:
        self.answer = answer


def _with_stock(
    ctx: ListContext,
    prepare: Callable[[], match.Drafted],
    run: Callable[[match.Drafted], Answer],
) -> Answer:
    """The stock movement is drafted, then ``run`` names it to its command. A
    command that did nothing now leaves no draft behind."""
    try:
        with conflict_savepoint(ctx.db):
            answer = run(prepare())
            if answer.outcome != DONE:
                raise _NothingDone(answer)
    except _NothingDone as nothing:
        return nothing.answer
    return answer


def _commands(calls: Sequence[tuple[Any, Any]]) -> frozenset[str]:
    return frozenset(command.name for command, _ in calls)


def _settle_prices(
    ctx: ListContext,
    bill: Any,
    lines: Sequence[Any],
    invoice_id: UUID,
    rate_part: Decimal,
    drafted: match.Drafted,
) -> None:
    """What the bill prices stock otherwise than the order leaves "received,
    not billed" in the same save."""
    books = match.price_books()
    if books is None:
        return
    said = _billed_lines(ctx, lines, invoice_id, bill.rate or Decimal(1))
    if not said:
        return
    with grounds.pressed(bill.id, invoice_id, _commands(drafted.calls)):
        note = books.settle(ctx, bill, invoice_id, said, rate_part, drafted)
    if note:
        bill.asset_note = "; ".join(x for x in (bill.asset_note, note) if x)[:200]


def _book_bill(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    held = ctx.db.get(SupplierBill, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        lines = _bill_lines(ctx.db, ctx.tenant_id, record_id)
        _need_without_order(ctx, lines)
        price_credits.gate(ctx, "bill", held, lines)
    return _with_stock(
        ctx,
        partial(_bill_stock, ctx, record_id),
        lambda drafted: run_command(
            ctx,
            BILL_ACTIONS["book"],
            Act(record_id),
            key,
            first=drafted.calls,
            then=partial(_make_invoice, ctx, record_id, key.value, drafted),
        ),
    )


def _reverse_bill(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    act = Act(record_id, reason=reason, day=day)
    held = ctx.db.get(SupplierBill, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        lines = _bill_lines(ctx.db, ctx.tenant_id, record_id)
        price_credits.refuse_while_credited(ctx, lines)
        price_credits.gate(ctx, "bill_reverse", held, lines)
    with conflict_savepoint(ctx.db):
        books = match.price_books()
        invoice = _invoice_of(ctx.db, ctx.tenant_id, record_id)
        first: tuple[tuple[Any, Any], ...] = ()
        if books is not None and invoice is not None:
            today = company_day(ctx.db, ctx.tenant_id, ctx.now)
            first = books.undoing(ctx, invoice.id, reason, today)
        answer = run_command(
            ctx,
            BILL_ACTIONS["reverse"],
            act,
            key,
            first=first,
            then=partial(_unmake_invoice, ctx, record_id, key.value, reason, day),
        )
    return answer


def _unmake_invoice(
    ctx: ListContext, record_id: UUID, key: str, reason: str, day: date | None
) -> None:
    tax_release.hold(ctx)  # before anything is booked
    invoice = _invoice_of(ctx.db, ctx.tenant_id, record_id)
    if invoice is None:
        raise Refused("the invoice of this bill was not found")
    capitalise.on_reversal(
        ctx,
        _bill_lines(ctx.db, ctx.tenant_id, record_id),
        reason=reason,
        day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
    )
    cancel_bill(ctx, invoice.id, reason=reason, key=f"{key}:credit")


carried_by(SupplierBill, "book", _book_bill)
carried_by(SupplierBill, "ask", _ask)
carried_by(SupplierBill, "approve", _approve_and_book)
carried_by(SupplierBill, "reverse", _reverse_bill)


# ------------------------------------------------------------------ credits


def _credit_lines(
    db: Session, tenant_id: UUID, credit_id: UUID
) -> list[SupplierCreditLine]:
    return list(
        db.scalars(
            select(SupplierCreditLine)
            .where(
                SupplierCreditLine.tenant_id == tenant_id,
                SupplierCreditLine.credit == credit_id,
            )
            .order_by(SupplierCreditLine.line)
        )
    )


def _credit_also(
    db: Session, tenant_id: UUID, credit_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {SupplierCreditLine: [x.id for x in _credit_lines(db, tenant_id, credit_id)]}


def _credit_complete(locked: Locked, credit: SupplierCredit) -> str | None:
    if not locked.all(SupplierCreditLine):
        return "Add what is credited."
    return None


def _uses_of(
    db: Session, tenant_id: UUID, credit_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        SupplierCreditUse: list(
            db.scalars(
                select(SupplierCreditUse.id).where(
                    SupplierCreditUse.tenant_id == tenant_id,
                    SupplierCreditUse.credit == credit_id,
                )
            )
        )
    }


def _uses_back(
    locked: Locked, credit: SupplierCredit, value: Any, now: datetime
) -> list[Any]:
    """What was set against other bills goes back with the credit."""
    for use in locked.all(SupplierCreditUse):
        if use.status == "applied":
            use.status = "reversed"
    return []


CREDIT_ACTIONS = actions_of(
    SupplierCredit,
    module=module,
    steps={
        "book": Step(
            also=_credit_also, blocked=_credit_complete, person_only=True, then=True
        ),
        "cancel": Step(),
        "reverse": Step(
            writes=(SupplierCreditUse,),
            also=_uses_of,
            rule=_uses_back,
            person_only=True,
            then=True,
        ),
    },
)


def _lowered(
    db: Session, tenant_id: UUID, bill: UUID | None, lines: Sequence[Any]
) -> dict[int, int]:
    """Credit line number -> number of the bill line it names; the booked bill's
    lines stand in the bill's order."""
    if bill is None:
        return {}
    numbers = {x.id: n for n, x in enumerate(_bill_lines(db, tenant_id, bill), 1)}
    return {
        n: numbers[x.bill_line]
        for n, x in enumerate(lines, start=1)
        if x.bill_line in numbers
    }


def _make_credit(ctx: ListContext, record_id: UUID, key: str) -> None:
    held = ctx.db.get(SupplierCredit, record_id)
    assert held is not None
    lines = _credit_lines(ctx.db, ctx.tenant_id, record_id)
    name = ctx.db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id == held.supplier
        )
    )
    original = None
    if held.bill is not None:
        invoice = _invoice_of(ctx.db, ctx.tenant_id, held.bill)
        if invoice is None:
            raise Refused("Book the bill before a credit against it.")
        original = invoice.id
        # a credit of a bill takes the bill's rate, so nothing is left over
        if held.rate is not None and held.rate != invoice.exchange_rate:
            raise Refused(
                "A credit against a bill takes the bill's rate: leave the rate empty."
            )
        held.rate = ctx.db.get(SupplierBill, held.bill).rate
    else:
        _keep_rate(ctx, held, "supplier_credit", held.credited_on)
    said = [
        PayableLineInput(
            description=x.description,
            quantity=x.credited,
            unit_price=x.unit_price,
            posting_account_ref=str(_account(x.expense_account, "of each line")),
            tax_amount=x.tax or Decimal(0),
            tax_account_ref=x.tax_account or None,
        )
        for x in lines
    ]
    book_credit(
        ctx,
        CreateCreditNote(
            number=held.number,
            supplier_ref=str(held.supplier),
            supplier_name_snapshot=name or str(held.supplier),
            supplier_document_number=held.supplier_number,
            credit_date=held.credited_on,
            currency_code=held.currency_code,
            exchange_rate=held.rate or Decimal(1),
            liability_account_ref=held.liability_account,
            lines=tuple(said),
            original_invoice_id=original,
        ),
        key=key,
        lowers=_lowered(ctx.db, ctx.tenant_id, held.bill, lines),
    )


def _book_credit(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    held = ctx.db.get(SupplierCredit, record_id)
    lines = _credit_lines(ctx.db, ctx.tenant_id, record_id)
    ours = held is not None and held.tenant_id == ctx.tenant_id

    def prepare() -> match.Drafted:
        if not ours:
            return match.Drafted()
        price_credits.before_booking(ctx, held, lines)
        bill = ctx.db.get(SupplierBill, held.bill) if held.bill else None
        rate = _rate_to_be(ctx, held if bill is None else bill, held.credited_on)
        return price_credits.prepared(ctx, held, lines, rate)

    return _with_stock(
        ctx,
        prepare,
        lambda drafted: run_command(
            ctx,
            CREDIT_ACTIONS["book"],
            Act(record_id),
            key,
            first=drafted.calls,
            then=partial(
                _credit_booked, ctx, record_id, key.value, held, lines, drafted
            ),
        ),
    )


def _credit_booked(
    ctx: ListContext,
    record_id: UUID,
    key: str,
    held: Any,
    lines: Sequence[Any],
    drafted: match.Drafted,
) -> None:
    _make_credit(ctx, record_id, key)
    price_credits.after_booking(ctx, held, lines, drafted)


def _credit_note(db: Session, tenant_id: UUID, credit_id: UUID) -> CreditNote:
    """The booked note of a credit record: its number is the record's."""
    held = db.get(SupplierCredit, credit_id)
    assert held is not None
    note = db.scalar(
        select(CreditNote).where(
            CreditNote.tenant_id == tenant_id, CreditNote.number == held.number.upper()
        )
    )
    if note is None:
        raise Refused("the booked credit note was not found")
    return note


def _reverse_credit(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    act = Act(record_id, reason=reason, day=day)
    held = ctx.db.get(SupplierCredit, record_id)
    lines = _credit_lines(ctx.db, ctx.tenant_id, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        price_credits.before_reversal(ctx, held, lines)
    with conflict_savepoint(ctx.db):
        first: tuple[tuple[Any, Any], ...] = ()
        if held is not None and held.tenant_id == ctx.tenant_id:
            today = day or company_day(ctx.db, ctx.tenant_id, ctx.now)
            first = price_credits.undoing(ctx, held, reason=reason, day=today)
        answer = run_command(
            ctx,
            CREDIT_ACTIONS["reverse"],
            act,
            key,
            first=first,
            then=partial(
                _credit_taken_back, ctx, record_id, held, lines, reason=reason, day=day
            ),
        )
    return answer


def _credit_taken_back(
    ctx: ListContext,
    record_id: UUID,
    held: Any,
    lines: Sequence[Any],
    *,
    reason: str,
    day: date | None,
) -> None:
    tax_release.hold(ctx)  # before anything is booked
    on = day or company_day(ctx.db, ctx.tenant_id, ctx.now)
    price_credits.after_reversal(ctx, held, lines, reason=reason, day=on)
    reverse_credit(
        ctx,
        _credit_note(ctx.db, ctx.tenant_id, record_id).id,
        reason=reason,
        day=on,
    )


carried_by(SupplierCredit, "book", _book_credit)
carried_by(SupplierCredit, "reverse", _reverse_credit)


# -------------------------------------------------------- credit used later


def _use_fits(locked: Locked, use: SupplierCreditUse) -> str | None:
    return None if use.taken > 0 else "Say how much."


CREDIT_USE_ACTIONS = actions_of(
    SupplierCreditUse,
    module=module,
    steps={
        "apply": Step(blocked=_use_fits, person_only=True, then=True),
        "cancel": Step(),
        "reverse": Step(person_only=True),
    },
)


def _apply_use(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        answer = run_command(
            ctx,
            CREDIT_USE_ACTIONS["apply"],
            Act(record_id),
            key,
            then=partial(_set_against_bill, ctx, record_id, key.value),
        )
    return answer


def _set_against_bill(ctx: ListContext, record_id: UUID, key: str) -> None:
    use = ctx.db.get(SupplierCreditUse, record_id)
    assert use is not None
    invoice = _invoice_of(ctx.db, ctx.tenant_id, use.bill)
    if invoice is None:
        raise Refused("Book the bill before a credit against it.")
    made = apply_to_bill(
        ctx,
        _credit_note(ctx.db, ctx.tenant_id, use.credit).id,
        invoice.id,
        use.taken,
        key=key,
    )
    use.applications = ",".join(str(x) for x in made)
    ctx.db.flush()


def _reverse_use(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    act = Act(record_id, reason=reason, day=day)
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, CREDIT_USE_ACTIONS["reverse"], act, key)
        if answer.outcome == DONE:
            use = ctx.db.get(SupplierCreditUse, record_id)
            assert use is not None
            made = [UUID(x) for x in (use.applications or "").split(",") if x]
            take_back_use(ctx, made, reason=reason)
    return answer


carried_by(SupplierCreditUse, "apply", _apply_use)
carried_by(SupplierCreditUse, "reverse", _reverse_use)


# ------------------------------------------------------------------ advances


def _advance_entry(locked: Locked, value: Any, advance: SupplierAdvance) -> Entry:
    kept = advance.withheld or Decimal(0)
    lines = [
        Line(_account(advance.advance_account, "for advances"), debit=advance.paid),
        Line(
            _account(advance.paid_from_account, "paid from"),
            credit=advance.paid - kept,
        ),
    ]
    if kept:
        owed_on = _account(advance.withheld_account, "for withheld tax")
        lines.append(Line(owed_on, credit=kept))
    return Entry(
        day=advance.paid_on, currency=advance.currency_code, lines=tuple(lines)
    )


def _paid_something(locked: Locked, advance: SupplierAdvance) -> str | None:
    return None if advance.paid > 0 else "Say how much is paid."


def _unused(locked: Locked, advance: SupplierAdvance) -> str | None:
    if advance.refunded:
        return "Reverse the refund first."
    return "Reverse what was taken off bills first." if advance.used else None


ADVANCE_ACTIONS = actions_of(
    SupplierAdvance,
    module=module,
    steps={
        "pay": Step(
            blocked=_paid_something,
            booking=Booking(kind="supplier_advance", entry=_advance_entry),
            # the bank's or provider's own report still records it
            person_only=True,
            on_report=True,
        ),
        "cancel": Step(),
        "reverse": Step(blocked=_unused, person_only=True),
    },
)


def _withhold_on_advance(ctx: ListContext, advance: SupplierAdvance) -> None:
    """D-632: an advance keeps back its own share, on its part without VAT, so
    the bill's payment keeps back only the share of the rest."""
    authority = withholding.for_advances(ctx.db, ctx.tenant_id)
    if authority is None or advance.paid <= 0:
        return
    base = advance.before_tax
    if base is None and advance.purchase_order is not None:
        totals = match.order_totals(ctx.db, ctx.tenant_id, advance.purchase_order)
        if totals is not None:
            base = (advance.paid * totals[0] / totals[1]).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
    if base is None:
        raise RefusedAmount("Say how much of the advance is without VAT.")
    if not 0 < base <= advance.paid:
        raise RefusedAmount("The part without VAT is above the advance.")
    kept = withholding.withholdings_for(
        ctx.db,
        tenant_id=ctx.tenant_id,
        authority=authority,
        payment_number=advance.number,
        supplier_ref=str(advance.supplier),
        base=base,
        currency_code=advance.currency_code,
        day=advance.paid_on,
        now=ctx.now,
        of=withholding.ADVANCE,
    )
    if not kept:
        return
    advance.withheld = sum((x.amount for x in kept), Decimal(0))
    advance.withheld_account = kept[0].account_ref
    withholding.counts_when_paid(
        ctx.db,
        tenant_id=ctx.tenant_id,
        payment_number=advance.number,
        day=advance.paid_on,
        now=ctx.now,
        of=withholding.ADVANCE,
    )
    ctx.db.flush()


def _pay_advance(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """The advance is paid and banking is told what left, in one save."""
    with conflict_savepoint(ctx.db):
        work = ctx.db.begin_nested()
        draft = ctx.db.get(SupplierAdvance, record_id)
        if (
            draft is not None
            and draft.tenant_id == ctx.tenant_id
            and draft.status == "draft"
        ):
            _withhold_on_advance(ctx, draft)
        answer = run_command(ctx, ADVANCE_ACTIONS["pay"], Act(record_id), key)
        if answer.outcome != DONE:
            # not paid: nothing is kept back and no return hears of it
            work.rollback()
        else:
            advance = ctx.db.get(SupplierAdvance, record_id)
            assert advance is not None
            # the advance is locked now, then the order. Money the bank or the
            # provider reports has left: it is recorded, and listed if wrong
            if key.kind != "message":
                match.check_advance(ctx.db, ctx.tenant_id, advance)
            work.commit()
            reference = advance.reference or advance.number
            chosen = str((values or {}).get("bank_account") or "")
            own = bank().account_paid_from(
                ctx.db,
                ctx.tenant_id,
                ledger_account=advance.paid_from_account,
                currency_code=advance.currency_code,
                chosen=chosen,
            )
            advance.reference_key = references.take(
                ctx.db, ctx.tenant_id, reference, own
            )
            bank().claim(ctx, ADVANCE_PAID, record_id, reference)
            bank().note_paid(
                ctx,
                ADVANCE_PAID,
                record_id,
                day=advance.paid_on,
                amount=Money.of(
                    advance.paid - (advance.withheld or Decimal(0)),
                    currency(advance.currency_code),
                ),
                ledger_account=advance.paid_from_account,
                reference=reference,
                words=f"Advance to a supplier {advance.number}",
                chosen_account=chosen,
            )
    return answer


def _reverse_advance(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    act = Act(record_id, reason=reason, day=day)
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, ADVANCE_ACTIONS["reverse"], act, key)
        if answer.outcome == DONE:
            advance = ctx.db.get(SupplierAdvance, record_id)
            assert advance is not None
            if advance.withheld:
                withholding.counts_no_more(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    payment_number=advance.number,
                    day=max(
                        day or company_day(ctx.db, ctx.tenant_id, ctx.now),
                        advance.paid_on,
                    ),
                    now=ctx.now,
                    why="reversed",
                    of=withholding.ADVANCE,
                )
            asked = bool(
                bank().left_choices(ctx.db, ctx.tenant_id, ADVANCE_PAID, record_id)
            )
            left = said_left(values, asked)
            bank().release(ctx, ADVANCE_PAID, record_id, reason, day=day, left=left)
    return answer


carried_by(SupplierAdvance, "pay", _pay_advance)
carried_by(SupplierAdvance, "reverse", _reverse_advance)


def _use_also(
    db: Session, tenant_id: UUID, use_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    use = db.get(SupplierAdvanceUse, use_id)
    if use is None or use.tenant_id != tenant_id:
        return {}
    try:
        obligation_id = UUID(use.obligation)
    except ValueError:
        return {SupplierAdvance: [use.advance]}
    invoice_id = db.scalar(
        select(PaymentObligation.invoice_id).where(
            PaymentObligation.tenant_id == tenant_id,
            PaymentObligation.id == obligation_id,
        )
    )
    allocations = db.execute(
        select(
            SupplierPaymentAllocation.id, SupplierPaymentAllocation.payment_id
        ).where(
            SupplierPaymentAllocation.tenant_id == tenant_id,
            SupplierPaymentAllocation.obligation_id == obligation_id,
        )
    ).all()
    return {
        SupplierAdvance: [use.advance],
        PaymentObligation: [obligation_id],
        SupplierInvoice: [] if invoice_id is None else [invoice_id],
        SupplierPayment: [x.payment_id for x in allocations],
        SupplierPaymentAllocation: [x.id for x in allocations],
    }


def _event(
    use: SupplierAdvanceUse,
    obligation: PaymentObligation,
    invoice: SupplierInvoice,
    kind: str,
    document: str,
    amount: Decimal,
    now: datetime,
) -> LiabilityEvent:
    return LiabilityEvent(
        tenant_id=use.tenant_id,
        obligation_id=obligation.id,
        event_kind=kind,
        document_kind=document,
        document_id=use.id,
        supplier_ref=invoice.supplier_ref,
        currency_code=use.currency_code,
        amount=amount,
        source_reference=str(use.id),
        source_fingerprint=fingerprint_of({document: str(use.id)}),
        occurred_at=now,
    )


def _take_off(
    locked: Locked, use: SupplierAdvanceUse, value: Any, now: datetime
) -> list[Any]:
    advance = locked.one(SupplierAdvance)
    due = locked.one(PaymentObligation)
    invoice = locked.one(SupplierInvoice)
    if advance is None or due is None or invoice is None:
        raise Refused("choose the advance and the amount due")
    if advance.status != "paid":
        raise Refused("the advance is not paid")
    if (
        invoice.status != "APPROVED"
        or invoice.supplier_ref != str(advance.supplier)
        or invoice.currency_code != advance.currency_code
        or use.currency_code != advance.currency_code
    ):
        raise Refused("the advance and the bill do not fit together")
    waiting = {x.id for x in locked.all(SupplierPayment) if x.status in _WAITING}
    held = sum(
        (
            x.amount
            for x in locked.all(SupplierPaymentAllocation)
            if x.payment_id in waiting
        ),
        Decimal(0),
    )
    if not 0 < use.taken <= min(advance_left(advance), due.outstanding_amount - held):
        raise RefusedAmount("more than is left of the advance or of the amount due")
    due.outstanding_amount -= use.taken
    due.status = (
        ObligationStatus.SETTLED
        if due.outstanding_amount == 0
        else ObligationStatus.PARTIALLY_SETTLED
    )
    due.updated_at = now
    advance.used = (advance.used or Decimal(0)) + use.taken
    return [
        _event(
            use,
            due,
            invoice,
            "settlement_observed",
            "supplier_advance_use",
            -use.taken,
            now,
        )
    ]


def _put_back(
    locked: Locked, use: SupplierAdvanceUse, value: Any, now: datetime
) -> list[Any]:
    advance = locked.one(SupplierAdvance)
    due = locked.one(PaymentObligation)
    invoice = locked.one(SupplierInvoice)
    if advance is None or due is None or invoice is None:
        raise Refused("what this settled was not found")
    due.outstanding_amount += use.taken
    due.status = (
        ObligationStatus.OPEN
        if due.outstanding_amount == due.original_amount
        else ObligationStatus.PARTIALLY_SETTLED
    )
    due.updated_at = now
    advance.used = (advance.used or Decimal(0)) - use.taken
    return [
        _event(
            use,
            due,
            invoice,
            "settlement_reversed",
            "supplier_advance_use_reversal",
            use.taken,
            now,
        )
    ]


def _use_entry(locked: Locked, value: Any, use: SupplierAdvanceUse) -> Entry:
    advance = locked.one(SupplierAdvance)
    invoice = locked.one(SupplierInvoice)
    assert advance is not None and invoice is not None
    lines = (
        Line(
            _account(invoice.liability_account_ref, "owed on"),
            debit=use.taken,
        ),
        Line(_account(advance.advance_account, "for advances"), credit=use.taken),
    )
    rate = invoice.exchange_rate
    return Entry(
        day=use.used_on,
        currency=use.currency_code,
        lines=lines,
        rate=None if rate == 1 else rate,
    )


_USE_WRITES = (SupplierAdvance, PaymentObligation, LiabilityEvent)

USE_ACTIONS = actions_of(
    SupplierAdvanceUse,
    module=module,
    steps={
        "apply": Step(
            writes=_USE_WRITES,
            also=_use_also,
            rule=_take_off,
            booking=Booking(kind="supplier_advance_use", entry=_use_entry),
            then=True,
            person_only=True,
        ),
        "cancel": Step(),
        "reverse": Step(
            writes=_USE_WRITES,
            also=_use_also,
            rule=_put_back,
            person_only=True,
            then=True,
        ),
    },
)


def _apply(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """D-721: on a bill that still defers tax, taking the advance off releases
    that tax as a payment would, in the same save."""
    tax_release.hold(ctx)  # the command locks the bill and what is owed
    return run_command(
        ctx,
        USE_ACTIONS["apply"],
        Act(record_id),
        key,
        then=partial(_release_on_use, ctx, record_id),
    )


def _release_on_use(ctx: ListContext, use_id: UUID) -> None:
    tax_release.hold(ctx)
    use = ctx.db.get(SupplierAdvanceUse, use_id)
    assert use is not None
    invoice = _bill_of_use(ctx, use)
    rows = service.release_advance_tax(
        ctx.db,
        tenant_id=ctx.tenant_id,
        use_id=use.id,
        invoice_id=invoice.id,
        taken=use.taken,
        day=use.used_on,
        at=ctx.now,
    )
    _book_release(ctx, use, invoice, rows, "supplier_advance_use_release")
    tax_release.claim(ctx, rows, day=use.used_on, evidence=invoice.number)


def _reverse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    on = day or company_day(ctx.db, ctx.tenant_id, ctx.now)
    tax_release.hold(ctx)  # the command locks the bill and what is owed
    return run_command(
        ctx,
        USE_ACTIONS["reverse"],
        Act(record_id, reason=reason, day=day),
        key,
        then=partial(_take_back_release, ctx, record_id, on),
    )


def _take_back_release(ctx: ListContext, use_id: UUID, day: date) -> None:
    tax_release.hold(ctx)
    use = ctx.db.get(SupplierAdvanceUse, use_id)
    assert use is not None
    rows = service.take_back_advance_tax(
        ctx.db, tenant_id=ctx.tenant_id, use_id=use.id, day=day, at=ctx.now
    )
    if rows:
        _book_release(
            ctx,
            use,
            _bill_of_use(ctx, use),
            rows,
            "supplier_advance_use_release_reversal",
        )
        made = service._advance_tax_releases(ctx.db, ctx.tenant_id, use.id)
        tax_release.take_back(ctx, [x for x in made if not x.reverses], day=day)


def _bill_of_use(ctx: ListContext, use: SupplierAdvanceUse) -> SupplierInvoice:
    due = ctx.db.get(PaymentObligation, UUID(use.obligation))
    assert due is not None
    invoice = ctx.db.get(SupplierInvoice, due.invoice_id)
    assert invoice is not None
    return invoice


def _book_release(
    ctx: ListContext,
    use: SupplierAdvanceUse,
    invoice: SupplierInvoice,
    rows: Sequence[SupplierAdvanceTaxRelease],
    kind: str,
) -> None:
    """The tax moved between the two accounts, at the bill's rate. A negative
    row (put back) is the same pair the other way round."""
    if not rows:
        return
    lines: list[Line] = []
    for row in rows:
        debit, credit = row.release_account_ref, row.deferral_account_ref
        if row.reverses:
            debit, credit = credit, debit
        amount = abs(row.amount)
        lines.append(Line(_account(debit, "for claimed tax"), debit=amount))
        lines.append(Line(_account(credit, "for deferred tax"), credit=amount))
    rate = invoice.exchange_rate
    bound_ledger().book(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner="payables",
        kind=kind,
        document_id=use.id,
        entry=Entry(
            day=rows[0].released_on,
            currency=use.currency_code,
            lines=tuple(lines),
            rate=None if rate == 1 else rate,
        ),
        actor_id=ctx.actor_id,
    )


carried_by(SupplierAdvanceUse, "apply", _apply)
# not shown first, like every reversal here: the VAT it holds again is kept in the
# tax register, whose rows have no history, so the preview was refused
carried_by(SupplierAdvanceUse, "reverse", _reverse)

__all__ = ["ADVANCE_ACTIONS", "BILL_ACTIONS", "USE_ACTIONS", "WITHOUT_ORDER"]
