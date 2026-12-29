"""Recording what was paid to the tax office, and taking it back.

One money command each way: the entry is booked in the same save (owed tax,
penalty and interest against the bank account's ledger account), and whoever
keeps the bank is told, so the statement line can be matched with it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.booking import Booking, Entry, Line
from dotmac_kernel.commands import Command, Effect, Key, Locked, Move, run_command
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.record_actions import Act
from dotmac_kernel.records import Entry as Listed
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_tax import books, names
from dotmac_tax.bank import Bank, bank
from dotmac_tax.manifest import module
from dotmac_tax.models import (
    StatutoryReportDefinition,
    TaxFilingObligation,
    TaxPayment,
    TaxReturn,
)
from dotmac_tax.references import references, waiting_references, waiting_tax

_FILED = ("filed", "accepted")
_REF = "tax.payment:"


@dataclass(frozen=True)
class Payment:
    return_id: UUID
    obligation_id: UUID
    bank_account_id: UUID
    cash_account_id: UUID
    layout_code: str
    currency_code: str
    paid_on: date
    tax: Decimal
    penalty: Decimal
    interest: Decimal
    reference: str
    #: Who asked, where a job books what they asked for.
    asked_by: UUID | None = None


def open_amount(returns: Iterable[Any], payments: Iterable[Any]) -> Decimal:
    """What the latest filed version says is owed, less what stands paid."""
    filed = [r for r in returns if r.status in _FILED]
    if not filed:
        return Decimal(0)
    owed = max(filed, key=lambda r: r.filed_at).payable_amount
    paid = sum((p.tax_amount for p in payments if p.status == "recorded"), Decimal(0))
    return owed - paid


def _of_period(
    db: Session, tenant_id: UUID, obligation_id: UUID
) -> tuple[list[Any], list[Any]]:
    returns = db.scalars(
        select(TaxReturn).where(
            TaxReturn.tenant_id == tenant_id,
            TaxReturn.obligation_id == obligation_id,
        )
    ).all()
    payments = db.scalars(
        select(TaxPayment).where(
            TaxPayment.tenant_id == tenant_id,
            TaxPayment.obligation_id == obligation_id,
        )
    ).all()
    return list(returns), list(payments)


def _find(
    db: Session, tenant_id: UUID, value: Payment
) -> Mapping[type, Iterable[UUID]]:
    returns, payments = _of_period(db, tenant_id, value.obligation_id)
    if value.return_id not in {r.id for r in returns}:
        raise NotFoundError("There is no such return.")
    return {
        TaxReturn: [r.id for r in returns],
        TaxPayment: [p.id for p in payments],
    }


def _record(locked: Locked, value: Payment, now: datetime) -> Sequence[Any]:
    returns = locked.all(TaxReturn)
    asked = next(r for r in returns if r.id == value.return_id)
    if asked.status not in _FILED:
        raise ConflictError("Only a filed return is paid.", code="blocked")
    if min(value.tax, value.penalty, value.interest) < 0 or (
        value.tax + value.penalty + value.interest <= 0
    ):
        raise BadRequestError("Say what was paid.")
    db = object_session(asked)
    assert db is not None
    # not the reference this payment itself carries
    asked_for = [
        x
        for x in waiting_references(db, locked.tenant_id, [r.id for r in returns])
        if value.reference not in (x.number, x.order_id)
    ]
    still = open_amount(returns, locked.all(TaxPayment))
    still -= sum((Decimal(x.detail.get("tax", "0")) for x in asked_for), Decimal(0))
    if value.tax > max(still, Decimal(0)):
        named = ", ".join(x.number or x.title for x in asked_for)
        waits = f" Waiting on reference {named}." if asked_for else ""
        raise ConflictError(
            f"Only {max(still, Decimal(0))} of the tax is still open.{waits}",
            code="blocked",
        )
    return (
        TaxPayment(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            return_id=value.return_id,
            obligation_id=value.obligation_id,
            bank_account_id=value.bank_account_id,
            paid_on=value.paid_on,
            reference=value.reference,
            currency_code=value.currency_code,
            tax_amount=value.tax,
            penalty_amount=value.penalty,
            interest_amount=value.interest,
            status="recorded",
            recorded_by_id=value.asked_by or UUID(locked.actor_id),
            recorded_at=now,
        ),
    )


def payment_entry(locked: Any, value: Payment, record: Any) -> Entry:
    lines = []
    if value.tax:
        lines.append(
            Line(
                role=books.TAX_OWED,
                keys=((books.RETURN_KEY, value.layout_code),),
                debit=value.tax,
            )
        )
    if value.penalty:
        lines.append(Line(role=books.PENALTY, debit=value.penalty))
    if value.interest:
        lines.append(Line(role=books.INTEREST, debit=value.interest))
    total = value.tax + value.penalty + value.interest
    lines.append(Line(value.cash_account_id, credit=total))
    return Entry(day=value.paid_on, currency=value.currency_code, lines=tuple(lines))


RECORD = Command(
    name=names.RECORD_PAYMENT,
    module=module,
    permission="tax.payment.change",
    action=names.RECORD_PAYMENT,
    record=TaxPayment,
    find=_find,
    rule=_record,
    writes=(TaxPayment,),
    stamp=lambda row: (str(row.recorded_by_id), row.recorded_at),
    effect=Effect(
        constraint="uq_tax_payments_live_ref",
        identity=lambda v: {
            "obligation_id": v.obligation_id,
            "reference": v.reference,
        },
        content=lambda v: {
            "bank_account_id": v.bank_account_id,
            "paid_on": v.paid_on,
            "tax_amount": v.tax,
            "penalty_amount": v.penalty,
            "interest_amount": v.interest,
        },
        live=("recorded",),
    ),
    booking=Booking(kind="tax_payment", entry=payment_entry),
)


def _find_reversed(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    row = db.get(TaxPayment, value.record_id)
    if row is None or row.tenant_id != tenant_id:
        raise NotFoundError("There is no such payment.")
    return {TaxPayment: [row.id]}


def _reverse(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    row = locked.all(TaxPayment)[0]
    row.status = "reversed"
    row.reversed_on = value.day
    return ()


REVERSE = Command(
    name=names.REVERSE_PAYMENT,
    module=module,
    permission="tax.payment.reverse",
    action=names.REVERSE_PAYMENT,
    record=TaxPayment,
    find=_find_reversed,
    rule=_reverse,
    writes=(TaxPayment,),
    stamp=lambda row: (str(row.recorded_by_id), row.recorded_at),
    move=Move(
        record_id=lambda v: v.record_id, end="reversed", from_states=("recorded",)
    ),
    booking=Booking(kind="tax_payment", reverses=True),
    needs_reason=True,
    person_only=True,
)


def _keeper() -> Bank:
    found = bank()
    if found is None:
        raise ConflictError("No bank accounts are kept here.", code="blocked")
    return found


def _number(values: Mapping[str, Any], name: str, places: int) -> Decimal:
    said = values.get(name)
    if said in (None, ""):
        return Decimal(0)
    return Decimal(str(said)).quantize(
        Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP
    )


def account_options(ctx: ListContext) -> list[tuple[str, str]]:
    found = bank()
    return [] if found is None else found.options(ctx)


def opening_values(ctx: ListContext, record_id: Any) -> Mapping[str, str]:
    """The form starts at what is still open."""
    # the other questions are of this payment: nothing of them is stored yet,
    # and an empty day is the company's day when pressed
    opened = dict.fromkeys(
        (
            "day",
            "bank_account",
            "amount",
            "penalty",
            "interest",
            "reference",
            "how",
            "service_type",
        ),
        "",
    )
    row = ctx.db.get(TaxReturn, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        return opened
    returns, payments = _of_period(ctx.db, ctx.tenant_id, row.obligation_id)
    still = open_amount(returns, payments)
    try:
        still -= waiting_tax(ctx.db, ctx.tenant_id, [r.id for r in returns])
    except ConflictError:
        return opened  # what waits can't be asked: no amount is guessed
    return {**opened, "amount": str(max(still, Decimal(0)))}


def _filed_return(ctx: ListContext, record_id: str) -> tuple[Any, Any, Any]:
    row = ctx.db.get(TaxReturn, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such return.")
    period = ctx.db.get(TaxFilingObligation, row.obligation_id)
    assert period is not None
    layout = ctx.db.get(StatutoryReportDefinition, period.definition_id)
    assert layout is not None
    return row, period, layout


def _account(ctx: ListContext, account_id: UUID, currency: str) -> UUID:
    held = _keeper().account(ctx.db, ctx.tenant_id, account_id)
    if held is None or held[1] != currency:
        raise ConflictError(
            "Choose a bank account in the return's currency that names a "
            "ledger account.",
            code="blocked",
        )
    return held[0]


def _pay(ctx: ListContext, value: Payment, minor_units: int, words: str) -> None:
    """Book the payment and tell the bank, in one save."""
    with conflict_savepoint(ctx.db):
        key = ctx.key or f"pay:{value.return_id}:{value.reference}"
        kind = "job" if running_job() else "form"
        answer = run_command(ctx, RECORD, value, Key(kind, key))
        total = value.tax + value.penalty + value.interest
        ref = f"{_REF}{answer.record_id}"
        _keeper().out(
            ctx,
            value.bank_account_id,
            value.paid_on,
            Money(total, Currency(value.currency_code, minor_units)),
            ref,
            words,
            reference=value.reference,
        )


def _day(value: Any, otherwise: date) -> date:
    if value in (None, ""):
        return otherwise
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def record_button(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """Note a payment made, or ask for a reference to pay by."""
    row, period, layout = _filed_return(ctx, record_id)
    account_id = UUID(str(values.get("bank_account")))
    cash = _account(ctx, account_id, row.currency_code)
    tax = _number(values, "amount", row.minor_units)
    penalty = _number(values, "penalty", row.minor_units)
    interest = _number(values, "interest", row.minor_units)
    if values.get("how") == "reference":
        amounts = (tax, penalty, interest)
        _ask_reference(ctx, row, period, layout, account_id, amounts, values)
        return
    reference = str(values.get("reference") or "").strip()
    if not reference:
        raise BadRequestError("Say the reference of the payment.")
    value = Payment(
        return_id=row.id,
        obligation_id=period.id,
        bank_account_id=account_id,
        cash_account_id=cash,
        layout_code=layout.code,
        currency_code=row.currency_code,
        paid_on=_day(values.get("day"), company_day(ctx.db, ctx.tenant_id, ctx.now)),
        tax=tax,
        penalty=penalty,
        interest=interest,
        reference=reference,
    )
    _pay(ctx, value, row.minor_units, f"Tax paid: {layout.name}, {reference}")


def _ask_reference(
    ctx: ListContext,
    row: Any,
    period: Any,
    layout: Any,
    account_id: UUID,
    amounts: tuple[Decimal, Decimal, Decimal],
    values: Mapping[str, Any],
) -> None:
    keeper = references()
    if keeper is None:
        raise ConflictError("No payment references are kept here.", code="blocked")
    tax, penalty, interest = amounts
    # two people asking at once take turns
    ctx.db.execute(
        select(TaxReturn.id)
        .where(
            TaxReturn.tenant_id == ctx.tenant_id,
            TaxReturn.obligation_id == period.id,
        )
        .with_for_update()
    ).all()
    returns, payments = _of_period(ctx.db, ctx.tenant_id, period.id)
    if row.status not in _FILED:
        raise ConflictError("Only a filed return is paid.", code="blocked")
    if min(amounts) < 0 or sum(amounts) <= 0:
        raise BadRequestError("Say what is to be paid.")
    still = open_amount(returns, payments)
    still -= waiting_tax(ctx.db, ctx.tenant_id, [r.id for r in returns])
    if tax > max(still, Decimal(0)):
        raise ConflictError(
            f"Only {max(still, Decimal(0))} of the tax is still open.",
            code="blocked",
        )
    keeper.make(
        ctx,
        subject_kind="tax.return",
        subject_id=row.id,
        title=f"Tax: {layout.name}",
        detail={
            "bank_account": str(account_id),
            "tax": str(tax),
            "penalty": str(penalty),
            "interest": str(interest),
        },
        amount=tax + penalty + interest,
        currency=row.currency_code,
        minor_units=row.minor_units,
        service_type=str(values.get("service_type") or "").strip(),
    )


def paid_by_reference(ctx: ListContext, held: Any, on: date) -> None:
    """A tax reference was paid: booked like a payment noted by hand."""
    row, period, layout = _filed_return(ctx, str(held.subject_id))
    account_id = UUID(held.detail["bank_account"])
    number = held.number or held.order_id
    value = Payment(
        return_id=row.id,
        obligation_id=period.id,
        bank_account_id=account_id,
        cash_account_id=_account(ctx, account_id, row.currency_code),
        layout_code=layout.code,
        currency_code=row.currency_code,
        paid_on=on,
        tax=Decimal(held.detail["tax"]),
        penalty=Decimal(held.detail["penalty"]),
        interest=Decimal(held.detail["interest"]),
        reference=number,
        asked_by=held.asked_by_id,
    )
    _pay(ctx, value, row.minor_units, f"Tax paid: {layout.name}, {number}")


_NOTED_AGAIN_DAYS = 31


def note_again(db: Session, tenant_id: UUID, now: datetime) -> int:
    """For the job: a recent payment the bank has no note of is told again, and
    a recent reversal whose note still stands is withdrawn again."""
    keeper = bank()
    if keeper is None:
        return 0
    rows = db.scalars(
        select(TaxPayment).where(
            TaxPayment.tenant_id == tenant_id,
            TaxPayment.status == "recorded",
            TaxPayment.recorded_at >= now - timedelta(days=_NOTED_AGAIN_DAYS),
        )
    ).all()
    told = 0
    for row in rows:
        ref = f"{_REF}{row.id}"
        if keeper.noted(db, tenant_id, ref):
            continue
        filed = db.get(TaxReturn, row.return_id)
        assert filed is not None
        total = row.tax_amount + row.penalty_amount + row.interest_amount
        keeper.out(
            SimpleNamespace(db=db, tenant_id=tenant_id),
            row.bank_account_id,
            row.paid_on,
            Money(total, Currency(row.currency_code, filed.minor_units)),
            ref,
            f"Tax paid: {row.reference}",
            reference=row.reference,
            again=f"{now:%Y%m%d%H%M}",
        )
        told += 1
    undone = db.scalars(
        select(TaxPayment).where(
            TaxPayment.tenant_id == tenant_id,
            TaxPayment.status != "recorded",
            TaxPayment.recorded_at >= now - timedelta(days=_NOTED_AGAIN_DAYS),
        )
    ).all()
    for row in undone:
        ref = f"{_REF}{row.id}"
        if keeper.standing(db, tenant_id, ref) and not keeper.held(db, tenant_id, ref):
            keeper.back(
                SimpleNamespace(db=db, tenant_id=tenant_id),
                ref,
                "Tax payment reversed",
            )
    return told


def noted_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Listed]:
    """On the payment's page: whether the bank has its note."""
    row = ctx.db.get(TaxPayment, UUID(str(record_id)))
    keeper = bank()
    if row is None or row.tenant_id != ctx.tenant_id or keeper is None:
        return []
    ref = f"{_REF}{row.id}"
    if row.status == "recorded":
        noted = keeper.noted(ctx.db, ctx.tenant_id, ref)
        words = f"Noted with the bank: {'yes' if noted else 'not yet'}"
    elif keeper.standing(ctx.db, ctx.tenant_id, ref):
        words = "The note at the bank is not withdrawn yet: it is asked again."
    else:
        return []
    return [Listed("noted", row.recorded_at, "", words)][offset : offset + limit]


def reverse_button(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    payment_id = UUID(str(record_id))
    why = str(values.get("why") or "").strip()
    if not why:
        raise BadRequestError("Say why.")
    ref = f"{_REF}{payment_id}"
    with conflict_savepoint(ctx.db):
        run_command(
            ctx,
            REVERSE,
            Act(payment_id, why, company_day(ctx.db, ctx.tenant_id, ctx.now)),
            Key("form", ctx.key or f"reverse:{payment_id}"),
        )
        # after the tax rows are locked: tax comes before banking
        if held := _keeper().held(ctx.db, ctx.tenant_id, ref):
            raise ConflictError(held, code="blocked")
        _keeper().back(ctx, ref, why)


__all__ = [
    "RECORD",
    "REVERSE",
    "Payment",
    "account_options",
    "open_amount",
    "opening_values",
    "payment_entry",
    "paid_by_reference",
    "record_button",
    "reverse_button",
]
