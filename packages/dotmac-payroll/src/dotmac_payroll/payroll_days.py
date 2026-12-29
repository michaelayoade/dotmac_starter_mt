"""Composed beside the staff directory and payroll: which days of a period are
paid, from the employment periods, approved unpaid leave and suspensions without
pay. Every payslip is worked out through here, so no road can leave those out.
It also gives payroll what only the staff records know: who has left, the
numbers a statutory file names, and the person's payslips on "My work"."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import fields
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, DomainError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Currency
from dotmac_kernel.notice_road import (
    NOTICE_DECLARATIONS_POINT,
    NoticeDeclaration,
    raise_notice,
)
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve
from dotmac_people import (
    DETAILS_MISSING,
    FINAL_PAY_ROADS,
    HOURLY_WORK,
    LEAVER_DUES,
    MY_LISTS,
    PAID_ROADS,
    PAYROLL_HAS_SOMETHING,
    DetailsMissing,
    FinalPayRoad,
    HourlyWork,
    LeaverDues,
    MyList,
    PaidRoad,
    PeopleError,
    StaffLeaveOwed,
    StaffMonthFacts,
    StaffPaidDays,
    payroll_facts,
    private_address_of,
    staff_of,
    staff_record,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import (
    Due,
    NotFollowed,
    months_back,
    outstanding,
    paid_months,
    pay,
)
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayrollCalculation,
    PayrollLiability,
    PayrollRun,
    PayStructure,
    PayStructureRevision,
)
from dotmac_payroll.pay import posted_periods
from dotmac_payroll.ports import (
    DAYS_SOURCES,
    FINAL_LEAVE,
    LEAVE_ENCASHED,
    LEAVERS,
    PERSON_NUMBERS,
    DaysSource,
    FinalLeave,
    LeaveEncashed,
    LeaveOwed,
    Leavers,
    MonthFacts,
    PayDays,
    PersonNumbers,
)
from dotmac_payroll.records import PayAccount, PayPart, Payslip
from dotmac_payroll.service import PayrollRuleViolation
from dotmac_payroll.settings import DIFFERENCE_MONTHS, WORKING_DAYS_PAY

_LOG = logging.getLogger(__name__)


def _staff(db: Session, tenant_id: UUID, employee_ref: str) -> Any:
    try:
        return staff_of(db, tenant_id, UUID(employee_ref))
    except ValueError:
        return None


_SHAPES: Final = (
    (StaffPaidDays, PayDays),
    (StaffMonthFacts, MonthFacts),
    (StaffLeaveOwed, LeaveOwed),
)


def _people(call: Callable[..., Any], *args: Any, **said: Any) -> Any:
    """People's answer and refusal as payroll's own, field by field."""
    try:
        found = call(*args, **said)
    except PeopleError as refused:
        raise PayrollRuleViolation(str(refused)) from None
    for theirs, ours in _SHAPES:
        if isinstance(found, theirs):
            return ours(**{f.name: getattr(found, f.name) for f in fields(theirs)})
    return found


def _working(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, WORKING_DAYS_PAY, tenant_id=tenant_id))


def paid_days(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> PayDays:
    return _people(
        payroll_facts.paid_days,
        db,
        tenant_id,
        employee_ref,
        first,
        last,
        working=_working(db, tenant_id),
    )


def month_facts(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> MonthFacts:
    return _people(
        payroll_facts.month_facts,
        db,
        tenant_id,
        employee_ref,
        first,
        last,
        working_days_pay=_working(db, tenant_id),
    )


def leave_owed(*asked: Any) -> LeaveOwed:
    return _people(payroll_facts.leave_owed, *asked)


def encash_owed(*asked: Any) -> LeaveOwed:
    return _people(payroll_facts.encash_owed, *asked)


def leave_paid(*said: Any) -> None:
    _people(payroll_facts.leave_paid, *said)


def leave_returned(*said: Any) -> None:
    _people(payroll_facts.leave_returned, *said)


def encash_paid(*said: Any) -> None:
    _people(payroll_facts.encash_paid, *said)


def encash_returned(*said: Any) -> None:
    _people(payroll_facts.encash_returned, *said)


def payable(db: Session, tenant_id: UUID) -> set[UUID]:
    """Staff, also who starts later; who left, until their final pay is posted
    and nothing of their pay is unpaid."""
    today = company_day(db, tenant_id, datetime.now(UTC))
    staff = payroll_facts.last_days(db, tenant_id)
    posted = (
        select(Payslip.employee_ref)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
    )
    final = set(db.scalars(posted.where(Payslip.final_day.is_not(None))))
    unpaid = set(
        db.scalars(
            posted.join(
                PayrollLiability,
                PayrollLiability.calculation_id == PayrollCalculation.id,
            )
            .join(PayPart, PayPart.liability_id == PayrollLiability.id)
            .where(PayPart.settlement_id.is_(None))
        )
    )
    found = set()
    for party, last, ended in staff:
        if last is None:
            owed = not ended
        else:
            owed = last >= today or str(party) not in final
        if owed or str(party) in unpaid:
            found.add(party)
    return found


#: "My payslips" of the person's own records, beside the staff work pages.
_MY_PAYSLIPS: Final = "my/records/payroll.payslip"


def _my_payslips(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    return [
        (f"{first} to {last}", _MY_PAYSLIPS)
        for first, last in posted_periods(db, tenant_id, str(person), most=6)
    ]


def final_pay(db: Session, tenant_id: UUID, actor: UUID, employee_id: UUID) -> None:
    """One run for one person, for the month of the last day. An ordinary run:
    approved, posted, paid and reversed like any other."""
    employee = staff_record(db, employee_id)
    if employee is None or employee.tenant_id != tenant_id:
        raise ConflictError("The person is not on the staff.", code="blocked")
    last = employee.date_of_leaving
    if last is None:
        raise ConflictError("End the employment first.", code="blocked")
    ref = str(employee.party_id)
    first = last.replace(day=1)
    until = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    structure = db.execute(
        select(PayStructure.currency_code, PayStructure.minor_units)
        .join(
            PayStructureRevision, PayStructureRevision.structure_id == PayStructure.id
        )
        .join(
            EmployeePayAssignment,
            EmployeePayAssignment.revision_id == PayStructureRevision.id,
        )
        .where(
            EmployeePayAssignment.tenant_id == tenant_id,
            EmployeePayAssignment.employee_ref == ref,
            EmployeePayAssignment.status == "active",
            EmployeePayAssignment.effective_from <= until,
            (EmployeePayAssignment.effective_to.is_(None))
            | (EmployeePayAssignment.effective_to >= first),
        )
        .order_by(EmployeePayAssignment.effective_from.desc())
        .limit(1)
    ).first()
    if structure is None:
        raise ConflictError("This person has no pay structure.", code="blocked")
    reversed_slips = [
        slip
        for slip in pay.overlapping(db, tenant_id, ref, first, until)
        if slip.reversed_at is not None
    ]
    corrects = {ref: (reversed_slips[-1].id, "Final pay")} if reversed_slips else None
    try:
        with db.begin_nested():
            made = pay.propose_run(
                db,
                tenant_id=tenant_id,
                actor=actor,
                run_ref=f"final-{last}-{uuid4().hex[:6]}",
                period_start=first,
                period_end=until,
                currency=Currency(structure.currency_code, structure.minor_units),
                only=(ref,),
                corrects=corrects,
                final_day=last,
            )
            if not made.made:
                why = " ".join(reason for _, reason in made.refused)
                raise PayrollRuleViolation(why or "This person is not in pay.")
    except PayrollRuleViolation as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def _their_payslips(db: Session, tenant_id: UUID, ref: str) -> list[Any]:
    """``(payslip, run)`` of the latest months: an ending reaches no further."""
    return list(
        db.execute(
            select(Payslip, PayrollRun)
            .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                Payslip.tenant_id == tenant_id,
                Payslip.employee_ref == ref,
                Payslip.reversed_at.is_(None),
                PayrollRun.status != "cancelled",
            )
            .order_by(Payslip.period_end.desc())
            .limit(3)
        ).all()
    )


def stale_pay(db: Session, tenant_id: UUID, person: UUID) -> list[str]:
    said = []
    for slip, run in _their_payslips(db, tenant_id, str(person)):
        now = pay.days_now(db, tenant_id, slip)
        if not now:
            continue
        month = f"{slip.period_start:%B %Y}"
        if run.status != "finalized":
            said.append(f"Pay of {month} is waiting on other days ({now})")
        else:
            said.append(
                f"Pay of {month} is posted. It was worked out on: {slip.days_note}. "
                f"Now: {now}. Reverse that payslip and make it again for the "
                "difference."
            )
    return said


def remake_final_pay(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A final pay not posted whose last day has moved is cancelled and made
    again; taken back, it is only cancelled. A run of one person only."""
    runs = db.scalars(
        select(PayrollRun.id)
        .join(PayrollCalculation, PayrollCalculation.run_id == PayrollRun.id)
        .join(Payslip, Payslip.calculation_id == PayrollCalculation.id)
        .where(
            PayrollRun.tenant_id == tenant_id,
            PayrollRun.status.in_(("draft", "approved")),
            Payslip.final_day.is_not(None),
        )
    ).all()
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    for run_id in set(runs):
        slips = db.scalars(
            select(Payslip)
            .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
            .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
        ).all()
        if len(slips) != 1:
            continue
        slip = slips[0]
        employee = staff_of(db, tenant_id, UUID(slip.employee_ref))
        if employee is None or employee.date_of_leaving == slip.final_day:
            continue
        run = db.get(PayrollRun, run_id)
        try:
            with db.begin_nested():
                carry_out(
                    ctx,
                    PayrollRun,
                    "cancel",
                    run_id,
                    key=Key("job", f"ending-moved:{run_id}"),
                    reason="Their last day changed",
                )
                if employee.date_of_leaving is not None:
                    final_pay(db, tenant_id, run.created_by_id, employee.id)
        except DomainError as refused:
            _LOG.warning("final pay %s not made again: %s", run_id, refused)


_RUNS: Final = "payroll.run.read"
_LOAN_READ: Final = "payroll.loan.read"
_ACCOUNTS: Final = "payroll.pay_account.read"


def stale_shown(ctx: ListContext, person: UUID) -> list[str]:
    """Pay worked out on other days says days of pay: without the right to
    the pay runs, only that payroll has something."""
    said = stale_pay(ctx.db, ctx.tenant_id, person)
    if said and not ctx.can(_RUNS):
        return [PAYROLL_HAS_SOMETHING]
    return said


def owing(ctx: ListContext, person: UUID) -> list[str]:
    stale = stale_pay(ctx.db, ctx.tenant_id, person)
    loans = pay.open_loans(ctx.db, ctx.tenant_id, str(person))
    said = list(stale) if ctx.can(_RUNS) else []
    if ctx.can(_LOAN_READ):
        said += [
            f"Loan: {loan.currency_code} {left:,.2f} still owed" for loan, left in loans
        ]
    if (stale and not ctx.can(_RUNS)) or (loans and not ctx.can(_LOAN_READ)):
        said.append(PAYROLL_HAS_SOMETHING)
    return said


def _has_left(db: Session, tenant_id: UUID, person: UUID) -> bool:
    employee = _staff(db, tenant_id, str(person))
    last = None if employee is None else employee.date_of_leaving
    return last is not None and last < company_day(db, tenant_id, datetime.now(UTC))


def owed_to(db: Session, tenant_id: UUID, person: UUID) -> list[str]:
    """For the staff record of somebody who has left."""
    owed = pay.owed_after_leaving(db, tenant_id, only=str(person))
    if not owed:
        return []
    told = (
        "A message goes to their private address."
        if private_address_of(db, tenant_id, person)
        else "Not told: no private address they confirmed."
    )
    return [
        f"{one.period_start:%B %Y}: {one.currency_code} {one.amount:,.2f} more is "
        "due than was paid. "
        + (
            "Make final pay again. "
            if one.by_run
            else "No run pays it: pay it by hand, then say so on that payslip. "
            + pay.BOOKS_NOTHING
            + " "
        )
        + told
        for one in owed
    ]


_OWED_SAID: Final = (
    "{month} was paid already, and your days or hours of that month changed "
    "after you left: more is due to you than was paid. The pay office pays it. "
    "If it does not reach you, ask them.\n"
)


def tell_owed(db: Session, tenant_id: UUID, now: datetime, only: str = "") -> None:
    """By e-mail to the private address they confirmed, as their final papers
    go: they sign in nowhere. Once for each month and what is due; no amount."""
    for one in pay.owed_after_leaving(db, tenant_id, only=only):
        address = private_address_of(db, tenant_id, UUID(one.employee_ref))
        if not address:
            continue  # said on the staff record; tried again on the next round
        said = f"{one.employee_ref}|{one.period_start}|{one.amount}|{one.part_due}"
        month = f"{one.period_start:%B %Y}"
        create_dispatch(
            db,
            tenant_id,
            idempotency_key=f"owed-left:{sha256(said.encode()).hexdigest()[:40]}",
            on_conflict="return_existing",
            channel="email",
            category="payroll",
            address=address,
            subject=f"Your pay of {month}",
            text=_OWED_SAID.format(month=month),
            template_provenance="people:payroll_days",
        )


DIFFERENCE_NEXT: Final = NoticeDeclaration(
    code="payroll_people.difference_next_pay",
    label="A month already paid changed: the difference comes with the next pay",
    variables=("month",),
    audiences=("person",),
    outside=(),
    channels=("email", "screen"),
    own_money=True,
    sample={"month": "November 2026"},
)
DIFFERENCE_LOOKED_AT: Final = NoticeDeclaration(
    code="payroll_people.difference_looked_at",
    label="A month already paid changed: the pay office looks at it",
    variables=("month",),
    audiences=("person",),
    outside=(),
    channels=("email", "screen"),
    own_money=True,
    sample={"month": "November 2026"},
)
_NEXT: Final = (
    "{month} was paid already. Your days or hours of that month changed; the "
    "difference comes with your next pay."
)
_LOOKED: Final = (
    "{month} was paid already. Your days or hours of that month changed; the "
    "pay office looks at what this changes."
)
_NOTICES: Final = (DIFFERENCE_NEXT, DIFFERENCE_LOOKED_AT)
_TEXTS: Final = tuple(
    MessageText(notice.code, "Your pay of {month}", body, channel=channel)
    for notice, body in ((DIFFERENCE_NEXT, _NEXT), (DIFFERENCE_LOOKED_AT, _LOOKED))
    for channel in notice.channels
)


def _changed_months(
    db: Session, tenant_id: UUID, person: UUID, first: date, last: date
) -> list[tuple[date, date, bool]]:
    """``(first, last, comes with the next pay)`` of paid periods whose pay the
    days as they are now would change."""
    ref = str(person)
    out = []
    limit = resolve(db, DIFFERENCE_MONTHS, tenant_id=tenant_id)
    source = DaysSource(
        "people", paid_days, month=month_facts, changes=payroll_facts.pay_changes
    )
    for start, end in paid_months(db, tenant_id, ref, first, last):
        try:
            found = outstanding(db, tenant_id, ref, start, end, source)
        except PayrollRuleViolation as exc:
            found = NotFollowed(start, str(exc))
        if found is None:
            continue
        in_time = (
            months_back(start, company_day(db, tenant_id, datetime.now(UTC))) <= limit
        )
        out.append((start, end, isinstance(found, Due) and in_time))
    return out


def paid_words(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    first: date,
    last: date,
    decided: bool,
) -> str:
    """For whoever decides, without an amount."""
    if not decided:
        months = paid_months(db, tenant_id, str(person), first, last)
        return " ".join(
            f"{start:%B %Y} was paid already: a change of its pay is not in that "
            "payslip."
            for start, _ in months
        )
    if _has_left(db, tenant_id, person):
        return " ".join(
            f"{start:%B %Y} was paid already; they have left: payroll looks at "
            "what is due to them."
            for start, _, _ in _changed_months(db, tenant_id, person, first, last)
        )
    return " ".join(
        f"{start:%B %Y} was paid already; "
        + (
            "the difference comes with the next pay."
            if comes
            else "payroll looks at the difference."
        )
        for start, _, comes in _changed_months(db, tenant_id, person, first, last)
    )


def paid_tell(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    first: date,
    last: date,
    key: str,
    now: datetime,
) -> None:
    if _has_left(db, tenant_id, person):
        # no next pay, and no screen: what is due goes to their private address
        tell_owed(db, tenant_id, now, only=str(person))
        return
    for start, _, comes in _changed_months(db, tenant_id, person, first, last):
        notice = DIFFERENCE_NEXT if comes else DIFFERENCE_LOOKED_AT
        raise_notice(
            db,
            tenant_id,
            notice.code,
            key=f"{notice.code}:{key}:{start}",
            values={"month": f"{start:%B %Y}"},
            audiences={"person": [person]},
            now=now,
        )


def account_missing(ctx: ListContext, person: UUID) -> list[tuple[str, str]]:
    account = ctx.db.scalar(
        select(PayAccount).where(
            PayAccount.tenant_id == ctx.tenant_id,
            PayAccount.employee_ref == str(person),
        )
    )
    if account is None or account.number_secret_sealed is None:
        said = "not given"
    elif account.number_approved_at is None:
        said = "waiting for approval"
    else:
        return []
    # their own page stays as it is; anybody else needs the right to accounts
    if str(person) != ctx.actor_id and not ctx.can(_ACCOUNTS):
        return [(PAYROLL_HAS_SOMETHING, "")]
    return [("Bank account", said)]


module = ModuleManifest(
    code="payroll_people",
    version="0.1.0",
    dependencies=("people", "payroll"),
    works_with=("template_studio",),
    contributions=(
        Contribution(PAID_ROADS, PaidRoad("payroll", paid_words, paid_tell)),
        *(Contribution(NOTICE_DECLARATIONS_POINT, one) for one in _NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, one) for one in _TEXTS),
        Contribution(
            DAYS_SOURCES,
            DaysSource(
                code="people",
                days=paid_days,
                month=month_facts,
                changes=payroll_facts.pay_changes,
            ),
        ),
        Contribution(
            PERSON_NUMBERS,
            PersonNumbers(
                "people",
                payroll_facts.person_numbers,
                payroll_facts.numbers_missing,
                payroll_facts.numbers_changed,
            ),
        ),
        Contribution(
            LEAVERS,
            Leavers("people", payroll_facts.left, payroll_facts.leaving, payable),
        ),
        Contribution(
            FINAL_LEAVE,
            FinalLeave("people", leave_owed, leave_paid, leave_returned),
        ),
        Contribution(
            LEAVE_ENCASHED,
            LeaveEncashed("people", encash_owed, encash_paid, encash_returned),
        ),
        Contribution(
            FINAL_PAY_ROADS,
            FinalPayRoad(
                "payroll",
                final_pay,
                stale_shown,
                owed_to,
                "payroll.payslip.read",
                asks_rights=(_RUNS,),
            ),
        ),
        Contribution(HOURLY_WORK, HourlyWork("owed_after_leaving", tell_owed)),
        Contribution(HOURLY_WORK, HourlyWork("final_pay_again", remake_final_pay)),
        Contribution(
            LEAVER_DUES,
            LeaverDues("payroll", owing, asks_rights=(_RUNS, _LOAN_READ)),
        ),
        Contribution(
            DETAILS_MISSING,
            DetailsMissing("payroll", account_missing, asks_rights=(_ACCOUNTS,)),
        ),
        Contribution(MY_LISTS, MyList("payslips", "My payslips", _my_payslips)),
    ),
)

__all__ = ["module", "paid_days"]
