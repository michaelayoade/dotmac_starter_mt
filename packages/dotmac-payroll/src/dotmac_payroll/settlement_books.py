"""Money payroll pays out, and what comes back, in the books in the same save.

One payment per press: salaries (the bank file, or by hand) and one statutory
account and receiver. Its entry debits what is owed, one line per account, and
credits the ledger account of the bank account. Neither the entry nor the note
to the bank names a person.

Rights are asked by the caller. Every function takes a ``ListContext`` (or the
session), does all of it or raises `pay.Refused`, and is called from an action
of the caller's own, never from a declared action's step: a step may not book.

A payment noted before payments were records has no ``payment_id`` and no
entry; its part comes back by the same command, with nothing booked. No new one
is made.

Locks are taken in one order everywhere: the payments, by id, and then what is
owed, by id.

A reason a person types stays on payroll's own records; the ledger and the bank
note are told fixed words.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.booking import Entry, Line, bound_ledger, has_books
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_payroll import books, pay, references, service
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollLiability,
    PayrollLiabilitySettlement,
    PayrollPayment,
    PayrollRun,
    PayrollSettlementReversal,
)
from dotmac_payroll.ports import PAYROLL_BANK, SALARY
from dotmac_payroll.records import PayPart

SALARIES: Final = "salaries"
STATUTORY: Final = "statutory"
_NET: Final = "employee-net-pay"
_PAYMENT: Final = "payroll_payment"
_RETURN: Final = "salary_return"
#: All that whoever matches sees of a private note: no run, name or number.
SALARY_WORDS: Final = "Salary payment"
RETURNED_WORDS: Final = "Salary returned"
#: What leaves payroll about an undoing. What a person typed stays here.
_UNDONE: Final = "payroll payment taken back"
#: How long a payment the bank has no note of is still told again.
_NOTED_AGAIN_DAYS: Final = 31
#: A note that starts so is a private line: banking shows it to who may pay.
_PRIVATE: Final = f"private:{SALARY}:"


def _keeper() -> Any | None:
    """Who keeps the bank accounts, or None where none are kept. Unreadable is
    refused, never taken for none."""
    try:
        found = active_contributions(PAYROLL_BANK)
    except ContributionError:
        raise pay.Refused("No bank accounts are kept here.") from None
    return found[0].target if found else None


def _bank() -> Any:
    found = _keeper()
    if found is None:
        raise pay.Refused("No bank accounts are kept here.")
    return found


def _account(
    db: Session, tenant_id: UUID, account_id: UUID | None, currency: str
) -> UUID | None:
    """The ledger account the money leaves. None, with no bank account: paid
    where no bank accounts are kept."""
    if account_id is None:
        if _keeper() is not None:
            raise pay.Refused("Choose the bank account it was paid from.")
        return None
    held = _bank().account(db, tenant_id, account_id)
    if held is None or held[1] != currency:
        raise pay.Refused(
            "Choose a bank account in the payment's currency that names a "
            "ledger account."
        )
    return held[0]


def _said(reference: str) -> str:
    text = reference.strip()
    if not text:
        raise pay.Refused("Say the reference of the payment.")
    return text[:200]


def _ref(payment: PayrollPayment) -> str:
    plain = f"payroll.payment:{payment.id}"
    return f"{_PRIVATE}{plain}" if payment.kind == SALARIES else plain


@dataclass(frozen=True)
class Paid:
    """One press that paid: a statutory account's months, or salary parts."""

    record_id: UUID
    kind: str
    bank_account_id: UUID | None
    day: date
    reference: str
    key: str
    account_ref: str = ""
    beneficiary_ref: str = ""
    split: tuple[tuple[UUID, Decimal], ...] = ()
    parts: tuple[UUID, ...] = ()
    note_bank: bool = False
    #: By a provider's reference: the money that left and its currency. The
    #: months are chosen when it is booked, and the job acts for who asked.
    sent: Decimal | None = None
    currency: str = ""
    asked_by: UUID | None = None


@dataclass(frozen=True)
class TakenBack:
    record_id: UUID
    day: date
    #: What the person said; it stays on payroll.
    why: str
    sent_back: bool = False
    salaries: bool = False
    #: All the ledger says.
    reason: str = _UNDONE


@dataclass(frozen=True)
class CameBack:
    settlement_id: UUID
    day: date
    why: str


def _money(amount: Decimal, currency: str, minor_units: int) -> Money:
    return Money(amount, Currency(currency, minor_units))


def _entry(day: date, currency: str, lines: Sequence[Line]) -> Entry:
    return Entry(day=day, currency=currency, lines=tuple(lines))


def _by_account(
    amounts: dict[str, Decimal], cash: UUID | None, *, back: bool = False
) -> list[Line]:
    """One line per account, and the bank's. ``back``: the money came in."""
    lines = [
        Line(
            role=books.BY_CODE,
            keys=(("code", code),),
            debit=Decimal(0) if back else amount,
            credit=amount if back else Decimal(0),
        )
        for code, amount in sorted(amounts.items())
    ]
    total = sum(amounts.values(), Decimal(0))
    # no bank account: the role "paid from by hand", as a loan paid by hand
    money: dict[str, Any] = {"debit": total} if back else {"credit": total}
    if cash is None:
        lines.append(Line(role=books.PAID_FROM, **money))
    else:
        lines.append(Line(cash, **money))
    return lines


def _again(
    db: Session,
    tenant_id: UUID,
    payment_id: UUID,
    **pressed: Any,
) -> PayrollPayment | None:
    """The same press sent twice gives the same payment; anything else under the
    same id is refused."""
    found = db.scalar(
        select(PayrollPayment).where(
            PayrollPayment.tenant_id == tenant_id, PayrollPayment.id == payment_id
        )
    )
    if found is None:
        return None
    if any(getattr(found, name) != value for name, value in pressed.items()):
        raise pay.Refused("That payment was already recorded differently.")
    return found


def _settled_by(
    db: Session, tenant_id: UUID, payment_id: UUID
) -> list[PayrollLiabilitySettlement]:
    """What one press settled, reversed since or not."""
    return list(
        db.scalars(
            select(PayrollLiabilitySettlement).where(
                PayrollLiabilitySettlement.tenant_id == tenant_id,
                or_(
                    and_(
                        PayrollLiabilitySettlement.payment_id == payment_id,
                        PayrollLiabilitySettlement.used_by_id.is_(None),
                    ),
                    PayrollLiabilitySettlement.used_by_id == payment_id,
                ),
            )
        )
    )


def _part_of(settlement: PayrollLiabilitySettlement) -> UUID:
    """A part's settlement is named ``part:<id>:...`` (`pay.settle_part`)."""
    return UUID(settlement.settlement_ref.split(":")[1])


def _not_ahead(db: Session, tenant_id: UUID, day: date) -> None:
    if day > company_day(db, tenant_id, datetime.now(UTC)):
        raise pay.Refused("The day has not come yet.")


def _payment(db: Session, tenant_id: UUID, payment_id: UUID) -> PayrollPayment:
    row = db.scalar(
        select(PayrollPayment)
        .where(PayrollPayment.tenant_id == tenant_id, PayrollPayment.id == payment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise pay.Refused("That payment is not there.")
    return row


def _lock_payments(db: Session, tenant_id: UUID, ids: Iterable[UUID]) -> None:
    """In the one order, before anything that is owed is locked."""
    for payment_id in sorted(set(ids), key=str):
        _payment(db, tenant_id, payment_id)


def lock_payments_of(db: Session, tenant_id: UUID, calculation_id: UUID) -> None:
    """For reversing a payslip: its payments are locked before what it owes."""
    _lock_payments(
        db,
        tenant_id,
        db.scalars(
            select(PayrollLiabilitySettlement.payment_id)
            .join(
                PayrollLiability,
                PayrollLiability.id == PayrollLiabilitySettlement.liability_id,
            )
            .where(
                PayrollLiabilitySettlement.tenant_id == tenant_id,
                PayrollLiability.calculation_id == calculation_id,
                PayrollLiabilitySettlement.payment_id.is_not(None),
            )
        ),
    )


def _standing(
    db: Session, tenant_id: UUID, *where: Any
) -> list[PayrollLiabilitySettlement]:
    """Settlements that were not reversed."""
    return list(
        db.scalars(
            select(PayrollLiabilitySettlement)
            .outerjoin(
                PayrollSettlementReversal,
                PayrollSettlementReversal.settlement_id
                == PayrollLiabilitySettlement.id,
            )
            .where(
                PayrollLiabilitySettlement.tenant_id == tenant_id,
                PayrollSettlementReversal.id.is_(None),
                *where,
            )
            .order_by(
                PayrollLiabilitySettlement.recorded_at, PayrollLiabilitySettlement.id
            )
        )
    )


def _reverse(
    db: Session,
    tenant_id: UUID,
    settlement: PayrollLiabilitySettlement,
    actor: UUID,
    reason: str,
) -> PayrollSettlementReversal:
    try:
        return service.reverse_liability_settlement(
            db,
            tenant_id=tenant_id,
            settlement_id=settlement.id,
            return_ref=f"back:{settlement.id}",
            reason=reason,
            reversed_by_id=actor,
            reversed_at=datetime.now(UTC),
            one_part=True,
        )
    except (service.PayrollConflict, service.PayrollRuleViolation) as exc:
        raise pay.Refused(str(exc)) from exc


# ── what is open ────────────────────────────────────────────────────────────


def _owed_to(tenant_id: UUID, account_ref: str, beneficiary_ref: str) -> Any:
    return (
        select(PayrollLiability, PayrollRun)
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollLiability.calculation_id,
        )
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollRun.status == "finalized",
            PayrollLiability.liability_account_ref == account_ref,
            PayrollLiability.beneficiary_ref == beneficiary_ref,
            # never a person's own money
            PayrollLiability.beneficiary_type == "external",
            PayrollLiability.settlement_mode == "external",
            PayrollLiability.liability_key != _NET,
        )
        .order_by(PayrollRun.period_start, PayrollLiability.id)
    )


def open_months(
    db: Session, tenant_id: UUID, account_ref: str, beneficiary_ref: str
) -> list[tuple[UUID, date, date, Decimal]]:
    """``(liability, period from, to, open)``, oldest first."""
    found = []
    for owed, run in db.execute(_owed_to(tenant_id, account_ref, beneficiary_ref)):
        still = service.effective_liability_amount(owed) - owed.amount_settled
        if still > 0:
            found.append((owed.id, run.period_start, run.period_end, still))
    return found


# ── paying ──────────────────────────────────────────────────────────────────


def _record_statutory(ctx: Any, press: Any, value: Paid) -> PayrollPayment:
    """Pay the named months. Money left unused on an earlier payment of the
    same account and receiver goes first; only the rest leaves the bank."""
    db, tenant_id = ctx.db, ctx.tenant_id
    actor = value.asked_by or UUID(str(ctx.actor_id))
    payment_id, account_ref = value.record_id, value.account_ref
    beneficiary_ref, bank_account_id = value.beneficiary_ref, value.bank_account_id
    day, split, key, sent = value.day, value.split, value.key, value.sent
    reference = _said(value.reference)
    if sent is None and (not split or len({i for i, _ in split}) != len(split)):
        raise pay.Refused("Say which months are paid, each once.")
    if again := _again(
        db,
        tenant_id,
        payment_id,
        kind=STATUTORY,
        reference=reference,
        paid_on=day,
        bank_account_id=bank_account_id,
        account_ref=account_ref,
        beneficiary_ref=beneficiary_ref,
    ):
        if sent is not None:
            return again
        settled: dict[UUID, Decimal] = defaultdict(Decimal)
        for settlement in _settled_by(db, tenant_id, again.id):
            settled[settlement.liability_id] += settlement.amount
        if settled != dict(split):
            raise pay.Refused("That payment was already recorded differently.")
        return again
    _not_ahead(db, tenant_id, day)
    open_now = {
        i: open_
        for i, _, _, open_ in open_months(db, tenant_id, account_ref, beneficiary_ref)
    }
    found = {
        owed.id: owed
        for owed, _ in db.execute(_owed_to(tenant_id, account_ref, beneficiary_ref))
    }
    if sent is None:
        if any(
            i not in open_now or not 0 < amount <= open_now[i] for i, amount in split
        ):
            raise pay.Refused("Never more than is open for a month.")
        kinds = {(found[i].currency_code, found[i].minor_units) for i, _ in split}
    else:
        kinds = {
            (row.currency_code, row.minor_units)
            for row in found.values()
            if row.currency_code == value.currency
        }
    if len(kinds) != 1:
        raise pay.Refused("One payment is in one currency.")
    currency, minor_units = kinds.pop()
    if sent is None:
        number_open = references.open_reference(
            db, tenant_id, account_ref, beneficiary_ref, currency
        )
        if number_open is not None:
            raise pay.Refused(
                f"Reference {number_open} is open for this. Cancel it first."
            )
    else:
        # the money has left: the oldest months first, and what is more than is
        # owed now stays unused on this payment
        remaining, filled = sent, []
        for liability_id, open_ in open_now.items():
            if found[liability_id].currency_code == currency and remaining > 0:
                filled.append((liability_id, min(open_, remaining)))
                remaining -= filled[-1][1]
        split = tuple(filled)
    cash = _account(db, tenant_id, bank_account_id, currency)
    with conflict_savepoint(db):
        wanted_from = (
            PayrollPayment.tenant_id == tenant_id,
            PayrollPayment.status == "recorded",
            PayrollPayment.kind == STATUTORY,
            PayrollPayment.account_ref == account_ref,
            PayrollPayment.beneficiary_ref == beneficiary_ref,
            PayrollPayment.currency_code == currency,
            PayrollPayment.unused > 0,
        )
        # money sent by reference left the bank whole: older money is not used
        older = (
            []
            if sent is not None
            else list(
                db.scalars(
                    select(PayrollPayment)
                    .where(*wanted_from)
                    .order_by(PayrollPayment.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
        )
        # locked in the one order, used oldest first
        older.sort(key=lambda row: (row.paid_on, str(row.id)))
        total = sum((amount for _, amount in split), Decimal(0))
        leaves = (
            sent
            if sent is not None
            else total - min(total, sum((x.unused for x in older), Decimal(0)))
        )
        payment = PayrollPayment(
            id=payment_id,
            tenant_id=tenant_id,
            kind=STATUTORY,
            account_ref=account_ref,
            beneficiary_ref=beneficiary_ref,
            bank_account_id=bank_account_id,
            cash_account_id=cash,
            currency_code=currency,
            minor_units=minor_units,
            paid_on=day,
            amount=leaves,
            unused=Decimal(0) if sent is None else sent - total,
            reference=reference,
            request_key=key[:200],
            status="recorded",
            recorded_by_id=actor,
            recorded_at=datetime.now(UTC),
        )
        db.add(payment)
        db.flush()
        number = 0
        for liability_id, wanted in sorted(split, key=lambda one: str(one[0])):
            while wanted > 0:
                source = next((x for x in older if x.unused > 0), payment)
                amount = wanted if source is payment else min(wanted, source.unused)
                number += 1
                service.record_liability_settlement(
                    db,
                    tenant_id=tenant_id,
                    liability_id=liability_id,
                    amount=_money(amount, currency, minor_units),
                    settlement_ref=f"pay:{payment.id}:{number}",
                    evidence_ref=reference,
                    recorded_by_id=actor,
                    recorded_at=datetime.now(UTC),
                    payment_id=source.id,
                    used_by_id=None if source is payment else payment.id,
                )
                if source is not payment:
                    source.unused -= amount
                wanted -= amount
        db.flush()
        if leaves:
            press.made.append(
                _entry(day, currency, _by_account({account_ref: leaves}, cash))
            )
        if leaves and bank_account_id is not None:
            press.after.append(
                partial(
                    _bank().out,
                    ctx,
                    bank_account_id,
                    day,
                    _money(leaves, currency, minor_units),
                    _ref(payment),
                    f"Payroll deductions, {account_ref}, {reference}",
                    reference=reference,
                )
            )
        pay._record(db, tenant_id, actor, pay.AUDIT_PAID, _PAYMENT, payment.id)
    return payment


def _record_salaries(ctx: Any, press: Any, value: Paid) -> PayrollPayment:
    """These parts were paid from that account on that day: one entry.

    ``note_bank``: paid by hand. False: the bank file holds these parts and
    has its own lines at the bank."""
    db, tenant_id, actor = ctx.db, ctx.tenant_id, UUID(str(ctx.actor_id))
    payment_id, part_ids, key = value.record_id, value.parts, value.key
    bank_account_id, day = value.bank_account_id, value.day
    note_bank = value.note_bank
    if note_bank:  # by hand
        pay.refuse_while_bank_off(db, tenant_id, [(SALARY, p) for p in part_ids])
    reference = _said(value.reference)
    if not part_ids or len(set(part_ids)) != len(part_ids):
        raise pay.Refused("Choose what was paid.")
    if again := _again(
        db,
        tenant_id,
        payment_id,
        kind=SALARIES,
        reference=reference,
        paid_on=day,
        bank_account_id=bank_account_id,
    ):
        done = {_part_of(one) for one in _settled_by(db, tenant_id, again.id)}
        if done != set(part_ids):
            raise pay.Refused("That payment was already recorded differently.")
        return again
    _not_ahead(db, tenant_id, day)
    with conflict_savepoint(db):
        amounts: dict[str, Decimal] = defaultdict(Decimal)
        kinds: set[tuple[str, int]] = set()
        parts = []
        # one order for everybody, so two presses don't wait on each other
        for part_id in sorted(part_ids, key=str):
            part, owed, slip = pay._part(db, tenant_id, part_id)
            if part.settlement_id is not None:
                raise pay.Refused("That part is already paid.")
            amounts[owed.liability_account_ref] += part.amount
            kinds.add((owed.currency_code, owed.minor_units))
            parts.append(part)
        if len(kinds) != 1:
            raise pay.Refused("One payment is in one currency.")
        currency, minor_units = kinds.pop()
        cash = _account(db, tenant_id, bank_account_id, currency)
        total = sum(amounts.values(), Decimal(0))
        payment = PayrollPayment(
            id=payment_id,
            tenant_id=tenant_id,
            kind=SALARIES,
            account_ref="",
            beneficiary_ref="",
            bank_account_id=bank_account_id,
            cash_account_id=cash,
            currency_code=currency,
            minor_units=minor_units,
            paid_on=day,
            amount=total,
            unused=Decimal(0),
            reference=reference,
            request_key=key[:200],
            status="recorded",
            recorded_by_id=actor,
            recorded_at=datetime.now(UTC),
        )
        db.add(payment)
        db.flush()
        for part in parts:
            if (
                note_bank
                and not pay.bank_is_off()
                and (guard := pay._guard()) is not None
            ):
                press.after.append(
                    partial(guard.claim, ctx, SALARY, part.id, reference)
                )
            pay.settle_part(
                db,
                tenant_id=tenant_id,
                actor=actor,
                part_id=part.id,
                reference=reference,
                payment_id=payment.id,
            )
        press.made.append(_entry(day, currency, _by_account(amounts, cash)))
        if note_bank and bank_account_id is not None:
            press.after.append(
                partial(
                    _bank().out,
                    ctx,
                    bank_account_id,
                    day,
                    _money(total, currency, minor_units),
                    _ref(payment),
                    SALARY_WORDS,
                    reference=reference,
                )
            )
        pay._record(db, tenant_id, actor, pay.AUDIT_PAID, _PAYMENT, payment.id)
    return payment


# ── what comes back ─────────────────────────────────────────────────────────


def _paid_from(db: Session, tenant_id: UUID, payment: PayrollPayment) -> UUID | None:
    """The ledger account the payment's money left. Paid by the role: the one
    its entry used, though the role may name another since. None: the ledger
    can't say, and the role is asked again."""
    if payment.cash_account_id is not None:
        return payment.cash_account_id
    lines_of = getattr(bound_ledger(), "lines_of", None) if has_books() else None
    if lines_of is None:
        return None
    left = [
        line.account_id
        for line in lines_of(
            db,
            tenant_id=tenant_id,
            owner="payroll",
            kind="payroll_payment",
            document_id=payment.id,
        )
        if line.credit and line.account_id is not None
    ]
    return left[0] if len(left) == 1 else None


def part_back_rule(
    ctx: Any, press: Any, locked: Any, value: CameBack, now: datetime
) -> Sequence[Any]:
    """The bank took one part and sent it back: its own entry, and the money in
    at the bank. The payment's entry stays. Sent twice, nothing happens twice:
    the reversal of the settlement is the record of it."""
    db, tenant_id, actor = ctx.db, ctx.tenant_id, UUID(str(ctx.actor_id))
    settlement_id, day, reason = value.settlement_id, value.day, value.why
    if not reason.strip():
        raise pay.Refused("Say why.")
    settlement = db.scalar(
        select(PayrollLiabilitySettlement).where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.id == settlement_id,
        )
    )
    if settlement is None:
        raise pay.Refused("That payment is not there.")
    if settlement.payment_id is None:
        return (pay.take_back_unbooked(ctx, press, settlement.id, reason),)
    payment = _payment(db, tenant_id, settlement.payment_id)
    if payment.kind != SALARIES or payment.status != "recorded":
        raise pay.Refused("That is not a standing salary payment.")
    part = db.scalar(
        select(PayPart).where(
            PayPart.tenant_id == tenant_id, PayPart.settlement_id == settlement.id
        )
    )
    if part is None:  # it came back already
        done = db.scalar(
            select(PayrollSettlementReversal).where(
                PayrollSettlementReversal.tenant_id == tenant_id,
                PayrollSettlementReversal.settlement_id == settlement.id,
            )
        )
        if done is None:
            raise pay.Refused("That part was taken back already.")
        return (done,)
    if day < payment.paid_on:
        raise pay.Refused("It can't come back before it was paid.")
    _not_ahead(db, tenant_id, day)
    with conflict_savepoint(db):
        part, owed, slip = pay._part(db, tenant_id, part.id)
        claimed = pay.claimed_back(db, tenant_id, slip.id)
        if claimed > pay.paid_amount(db, tenant_id, owed.id) - part.amount:
            raise pay.Refused("This money is already being taken back from the person.")
        written_there = False
        if (guard := pay._guard()) is not None:
            # asked before the claim is released
            if guard.noted is not None:
                written_there = guard.noted(db, tenant_id, SALARY, part.id)
            press.after.append(
                partial(guard.release, ctx, SALARY, part.id, _UNDONE, value.day)
            )
        reversal = _reverse(db, tenant_id, settlement, actor, reason)
        part.settlement_id = None
        db.flush()
        press.made.append(
            _entry(
                day,
                payment.currency_code,
                _by_account(
                    {owed.liability_account_ref: settlement.amount},
                    _paid_from(db, tenant_id, payment),
                    back=True,
                ),
            )
        )
        if payment.bank_account_id is not None and not written_there:
            press.after.append(
                partial(
                    _bank().came_in,
                    ctx,
                    payment.bank_account_id,
                    day,
                    _money(
                        settlement.amount, payment.currency_code, payment.minor_units
                    ),
                    f"{_PRIVATE}payroll.return:{reversal.id}",
                    RETURNED_WORDS,
                )
            )
        pay._record(db, tenant_id, actor, pay.AUDIT_PAID, "pay_part", part.id)
    return (reversal,)


def _take_back_statutory(ctx: Any, press: Any, value: TakenBack) -> None:
    """The whole payment, never a piece. ``sent_back``: the bank returned the
    money, and it is noted coming in; the line matched with its going out stays
    matched. False: it was noted by mistake, and the note of it going out is
    withdrawn."""
    db, tenant_id, actor = ctx.db, ctx.tenant_id, UUID(str(ctx.actor_id))
    payment_id, day, reason = value.record_id, value.day, value.why
    sent_back = value.sent_back
    if not reason.strip():
        raise pay.Refused("Say why.")
    lenders = db.scalars(
        select(PayrollLiabilitySettlement.payment_id).where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.used_by_id == payment_id,
        )
    )
    _lock_payments(db, tenant_id, (payment_id, *lenders))
    payment = _payment(db, tenant_id, payment_id)
    if payment.kind != STATUTORY:
        raise pay.Refused("That is a salary payment.")
    if payment.status == "reversed":
        return
    if day < payment.paid_on:
        raise pay.Refused("Not before the day it was paid.")
    _not_ahead(db, tenant_id, day)
    mine = _standing(db, tenant_id, PayrollLiabilitySettlement.payment_id == payment.id)
    if any(x.used_by_id not in (None, payment.id) for x in mine):
        raise pay.Refused(
            "Money of this payment was used by a later one: take that back first."
        )
    ref = _ref(payment)
    # money that truly came back leaves a matched line right: only the
    # withdrawal of a note asks
    noted = payment.bank_account_id is not None  # banking was told of it
    if noted and not sent_back and payment.amount:
        if held := _bank().held(db, tenant_id, ref):
            raise pay.Refused(held)
    with conflict_savepoint(db):
        # what this press paid out of an older payment goes back to that one
        borrowed = _standing(
            db,
            tenant_id,
            PayrollLiabilitySettlement.used_by_id == payment.id,
            PayrollLiabilitySettlement.payment_id != payment.id,
        )
        for settlement in sorted(
            (*mine, *borrowed), key=lambda one: str(one.liability_id)
        ):
            _reverse(db, tenant_id, settlement, actor, reason)
        for settlement in borrowed:
            _payment(db, tenant_id, settlement.payment_id).unused += settlement.amount
        payment.status = "reversed"
        payment.unused = Decimal(0)
        payment.reversed_on = day
        payment.reversed_by_id = actor
        payment.reverse_reason = reason.strip()[:500]
        db.flush()
        if noted and payment.amount:
            if sent_back:
                press.after.append(
                    partial(
                        _bank().came_in,
                        ctx,
                        payment.bank_account_id,
                        day,
                        _money(
                            payment.amount,
                            payment.currency_code,
                            payment.minor_units,
                        ),
                        f"payroll.return:{payment.id}",
                        f"Payroll deductions returned, {payment.account_ref}, "
                        f"{payment.reference}",
                    )
                )
            else:
                press.after.append(partial(_bank().back, ctx, ref, _UNDONE))
        pay._record(db, tenant_id, actor, pay.AUDIT_REVERSED, _PAYMENT, payment.id)


def _take_back_salaries(ctx: Any, press: Any, value: TakenBack) -> None:
    """Salaries noted as paid by hand by mistake: the whole payment is undone,
    its entry reversed and its note withdrawn. Money the bank really returned is
    `part_returned`; a bank file's payment has lines of its own."""
    db, tenant_id, actor = ctx.db, ctx.tenant_id, UUID(str(ctx.actor_id))
    payment_id, day, reason = value.record_id, value.day, value.why
    if not reason.strip():
        raise pay.Refused("Say why.")
    payment = _payment(db, tenant_id, payment_id)
    if payment.kind != SALARIES:
        raise pay.Refused("That is not a salary payment.")
    if payment.status == "reversed":
        return
    if day < payment.paid_on:
        raise pay.Refused("Not before the day it was paid.")
    _not_ahead(db, tenant_id, day)
    mine = _standing(db, tenant_id, PayrollLiabilitySettlement.payment_id == payment.id)
    if len(mine) != len(_settled_by(db, tenant_id, payment.id)):
        raise pay.Refused("Part of it already came back: take the rest back so.")
    if pay._guard() is None and pay.bank_left_out(db):
        raise pay.Refused("Banking can't be read: a bank file may be out.")
    if not _by_hand(db, tenant_id, payment):
        raise pay.Refused("It was paid by a bank file: say on the file what was not.")
    ref = _ref(payment)
    noted = payment.bank_account_id is not None
    if noted and (held := _bank().held(db, tenant_id, ref)):
        raise pay.Refused(held)
    with conflict_savepoint(db):
        for settlement in sorted(mine, key=lambda one: str(_part_of(one))):
            part, owed, slip = pay._part(db, tenant_id, _part_of(settlement))
            claimed = pay.claimed_back(db, tenant_id, slip.id)
            if claimed > pay.paid_amount(db, tenant_id, owed.id) - part.amount:
                raise pay.Refused(
                    "This money is already being taken back from the person."
                )
            if (guard := pay._guard()) is not None:
                press.after.append(
                    partial(guard.release, ctx, SALARY, part.id, _UNDONE, day)
                )
            _reverse(db, tenant_id, settlement, actor, reason)
            part.settlement_id = None
            db.flush()
        payment.status = "reversed"
        payment.reversed_on = day
        payment.reversed_by_id = actor
        payment.reverse_reason = reason.strip()[:500]
        db.flush()
        if noted:
            press.after.append(partial(_bank().back, ctx, ref, _UNDONE))
        pay._record(db, tenant_id, actor, pay.AUDIT_REVERSED, _PAYMENT, payment.id)


def _by_hand(db: Session, tenant_id: UUID, payment: PayrollPayment) -> bool:
    """No part of it is held by a bank file."""
    guard = pay._guard()
    if guard is None:
        return not pay.bank_left_out(db)
    return all(
        guard.standing(db, tenant_id, SALARY, _part_of(one)) in (None, "paid by hand")
        for one in _settled_by(db, tenant_id, payment.id)
    )


# ── what the commands lock and do ───────────────────────────────────────────


def record_targets(db: Session, tenant_id: UUID, value: Paid) -> dict[type, Any]:
    payments = [PayrollPayment.id == value.record_id]
    owed: Any = [i for i, _ in value.split]
    if value.sent is not None:
        owed = [
            held.id
            for held, _ in db.execute(
                _owed_to(tenant_id, value.account_ref, value.beneficiary_ref)
            )
        ]
    if value.kind == STATUTORY:
        payments.append(
            and_(
                PayrollPayment.status == "recorded",
                PayrollPayment.kind == STATUTORY,
                PayrollPayment.account_ref == value.account_ref,
                PayrollPayment.beneficiary_ref == value.beneficiary_ref,
                PayrollPayment.unused > 0,
            )
        )
    else:
        owed = db.scalars(
            select(PayPart.liability_id).where(
                PayPart.tenant_id == tenant_id, PayPart.id.in_(value.parts)
            )
        ).all()
    return {
        PayrollPayment: db.scalars(
            select(PayrollPayment.id).where(
                PayrollPayment.tenant_id == tenant_id, or_(*payments)
            )
        ).all(),
        PayrollLiability: owed,
        PayPart: list(value.parts),
    }


def take_back_targets(
    db: Session, tenant_id: UUID, value: TakenBack
) -> dict[type, Any]:
    settled = db.scalars(
        select(PayrollLiabilitySettlement).where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            or_(
                PayrollLiabilitySettlement.payment_id == value.record_id,
                PayrollLiabilitySettlement.used_by_id == value.record_id,
            ),
        )
    ).all()
    return {
        PayrollPayment: sorted(
            {value.record_id, *(x.payment_id for x in settled if x.payment_id)},
            key=str,
        ),
        PayrollLiability: [x.liability_id for x in settled],
        PayPart: db.scalars(
            select(PayPart.id).where(
                PayPart.tenant_id == tenant_id,
                PayPart.settlement_id.in_([x.id for x in settled]),
            )
        ).all(),
    }


def part_back_targets(db: Session, tenant_id: UUID, value: CameBack) -> dict[type, Any]:
    settlement = db.scalar(
        select(PayrollLiabilitySettlement).where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.id == value.settlement_id,
        )
    )
    if settlement is None:
        return {}
    return {
        PayrollPayment: [settlement.payment_id] if settlement.payment_id else [],
        PayrollLiability: [settlement.liability_id],
        PayPart: db.scalars(
            select(PayPart.id).where(
                PayPart.tenant_id == tenant_id,
                PayPart.settlement_id == settlement.id,
            )
        ).all(),
    }


def record_rule(
    ctx: Any, press: Any, locked: Any, value: Paid, now: datetime
) -> Sequence[Any]:
    paid = _record_statutory if value.kind == STATUTORY else _record_salaries
    return (paid(ctx, press, value),)


def take_back_rule(
    ctx: Any, press: Any, locked: Any, value: TakenBack, now: datetime
) -> Sequence[Any]:
    if value.salaries:
        # both rights, whoever asks: the command itself asks only one
        if not ctx.can("payroll.run.pay"):
            raise ForbiddenError("You do not have the right to pay salaries.")
        _take_back_salaries(ctx, press, value)
    else:
        _take_back_statutory(ctx, press, value)
    return ()


# ── paying and taking back ──────────────────────────────────────────────────


def _recorded(ctx: Any, value: Paid, right: str) -> PayrollPayment:
    # the commands import the manifest, which imports this module
    from dotmac_payroll import payment_commands as commands

    kind = "job" if running_job() else "form"
    commands.run(ctx, commands.RECORD, value, Key(kind, value.key), right)
    return _payment(ctx.db, ctx.tenant_id, value.record_id)


def record_statutory(
    ctx: Any,
    payment_id: UUID,
    account_ref: str,
    beneficiary_ref: str,
    bank_account_id: UUID,
    day: date,
    reference: str,
    split: Sequence[tuple[UUID, Decimal]],
    key: str,
) -> PayrollPayment:
    value = Paid(
        payment_id,
        STATUTORY,
        bank_account_id,
        day,
        reference,
        key,
        account_ref=account_ref,
        beneficiary_ref=beneficiary_ref,
        split=tuple(split),
    )
    return _recorded(ctx, value, "payroll.statutory.pay")


def record_by_reference(ctx: Any, row: Any, on: date) -> Decimal:
    """A reference was paid: recorded for exactly its amount. Returns what was
    more than is owed."""
    value = Paid(
        uuid5(row.id, "payment"),
        STATUTORY,
        UUID(row.detail["bank_account"]),
        on,
        row.number or row.order_id,
        f"reference:{row.id}",
        account_ref=row.detail["account_ref"],
        beneficiary_ref=row.detail["beneficiary_ref"],
        sent=row.amount,
        currency=row.currency_code,
        asked_by=row.asked_by_id,
    )
    return _recorded(ctx, value, "payroll.statutory.pay").unused


def salaries_value(
    payment_id: UUID,
    part_ids: Sequence[UUID],
    bank_account_id: UUID,
    day: date,
    reference: str,
    note_bank: bool,
    key: str,
) -> Paid:
    return Paid(
        payment_id,
        SALARIES,
        bank_account_id,
        day,
        reference,
        key,
        parts=tuple(part_ids),
        note_bank=note_bank,
    )


def record_salaries(
    ctx: Any,
    payment_id: UUID,
    part_ids: Sequence[UUID],
    bank_account_id: UUID,
    day: date,
    reference: str,
    note_bank: bool,
    key: str,
) -> PayrollPayment:
    value = salaries_value(
        payment_id, part_ids, bank_account_id, day, reference, note_bank, key
    )
    return _recorded(ctx, value, "payroll.run.pay")


def part_returned(
    ctx: Any, settlement_id: UUID, day: date, reason: str, key: str
) -> None:
    from dotmac_payroll import payment_commands as commands

    value = CameBack(settlement_id, day, reason)
    commands.run(ctx, commands.PART_BACK, value, Key("form", key))


def take_back_statutory(
    ctx: Any,
    payment_id: UUID,
    day: date,
    reason: str,
    sent_back: bool,
    key: str,
) -> None:
    """The whole payment, never a piece. ``sent_back``: the bank returned the
    money, and it is noted coming in; the line matched with its going out stays
    matched. False: it was noted by mistake, and the note of it going out is
    withdrawn."""
    from dotmac_payroll import payment_commands as commands

    value = TakenBack(payment_id, day, reason, sent_back)
    commands.run(ctx, commands.TAKE_BACK, value, Key("form", key))


def take_back_salaries(
    ctx: Any, payment_id: UUID, day: date, reason: str, key: str
) -> None:
    """Salaries noted as paid by hand by mistake: the whole payment is undone,
    its entry reversed and its note withdrawn. Money the bank really returned is
    `part_returned`; a bank file's payment has lines of its own."""
    from dotmac_payroll import payment_commands as commands

    value = TakenBack(payment_id, day, reason, salaries=True)
    commands.run(ctx, commands.TAKE_BACK, value, Key("form", key))


# ── the bank's note ─────────────────────────────────────────────────────────


def _told(db: Session, tenant_id: UUID, payment: PayrollPayment) -> str | None:
    """The note's words, or None when no note of this payment goes to the bank."""
    if payment.kind == STATUTORY:
        return f"Payroll deductions, {payment.account_ref}, {payment.reference}"
    return SALARY_WORDS if _by_hand(db, tenant_id, payment) else None


def note_again(db: Session, tenant_id: UUID, now: datetime) -> int:
    """For the job: a recent payment the bank has no note of is told again."""
    try:
        keeper = _bank()
    except pay.Refused:
        return 0
    rows = db.scalars(
        select(PayrollPayment).where(
            PayrollPayment.tenant_id == tenant_id,
            PayrollPayment.status == "recorded",
            PayrollPayment.amount > 0,
            PayrollPayment.bank_account_id.is_not(None),
            PayrollPayment.recorded_at >= now - timedelta(days=_NOTED_AGAIN_DAYS),
        )
    ).all()
    told = 0
    for payment in rows:
        ref = _ref(payment)
        if keeper.noted(db, tenant_id, ref):
            continue
        words = _told(db, tenant_id, payment)
        if words is None:
            continue
        keeper.out(
            SimpleNamespace(db=db, tenant_id=tenant_id),
            payment.bank_account_id,
            payment.paid_on,
            _money(payment.amount, payment.currency_code, payment.minor_units),
            ref,
            words,
            reference=payment.reference,
            again=f"{now:%Y%m%d%H%M}",
        )
        told += 1
    return told


def note_again_job(session: Session, scope: Any, run_context: Any) -> Any:
    made = note_again(session, scope.tenant_id, datetime.now(UTC))
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"told {made}", counters={"told": made})


def free_statutory(
    db: Session, tenant_id: UUID, liability_id: UUID, actor: UUID, day: date
) -> None:
    """For reversing a payslip after its deductions were paid: what was paid for
    this person goes unused on the payment, with no entry, and the next payment
    for that account uses it first. Net pay is never freed this way."""
    owed = db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.id == liability_id,
        )
    )
    if owed is None or owed.liability_key == _NET:
        raise pay.Refused("Money of this payslip is paid: take that back first.")
    mine = _standing(
        db, tenant_id, PayrollLiabilitySettlement.liability_id == liability_id
    )
    if any(x.payment_id is None for x in mine):
        raise pay.Refused("Money of this payslip is paid: take that back first.")
    reason = f"payslip reversed on {day.isoformat()}"
    for settlement in mine:
        payment = _payment(db, tenant_id, settlement.payment_id)
        _reverse(db, tenant_id, settlement, actor, reason)
        payment.unused += settlement.amount
    db.flush()


__all__ = [
    "SALARIES",
    "STATUTORY",
    "free_statutory",
    "lock_payments_of",
    "note_again",
    "note_again_job",
    "open_months",
    "part_returned",
    "record_salaries",
    "record_statutory",
    "take_back_salaries",
    "take_back_statutory",
]
