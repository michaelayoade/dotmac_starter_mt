"""The salary run as people use it: propose, approve, post, take back one
payslip, pay, and staff loans.

Every function works in the caller's transaction and either does all of it or
raises. Rights are asked by the caller. ``employee_ref`` is the person's Party
id as text.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from functools import partial
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import access_holds
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import (
    active_contributions,
    is_absent,
    loaded_modules,
)
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.module_choice import left_out_holding
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.notice_road import (
    NoticeDeclaration,
    notice_accepted_at,
    notice_held_back,
    notice_state,
    raise_notice,
)
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import false, func, select, true
from sqlalchemy.orm import Session

from dotmac_payroll import books, differences, month_figures, service, worked
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayComponent,
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollLiability,
    PayrollLiabilitySettlement,
    PayrollRun,
    PayrollSettlementReversal,
    PayStructure,
    PayStructureRevision,
    PayStructureRule,
)
from dotmac_payroll.ports import (
    DAYS_SOURCES,
    FINAL_LEAVE,
    LEAVE_ENCASHED,
    LEAVERS,
    LOAN,
    PAYMENT_GUARDS,
    SALARY,
    LeaveOwed,
    PayDays,
)
from dotmac_payroll.records import (
    AgreedAmount,
    ComponentSource,
    Loan,
    LoanDue,
    LoanRepayment,
    PayAccount,
    PayCorrectionDone,
    PayPaidByHand,
    PayPaidByHandBack,
    PayPart,
    PayRate,
    PayRateBand,
    PayRelief,
    Payslip,
    PayslipTerms,
    PayTakeBack,
    PayToldByHand,
    Source,
)
from dotmac_payroll.settings import (
    ABSENT_UNPAID,
    DIFFERENCE_MONTHS,
    LEAVE_DAY_CALENDAR,
    LEAVER_LOANS_TO_NET,
    LOAN_LIMIT,
    MINUS_MONTHS,
    PAY_UNUSED_LEAVE,
    SECOND_ACCOUNT,
    SECOND_PERSON,
    TAKE_BACK,
    TAKE_BACK_INSTALMENTS,
    TELL_PAYSLIP,
    WORKING_DAYS_PAY,
)
from dotmac_payroll.worked import Refused
from dotmac_payroll.worked import round_money as _round

AUDIT_PROPOSED = "payroll.run.propose"
AUDIT_APPROVED = "payroll.run.approve"
AUDIT_POSTED = "payroll.run.post"
AUDIT_CHECKED = "payroll.run.check"
#: Nobody: a run drafted by the job was proposed by no person.
NOBODY: Final = UUID(int=0)
AUDIT_REVERSED = "payroll.payslip.reverse"
AUDIT_PAID = "payroll.payslip.pay"
AUDIT_LOAN = "payroll.loan.change"
AUDIT_ACCOUNT = "payroll.pay_account.approve"
AUDIT_OWN_ACCOUNT = "payroll.pay_account.approve_own"
AUDIT_OWN_APPROVED = "payroll.run.approve_own"
logger = logging.getLogger(__name__)

AUDIT_OWN_LOAN = "payroll.loan.approve_own"
AUDIT_OWN_WRITE_OFF = "payroll.loan.write_off_own"
AUDIT_OWN_TAKE_BACK = "payroll.loan.take_back_own"
AUDIT_SETUP = "payroll.setup.change"

#: What a payslip refuses with, said to the person as it is.
_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)


#: What leaves payroll about an undoing; the typed reason stays here.
TAKEN_BACK: Final = "payslip reversed"


def _now() -> datetime:
    return datetime.now(UTC)


def _record(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    action: str,
    entity: str,
    entity_id: UUID,
) -> None:
    nobody = actor.int == 0  # the job that drafts the month's run
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=None if nobody else actor,
        actor_type="service" if nobody else "user",
        actor_id="payroll" if nobody else str(actor),
        action=action,
        entity_type=entity,
        entity_id=str(entity_id),
        details={},
    )


def _one(point: str, what: str) -> Any:
    found = active_contributions(point)
    if len(found) != 1:
        raise Refused(f"{what} is not composed.")
    return found[0]


def _guard() -> Any | None:
    found = active_contributions(PAYMENT_GUARDS)
    return found[0] if found else None


# ── where an amount comes from ──────────────────────────────────────────────


def agreed_amount(
    db: Session, tenant_id: UUID, employee_ref: str, code: str, on: date
) -> AgreedAmount | None:
    return db.scalar(
        select(AgreedAmount)
        .where(
            AgreedAmount.tenant_id == tenant_id,
            AgreedAmount.employee_ref == employee_ref,
            AgreedAmount.component_code == code,
            AgreedAmount.from_day <= on,
        )
        .order_by(AgreedAmount.from_day.desc())
        .limit(1)
    )


def rate_on(db: Session, tenant_id: UUID, code: str, on: date) -> PayRate:
    found = db.scalar(
        select(PayRate)
        .where(
            PayRate.tenant_id == tenant_id,
            PayRate.code == code,
            PayRate.from_day <= on,
        )
        .order_by(PayRate.from_day.desc())
        .limit(1)
    )
    if found is None:
        raise Refused(f"No rate {code} applies on {on}.")
    return found


def _bands(db: Session, rate: PayRate) -> list[PayRateBand]:
    bands = db.scalars(
        select(PayRateBand).where(
            PayRateBand.tenant_id == rate.tenant_id,
            PayRateBand.rate_code == rate.code,
            PayRateBand.from_day == rate.from_day,
        )
    ).all()
    ordered = sorted(bands, key=lambda b: (b.up_to is None, b.up_to or 0))
    if not ordered or ordered[-1].up_to is not None:
        raise Refused(f"Rate {rate.code} needs bands ending in one without a limit.")
    return ordered


def _reliefs(db: Session, rate: PayRate) -> list[PayRelief]:
    found = list(
        db.scalars(
            select(PayRelief).where(
                PayRelief.tenant_id == rate.tenant_id,
                PayRelief.rate_code == rate.code,
                PayRelief.from_day == rate.from_day,
            )
        )
    )
    if rate.takes_reliefs and not found:
        raise Refused(f"Rate {rate.code} needs its reliefs from {rate.from_day}.")
    if found and not rate.takes_reliefs:
        raise Refused(f"Rate {rate.code} has reliefs but is not marked to take them.")
    return found


def apply_rate(
    db: Session,
    rate: PayRate,
    earlier: tuple[tuple[str, str, Decimal], ...],
    *,
    less: Decimal = Decimal(0),
) -> Decimal:
    """A rate with the bands and reliefs of its day (``worked.rated``)."""
    return worked.rated(
        rate,
        earlier,
        less=less,
        tables=lambda: (_bands(db, rate), _reliefs(db, rate)),
    )


def _rate_terms(db: Session, rate: PayRate) -> worked.Rate:
    """The rate as a payslip keeps it, with what applies of it today."""
    banded = rate.method != "percent"
    return worked.Rate(
        code=rate.code,
        from_day=rate.from_day,
        method=rate.method,
        percent=rate.percent,
        periods_a_year=rate.periods_a_year,
        takes_reliefs=rate.takes_reliefs,
        base_codes=rate.base_codes,
        less_codes=rate.less_codes,
        is_tax=rate.is_tax,
        bands=tuple(worked.Band(one.up_to, one.percent) for one in _bands(db, rate))
        if banded and rate.periods_a_year >= 1
        else (),
        reliefs=tuple(
            worked.Relief(one.name, one.method, one.amount, one.percent, one.base_codes)
            for one in _reliefs(db, rate)
        )
        if banded and rate.periods_a_year >= 1
        else (),
    )


# ── loans ───────────────────────────────────────────────────────────────────


def loan_total(loan: Loan) -> tuple[Decimal, Decimal]:
    """``(instalment of principal, interest on the whole term)`` of a loan."""
    part = (loan.principal / loan.months).quantize(Decimal("0.01"), ROUND_DOWN)
    if loan.interest != "flat":
        return part, Decimal(0)
    return part, (loan.principal * loan.yearly_percent / 100 * loan.months / 12)


def owed(db: Session, loan: Loan) -> Decimal:
    """Principal still owed: what was lent less what really came back."""
    paid = db.scalars(
        select(LoanRepayment.principal).where(
            LoanRepayment.tenant_id == loan.tenant_id,
            LoanRepayment.loan_id == loan.id,
        )
    )
    return loan.principal - loan.written_off - sum(paid, Decimal(0))


def instalment(db: Session, loan: Loan, minor_units: int) -> tuple[Decimal, Decimal]:
    """The next ``(principal, interest)``. Interest on what is left is worked on
    principal only, never on interest; the last instalment takes what remains."""
    left = owed(db, loan)
    if left <= 0:
        return Decimal(0), Decimal(0)
    part, flat = loan_total(loan)
    part = _round(part, minor_units)
    if left < part * 2:
        part = left
    if loan.interest == "flat":
        interest = flat / loan.months
    elif loan.interest == "reducing":
        interest = left * loan.yearly_percent / 1200
    else:
        interest = Decimal(0)
    return part, _round(interest, minor_units)


def _loans_due(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    run: PayrollRun,
    *,
    every: bool = False,
) -> list[Loan]:
    """Paid-out loans that owe and have no instalment in an overlapping period.
    Found by the payslip's period, never by when money was noted."""
    loans = db.scalars(
        select(Loan)
        .where(
            Loan.tenant_id == tenant_id,
            Loan.employee_ref == employee_ref,
            Loan.status == "paid_out",
            # On a final pay there is no later payslip to start on.
            true() if every else Loan.first_day <= run.period_end,
            Loan.currency_code == run.currency_code,
        )
        .order_by(Loan.paid_out_on, Loan.id)
        .with_for_update()
    ).all()
    due = []
    for loan in loans:
        # A take-back of pay is in no pay before the person was told of it.
        if not told(db, loan):
            continue
        taken = db.scalar(
            select(LoanDue.id)
            .join(Payslip, Payslip.id == LoanDue.payslip_id)
            .join(
                PayrollCalculation,
                PayrollCalculation.id == Payslip.calculation_id,
            )
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                LoanDue.tenant_id == tenant_id,
                LoanDue.loan_id == loan.id,
                Payslip.reversed_at.is_(None),
                PayrollRun.status != "cancelled",
                Payslip.period_start <= run.period_end,
                Payslip.period_end >= run.period_start,
            )
            .limit(1)
        )
        if (every or taken is None) and owed(db, loan) > 0:
            due.append(loan)
    return due


def told(db: Session, loan: Loan) -> bool:
    """Any loan, but for a take-back of pay only once the person was told: its
    message handed over or shown, or somebody's word that they told them where
    the system could not. Where no messages are composed, never by the first."""
    if loan.over_payslip_id is None:
        return True
    if differences.take_back_of(db, loan.tenant_id, loan.id) is None:
        return True
    return system_told(db, loan) or told_by_hand_note(db, loan) is not None


def _told_key(loan: Loan) -> str:
    return f"{TAKE_BACK_NOTICE.code}:{loan.id}"


def _told_keys(db: Session, loan: Loan) -> list[str]:
    """The message's key, and a further one for each time what was queued was
    held back by a suspension: such a key never sends again."""
    keys = [_told_key(loan)]
    while notice_held_back(db, loan.tenant_id, TAKE_BACK_NOTICE.code, keys[-1]):
        keys.append(f"{_told_key(loan)}#{len(keys) + 1}")
    return keys


def system_told(db: Session, loan: Loan) -> bool:
    """The message itself was handed over or shown; a person's word is not it."""
    return any(
        notice_accepted_at(db, loan.tenant_id, TAKE_BACK_NOTICE.code, key) is not None
        for key in _told_keys(db, loan)
    )


def told_by_hand_note(db: Session, loan: Loan) -> PayToldByHand | None:
    """The note that stands: the latest row, unless it takes the word back."""
    latest = db.scalar(
        select(PayToldByHand)
        .where(
            PayToldByHand.tenant_id == loan.tenant_id,
            PayToldByHand.loan_id == loan.id,
        )
        .order_by(PayToldByHand.number.desc())
        .limit(1)
    )
    return None if latest is None or latest.kind != "told" else latest


def _messages_run() -> bool:
    """Whether the module that sends messages runs in this app."""
    return "template_studio" in loaded_modules().codes


def _message_states(db: Session, loan: Loan) -> set[str]:
    return {
        notice_state(db, loan.tenant_id, TAKE_BACK_NOTICE.code, key)
        for key in _told_keys(db, loan)
    }


def why_not_told(db: Session, loan: Loan) -> str:
    """For the loan's page: why nothing is taken from pay yet."""
    if not _messages_run():
        return "no messages are sent here"
    if _person(loan) in access_holds.suspended(db, loan.tenant_id):
        return "suspended"
    states = _message_states(db, loan)
    if "" in states:
        return "the message is still on its way"
    if "unknown" in states:
        return "no message was made yet"
    return "the message reached nobody"


def _person(loan: Loan) -> UUID | None:
    try:
        return UUID(loan.employee_ref)
    except ValueError:
        return None


def _taken_back_loan(db: Session, tenant_id: UUID, loan_id: UUID) -> Loan:
    loan = _loan(db, tenant_id, loan_id)
    if (
        loan.status != "paid_out"
        or differences.take_back_of(db, tenant_id, loan.id) is None
    ):
        raise Refused("Only an approved take-back of pay is noted this way.")
    return loan


def _not_ones_own(db: Session, loan: Loan, actor: UUID) -> None:
    """Never the borrower's own word, whatever the second-person setting says;
    for who made the draft, the setting decides."""
    if actor.int == 0:
        raise Refused("Only a person says this.")
    if loan.employee_ref == str(actor):
        raise Refused("Somebody else notes that you were told.")
    if loan.made_by == actor and resolve(db, SECOND_PERSON, tenant_id=loan.tenant_id):
        raise Refused("Somebody else notes this on a take-back you made.")


def _note(
    db: Session,
    loan: Loan,
    actor: UUID,
    kind: str,
    day: date | None,
    words: str,
    row_id: UUID | None,
) -> PayToldByHand:
    last = db.scalar(
        select(func.max(PayToldByHand.number)).where(
            PayToldByHand.tenant_id == loan.tenant_id,
            PayToldByHand.loan_id == loan.id,
        )
    )
    row = PayToldByHand(
        id=row_id or uuid4(),
        tenant_id=loan.tenant_id,
        loan_id=loan.id,
        number=(last or 0) + 1,
        kind=kind,
        day=day,
        words=words.strip()[:400],
        said_by=actor,
        said_at=_now(),
    )
    db.add(row)
    db.flush()
    _record(db, loan.tenant_id, actor, AUDIT_LOAN, "loan", loan.id)
    return row


def note_told_by_hand(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    loan_id: UUID,
    day: date,
    how: str,
    row_id: UUID | None = None,
) -> PayToldByHand:
    """A person's word takes the place of the system's proof (D-1517), only where
    the system can't tell the borrower: no messages are sent here, or the
    message was held back, was never made for somebody suspended or with no
    person's id, or was not proved to have arrived. Not while one waits."""
    loan = _taken_back_loan(db, tenant_id, loan_id)
    _not_ones_own(db, loan, actor)
    if owed(db, loan) <= 0:
        raise Refused("Nothing is owed on it any more.")
    if not how.strip():
        raise Refused("Say how they were told.")
    if day > company_day(db, tenant_id, _now()) or (
        loan.paid_out_on is not None and day < loan.paid_out_on
    ):
        raise Refused("A day from the approval to today.")
    if told(db, loan):
        raise Refused("They were told already.")
    # nobody sends messages here: a person's word is the only one there is
    if _messages_run():
        states = _message_states(db, loan)
        if "" in states:
            raise Refused("The message is still on its way.")
        person = _person(loan)
        if (
            "unknown" in states
            and person is not None
            and person not in access_holds.suspended(db, tenant_id)
        ):
            raise Refused(
                "No message was made for it yet. It is made within a day, unless "
                "this message is switched off."
            )
    return _note(db, loan, actor, "told", day, how, row_id)


def take_back_told_by_hand(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    loan_id: UUID,
    reason: str,
    row_id: UUID | None = None,
) -> PayToldByHand:
    """Until the first instalment was taken: then it is corrected first."""
    loan = _taken_back_loan(db, tenant_id, loan_id)
    _not_ones_own(db, loan, actor)
    if not reason.strip():
        raise Refused("Say why.")
    if told_by_hand_note(db, loan) is None:
        raise Refused("No telling by hand stands on it.")
    taken = db.execute(
        select(LoanRepayment.principal, LoanRepayment.interest).where(
            LoanRepayment.tenant_id == tenant_id,
            LoanRepayment.loan_id == loan.id,
            LoanRepayment.payslip_id.is_not(None),
        )
    ).all()
    if sum((principal + interest for principal, interest in taken), Decimal(0)):
        raise Refused("An instalment was taken: correct that payslip first.")
    if _on_a_live_run(db, loan):
        raise Refused("A run not posted takes an instalment: cancel that run first.")
    return _note(db, loan, actor, "back", None, reason, row_id)


def tell_take_backs_again(db: Session, tenant_id: UUID) -> int:
    """Every paid-out take-back that still owes and whose message never reached
    the person, said again once they are not suspended: also after somebody's
    word by hand, and also with the drafting of take-backs switched off since.
    One savepoint each, no lock on the loans, the same key (said once)."""
    held = access_holds.suspended(db, tenant_id)
    rows = db.execute(
        select(Loan, PayTakeBack)
        .join(
            PayTakeBack,
            (PayTakeBack.loan_id == Loan.id)
            & (PayTakeBack.tenant_id == Loan.tenant_id),
        )
        .where(Loan.tenant_id == tenant_id, Loan.status == "paid_out")
    ).all()
    made = 0
    for loan, found in rows:
        if _person(loan) in held or owed(db, loan) <= 0 or system_told(db, loan):
            continue
        try:
            with db.begin_nested():
                made += _tell_take_back(db, loan, found, _told_keys(db, loan)[-1])
        except Exception:  # one never stops the others; the next day asks again
            logger.exception("payroll: a take-back of pay could not be told")
    return made


def _still_owed_words(
    db: Session, tenant_id: UUID, key: str, now: datetime
) -> str | None:
    """Asked just before the message goes."""
    loan = db.scalar(
        select(Loan).where(
            Loan.tenant_id == tenant_id,
            Loan.id == UUID(key.rsplit(":", 1)[1].split("#")[0]),
        )
    )
    if loan is None or loan.status == "dropped":
        return "the take-back was taken back"
    if loan.status == "paid_out" and owed(db, loan) <= 0:
        return "nothing is owed any more"
    return None


TAKE_BACK_NOTICE: Final = NoticeDeclaration(
    code="payroll.pay_take_back",
    # nothing is taken back before this was handed over
    may_opt_out=False,
    # a suspended person gets the date-only word, which does not count as told
    own_money=True,
    label="Pay paid too much is to be taken back",
    variables=("month", "quantity", "amount", "instalments"),
    audiences=("person",),
    outside=(),
    channels=("email", "screen"),
    sample={
        "month": "November 2026",
        "quantity": "2 days",
        "amount": "NGN 20,000.00",
        "instalments": "3",
    },
    must_check=True,
    still_valid=_still_owed_words,
)
_TAKE_BACK_SAID: Final = (
    "Too much was paid for {month}: {quantity} that were paid were not due. "
    "{amount} is to be taken back, proposed in {instalments} monthly "
    "instalments; it takes longer where a month leaves less room. If you no "
    "longer work here, please pay it to the company. Pension and tax of it are "
    "seen to by the pay office."
)
TAKE_BACK_TEXTS: Final = tuple(
    MessageText(
        TAKE_BACK_NOTICE.code,
        "Pay of {month} to be taken back",
        _TAKE_BACK_SAID,
        channel=channel,
    )
    for channel in TAKE_BACK_NOTICE.channels
)


def _tell_take_back(
    db: Session,
    loan: Loan,
    found: differences.Back | PayTakeBack | None,
    key: str = "",
) -> int:
    """Month, days or hours, what is owed now, instalments; never why."""
    person = _person(loan)
    if found is None or person is None:
        return 0
    days = (found.part_paid - found.part_due) * found.days_counted
    quantity = " and ".join(
        f"{value.quantize(Decimal('0.01')).normalize():f} {unit}"
        for value, unit in ((days, "days"), (found.hours, "hours"))
        if value > 0
    )
    return raise_notice(
        db,
        loan.tenant_id,
        TAKE_BACK_NOTICE.code,
        key=key or _told_key(loan),
        values={
            "month": f"{found.period_start:%B %Y}",
            "quantity": quantity or "some hours",
            "amount": f"{loan.currency_code} {owed(db, loan):,.2f}",
            "instalments": str(loan.months),
        },
        audiences={"person": [person]},
        now=_now(),
    )


def draft_take_backs(
    db: Session, *, tenant_id: UUID, actor: UUID, only: tuple[str, ...] = ()
) -> int:
    """For every paid month of the last months that was too much: a draft loan
    of the net, with what it is made of. Nothing is taken: somebody approves it
    first. Leavers too, who get no next payslip. Off unless switched on."""
    if not resolve(db, TAKE_BACK, tenant_id=tenant_id):
        return 0
    months = resolve(db, MINUS_MONTHS, tenant_id=tenant_id)
    if not months or not active_contributions(DAYS_SOURCES):
        return 0
    source = _one(DAYS_SOURCES, "A source of paid days")
    today = company_day(db, tenant_id, _now())
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    query = (
        select(Payslip.employee_ref, Payslip.period_start, Payslip.period_end)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
            Payslip.period_start >= date(year, month + 1, 1),
        )
        .distinct()
        .order_by(Payslip.employee_ref, Payslip.period_start)
    )
    if only:
        query = query.where(Payslip.employee_ref.in_(only))
    made = 0
    for ref, first, last in db.execute(query).all():
        try:
            with db.begin_nested():
                made += _draft_take_back(db, tenant_id, actor, ref, first, last, source)
        except _REFUSALS:
            continue  # one month never stops the others; its payslip says it
    return made


def _draft_take_back(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    first: date,
    last: date,
    source: Any,
) -> int:
    """With the month's payslips held, so two at once make one."""
    found = differences.outstanding(
        db, tenant_id, employee_ref, first, last, source, lock=True
    )
    if not isinstance(found, differences.Back):
        return 0
    slip = db.get(Payslip, found.payslip_id)
    calculation = db.get(PayrollCalculation, slip.calculation_id)
    net = db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.calculation_id == slip.calculation_id,
            PayrollLiability.liability_key == "employee-net-pay",
        )
    )
    if net is None:
        return 0
    paid = paid_amount(db, tenant_id, net.id)
    # Taken back only against what was really paid, and only once all that was
    # due went out: else what is still to pay would be paid on top.
    if paid < service.effective_liability_amount(net):
        return 0
    amount = min(found.net, paid - claimed_back(db, tenant_id, slip.id))
    if amount <= 0:
        return 0
    # Also one that was cut: a dropped take-back of these days and this amount
    # is not drafted again.
    if any(
        loan.status == "dropped"
        and row.part_due == found.part_due
        and loan.principal == amount
        for row, loan in differences.take_backs(
            db, tenant_id, employee_ref, first, last
        )
    ):
        return 0
    minor = db.get(PayrollRun, calculation.run_id).minor_units
    said = f"Paid too much: {first:%B %Y}"
    if amount < found.net:
        said += (
            f" ({amount:,.2f} of {found.net:,.2f} is asked back, what that "
            "payslip still paid out; the rest is not claimed)"
        )
        found = differences.cut(found, amount, minor)
    loan = make_loan(
        db,
        tenant_id=tenant_id,
        actor=actor,
        employee_ref=employee_ref,
        purpose=said,
        currency=Currency(calculation.currency_code, minor),
        principal=amount,
        interest="none",
        yearly_percent=Decimal(0),
        months=resolve(db, TAKE_BACK_INSTALMENTS, tenant_id=tenant_id),
        first_day=company_day(db, tenant_id, _now()),
    )
    # Pension and tax are not followed by the program: no gross is carried.
    loan.over_payslip_id, loan.over_gross = slip.id, Decimal(0)
    db.add(differences.take_back_row(tenant_id, loan.id, found))
    db.flush()
    return 1


def _still_too_much(
    db: Session, tenant_id: UUID, loan: Loan
) -> differences.Back | None:
    """A take-back is approved only for what is still too much; said as it is
    now. None for any other loan."""
    row = differences.take_back_of(db, tenant_id, loan.id)
    if row is None:
        return None
    now = None
    if resolve(db, TAKE_BACK, tenant_id=tenant_id):
        now = differences.outstanding(
            db,
            tenant_id,
            loan.employee_ref,
            row.period_start,
            row.period_end,
            _one(DAYS_SOURCES, "A source of paid days"),
            # held until this approval is saved, as a claim by hand holds it
            lock=True,
            without=loan.id,
        )
    if not isinstance(now, differences.Back) or now.net < loan.principal:
        raise Refused(
            "This is no longer too much as written: drop it, and the next run "
            "works it out again."
        )
    return now


def make_loan(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    purpose: str,
    currency: Currency,
    principal: Decimal,
    interest: str,
    yearly_percent: Decimal,
    months: int,
    first_day: date,
    loan_id: UUID | None = None,
) -> Loan:
    if interest not in ("none", "flat", "reducing"):
        raise Refused("Choose the way of interest.")
    if not principal.is_finite() or principal <= 0 or not 0 < months <= 600:
        raise Refused("Say the amount and the months.")
    if not 0 <= yearly_percent <= 100 or (interest != "none") != (yearly_percent > 0):
        raise Refused("The rate does not go with the way of interest.")
    row = Loan(
        id=loan_id or uuid4(),
        tenant_id=tenant_id,
        employee_ref=employee_ref,
        purpose=purpose.strip()[:200] or "Loan",
        currency_code=currency.code,
        principal=_round(principal, currency.minor_units),
        interest=interest,
        yearly_percent=yearly_percent,
        months=months,
        first_day=first_day,
        status="draft",
        made_by=actor,
    )
    db.add(row)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", row.id)
    return row


def _loan(db: Session, tenant_id: UUID, loan_id: UUID) -> Loan:
    row = db.scalar(
        select(Loan)
        .where(Loan.tenant_id == tenant_id, Loan.id == loan_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise Refused("The loan is not there.")
    return row


def approve_loan(db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID) -> None:
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "draft":
        raise Refused("Only a new loan is approved.")
    second = resolve(db, SECOND_PERSON, tenant_id=tenant_id)
    own = loan.employee_ref == str(actor) or loan.made_by == actor
    if own and second:
        raise Refused("Somebody else approves this loan.")
    found = _still_too_much(db, tenant_id, loan)
    loan.status, loan.approved_by = "approved", actor
    if loan.over_payslip_id is not None:
        # The money left with the payslip: there is nothing to pay out.
        loan.status, loan.paid_out_on = "paid_out", company_day(db, tenant_id, _now())
        loan.paid_out_reference = "paid with the payslip"
        books.claimed(db, loan, day=loan.paid_out_on, actor=actor)
    db.flush()
    said = AUDIT_OWN_LOAN if own else AUDIT_LOAN
    _record(db, tenant_id, actor, said, "loan", loan.id)
    _tell_take_back(db, loan, found)


#: Session mark: the bank road has booked this loan's payout itself, so the
#: command that moves its status must not book it again.
BOOKED_BY_BANK: Final = "payroll.loans_booked_by_bank"


def mark_loan_paid(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    loan_id: UUID,
    on: date,
    reference: str,
) -> Loan:
    """Paid out, without its entry: for the caller that books it."""
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "approved" or not reference.strip():
        raise Refused("An approved loan is paid out, with its reference.")
    loan.status, loan.paid_out_on = "paid_out", on
    loan.paid_out_reference = reference.strip()[:200]
    db.flush()
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", loan.id)
    return loan


def pay_out_loan(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    loan_id: UUID,
    on: date,
    reference: str,
    from_account: UUID | None = None,
) -> None:
    """``from_account``: the ledger account of the bank account a file paid
    from. The entry stands on it until its bank line is matched."""
    loan = mark_loan_paid(
        db,
        tenant_id=tenant_id,
        actor=actor,
        loan_id=loan_id,
        on=on,
        reference=reference,
    )
    books.paid_out(db, loan, day=on, from_account=from_account, actor=actor)


def write_off_loan(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID, reason: str
) -> None:
    """What is still owed is not asked for again, and leaves the books as a
    loss."""
    loan = _loan(db, tenant_id, loan_id)
    left = owed(db, loan)
    if loan.status != "paid_out" or left <= 0 or not reason.strip():
        raise Refused("Say why, for a paid-out loan that still owes.")
    own = loan.employee_ref == str(actor)
    if own and resolve(db, SECOND_PERSON, tenant_id=tenant_id):
        raise Refused("Somebody else writes off your own loan.")
    books.written_off(
        db, loan, left, day=company_day(db, tenant_id, _now()), actor=actor
    )
    loan.written_off = loan.written_off + left
    loan.written_off_on = company_day(db, tenant_id, _now())
    loan.written_off_by = actor
    loan.written_off_reason = reason.strip()[:400]
    db.flush()
    said = AUDIT_OWN_WRITE_OFF if own else AUDIT_LOAN
    _record(db, tenant_id, actor, said, "loan", loan.id)


def take_back_write_off(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID, reason: str
) -> None:
    """A write-off recorded by mistake: what it forgave is owed again."""
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "paid_out" or loan.written_off <= 0 or not reason.strip():
        raise Refused("Say why, for a loan with a write-off.")
    own = loan.employee_ref == str(actor)
    if own and resolve(db, SECOND_PERSON, tenant_id=tenant_id):
        raise Refused("Somebody else takes back a write-off on your own loan.")
    books.write_off_back(db, loan, day=company_day(db, tenant_id, _now()), actor=actor)
    loan.written_off = Decimal(0)
    loan.written_off_on = loan.written_off_by = loan.written_off_reason = None
    loan.write_offs_undone = (loan.write_offs_undone or 0) + 1
    db.flush()
    said = AUDIT_OWN_WRITE_OFF if own else AUDIT_LOAN
    _record(db, tenant_id, actor, said, "loan", loan.id)


def claim_overpaid(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    payslip_id: UUID,
    amount: Decimal,
    months: int,
    first_day: date,
    reason: str,
    gross: Decimal,
    other_pay: bool = False,
) -> Loan:
    """``other_pay``: said by the person where a take-back of this month is
    there already, that this is not the same money.

    ``gross``: how much of the payslip's gross pay was wrong (0: none of
    it). The tax of the period the money is first taken back in follows it.

    A paid payslip was too high. A person chooses to take it back: all from
    the next payslip (one month) or over months, as a loan already paid out.
    Never done by itself, and it is approved like any loan."""
    slip = db.scalar(
        select(Payslip)
        .where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
        .with_for_update()
    )
    if slip is None or slip.reversed_at is not None or not reason.strip():
        raise Refused("Choose a payslip that stands, and say why.")
    if not other_pay and (made := take_back_said(db, tenant_id, slip)):
        raise Refused(
            f"{made} Every amount is taken once: if this is other pay, say so."
        )
    calculation = db.get(PayrollCalculation, slip.calculation_id)
    net = db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.calculation_id == slip.calculation_id,
            PayrollLiability.liability_key == "employee-net-pay",
        )
    )
    paid = Decimal(0) if net is None else paid_amount(db, tenant_id, net.id)
    asked = claimed_back(db, tenant_id, slip.id)
    minor = db.get(PayrollRun, calculation.run_id).minor_units
    if not amount.is_finite() or not 0 < _round(amount, minor) <= paid - asked:
        raise Refused("Never more than was paid on that payslip.")
    if not takes_loans(
        db, tenant_id, slip.employee_ref, first_day, calculation.currency_code
    ):
        raise Refused("That person's structure takes no loans: add one first.")
    if not gross.is_finite() or not 0 <= gross <= calculation.gross_amount:
        raise Refused("Say how much of that payslip's gross pay was wrong.")
    loan = make_loan(
        db,
        tenant_id=tenant_id,
        actor=actor,
        employee_ref=slip.employee_ref,
        purpose=f"Paid too much: {reason.strip()}",
        currency=Currency(calculation.currency_code, minor),
        principal=amount,
        interest="none",
        yearly_percent=Decimal(0),
        months=months,
        first_day=first_day,
    )
    loan.over_payslip_id, loan.over_gross = slip.id, _round(gross, minor)
    db.flush()
    return loan


def figures_set_right(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID, words: str
) -> None:
    """A person says the pension and tax that a take-back found paid too much
    have been corrected, and how; for one withdrawn since, that the correction
    was turned back. The program corrects neither itself."""
    loan = _loan(db, tenant_id, loan_id)
    said_before = set(
        db.scalars(
            select(PayCorrectionDone.turned_back).where(
                PayCorrectionDone.tenant_id == tenant_id,
                PayCorrectionDone.loan_id == loan.id,
            )
        )
    )
    withdrawn = loan.status == "dropped" and False in said_before
    if (not withdrawn and loan.status != "paid_out") or differences.take_back_of(
        db, tenant_id, loan.id
    ) is None:
        raise Refused("Only an approved take-back of changed days has these.")
    if not words.strip():
        raise Refused("Say how they were set right.")
    if withdrawn in said_before:
        raise Refused("That was said already.")
    db.add(
        PayCorrectionDone(
            tenant_id=tenant_id,
            loan_id=loan.id,
            turned_back=withdrawn,
            words=words.strip()[:400],
            done_by=actor,
            done_at=_now(),
        )
    )
    db.flush()
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", loan.id)


def take_back_said(db: Session, tenant_id: UUID, slip: Payslip) -> str:
    """The take-backs of changed days that stand or wait for the month of this
    payslip, in words; "" where there is none."""
    said = [
        f"{loan.currency_code} {loan.principal:,.2f} "
        + ("is being taken back" if loan.status == "paid_out" else "is proposed")
        for _row, loan in differences.take_backs(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
        if loan.status != "dropped"
    ]
    if not said:
        return ""
    return (
        f"For changed days of {slip.period_start:%B %Y} a take-back is there: "
        f"{'; '.join(said)}."
    )


def drop_loan(db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID) -> None:
    """A loan or claim made by mistake, before any money moved."""
    loan = _loan(db, tenant_id, loan_id)
    guard = _guard()
    held = None if guard is None else guard.standing(db, tenant_id, LOAN, loan.id)
    if loan.status not in ("draft", "approved") or held:
        raise Refused("Only a loan not yet paid out is dropped.")
    loan.status = "dropped"
    db.flush()
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", loan.id)


def _on_a_live_run(db: Session, loan: Loan) -> bool:
    """An instalment a run not yet posted proposes to take."""
    return (
        db.scalar(
            select(LoanDue.id)
            .join(Payslip, Payslip.id == LoanDue.payslip_id)
            .join(
                PayrollCalculation,
                PayrollCalculation.id == Payslip.calculation_id,
            )
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                LoanDue.tenant_id == loan.tenant_id,
                LoanDue.loan_id == loan.id,
                Payslip.reversed_at.is_(None),
                PayrollRun.status.not_in(("cancelled", "finalized")),
            )
            .limit(1)
        )
        is not None
    )


def _nothing_happened_since(db: Session, loan: Loan) -> None:
    """What was paid or claimed is taken back only while it is all still owed
    and no run is about to take from it."""
    interest = db.scalars(
        select(LoanRepayment.interest).where(
            LoanRepayment.tenant_id == loan.tenant_id,
            LoanRepayment.loan_id == loan.id,
        )
    )
    if loan.written_off or owed(db, loan) != loan.principal or sum(interest):
        raise Refused("Money already came back or was written off on this loan.")
    if _on_a_live_run(db, loan):
        raise Refused("A run not posted takes an instalment: cancel that run first.")


def _not_with_the_bank(db: Session, loan: Loan) -> None:
    guard = _guard()
    if guard is not None and guard.standing(db, loan.tenant_id, LOAN, loan.id):
        raise Refused(
            "It is in a bank file or paid by the bank. If the bank did not pay, "
            "say so on the file; if it did, the person pays it back."
        )


def _own_take_back(db: Session, loan: Loan, actor: UUID) -> str:
    """Ending your own debt follows the rule of approving your own loan; the
    name to record it under."""
    own = loan.employee_ref == str(actor) or loan.made_by == actor
    if own and resolve(db, SECOND_PERSON, tenant_id=loan.tenant_id):
        raise Refused("Somebody else takes back your own loan.")
    return AUDIT_OWN_TAKE_BACK if own else AUDIT_LOAN


def withdraw_loan_approval(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID
) -> None:
    """Until it is paid. A claim for overpaid pay is paid out by its approval,
    so it ends here: its entry is reversed and it is claimed anew if wanted."""
    loan = _loan(db, tenant_id, loan_id)
    claim = loan.over_payslip_id is not None
    said = AUDIT_LOAN
    if claim and loan.status == "paid_out":
        said = _own_take_back(db, loan, actor)
        _nothing_happened_since(db, loan)
        if loan.corrected_payslip_id is not None:
            raise Refused("The tax of a payslip has already followed this claim.")
        books.take_back(db, loan, "loan_claim", loan.id, actor=actor)
        loan.status = "dropped"
    elif not claim and loan.status == "approved":
        _not_with_the_bank(db, loan)
        loan.status, loan.approved_by = "draft", None
    else:
        raise Refused("Only an approval not yet paid out is withdrawn.")
    db.flush()
    _record(db, tenant_id, actor, said, "loan", loan.id)


def take_back_pay_out(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID, reason: str
) -> None:
    """A pay-out recorded by mistake: its entry is reversed and the loan ends.
    The books do not take the same document twice, so it is made again."""
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "paid_out" or loan.over_payslip_id is not None:
        raise Refused("Only a paid-out loan is taken back this way.")
    if not reason.strip():
        raise Refused("Say why.")
    said = _own_take_back(db, loan, actor)
    _nothing_happened_since(db, loan)
    _not_with_the_bank(db, loan)
    books.take_back(db, loan, "loan_payout", loan.id, actor=actor)
    loan.status = "dropped"
    db.flush()
    _record(db, tenant_id, actor, said, "loan", loan.id)


def take_back_hand_repayment(
    db: Session, *, tenant_id: UUID, actor: UUID, loan_id: UUID, reason: str
) -> None:
    """The latest repayment recorded by hand and still standing, when it was a
    mistake: an opposite row and the opposite entry."""
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "paid_out" or not reason.strip():
        raise Refused("Say why, on a paid-out loan.")
    reversed_rows = select(LoanRepayment.reverses_id).where(
        LoanRepayment.tenant_id == tenant_id,
        LoanRepayment.reverses_id.is_not(None),
    )
    row = db.scalar(
        select(LoanRepayment)
        .where(
            LoanRepayment.tenant_id == tenant_id,
            LoanRepayment.loan_id == loan.id,
            LoanRepayment.payslip_id.is_(None),
            LoanRepayment.reverses_id.is_(None),
            LoanRepayment.id.not_in(reversed_rows),
        )
        .order_by(LoanRepayment.recorded_at.desc())
        .limit(1)
    )
    if row is None:
        raise Refused("No repayment recorded by hand stands on this loan.")
    db.add(
        LoanRepayment(
            tenant_id=tenant_id,
            loan_id=loan.id,
            reverses_id=row.id,
            principal=-row.principal,
            interest=-row.interest,
            reference=reason.strip()[:200],
            recorded_by=actor,
            recorded_at=_now(),
        )
    )
    db.flush()
    books.take_back(db, loan, "loan_repayment", row.id, actor=actor)
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", loan.id)


def claimed_back(db: Session, tenant_id: UUID, payslip_id: UUID) -> Decimal:
    """What is being taken back as paid too much on one payslip."""
    return sum(
        db.scalars(
            select(Loan.principal).where(
                Loan.tenant_id == tenant_id,
                Loan.over_payslip_id == payslip_id,
                Loan.status != "dropped",
            )
        ),
        Decimal(0),
    )


def takes_loans(
    db: Session, tenant_id: UUID, employee_ref: str, on: date, currency: str
) -> bool:
    """Whether the person's structure has a component that takes loans, and
    pays in the currency of the loan."""
    found = db.scalar(
        select(PayStructureRule.id)
        .join(
            EmployeePayAssignment,
            (EmployeePayAssignment.tenant_id == PayStructureRule.tenant_id)
            & (EmployeePayAssignment.revision_id == PayStructureRule.revision_id),
        )
        .join(
            ComponentSource,
            (ComponentSource.tenant_id == PayStructureRule.tenant_id)
            & (ComponentSource.component_code == PayStructureRule.component_code),
        )
        .join(
            PayStructureRevision,
            (PayStructureRevision.tenant_id == PayStructureRule.tenant_id)
            & (PayStructureRevision.id == PayStructureRule.revision_id),
        )
        .join(
            PayStructure,
            (PayStructure.tenant_id == PayStructureRevision.tenant_id)
            & (PayStructure.id == PayStructureRevision.structure_id),
        )
        .where(
            PayStructureRule.tenant_id == tenant_id,
            ComponentSource.source == Source.LOANS,
            (ComponentSource.ended_on.is_(None)) | (ComponentSource.ended_on > on),
            PayStructure.currency_code == currency,
            EmployeePayAssignment.employee_ref == employee_ref,
            EmployeePayAssignment.status == "active",
            EmployeePayAssignment.effective_from <= on,
            (EmployeePayAssignment.effective_to.is_(None))
            | (EmployeePayAssignment.effective_to >= on),
        )
        .limit(1)
    )
    return found is not None


def last_day_set(db: Session, tenant_id: UUID, employee_ref: str) -> bool:
    return any(
        source.leaving is not None and source.leaving(db, tenant_id, employee_ref)
        for source in active_contributions(LEAVERS)
    )


def why_not_payable(db: Session, tenant_id: UUID, loan: Loan) -> str:
    """Why no money may go out for this loan now; "" when it may."""
    if last_day_set(db, tenant_id, loan.employee_ref):
        return "their last day is set"
    if not takes_loans(
        db, tenant_id, loan.employee_ref, loan.first_day, loan.currency_code
    ):
        return "their pay takes no loan instalments in this currency"
    return ""


def refuse_without_instalments(db: Session, tenant_id: UUID, loan_id: UUID) -> None:
    """Money is lent only where a payslip will take it back."""
    if why := why_not_payable(db, tenant_id, _loan(db, tenant_id, loan_id)):
        raise Refused(f"Not paid out: {why}.")


def missed_instalments(db: Session, loan: Loan) -> int:
    """Posted periods since the loan was paid out in which no payslip took an
    instalment of what it still owes."""
    if loan.status != "paid_out" or loan.paid_out_on is None or owed(db, loan) <= 0:
        return 0
    posted = db.execute(
        select(Payslip.period_start, Payslip.period_end, PayrollRun.finalized_at)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == loan.tenant_id,
            Payslip.employee_ref == loan.employee_ref,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
            Payslip.period_end >= loan.first_day,
        )
    ).all()
    taken = db.execute(
        select(Payslip.period_start, Payslip.period_end)
        .join(LoanDue, LoanDue.payslip_id == Payslip.id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            LoanDue.tenant_id == loan.tenant_id,
            LoanDue.loan_id == loan.id,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
    ).all()
    return len(
        {
            (first, last)
            for first, last, at in posted
            if company_day(db, loan.tenant_id, at) > loan.paid_out_on
            and not any(a <= last and b >= first for a, b in taken)
        }
    )


def refuse_leave_as_base(db: Session, tenant_id: UUID, rules: Any) -> None:
    """A percentage of money for leave would put it back into pay."""
    bases = {one for rule in rules for one in rule.basis_component_ids}
    if not bases:
        return
    found = db.scalar(
        select(PayComponent.component_code)
        .join(
            ComponentSource,
            (ComponentSource.tenant_id == PayComponent.tenant_id)
            & (ComponentSource.component_code == PayComponent.component_code),
        )
        .where(
            PayComponent.tenant_id == tenant_id,
            PayComponent.id.in_(bases),
            ComponentSource.source.in_((Source.LEAVE_PAID, Source.UNUSED_LEAVE)),
        )
        .limit(1)
    )
    if found is not None:
        raise Refused(f"{found} pays leave: it is no base of a percentage.")


def bank_is_off() -> bool:
    """Banking, or payroll's part with it, is installed and doesn't run."""
    return is_absent("banking") or is_absent("payroll_bank")


def bank_left_out(db: Session) -> bool:
    """Released without Banking although the database keeps it: its bank files
    can't be read (D-1970)."""
    return left_out_holding(db, "banking")


def refuse_while_bank_off(
    db: Session, tenant_id: UUID, items: Sequence[tuple[str, UUID]]
) -> None:
    """While the bank part is off, the claims are still asked: refused where one
    stands for any of ``items`` or can't be read. Where none stands, paying by
    hand works, and no claim is written."""
    if not bank_is_off():
        if _guard() is None and bank_left_out(db):
            raise Refused("Banking can't be read: a bank file may be out.")
        return
    guard = _guard()
    if guard is None or any(
        guard.standing(db, tenant_id, kind, item) is not None for kind, item in items
    ):
        raise Refused("Switch Banking on to pay: a bank file may be out.")


def hold_loan(db: Session, tenant_id: UUID, loan_id: UUID) -> None:
    """Take the bank claim's lock before the loan's, the order a bank file
    takes them in."""
    guard = _guard()
    if guard is not None:
        guard.standing(db, tenant_id, LOAN, loan_id)


def claim_loan_by_hand(ctx: Any, loan_id: UUID, reference: str) -> None:
    """``ctx``: a ``ListContext``. Held against the bank file like a salary."""
    refuse_while_bank_off(ctx.db, ctx.tenant_id, [(LOAN, loan_id)])
    guard = _guard()
    if guard is not None and not bank_is_off():
        guard.claim(ctx, LOAN, loan_id, reference)


def open_leaver_loans(db: Session, tenant_id: UUID) -> list[tuple[Loan, Decimal, date]]:
    """Who has left and still owes."""
    left: dict[str, date] = {}
    for source in active_contributions(LEAVERS):
        left.update(source.left(db, tenant_id))
    if not left:
        return []
    loans = db.scalars(
        select(Loan).where(
            Loan.tenant_id == tenant_id,
            Loan.status == "paid_out",
            Loan.employee_ref.in_(left),
        )
    ).all()
    found = [(loan, owed(db, loan), left[loan.employee_ref]) for loan in loans]
    return [row for row in found if row[1] > 0]


@dataclass(frozen=True, slots=True)
class OwedLeaver:
    """More is due of a paid month to somebody who has left, so no next payslip
    brings it."""

    employee_ref: str
    last_day: date
    period_start: date
    #: The payslip that paid the month.
    payslip_id: UUID
    currency_code: str
    #: Earnings less the fixed deductions; tax and pension are not in it.
    amount: Decimal
    part_due: Decimal
    #: A final pay made again carries it; else it is paid by hand, and noted.
    by_run: bool


def owed_after_leaving(
    db: Session, tenant_id: UUID, only: str = ""
) -> list[OwedLeaver]:
    """Who has left and is due more of a paid month than any posted payslip
    paid. Writes nothing. People who left, and months before their leaving,
    within "Months back" (12 where that is off)."""
    left: dict[str, date] = {}
    for leavers in active_contributions(LEAVERS):
        left.update(leavers.left(db, tenant_id))
    if only:
        left = {ref: day for ref, day in left.items() if ref == only}
    if not left or not active_contributions(DAYS_SOURCES):
        return []
    source = _one(DAYS_SOURCES, "A source of paid days")
    limit = resolve(db, DIFFERENCE_MONTHS, tenant_id=tenant_id)
    reach = limit or 12
    today = company_day(db, tenant_id, _now())
    found = []
    for ref, last_day in sorted(left.items()):
        if last_day >= today or differences.months_back(last_day, today) > reach:
            continue
        for first, last in differences.paid_months(
            db, tenant_id, ref, date.min, date.max
        ):
            if differences.months_back(first, last_day) > reach:
                continue
            one = differences.outstanding(db, tenant_id, ref, first, last, source)
            if not isinstance(one, differences.Due):
                continue
            slip, calculation = differences.paid_slip(db, tenant_id, ref, first, last)
            amount = sum(
                (
                    value if kind == "earning" else -value
                    for _code, _name, kind, value in one.lines.values()
                    if kind in ("earning", "deduction")
                ),
                Decimal(0),
            )
            found.append(
                OwedLeaver(
                    ref,
                    last_day,
                    first,
                    slip.id,
                    calculation.currency_code,
                    amount,
                    one.part_due,
                    bool(limit) and differences.months_back(first, last_day) <= limit,
                )
            )
    return found


#: Said wherever a payment by hand is asked for, noted or shown (D-1005).
BOOKS_NOTHING = (
    "Noting it books nothing: enter the payment, its tax and pension by hand, "
    "as a journal entry and in the month's returns."
)


def note_paid_by_hand(
    db: Session, *, tenant_id: UUID, actor: UUID, payslip_id: UUID, reference: str
) -> None:
    """What is due to somebody who left, of a month no run pays, was paid
    outside payroll: noted once, and the month is followed no further."""
    slip = db.scalar(
        select(Payslip)
        .where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if slip is None or slip.reversed_at is not None or not reference.strip():
        raise Refused("Choose a payslip that stands, and give the reference.")
    owed = [
        one
        for one in owed_after_leaving(db, tenant_id, only=slip.employee_ref)
        # the payslip the line names: posted, standing, and the one held
        if one.payslip_id == slip.id and not one.by_run
    ]
    if not owed:
        raise Refused("Nothing is owed of this month that no pay run pays.")
    before = db.scalar(
        select(func.count(PayPaidByHand.id)).where(
            PayPaidByHand.tenant_id == tenant_id,
            PayPaidByHand.employee_ref == slip.employee_ref,
            PayPaidByHand.period_start == slip.period_start,
        )
    )
    db.add(
        PayPaidByHand(
            tenant_id=tenant_id,
            employee_ref=slip.employee_ref,
            period_start=slip.period_start,
            number=before + 1,
            amount=owed[0].amount,
            currency_code=owed[0].currency_code,
            reference=reference.strip()[:200],
            noted_by=actor,
            noted_at=_now(),
        )
    )
    db.flush()
    _record(db, tenant_id, actor, AUDIT_PAID, "payslip", slip.id)


def take_back_paid_by_hand(
    db: Session, *, tenant_id: UUID, actor: UUID, payslip_id: UUID, reason: str
) -> None:
    """The note was a mistake, or the money did not arrive: an opposite row,
    and what is due is said again."""
    slip = db.scalar(
        select(Payslip)
        .where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if slip is None or not reason.strip():
        raise Refused("Say why.")
    note = differences.paid_by_hand(db, tenant_id, slip.employee_ref, slip.period_start)
    if note is None:
        raise Refused("No payment by hand is noted for this month.")
    db.add(
        PayPaidByHandBack(
            tenant_id=tenant_id,
            note_id=note.id,
            reason=reason.strip()[:400],
            taken_by=actor,
            taken_at=_now(),
        )
    )
    db.flush()
    _record(db, tenant_id, actor, AUDIT_PAID, "payslip", slip.id)


def open_loans(
    db: Session, tenant_id: UUID, employee_ref: str
) -> list[tuple[Loan, Decimal]]:
    """One person's paid-out loans that still owe."""
    loans = db.scalars(
        select(Loan).where(
            Loan.tenant_id == tenant_id,
            Loan.status == "paid_out",
            Loan.employee_ref == employee_ref,
        )
    ).all()
    found = [(loan, owed(db, loan)) for loan in loans]
    return [row for row in found if row[1] > 0]


def posted_periods(
    db: Session, tenant_id: UUID, employee_ref: str, *, most: int
) -> list[tuple[date, date]]:
    """The person's own posted payslips, newest first, without amounts."""
    rows = db.execute(
        select(Payslip.period_start, Payslip.period_end)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.employee_ref == employee_ref,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
        .order_by(Payslip.period_start.desc())
        .limit(most)
    )
    return [(row[0], row[1]) for row in rows]


def _tell_ready(db: Session, tenant_id: UUID, run_id: UUID) -> None:
    """One message each, without any amount. No address: no message."""
    if not resolve(db, TELL_PAYSLIP, tenant_id=tenant_id):
        return
    rows = db.execute(
        select(Payslip.id, Payslip.employee_ref)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ).all()
    for slip_id, ref in rows:
        try:
            person = UUID(ref)
        except ValueError:
            continue
        address = db.scalar(
            select(Party.email).where(Party.tenant_id == tenant_id, Party.id == person)
        )
        if not address:
            continue
        create_dispatch(
            db,
            tenant_id,
            idempotency_key=f"payslip-ready:{slip_id}",
            on_conflict="return_existing",
            channel="email",
            category="payroll",
            address=address,
            subject="Your payslip is ready",
            text="Your payslip is ready. Sign in and open My work to see it.\n",
            template_provenance="payroll:payslip_ready",
        )


def approve_account(
    db: Session, *, tenant_id: UUID, actor: UUID, account_id: UUID
) -> None:
    """Says the money may go there. By default somebody other than who changed
    it, and not its owner; a company may let the right's holder do it alone, and
    that is recorded as such. The owner is then told."""
    row = db.scalar(
        select(PayAccount)
        .where(PayAccount.tenant_id == tenant_id, PayAccount.id == account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.number_secret_sealed is None:
        raise Refused("There is no account number to approve.")
    if not (row.account_name or "").strip() or not (row.bank_code or "").strip():
        raise Refused("The name on the account or the bank is missing.")
    if row.number_approved_at is not None:
        raise Refused("This account is already approved.")
    own = row.employee_ref == str(actor) or row.number_changed_by == actor
    if own and resolve(db, SECOND_ACCOUNT, tenant_id=tenant_id):
        raise Refused("Somebody else approves this account.")
    row.number_approved_at, row.number_approved_by = _now(), actor
    db.flush()
    said = AUDIT_OWN_ACCOUNT if own else AUDIT_ACCOUNT
    _record(db, tenant_id, actor, said, "pay_account", row.id)
    try:
        person = UUID(row.employee_ref)
    except ValueError:
        return
    address = db.scalar(
        select(Party.email).where(Party.tenant_id == tenant_id, Party.id == person)
    )
    if address:
        create_dispatch(
            db,
            tenant_id,
            idempotency_key=f"salary-account:{row.id}:{row.number_approved_at}",
            on_conflict="return_existing",
            channel="email",
            category="payroll",
            address=address,
            subject="Your salary account was changed",
            text="The account your salary is paid into was changed. "
            "If you did not ask for this, tell your employer at once.\n",
            template_provenance="payroll:salary_account_changed",
        )


def repay_by_hand(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    loan_id: UUID,
    principal: Decimal,
    interest: Decimal,
    reference: str,
    row_id: UUID | None = None,
) -> LoanRepayment:
    loan = _loan(db, tenant_id, loan_id)
    if loan.status != "paid_out" or not reference.strip():
        raise Refused("Say the reference of money received on a paid-out loan.")
    if (
        not (principal.is_finite() and interest.is_finite())
        or principal < 0
        or interest < 0
        or principal + interest <= 0
        or principal > owed(db, loan)
    ):
        raise Refused("Never more than is owed.")
    row = LoanRepayment(
        id=row_id or uuid4(),
        tenant_id=tenant_id,
        loan_id=loan.id,
        principal=principal,
        interest=interest,
        reference=reference.strip()[:200],
        recorded_by=actor,
        recorded_at=_now(),
    )
    db.add(row)
    db.flush()
    books.repaid(
        db,
        loan,
        row,
        into=books.received(principal + interest),
        day=company_day(db, tenant_id, _now()),
        actor=actor,
    )
    _record(db, tenant_id, actor, AUDIT_LOAN, "loan", loan.id)
    return row


# ── proposing ───────────────────────────────────────────────────────────────


def end_assignment(
    db: Session, *, tenant_id: UUID, actor: UUID, assignment_id: UUID, last: date
) -> None:
    """The last day a person is on a structure, so the next one can start. Never
    before the start of a period already on a payslip."""
    row = db.scalar(
        select(EmployeePayAssignment)
        .where(
            EmployeePayAssignment.tenant_id == tenant_id,
            EmployeePayAssignment.id == assignment_id,
        )
        .with_for_update()
    )
    if row is None or row.status != "active" or last < row.effective_from:
        raise Refused("Choose a current assignment and a day after its start.")
    if any(
        slip.reversed_at is None and slip.period_start > last
        for slip in overlapping(db, tenant_id, row.employee_ref, last, date.max)
    ):
        raise Refused("There are payslips after that day.")
    row.effective_to = last
    db.flush()
    _record(db, tenant_id, actor, AUDIT_SETUP, "pay_assignment", row.id)


def overlapping(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> list[Payslip]:
    """Payslips of runs not cancelled that share a day, reversed ones too."""
    return list(
        db.scalars(
            select(Payslip)
            .join(
                PayrollCalculation,
                PayrollCalculation.id == Payslip.calculation_id,
            )
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                Payslip.tenant_id == tenant_id,
                Payslip.employee_ref == employee_ref,
                Payslip.period_start <= last,
                Payslip.period_end >= first,
                PayrollRun.status != "cancelled",
            )
        )
    )


def _to_correct(
    db: Session, tenant_id: UUID, employee_ref: str, run: PayrollRun
) -> list[Loan]:
    """Claims whose first money is taken in this run and whose wrong gross no
    standing payslip has followed yet."""
    found = []
    for loan in _loans_due(db, tenant_id, employee_ref, run):
        if not loan.over_gross:
            continue
        if loan.corrected_payslip_id is not None:
            slip = db.get(Payslip, loan.corrected_payslip_id)
            calculation = db.get(PayrollCalculation, slip.calculation_id)
            held = db.get(PayrollRun, calculation.run_id)
            if slip.reversed_at is None and held.status != "cancelled":
                continue
        found.append(loan)
    return found


def _already(
    db: Session, tenant_id: UUID, run: PayrollRun, standing: list[Payslip]
) -> dict[UUID, Decimal]:
    """What the standing payslips of this month paid, component by component."""
    paid: dict[UUID, Decimal] = {}
    for slip in standing:
        if slip.period_start < run.period_start or slip.period_end > run.period_end:
            raise Refused("A payslip of another period covers days of this month.")
        calculation = db.get(PayrollCalculation, slip.calculation_id)
        if db.get(PayrollRun, calculation.run_id).status != "finalized":
            raise Refused(
                "A run of this month is not posted: post it or cancel it first."
            )
        for component, amount in db.execute(
            select(
                PayrollCalculationLine.component_id, PayrollCalculationLine.amount
            ).where(
                PayrollCalculationLine.tenant_id == tenant_id,
                PayrollCalculationLine.calculation_id == calculation.id,
            )
        ):
            paid[component] = paid.get(component, Decimal(0)) + amount
    carried = differences.carried_by(db, tenant_id, [slip.id for slip in standing])
    for component, amount in carried.items():
        paid[component] = paid.get(component, Decimal(0)) - amount
    # A difference of this month that a later payslip paid was paid all the same.
    for slip in standing[:1]:
        for component, amount in differences.paid_over(
            db, tenant_id, slip.employee_ref, run.period_start, run.period_end
        ).items():
            paid[component] = paid.get(component, Decimal(0)) + amount
    return paid


def _overpaid(
    db: Session,
    tenant_id: UUID,
    standing: list[Payslip],
    gross: Decimal,
    deductions: Decimal,
) -> None:
    """Too much was paid already. Nothing is taken by itself: it goes on only
    when a person has recorded taking it back, and that is approved."""
    claims = list(
        db.scalars(
            select(Loan).where(
                Loan.tenant_id == tenant_id,
                Loan.over_payslip_id.in_([slip.id for slip in standing]),
                Loan.status != "dropped",
            )
        )
    )
    followed = sum((loan.over_gross or Decimal(0) for loan in claims), Decimal(0))
    said = (
        f"Already paid more than is due for this month: gross {gross:f}, "
        f"net {gross - deductions:f} still owed by the person. Nothing was taken."
    )
    if deductions or followed < gross:
        raise Refused(
            said + " Record it with 'Take back overpaid pay' on that payslip, "
            "then make the final pay again."
        )
    if any(loan.status != "paid_out" for loan in claims):
        raise Refused(said + " Approve the take-back first.")


#: Said of a loan that is due and finds nothing left of the share.
_NO_ROOM: Final = "due, no room this month, it stays open"


def _leave_terms(leave: LeaveOwed | None) -> worked.Leave | None:
    if leave is None:
        return None
    return worked.Leave(leave.days, leave.month_days, leave.note)


def _loan_taking(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    run: PayrollRun,
    terms: worked.Terms,
    without: service.WorkedOut,
    dues: list[tuple[Loan, Decimal, Decimal]],
    *,
    leaving: bool,
    standing: bool,
) -> worked.TakeLoans:
    """What the loan lines take. ``without``: the month with them at nothing.

    Every deduction of the month and every instalment together stay within the
    company's share of gross pay, a final pay too. Its setting for leavers
    lifts loans up to net pay, never pay that is being taken back."""
    limit = resolve(db, LOAN_LIMIT, tenant_id=tenant_id)
    to_net = leaving and resolve(db, LEAVER_LOANS_TO_NET, tenant_id=tenant_id)
    gross, others, left_here = without.gross, Decimal(0), Decimal(0)
    for rule, amount, _ in without.lines:
        if worked.is_loans(terms, rule.component_code):
            continue
        if rule.component_kind == "deduction":
            others += amount
        if rule.component_kind in ("earning", "deduction"):
            here = max(amount - terms.paid.get(rule.component_id, Decimal(0)), 0)
            left_here += here if rule.component_kind == "earning" else -here
    share = _round(gross * limit / 100, run.minor_units)
    # What earlier payslips of the month took from loans counts too, on whatever
    # line they took it.
    before = sum(
        (
            terms.paid.get(rule.component_id, Decimal(0))
            for rule, _, _ in without.lines
            if worked.is_loans(terms, rule.component_code)
        ),
        Decimal(0),
    )
    #: Taken by the loan lines of this payslip before the one asking.
    here_taken = Decimal(0)

    def take(rule: PayStructureRule, done: object) -> tuple[Decimal, str]:
        nonlocal here_taken
        taken = others + here_taken + before
        value, named, stays = Decimal(0), [], Decimal(0)
        no_room = False
        for loan in _loans_due(db, tenant_id, employee_ref, run, every=leaving):
            if any(held.id == loan.id for held, _, _ in dues):
                continue
            most = gross if to_net and loan.over_payslip_id is None else share
            room = most - taken
            if standing:
                # and never more than this payslip itself leaves.
                room = min(room, left_here - here_taken)
            available = max(room - value, Decimal(0))
            principal, interest = instalment(db, loan, run.minor_units)
            if leaving:
                # All that is owed, as far as the room goes.
                principal = owed(db, loan)
                stays += principal
            interest = min(interest, available)
            principal = min(principal, available - interest)
            if principal + interest <= 0:
                no_room = True
                continue
            dues.append((loan, principal, interest))
            value += principal + interest
            stays -= principal if leaving else 0
            named.append(str(loan.id)[:8])
        words = "loans:" + ",".join(named)
        if no_room:
            words += f"{'; ' if named else ''}{_NO_ROOM}"
        elif not named:
            words += "none due"
        if leaving and stays:
            words += f"; still owed {stays:f}"
        here_taken += value
        terms.loans[rule.component_code] = (_round(value, run.minor_units), words)
        return value, words

    return take


def propose_payslip(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    employee_ref: str,
    corrects_id: UUID | None = None,
    reason: str = "",
    final_day: date | None = None,
) -> Payslip:
    run = db.scalar(
        select(PayrollRun).where(
            PayrollRun.tenant_id == tenant_id, PayrollRun.id == run_id
        )
    )
    if run is None:
        raise Refused("The run is not there.")
    # what was checked is not what the run holds after this
    run.checked_by_id, run.checked_at = None, None
    before = overlapping(db, tenant_id, employee_ref, run.period_start, run.period_end)
    standing = [slip for slip in before if slip.reversed_at is None]
    reversed_ids = {slip.id for slip in before if slip.reversed_at is not None}
    if reversed_ids and (corrects_id not in reversed_ids or not reason.strip()):
        raise Refused("A second payslip is a named correction: say which and why.")
    if not reversed_ids and corrects_id is not None:
        raise Refused("There is no reversed payslip of this period to correct.")
    if corrects_id is not None and final_day is None:
        # The correction of a final pay is a final pay.
        final_day = next(s.final_day for s in before if s.id == corrects_id)
    if standing and final_day is None:
        raise Refused("There is already a payslip for days of this period.")
    paid = _already(db, tenant_id, run, standing)
    owed_leave: LeaveOwed | None = None
    leave_said = ""
    if final_day is not None:
        if (
            run.period_start.day != 1
            or (run.period_end + timedelta(days=1)).day != 1
            or not run.period_start <= final_day <= run.period_end
        ):
            raise Refused("Final pay is for the month of the last day.")
        found = _one(FINAL_LEAVE, "A source of unused leave").owed(
            db,
            tenant_id,
            employee_ref,
            run.period_start,
            run.period_end,
            bool(resolve(db, LEAVE_DAY_CALENDAR, tenant_id=tenant_id)),
        )
        if resolve(db, PAY_UNUSED_LEAVE, tenant_id=tenant_id):
            owed_leave = found
            if found.other_days:
                leave_said = (
                    f"; unused leave: {found.other_days.normalize():f} days, "
                    "not paid on leaving for its kind"
                )
        elif found.days or found.other_days:
            days_left = found.days + found.other_days
            leave_said = (
                f"; unused leave: {days_left.normalize():f} days, not paid by setting"
            )
    encashed: LeaveOwed | None = None
    if roads := active_contributions(LEAVE_ENCASHED):
        found_paid = roads[0].owed(  # type: ignore[attr-defined]
            db,
            tenant_id,
            employee_ref,
            run.period_start,
            run.period_end,
            bool(resolve(db, LEAVE_DAY_CALENDAR, tenant_id=tenant_id)),
        )
        encashed = found_paid if found_paid.days else None
    days: PayDays = _one(DAYS_SOURCES, "A source of paid days").days(
        db, tenant_id, employee_ref, run.period_start, run.period_end
    )
    # Interim, until the month's figures can't go stale (P1 to P5).
    # Lifted where pay found too high can be taken back.
    if resolve(db, ABSENT_UNPAID, tenant_id=tenant_id) and not resolve(
        db, TAKE_BACK, tenant_id=tenant_id
    ):
        raise Refused(
            "Not paying absent days is not in use yet: turn that setting off."
        )
    # A final pay on top of a posted payslip reads the figures that one used.
    topping_up = final_day is not None and bool(standing)
    figures = month_figures.confirmed(
        db,
        tenant_id,
        employee_ref,
        run.period_start,
        run.period_end,
        used=topping_up,
    )
    facts = None
    if month_figures.counts(db, tenant_id, employee_ref, run.period_end):
        if (
            run.period_start.day != 1
            or (run.period_end + timedelta(days=1)).day != 1
            or run.period_start.replace(day=1) != run.period_end.replace(day=1)
        ):
            raise Refused(
                "Absent days and hourly pay need a run of one calendar month."
            )
        absent_counts = resolve(db, ABSENT_UNPAID, tenant_id=tenant_id)
        if figures is None and absent_counts:
            raise Refused("Confirm their days for the month first.")
        if figures is not None:
            facts = month_figures.facts_now(
                db, tenant_id, employee_ref, run.period_start, run.period_end
            )
            if figures.status == "confirmed" and month_figures.changed(figures, facts):
                raise Refused("Their days changed since: reopen and confirm again.")
            if absent_counts and facts.absent_part:
                days = PayDays(
                    max(days.proration - facts.absent_part, Decimal(0)),
                    f"{days.note}; absent {facts.absent.normalize():f} days, not paid",
                )
    sources = {
        row.component_code: worked.SourceOf(row.source, row.rate_code)
        for row in db.scalars(
            select(ComponentSource).where(
                ComponentSource.tenant_id == tenant_id,
                (ComponentSource.ended_on.is_(None))
                | (ComponentSource.ended_on > run.period_end),
            )
        )
    }
    claims = _to_correct(db, tenant_id, employee_ref, run)
    this_month = {slip.id for slip in standing}
    wrong = sum(
        (loan.over_gross for loan in claims if loan.over_payslip_id not in this_month),
        Decimal(0),
    )
    terms = worked.Terms(
        proration=days.proration.quantize(Decimal("0.000001")),
        sources=sources,
        settings={
            spec.key: bool(resolve(db, spec, tenant_id=tenant_id))
            for spec in (
                WORKING_DAYS_PAY,
                ABSENT_UNPAID,
                LEAVE_DAY_CALENDAR,
                PAY_UNUSED_LEAVE,
                TAKE_BACK,
            )
        },
        final=final_day is not None,
        paid=paid,
        wrong=wrong,
        encashed=_leave_terms(encashed),
        unused=_leave_terms(owed_leave),
        month=None if figures is None else month_figures.quantities(facts, figures),
        days_counted=days.counted,
    )
    assignment, _ = service._assignment_for_period(db, tenant_id, employee_ref, run)
    structure = service.revision_with_rules(db, tenant_id, assignment.revision_id)
    earlier, not_followed = differences.due(
        db,
        tenant_id,
        employee_ref,
        run,
        _one(DAYS_SOURCES, "A source of paid days"),
        {rule.component_id for rule in structure.rules} if structure else set(),
    )
    for one in earlier:
        for component, (_code, _name, _kind, amount) in one.lines.items():
            terms.extra[component] = terms.extra.get(component, Decimal(0)) + amount

    def agreed_for(code: str) -> worked.Agreed | None:
        row = agreed_amount(db, tenant_id, employee_ref, code, run.period_end)
        if row is None:
            return None
        terms.agreed[code] = worked.Agreed(
            row.amount, str(row.contract_reference or row.id), row.from_day
        )
        return terms.agreed[code]

    def rate_for(code: str) -> worked.Rate:
        terms.rates[code] = _rate_terms(
            db, rate_on(db, tenant_id, code, run.period_end)
        )
        return terms.rates[code]

    dues: list[tuple[Loan, Decimal, Decimal]] = []
    used = worked.Used()

    def settle(
        lines: tuple[tuple[PayStructureRule, Decimal], ...],
    ) -> tuple[Decimal, ...]:
        """The month's figures less what was paid: only what is left."""
        if gone := set(paid) - {rule.component_id for rule, _ in lines}:
            raise Refused(
                f"The pay structure changed: {len(gone)} paid components are not in it."
            )
        left = worked.less_paid(lines, paid, terms)
        over = {
            kind: -sum(
                (
                    value
                    for (rule, _), value in zip(lines, left, strict=True)
                    if rule.component_kind == kind and value < 0
                ),
                Decimal(0),
            )
            for kind in ("earning", "deduction")
        }
        if over["earning"] or over["deduction"]:
            _overpaid(db, tenant_id, standing, over["earning"], over["deduction"])
        kept = tuple(max(value, Decimal(0)) for value in left)
        if not any(kept):
            raise Refused("Nothing is left to pay for this month.")
        return kept

    def work_out(revision: PayStructureRevision) -> service.WorkedOut:
        nonlocal used
        once = partial(
            worked.work_out,
            revision,
            terms,
            currency_code=run.currency_code,
            minor_units=run.minor_units,
            find_agreed=agreed_for,
            find_rate=rate_for,
        )
        # Once without the loans: the share they may take counts every
        # deduction, whatever stands before or after them in the structure.
        without, _ = once(take_loans=lambda rule, done: (Decimal(0), ""))
        take_loans = _loan_taking(
            db,
            tenant_id,
            employee_ref,
            run,
            terms,
            without,
            dues,
            leaving=final_day is not None,
            standing=bool(standing),
        )
        result, used = once(take_loans=take_loans, settle=settle if standing else None)
        return result

    calculation = service.calculate_employee_payroll(
        db,
        tenant_id=tenant_id,
        run_id=run_id,
        employee_ref=employee_ref,
        proration_factor=terms.proration,
        inputs=(),
        calculated_at=_now(),
        work_out=work_out,
    )
    slip = Payslip(
        id=uuid4(),
        tenant_id=tenant_id,
        calculation_id=calculation.id,
        run_id=run.id,
        employee_ref=employee_ref,
        period_start=run.period_start,
        period_end=run.period_end,
        days_note=days.note + leave_said,
        final_day=final_day,
        leave_days=owed_leave.days if owed_leave and used.unused else None,
        encashed_days=encashed.days if encashed and used.encashed else None,
        corrects_id=corrects_id,
        reason=reason.strip()[:400] or None,
    )
    if wrong and not used.taxed:
        raise Refused(
            "Pay is being taken back and no rate is marked as tax to follow it: "
            "mark it."
        )
    if owed_leave and owed_leave.days and not used.unused:
        raise Refused("The pay structure has no component for unused leave.")
    if encashed and not used.encashed:
        if final_day is not None:
            raise Refused(
                "The pay structure has no component for leave approved to be "
                "paid: add it, or cancel the request."
            )
        slip.days_note += (
            f"; {encashed.days.normalize():f} days of leave approved to be paid: "
            "no component of the pay structure takes it"
        )
    if any(_NO_ROOM in words for _, words in terms.loans.values()):
        slip.days_note += f"; a loan instalment {_NO_ROOM}"
    for loan, _principal, _interest in dues:
        if row := differences.take_back_of(db, tenant_id, loan.id):
            slip.days_note += f"; taken back for {row.period_start:%B %Y}"
    if not used.loans and _loans_due(db, tenant_id, employee_ref, run):
        slip.days_note += (
            "; a loan instalment is due: no component of the pay structure takes it"
        )
    db.add(slip)
    db.flush()
    for one in earlier:
        db.add(differences.kept(tenant_id, slip.id, one))
    for other in not_followed:
        slip.days_note += (
            f"; difference for {other.period_start:%B %Y} not paid: {other.why}"
        )
    db.add(
        PayslipTerms(
            tenant_id=tenant_id, payslip_id=slip.id, worked_with=worked.kept(terms)
        )
    )
    if figures is not None and figures.status == "confirmed":
        figures.payslip_id = slip.id
    for loan in claims:
        loan.corrected_payslip_id = slip.id
    for loan, principal, interest in dues:
        db.add(
            LoanDue(
                tenant_id=tenant_id,
                loan_id=loan.id,
                payslip_id=slip.id,
                principal=principal,
                interest=interest,
            )
        )
    db.flush()
    return slip


@dataclass(frozen=True, slots=True)
class Proposed:
    run_id: UUID
    made: int
    #: ``(employee_ref, why)`` of everybody who got none.
    refused: tuple[tuple[str, str], ...]


def unfilled(
    db: Session,
    tenant_id: UUID,
    refs: list[str],
    first: date,
    last: date,
) -> list[str]:
    """What the rates of these people's structures lack on the last day, each
    said once. A run is not started while a table it needs is empty."""
    codes = set(
        db.scalars(
            select(PayStructureRule.component_code)
            .join(
                EmployeePayAssignment,
                (EmployeePayAssignment.tenant_id == PayStructureRule.tenant_id)
                & (EmployeePayAssignment.revision_id == PayStructureRule.revision_id),
            )
            .where(
                PayStructureRule.tenant_id == tenant_id,
                EmployeePayAssignment.status == "active",
                EmployeePayAssignment.employee_ref.in_(refs),
                EmployeePayAssignment.effective_from <= last,
                (EmployeePayAssignment.effective_to.is_(None))
                | (EmployeePayAssignment.effective_to >= first),
            )
        )
    )
    wanted = db.scalars(
        select(ComponentSource.rate_code).where(
            ComponentSource.tenant_id == tenant_id,
            ComponentSource.source == Source.RATE,
            ComponentSource.component_code.in_(codes),
            (ComponentSource.ended_on.is_(None)) | (ComponentSource.ended_on > last),
        )
    )
    missing = []
    for code in sorted({code or "" for code in wanted}):
        try:
            rate = rate_on(db, tenant_id, code, last)
            if rate.method == "bands":
                _bands(db, rate)
                _reliefs(db, rate)
            elif rate.percent is None:
                raise Refused(f"Rate {rate.code} has no percent.")
        except Refused as exc:
            missing.append(str(exc))
    return missing


def propose_run(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    run_ref: str,
    period_start: date,
    period_end: date,
    currency: Currency,
    only: tuple[str, ...] = (),
    corrects: dict[str, tuple[UUID, str]] | None = None,
    final_day: date | None = None,
    keep_when_missing: bool = False,
) -> Proposed:
    """A draft run with a payslip for everybody assigned in the period. Whoever
    can't be worked out is named with the reason and gets none: nothing is
    guessed and nothing is left out in silence."""
    if final_day is not None and len(only) != 1:
        raise Refused("Final pay is one run for one person.")
    run = service.create_payroll_run(
        db,
        tenant_id=tenant_id,
        run_ref=run_ref,
        period_start=period_start,
        period_end=period_end,
        currency=currency,
        created_by_id=actor,
        created_at=_now(),
    )
    refs = sorted(
        set(
            db.scalars(
                select(EmployeePayAssignment.employee_ref).where(
                    EmployeePayAssignment.tenant_id == tenant_id,
                    EmployeePayAssignment.status == "active",
                    EmployeePayAssignment.effective_from <= period_end,
                    (EmployeePayAssignment.effective_to.is_(None))
                    | (EmployeePayAssignment.effective_to >= period_start),
                )
            )
        )
    )
    if only:
        refs = [ref for ref in refs if ref in only]
    if missing := unfilled(db, tenant_id, refs, period_start, period_end):
        if not keep_when_missing:
            raise Refused("Nothing was proposed. " + " ".join(missing))
        # drafted by itself: the run is there and says what it waits for
        why = " ".join(missing)
        run.left_out = [[ref, why] for ref in refs] or None
        _record(db, tenant_id, actor, AUDIT_PROPOSED, "payroll_run", run.id)
        return Proposed(run.id, 0, tuple((ref, why) for ref in refs))
    draft_take_backs(db, tenant_id=tenant_id, actor=actor, only=only)
    made, refused = 0, []
    for ref in refs:
        corrects_id, reason = (corrects or {}).get(ref, (None, ""))
        try:
            with db.begin_nested():
                propose_payslip(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    employee_ref=ref,
                    corrects_id=corrects_id,
                    reason=reason,
                    final_day=final_day,
                )
            made += 1
        except _REFUSALS as exc:
            refused.append((ref, str(exc)))
    run.left_out = [list(pair) for pair in refused] or None
    _record(db, tenant_id, actor, AUDIT_PROPOSED, "payroll_run", run.id)
    return Proposed(run.id, made, tuple(refused))


def propose_correction(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    run_ref: str,
    period_start: date,
    period_end: date,
    currency: Currency,
    payslip_id: UUID,
    reason: str,
) -> Proposed:
    """A run for one person: the named correction of a payslip taken back."""
    slip = db.scalar(
        select(Payslip).where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
    )
    if slip is None:
        raise Refused("The payslip is not there.")
    return propose_run(
        db,
        tenant_id=tenant_id,
        actor=actor,
        run_ref=run_ref,
        period_start=period_start,
        period_end=period_end,
        currency=currency,
        only=(slip.employee_ref,),
        corrects={slip.employee_ref: (slip.id, reason)},
    )


def cancel_run(
    db: Session, *, tenant_id: UUID, actor: UUID, run_id: UUID, reason: str
) -> None:
    """A run not yet final."""
    service.cancel_payroll_run(
        db,
        tenant_id=tenant_id,
        run_id=run_id,
        cancelled_by_id=actor,
        reason=reason,
        cancelled_at=_now(),
    )


def run_of_mine(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    """Runs somebody else approves: `approve` refuses one that pays the person."""
    if not resolve(db, SECOND_PERSON, tenant_id=tenant_id):
        return false()
    return (
        select(PayrollCalculation.id)
        .where(
            PayrollCalculation.tenant_id == tenant_id,
            PayrollCalculation.run_id == PayrollRun.id,
            PayrollCalculation.employee_ref == str(person_id),
        )
        .exists()
    )


def loan_of_mine(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    """Loans somebody else approves, as `approve_loan` refuses them."""
    if not resolve(db, SECOND_PERSON, tenant_id=tenant_id):
        return false()
    return (Loan.employee_ref == str(person_id)) | (Loan.made_by == person_id)


# ── approving and posting ───────────────────────────────────────────────────


def check_run(db: Session, *, tenant_id: UUID, actor: UUID, run_id: UUID) -> None:
    """Somebody looked the draft over. A run that nobody made needs this beside
    the approval where two people are asked for."""
    run = db.scalar(
        select(PayrollRun)
        .where(PayrollRun.tenant_id == tenant_id, PayrollRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or run.status != "draft":
        raise Refused("Only a draft run is checked.")
    run.checked_by_id, run.checked_at = actor, _now()
    db.flush()
    _record(db, tenant_id, actor, AUDIT_CHECKED, "payroll_run", run_id)


def check_has_a_use(created_by_id: UUID) -> str:
    return "" if created_by_id == NOBODY else "Only a run nobody made is checked."


def _two_looked(db: Session, tenant_id: UUID, run_id: UUID, actor: UUID) -> None:
    run = db.scalar(
        select(PayrollRun).where(
            PayrollRun.tenant_id == tenant_id, PayrollRun.id == run_id
        )
    )
    if run is None or run.created_by_id != NOBODY:
        return
    if run.checked_by_id is None or run.checked_by_id == actor:
        raise Refused(
            "Nobody made this run: one person checks it and another approves it."
        )


def approve(db: Session, *, tenant_id: UUID, actor: UUID, run_id: UUID) -> None:
    second = bool(resolve(db, SECOND_PERSON, tenant_id=tenant_id))
    if second:
        _two_looked(db, tenant_id, run_id, actor)
    pays_me = db.scalar(
        select(PayrollCalculation.id)
        .where(
            PayrollCalculation.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
            PayrollCalculation.employee_ref == str(actor),
        )
        .limit(1)
    )
    if second and pays_me:
        raise Refused("This run pays you: somebody else approves it.")
    made_it = db.scalar(
        select(PayrollRun.id).where(
            PayrollRun.tenant_id == tenant_id,
            PayrollRun.id == run_id,
            PayrollRun.created_by_id == actor,
        )
    )
    service.approve_payroll_run(
        db,
        tenant_id=tenant_id,
        run_id=run_id,
        approved_by_id=actor,
        approved_at=_now(),
        separation_of_duties=second,
    )
    said = AUDIT_OWN_APPROVED if pays_me or made_it else AUDIT_APPROVED
    _record(db, tenant_id, actor, said, "payroll_run", run_id)


def _still_the_versions(db: Session, tenant_id: UUID, run_id: UUID) -> None:
    """A change made while the run was proposed, or since: each payslip is still
    worked out on the pay of its day."""
    run = db.scalar(
        select(PayrollRun).where(
            PayrollRun.tenant_id == tenant_id, PayrollRun.id == run_id
        )
    )
    if run is None:
        return  # the posting says so
    stale = []
    for calculation in db.scalars(
        select(PayrollCalculation).where(
            PayrollCalculation.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
        )
    ):
        try:
            assignment, _ = service._assignment_for_period(
                db, tenant_id, calculation.employee_ref, run
            )
        except service.PayrollNotFound:
            stale.append(calculation.employee_ref)
            continue
        if assignment.revision_id != calculation.revision_id:
            stale.append(calculation.employee_ref)
    if stale:
        raise Refused(
            f"Pay setup changed since this run was proposed, for {len(stale)} "
            "of its people: cancel it and propose again."
        )


def terms_of(db: Session, tenant_id: UUID, slip: Payslip) -> worked.Terms | None:
    """What a payslip was worked out with; None for one that kept nothing."""
    said = db.scalar(
        select(PayslipTerms.worked_with).where(
            PayslipTerms.tenant_id == tenant_id, PayslipTerms.payslip_id == slip.id
        )
    )
    return None if said is None else worked.read(said)


def not_as_paid(db: Session, tenant_id: UUID, slip: Payslip) -> str:
    """ "" when the payslip, worked out again from what it kept, is line by line
    what it paid; else why not. Writes nothing."""
    terms = terms_of(db, tenant_id, slip)
    if terms is None:
        return "The payslip did not keep what it was worked out with."
    calculation = db.get(PayrollCalculation, slip.calculation_id)
    run = db.get(PayrollRun, calculation.run_id)
    revision = service.revision_with_rules(db, tenant_id, calculation.revision_id)
    if revision is None:
        return "The pay structure of the payslip is not there."
    try:
        result = worked.again(
            revision,
            terms,
            currency_code=calculation.currency_code,
            minor_units=run.minor_units,
        )
    except service.PayrollRuleViolation as exc:
        return str(exc)
    paid = dict(
        db.execute(
            select(
                PayrollCalculationLine.component_id, PayrollCalculationLine.amount
            ).where(
                PayrollCalculationLine.tenant_id == tenant_id,
                PayrollCalculationLine.calculation_id == calculation.id,
            )
        ).all()
    )
    now = {rule.component_id: amount for rule, amount, _ in result.lines}
    differs = sorted(
        rule.component_code
        for rule, amount, _ in result.lines
        if paid.get(rule.component_id) != amount
    )
    if differs or set(paid) != set(now):
        return "Worked out again it differs: " + ", ".join(differs or ["its lines"])
    return ""


def days_now(db: Session, tenant_id: UUID, slip: Payslip) -> str:
    """ "" while the payslip's days are still the person's; else what they are
    now, in words. An ending moved or taken back and leave approved since show
    here."""
    try:
        days: PayDays = _one(DAYS_SOURCES, "A source of paid days").days(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
    except service.PayrollRuleViolation as exc:
        return str(exc)
    if slip.final_day is not None:
        said = [
            source.leaving(db, tenant_id, slip.employee_ref)
            for source in active_contributions(LEAVERS)
            if source.leaving is not None
        ]
        if said and slip.final_day not in said:
            last = next((day for day in said if day is not None), None)
            return f"the last day is now {last or 'not set'}"
    return "" if _same_days(slip.days_note or "", days.note) else days.note


#: What a payslip's words may say after the days. Never "; unpaid": that is part
#: of the days.
_AFTER_DAYS: Final = re.compile(
    r"; (absent |unused leave|a loan instalment |difference for |taken back for "
    r"|[0-9.]+ days of leave approved )"
)


def _same_days(said: str, now: str) -> bool:
    """The days part exactly: "employed 31" is not "employed 3", and unpaid
    leave taken back is a change."""
    rest = said.removeprefix(now)
    return said.startswith(now) and (not rest or bool(_AFTER_DAYS.match(rest)))


def _still_their_days(db: Session, tenant_id: UUID, run_id: UUID) -> None:
    for slip in db.scalars(
        select(Payslip)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ):
        if now := days_now(db, tenant_id, slip):
            raise Refused(
                f"Somebody's days changed since this run was worked out ({now}): "
                "cancel and propose again."
            )
        if not month_figures.counts(db, tenant_id, slip.employee_ref, slip.period_end):
            continue
        row = month_figures.confirmed(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
        terms = terms_of(db, tenant_id, slip)
        used = None if terms is None else terms.month
        if row is None and used is None:
            continue
        facts = month_figures.facts_now(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
        # A final pay on top of a posted payslip has no confirmed row of its
        # own: it is compared with what it was worked out on (D-740).
        if (row is not None and month_figures.changed(row, facts)) or (
            used is not None and month_figures.differs(used, facts)
        ):
            raise Refused(
                "Somebody's hours or absences changed since this run was worked "
                "out: cancel it, reopen and confirm their month, and propose again."
            )


def post(db: Session, *, tenant_id: UUID, actor: UUID, run_id: UUID) -> None:
    """Approved to posted: what is owed is written, loan instalments are booked
    from the amounts on the payslips, and each net pay becomes one part."""
    _still_the_versions(db, tenant_id, run_id)
    _still_their_days(db, tenant_id, run_id)
    if active_contributions(DAYS_SOURCES) and (
        why := differences.too_much(
            db, tenant_id, run_id, _one(DAYS_SOURCES, "A source of paid days")
        )
    ):
        raise Refused(why)
    service.finalize_payroll_run(
        db,
        tenant_id=tenant_id,
        run_id=run_id,
        finalized_by_id=actor,
        finalized_at=_now(),
    )
    for made in db.scalars(
        select(Payslip)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ):
        made.released = "yes"
    db.flush()
    # before the loans: the one order rows are locked in
    month_figures.mark_used(db, tenant_id, run_id)
    rows = db.execute(
        select(LoanDue)
        .join(Payslip, Payslip.id == LoanDue.payslip_id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(LoanDue.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ).scalars()
    for due in rows:
        loan = _loan(db, tenant_id, due.loan_id)
        if loan.status != "paid_out" or due.principal > owed(db, loan):
            raise Refused(
                "A loan changed since the run was proposed: cancel and propose again."
            )
        row = LoanRepayment(
            tenant_id=tenant_id,
            loan_id=loan.id,
            payslip_id=due.payslip_id,
            principal=due.principal,
            interest=due.interest,
            reference="payslip",
            recorded_by=actor,
            recorded_at=_now(),
        )
        db.add(row)
        db.flush()
        slip = db.get(Payslip, due.payslip_id)
        books.repaid(
            db,
            loan,
            row,
            into=books.withheld_on(db, slip, due.principal + due.interest),
            day=slip.period_end,
            actor=actor,
        )
    paid_out = db.execute(
        select(Payslip)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(
            Payslip.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
            Payslip.leave_days > 0,
        )
    ).scalars()
    for slip in paid_out:
        _one(FINAL_LEAVE, "A source of unused leave").paid(
            db, tenant_id, actor, slip.employee_ref, slip.id, slip.leave_days
        )
    for slip in db.scalars(
        select(Payslip)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(
            Payslip.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
            Payslip.encashed_days > 0,
        )
    ):
        _one(LEAVE_ENCASHED, "A source of leave approved to be paid").paid(
            db, tenant_id, actor, slip.employee_ref, slip.id, slip.encashed_days
        )
    nets = db.scalars(
        select(PayrollLiability).where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.run_id == run_id,
            PayrollLiability.liability_key == "employee-net-pay",
            PayrollLiability.amount > 0,
        )
    )
    for net in nets:
        db.add(
            PayPart(
                tenant_id=tenant_id,
                liability_id=net.id,
                amount=net.amount,
                made_at=_now(),
            )
        )
    db.flush()
    _tell_ready(db, tenant_id, run_id)
    _record(db, tenant_id, actor, AUDIT_POSTED, "payroll_run", run_id)


# ── paying ──────────────────────────────────────────────────────────────────


def _part(
    db: Session, tenant_id: UUID, part_id: UUID
) -> tuple[PayPart, PayrollLiability, Payslip]:
    """Locked, with the payslip it is part of."""
    part = db.scalar(
        select(PayPart)
        .where(PayPart.tenant_id == tenant_id, PayPart.id == part_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if part is None:
        raise Refused("That payment is not there.")
    liability = db.scalar(
        select(PayrollLiability)
        .where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.id == part.liability_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    slip = db.scalar(
        select(Payslip)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.calculation_id == liability.calculation_id,
        )
        .execution_options(populate_existing=True)
    )
    if slip is None or slip.reversed_at is not None:
        raise Refused("The payslip was reversed.")
    return part, liability, slip


def _standing(db: Session, tenant_id: UUID, part_id: UUID) -> str | None:
    guard = _guard()
    return None if guard is None else guard.standing(db, tenant_id, SALARY, part_id)


def split_part(
    db: Session, *, tenant_id: UUID, actor: UUID, part_id: UUID, amount: Decimal
) -> PayPart:
    """Pay in parts: take ``amount`` off an unpaid part into a part of its own."""
    part, liability, _ = _part(db, tenant_id, part_id)
    if part.settlement_id is not None or _standing(db, tenant_id, part.id):
        raise Refused("That part is paid or on its way.")
    if (
        not amount.is_finite()
        or amount != _round(amount, liability.minor_units)
        or not 0 < amount < part.amount
    ):
        raise Refused("Say an amount less than the part.")
    part.amount -= amount
    made = PayPart(
        tenant_id=tenant_id,
        liability_id=part.liability_id,
        amount=amount,
        made_at=_now(),
    )
    db.add(made)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_PAID, "pay_part", made.id)
    return made


def settle_part(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    part_id: UUID,
    reference: str,
    payment_id: UUID | None = None,
) -> PayrollLiability:
    """Write that this part was paid. The bank file and payment by hand both come
    here; which of them holds the part is the guard's to keep."""
    part, liability, _ = _part(db, tenant_id, part_id)
    if part.settlement_id is not None:
        raise Refused("That part is already paid.")
    row = service.record_liability_settlement(
        db,
        tenant_id=tenant_id,
        liability_id=liability.id,
        amount=Money(
            part.amount, Currency(liability.currency_code, liability.minor_units)
        ),
        # A part paid, sent back and paid again is a new settlement.
        settlement_ref=f"part:{part.id}:{uuid4().hex[:12]}",
        evidence_ref=reference,
        recorded_by_id=actor,
        recorded_at=_now(),
        payment_id=payment_id,
    )
    part.settlement_id = row.id
    db.flush()
    _record(db, tenant_id, actor, AUDIT_PAID, "pay_part", part.id)
    return liability


def take_back(ctx: Any, part_id: UUID, reason: str, day: date | None = None) -> None:
    """The bank sent it back, or it was noted by mistake: owed again. A part
    paid with an entry comes back on ``day`` with an entry of its own."""
    # read without a lock first: a payment's command locks the payment before
    # the part, as every other road does
    held = ctx.db.get(PayPart, part_id)
    if held is None or held.tenant_id != ctx.tenant_id:
        raise Refused("That payment is not there.")
    if held.settlement_id is None or not reason.strip():
        raise Refused("A paid part is taken back, with a reason.")
    settlement = ctx.db.get(PayrollLiabilitySettlement, held.settlement_id)
    if settlement is None:
        raise Refused("That payment is not there.")
    if settlement.payment_id is not None and day is None:
        raise Refused("Say the day it came back.")
    from dotmac_payroll import settlement_books

    if settlement.payment_id is None and day is not None:
        # no entry to date: the typed day is kept with the reason
        reason = f"{reason.strip()} (came back on {day.isoformat()})"
    key = f"back:{settlement.id}"
    settlement_books.part_returned(
        ctx,
        settlement.id,
        day or company_day(ctx.db, ctx.tenant_id, _now()),
        reason,
        key,
    )


def take_back_unbooked(
    ctx: Any, press: Any, settlement_id: UUID, reason: str
) -> PayrollSettlementReversal:
    """A part noted paid before payments were records: no entry to reverse.
    Only inside the command of a part coming back."""
    part_id = ctx.db.scalar(
        select(PayPart.id).where(
            PayPart.tenant_id == ctx.tenant_id,
            PayPart.settlement_id == settlement_id,
        )
    )
    if part_id is None:
        raise Refused("That part was taken back already.")
    part, liability, slip = _part(ctx.db, ctx.tenant_id, part_id)
    claimed = claimed_back(ctx.db, ctx.tenant_id, slip.id)
    if claimed > paid_amount(ctx.db, ctx.tenant_id, liability.id) - part.amount:
        raise Refused("This money is already being taken back from the person.")
    guard = _guard()
    if guard is not None:
        today = company_day(ctx.db, ctx.tenant_id, ctx.now)
        press.after.append(
            partial(guard.release, ctx, SALARY, part_id, TAKEN_BACK, today)
        )
    reversal = service.reverse_liability_settlement(
        ctx.db,
        tenant_id=ctx.tenant_id,
        settlement_id=settlement_id,
        return_ref=f"back:{settlement_id}",
        reason=reason,
        reversed_by_id=UUID(ctx.actor_id),
        reversed_at=_now(),
        one_part=True,
    )
    part.settlement_id = None
    ctx.db.flush()
    _record(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), AUDIT_PAID, "pay_part", part.id)
    return reversal


# ── taking back one payslip ─────────────────────────────────────────────────


def reverse_payslip(
    db: Session, *, tenant_id: UUID, actor: UUID, payslip_id: UUID, reason: str
) -> None:
    """One posted payslip, once, leaving the others alone: what it owes becomes
    zero and its loan instalments are given back. Refused while any of its money
    is paid or on its way; then nothing is written."""
    if not reason.strip():
        raise Refused("Say why.")
    slip = db.scalar(
        select(Payslip)
        .where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if slip is None:
        raise Refused("The payslip is not there.")
    if slip.reversed_at is not None:
        raise Refused("This payslip is already reversed.")
    if differences.paid_by_hand(db, tenant_id, slip.employee_ref, slip.period_start):
        raise Refused(
            "A payment by hand is noted for this month, and a payslip made again "
            "pays that money again. To pay salary the bank sent back, don't make "
            "the payslip again: use Take back on that payment and pay it again. "
            "If the payslip must be made again for another reason, take the note "
            "back with Take back paid by hand, and reverse the journal entry and "
            "returns made for it. If the person kept the money, use Pay in parts "
            "on the new payslip and mark what they received as Paid by hand; "
            "record tax and pension already sent as paid, not to be sent again."
        )
    calculation = db.get(PayrollCalculation, slip.calculation_id)
    run = db.get(PayrollRun, calculation.run_id)
    if run.status != "finalized":
        raise Refused("A run not yet posted is cancelled instead.")
    if claimed_back(db, tenant_id, slip.id):
        raise Refused("Money of this payslip is being taken back from the person.")
    if slip.final_day is None and any(
        other.reversed_at is None and other.final_day is not None
        for other in overlapping(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
    ):
        # The final pay was worked out on top of this one.
        raise Refused("Take back the final pay first.")
    if any(
        row.payslip_id != slip.id
        for row in differences.over(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
    ):
        raise Refused(
            "A later payslip paid a difference of this one: take that one back first."
        )
    # payments before what is owed: the one order (`settlement_books`)
    from dotmac_payroll import settlement_books

    settlement_books.lock_payments_of(db, tenant_id, slip.calculation_id)
    liabilities = db.scalars(
        select(PayrollLiability)
        .where(
            PayrollLiability.tenant_id == tenant_id,
            PayrollLiability.calculation_id == slip.calculation_id,
            PayrollLiability.settlement_mode != "internal_recovery",
        )
        .order_by(PayrollLiability.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for liability in liabilities:
        if liability.amount_settled:
            settlement_books.free_statutory(
                db, tenant_id, liability.id, actor, company_day(db, tenant_id, _now())
            )
    parts = db.scalars(
        select(PayPart).where(
            PayPart.tenant_id == tenant_id,
            PayPart.liability_id.in_([row.id for row in liabilities]),
        )
    ).all()
    if any(_standing(db, tenant_id, part.id) for part in parts):
        raise Refused("A payment of this payslip is in a bank file.")
    for liability in liabilities:
        amount = service.effective_liability_amount(liability)
        if not amount:
            continue
        service.adjust_liability(
            db,
            tenant_id=tenant_id,
            liability_id=liability.id,
            amount=Money(
                -amount, Currency(liability.currency_code, liability.minor_units)
            ),
            adjustment_ref=f"reverse:{slip.id}",
            reason=reason,
            evidence_ref=f"payslip:{slip.id}",
            offset_account_ref=f"reversal:{slip.id}",
            adjusted_by_id=actor,
            adjusted_at=_now(),
        )
    month_figures.release(db, tenant_id, slip.id)
    taken = db.scalars(
        select(LoanRepayment).where(
            LoanRepayment.tenant_id == tenant_id,
            LoanRepayment.payslip_id == slip.id,
            LoanRepayment.reverses_id.is_(None),
        )
    ).all()
    for row in taken:
        db.add(
            LoanRepayment(
                tenant_id=tenant_id,
                loan_id=row.loan_id,
                payslip_id=slip.id,
                reverses_id=row.id,
                principal=-row.principal,
                interest=-row.interest,
                reference="payslip reversed",
                recorded_by=actor,
                recorded_at=_now(),
            )
        )
        books.take_back_repayment(
            db,
            _loan(db, tenant_id, row.loan_id),
            row.id,
            actor=actor,
        )
    books.payslip_taken_back(db, slip, actor=actor)
    if slip.leave_days:
        _one(FINAL_LEAVE, "A source of unused leave").returned(
            db, tenant_id, actor, slip.employee_ref, slip.id
        )
    if slip.encashed_days:
        _one(LEAVE_ENCASHED, "A source of leave approved to be paid").returned(
            db, tenant_id, actor, slip.employee_ref, slip.id
        )
    slip.reversed_at, slip.reversed_by = _now(), actor
    slip.status = "reversed"
    slip.reversal_reason = reason.strip()[:400]
    db.flush()
    _record(db, tenant_id, actor, AUDIT_REVERSED, "payslip", slip.id)


def paid_amount(db: Session, tenant_id: UUID, liability_id: UUID) -> Decimal:
    """What really left and did not come back."""
    rows = db.execute(
        select(PayrollLiabilitySettlement.amount)
        .outerjoin(
            PayrollSettlementReversal,
            PayrollSettlementReversal.settlement_id == PayrollLiabilitySettlement.id,
        )
        .where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.liability_id == liability_id,
            PayrollSettlementReversal.id.is_(None),
        )
    ).scalars()
    return sum(rows, Decimal(0))
