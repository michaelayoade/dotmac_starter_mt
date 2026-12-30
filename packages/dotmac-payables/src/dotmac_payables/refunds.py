"""Money a supplier pays back, of a credit's unused amount or of an advance.
Debit the account it was received into, credit what the credit or the advance
stands on. Tax is untouched: the credit note already said it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import Booking, Entry, Line
from dotmac_kernel.commands import DONE, Answer, Key, Locked, run_command
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_payables import service, withholding
from dotmac_payables.actions import _account, _keep_rate
from dotmac_payables.bank_questions import REFUND_RECEIVED, said_left
from dotmac_payables.contracts import (
    Refused,
    RefusedAmount,
)
from dotmac_payables.manifest import module
from dotmac_payables.models import CreditNote, LiabilityEvent
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierCredit,
    SupplierRefund,
    advance_left,
)
from dotmac_payables.with_bank import bank, bank_runs


def _note_of(db: Session, tenant_id: UUID, credit_id: UUID) -> CreditNote | None:
    """The booked note of a credit record: its number is the record's."""
    held = db.get(SupplierCredit, credit_id)
    if held is None or held.tenant_id != tenant_id:
        return None
    return db.scalar(
        select(CreditNote).where(
            CreditNote.tenant_id == tenant_id,
            CreditNote.number == held.number.upper(),
        )
    )


def _also(
    db: Session, tenant_id: UUID, refund_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    refund = db.get(SupplierRefund, refund_id)
    if refund is None or refund.tenant_id != tenant_id:
        return {}
    if refund.advance is not None:
        return {SupplierAdvance: [refund.advance]}
    if refund.credit is None:
        return {}
    note = _note_of(db, tenant_id, refund.credit)
    return {} if note is None else {CreditNote: [note.id]}


def _event(
    refund: SupplierRefund,
    note: CreditNote,
    kind: str,
    amount: Decimal,
    day: date,
) -> LiabilityEvent:
    """What we owe this supplier changes by the books' own day. ``document_id``
    is the credit note: the daily check finds the account through it."""
    return LiabilityEvent(
        tenant_id=refund.tenant_id,
        event_kind=kind,
        document_kind="credit_note",
        document_id=note.id,
        supplier_ref=note.supplier_ref,
        currency_code=note.currency_code,
        amount=amount,
        source_reference=str(refund.id),
        source_fingerprint=fingerprint_of({kind: str(refund.id)}),
        # noon, so that no time zone moves it off its day
        occurred_at=datetime.combine(day, time(12), tzinfo=UTC),
    )


def tax_share(advance: Any, amount: Decimal) -> Decimal:
    """Of ``amount`` of the advance paid back, the part that was tax kept back:
    the share of all that is then paid back, less what the refunds that stand
    already gave back, so the last one takes what is left."""
    kept = advance.withheld or Decimal(0)
    if not kept:
        return Decimal(0)
    total = (advance.refunded or Decimal(0)) + amount
    given = advance.refunded_tax or Decimal(0)
    due = (kept * total / advance.paid).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return min(max(due - given, Decimal(0)), kept - given)


def take(
    locked: Locked, refund: SupplierRefund, value: Any, now: datetime
) -> list[Any]:
    """Judged with the credit note or the advance locked."""
    if (refund.credit is None) == (refund.advance is None):
        raise Refused("Choose the credit or the advance: one of the two.")
    if refund.refunded <= 0:
        raise RefusedAmount("Say how much was paid back.")
    if refund.advance is not None:
        advance = locked.one(SupplierAdvance)
        if advance is None or advance.status != "paid":
            raise Refused("The advance is not paid.")
        _fits(refund, str(advance.supplier), advance.currency_code, advance.paid_on)
        if refund.refunded > advance_left(advance):
            raise RefusedAmount("That is more than is left of the advance.")
        share = tax_share(advance, refund.refunded)
        refund.withheld = share or None
        advance.refunded_tax = (advance.refunded_tax or Decimal(0)) + share
        advance.refunded = (advance.refunded or Decimal(0)) + refund.refunded
        return []
    note = locked.one(CreditNote)
    if note is None or note.status != "APPROVED":
        raise Refused("The credit is not booked.")
    _fits(refund, note.supplier_ref, note.currency_code, note.credit_date)
    if refund.refunded > note.available_amount:
        raise RefusedAmount("That is more than is unused of the credit.")
    note.available_amount -= refund.refunded
    note.updated_at = now
    return [
        _event(refund, note, "credit_refunded", refund.refunded, refund.refunded_on)
    ]


def _fits(
    refund: SupplierRefund, supplier: str, currency: str, not_before: date
) -> None:
    if supplier != str(refund.supplier):
        raise Refused("That is another supplier's.")
    if currency != refund.currency_code:
        raise Refused(f"It was in {currency}.")
    if refund.refunded_on < not_before:
        raise Refused("Money cannot come back before it went.")


def put_back(
    locked: Locked, refund: SupplierRefund, value: Act, now: datetime
) -> list[Any]:
    if refund.advance is not None:
        advance = locked.one(SupplierAdvance)
        if advance is None:
            raise Refused("The advance was not found.")
        advance.refunded = (advance.refunded or Decimal(0)) - refund.refunded
        advance.refunded_tax = (advance.refunded_tax or Decimal(0)) - (
            refund.withheld or Decimal(0)
        )
        return []
    note = locked.one(CreditNote)
    if note is None:
        raise Refused("The credit was not found.")
    # the database raises what is unused, from the rows that stand
    return [
        _event(
            refund,
            note,
            "credit_refund_reversed",
            -refund.refunded,
            value.day or company_day(object_session(refund), locked.tenant_id, now),
        )
    ]


def entry(locked: Locked, value: Any, refund: SupplierRefund) -> Entry:
    if refund.advance is not None:
        advance = locked.one(SupplierAdvance)
        assert advance is not None
        of = _account(advance.advance_account, "for advances")
        paid_off = ("payables", "supplier_advance", advance.id)
    else:
        note = locked.one(CreditNote)
        assert note is not None
        of = _account(note.liability_account_ref, "owed on")
        paid_off = ("payables", "credit_note", note.id)
    rate = None if refund.rate in (None, 1) else refund.rate
    # the tax share never left the bank: it is no longer owed instead
    kept = refund.withheld or Decimal(0)
    lines = [
        Line(
            _account(refund.received_account, "received into"),
            debit=refund.refunded - kept,
        ),
        # abroad, the ledger books the difference of the two rates
        Line(of, credit=refund.refunded, settles=None if rate is None else paid_off),
    ]
    if kept:
        assert advance is not None
        owed_on = _account(advance.withheld_account, "for withheld tax")
        lines.append(Line(owed_on, debit=kept))
    return Entry(
        day=refund.refunded_on,
        currency=refund.currency_code,
        lines=tuple(lines),
        rate=rate,
    )


_WRITES = (SupplierAdvance, CreditNote, LiabilityEvent)

REFUND_ACTIONS = actions_of(
    SupplierRefund,
    module=module,
    steps={
        "record": Step(
            writes=_WRITES,
            also=_also,
            rule=take,
            booking=Booking(kind="supplier_refund", entry=entry),
            # the bank's or provider's own report still records it
            person_only=True,
            on_report=True,
        ),
        "cancel": Step(),
        "reverse": Step(writes=_WRITES, also=_also, rule=put_back, person_only=True),
    },
)


def refuse_held_tax(db: Session, tenant_id: UUID, note: CreditNote) -> None:
    """A cash credit keeps its unused amount. One that split held tax may be
    refunded: a refund reversed raises what is unused from the rows, and the tax
    does not move."""
    if service._credit_is_cash(db, tenant_id, note.id):
        raise Refused(
            "This credit is part of a payment record; a refund of it cannot be "
            "recorded here."
        )


def _received_into(ctx: ListContext, refund: SupplierRefund) -> None:
    if not bank_runs():
        raise Refused(
            "Money a supplier pays back is recorded on a bank account, which needs "
            "Banking: switch Banking on first."
        )
    account = (
        None
        if refund.received_into is None
        else bank().our_account(ctx.db, ctx.tenant_id, refund.received_into)
    )
    if account is None or not account.active or not account.our_money:
        raise Refused("Choose the bank account it was received into.")
    if account.currency_code != refund.currency_code:
        raise Refused("That bank account is in another currency.")
    if not account.ledger_account:
        raise Refused("That bank account names no account of the books.")
    refund.received_account = account.ledger_account


def _say_what_arrives(
    ctx: ListContext, refund: SupplierRefund, values: Mapping[str, Any] | None
) -> None:
    """The amount is of the advance, tax included; less arrives at the bank."""
    if refund.advance is None:
        return
    advance = ctx.db.get(SupplierAdvance, refund.advance)
    if advance is None or advance.tenant_id != ctx.tenant_id:
        return
    share = tax_share(advance, refund.refunded)
    if share and (values or {}).get("reaches_bank") != "yes":
        raise RefusedAmount(
            f"{refund.refunded} is of the advance, tax included: "
            f"{refund.refunded - share} must have reached the bank ({share} was "
            "kept back as tax). Confirm that figure, or correct the amount."
        )


def _record(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        refund = ctx.db.get(SupplierRefund, record_id)
        if (
            refund is not None
            and refund.tenant_id == ctx.tenant_id
            and refund.status == "draft"
        ):
            _received_into(ctx, refund)
            _say_what_arrives(ctx, refund, values)
            if refund.credit is not None:
                note = _note_of(ctx.db, ctx.tenant_id, refund.credit)
                if note is not None:
                    refuse_held_tax(ctx.db, ctx.tenant_id, note)
            if refund.currency_code != company_currency(ctx.db, ctx.tenant_id):
                _keep_rate(ctx, refund, "supplier_refund", refund.refunded_on)
            ctx.db.flush()
        answer = run_command(ctx, REFUND_ACTIONS["record"], Act(record_id), key)
        if answer.outcome == DONE and refund is not None:
            _note_received(ctx, refund)
            _tax_given_back(ctx, refund)
        return answer


def _tax_given_back(ctx: ListContext, refund: SupplierRefund) -> None:
    if not refund.withheld:
        return
    advance = ctx.db.get(SupplierAdvance, refund.advance)
    assert advance is not None
    withholding.part_given_back(
        ctx.db,
        tenant_id=ctx.tenant_id,
        payment_number=advance.number,
        refund_ref=str(refund.id),
        tax=Money.of(refund.withheld, currency(refund.currency_code)),
        day=refund.refunded_on,
        now=ctx.now,
    )


def _tax_counts_again(ctx: ListContext, record_id: UUID, day: date | None) -> None:
    refund = ctx.db.get(SupplierRefund, record_id)
    if refund is None or not refund.withheld:
        return
    advance = ctx.db.get(SupplierAdvance, refund.advance)
    assert advance is not None
    withholding.counts_when_paid(
        ctx.db,
        tenant_id=ctx.tenant_id,
        payment_number=advance.number,
        day=max(day or company_day(ctx.db, ctx.tenant_id, ctx.now), refund.refunded_on),
        now=ctx.now,
        of=withholding.ADVANCE,
        once_ref=str(refund.id),
    )


def _note_received(ctx: ListContext, refund: SupplierRefund) -> None:
    """D-677: banking is told what came in, so the bank's line finds it."""
    bank().note_received(
        ctx,
        REFUND_RECEIVED,
        refund.id,
        day=refund.refunded_on,
        amount=Money.of(
            refund.refunded - (refund.withheld or Decimal(0)),
            currency(refund.currency_code),
        ),
        into=refund.received_into,
        reference=refund.reference or refund.number,
        words=f"Refund from a supplier {refund.number}",
    )


def _reverse(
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
        answer = run_command(ctx, REFUND_ACTIONS["reverse"], act, key)
        if answer.outcome == DONE:
            _tax_counts_again(ctx, record_id, day)
            asked = bool(
                bank().left_choices(
                    ctx.db,
                    ctx.tenant_id,
                    REFUND_RECEIVED,
                    record_id,
                    coming_in=True,
                )
            )
            left = said_left(values, asked)
            bank().release(ctx, REFUND_RECEIVED, record_id, reason, day=day, left=left)
        return answer


carried_by(SupplierRefund, "record", _record)
carried_by(SupplierRefund, "reverse", _reverse)

__all__ = ["REFUND_ACTIONS", "entry", "put_back", "refuse_held_tax", "take"]
