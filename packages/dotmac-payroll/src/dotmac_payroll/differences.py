"""Days that changed after the payslip: what the next one pays of them.

One rule: what the month should be now, worked out with what its payslip was
worked out with, less what standing payslips and standing differences of it
paid. A difference to the person's advantage comes with the next pay, and only
one an approved change names. One against them is worked out whole and, where
the company switched it on, is proposed as a take-back somebody approves.
Everything else is said, never paid and never dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import month_figures, service, worked
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollRun,
)
from dotmac_payroll.ports import DaysSource, PayDays
from dotmac_payroll.records import (
    Loan,
    PayDifference,
    PayPaidByHand,
    PayPaidByHandBack,
    Payslip,
    PayTakeBack,
    Source,
)
from dotmac_payroll.settings import (
    DIFFERENCE_MONTHS,
    MINUS_MONTHS,
    TAKE_BACK,
    WORKING_DAYS_PAY,
)


@dataclass(frozen=True, slots=True)
class Due:
    period_start: date
    period_end: date
    #: ``component id -> (code, name, kind, amount)``.
    lines: dict[UUID, tuple[str, str, str, Decimal]]
    part_paid: Decimal
    part_due: Decimal
    changes: tuple[tuple[str, UUID, str], ...]


@dataclass(frozen=True, slots=True)
class Back:
    """A month paid too much, worked out whole."""

    period_start: date
    period_end: date
    payslip_id: UUID
    #: ``component id -> (code, name, kind, amount too much)``.
    lines: dict[UUID, tuple[str, str, str, Decimal]]
    #: What the person is asked for: earnings less deductions paid too much.
    net: Decimal
    part_paid: Decimal
    part_due: Decimal
    days_counted: int
    changes: tuple[tuple[str, UUID, str], ...]
    #: Hours paid too much, of pay by the hour.
    hours: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class NotFollowed:
    period_start: date
    why: str


def _standing(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    *,
    period: tuple[date, date] | None = None,
    before: date | None = None,
    lock: bool = False,
) -> list[tuple[Payslip, PayrollCalculation]]:
    """Posted payslips that stand, oldest posting first."""
    query = (
        select(Payslip, PayrollCalculation)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.employee_ref == employee_ref,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
        .order_by(PayrollRun.finalized_at, Payslip.id)
    )
    if period is not None:
        query = query.where(
            Payslip.period_start == period[0], Payslip.period_end == period[1]
        )
    if before is not None:
        query = query.where(Payslip.period_end < before)
    if lock:
        query = query.with_for_update(of=Payslip)
    return [(row[0], row[1]) for row in db.execute(query)]


def paid_slip(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> tuple[Payslip, PayrollCalculation]:
    """The newest posted payslip that stands of exactly this period."""
    return _standing(db, tenant_id, employee_ref, period=(first, last))[-1]


def _other_days(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> bool:
    """A posted payslip that stands shares a day with the period without being
    of exactly it."""
    return (
        db.scalar(
            select(Payslip.id)
            .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                Payslip.tenant_id == tenant_id,
                Payslip.employee_ref == employee_ref,
                Payslip.reversed_at.is_(None),
                PayrollRun.status == "finalized",
                Payslip.period_start <= last,
                Payslip.period_end >= first,
                (Payslip.period_start != first) | (Payslip.period_end != last),
            )
            .limit(1)
        )
        is not None
    )


def _part_now(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    days_source: DaysSource,
    terms: worked.Terms,
) -> tuple[PayDays, Decimal, dict[str, Decimal] | None]:
    """The days as they are now, the paid part of the period counted as the
    payslip counted it, and the kept month with the hours as they are now where
    the payslip paid by the hour."""
    days = days_source.days(db, tenant_id, employee_ref, first, last)
    part, month = days.proration, terms.month
    if month is not None:
        facts = month_figures.facts_now(db, tenant_id, employee_ref, first, last)
        if terms.settings.get("absent_days_unpaid"):
            part = max(part - facts.absent_part, Decimal(0))
        if _hourly(terms):
            month = {**month, "hours": facts.hours}
    return days, part.quantize(Decimal("0.000001")), month


def _hourly(terms: worked.Terms) -> list[str]:
    """The components this payslip paid by the hour."""
    return [
        code
        for code in terms.agreed
        if getattr(terms.sources.get(code), "source", None) == Source.HOURS
    ]


def paid_days_since(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    days_source: DaysSource,
) -> str:
    """For "Changed after pay": the paid days now, where they are not those the
    newest payslip, with the differences paid since, stands on. "" otherwise."""
    from dotmac_payroll.pay import terms_of

    slips = _standing(db, tenant_id, employee_ref, period=(first, last))
    if not slips:
        return ""
    terms = terms_of(db, tenant_id, slips[-1][0])
    if terms is None:
        return ""
    paid = _stands(db, tenant_id, employee_ref, first, last, terms)
    try:
        days, part, _month = _part_now(
            db, tenant_id, employee_ref, first, last, days_source, terms
        )
    except service.PayrollRuleViolation:
        return ""
    if part == paid or days.counted is None:
        return ""
    now = (
        (part * days.counted)
        .quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING)
        .normalize()
    )
    return f"paid days now {now:f} of {days.counted}"


def paid_months(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> list[tuple[date, date]]:
    """The periods of posted payslips that stand and share a day with these."""
    return sorted(
        {
            (slip.period_start, slip.period_end)
            for slip, _ in _standing(db, tenant_id, employee_ref)
            if slip.period_start <= last and slip.period_end >= first
        }
    )


def last_standing_payslip(
    db: Session, tenant_id: UUID, employee_ref: str, over: date
) -> UUID | None:
    """The released, not reversed payslip whose days include ``over``, for who
    sends it: the latest period, then the latest calculation."""
    return db.scalar(
        select(Payslip.id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.employee_ref == employee_ref,
            Payslip.released == "yes",
            Payslip.reversed_at.is_(None),
            Payslip.period_start <= over,
            Payslip.period_end >= over,
        )
        .order_by(Payslip.period_end.desc(), PayrollCalculation.calculated_at.desc())
        .limit(1)
    )


def months_back(first: date, today: date) -> int:
    return (today.year - first.year) * 12 + today.month - first.month


def _add(into: dict[UUID, Decimal], rows: Sequence[PayDifference]) -> None:
    for row in rows:
        for component, _code, _name, _kind, amount in row.lines:
            key = UUID(component)
            into[key] = into.get(key, Decimal(0)) + Decimal(amount)


def take_backs(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> list[tuple[PayTakeBack, Loan]]:
    """Every take-back of this month, dropped ones too."""
    rows = db.execute(
        select(PayTakeBack, Loan)
        .join(Loan, (Loan.id == PayTakeBack.loan_id) & (Loan.tenant_id == tenant_id))
        .where(
            PayTakeBack.tenant_id == tenant_id,
            Loan.employee_ref == employee_ref,
            PayTakeBack.period_start == first,
            PayTakeBack.period_end == last,
        )
    )
    return [(row[0], row[1]) for row in rows]


def paid_by_hand(
    db: Session, tenant_id: UUID, employee_ref: str, first: date
) -> PayPaidByHand | None:
    """The note that stands: what was due of this month was paid outside
    payroll."""
    return db.scalar(
        select(PayPaidByHand).where(
            PayPaidByHand.tenant_id == tenant_id,
            PayPaidByHand.employee_ref == employee_ref,
            PayPaidByHand.period_start == first,
            PayPaidByHand.id.not_in(
                select(PayPaidByHandBack.note_id).where(
                    PayPaidByHandBack.tenant_id == tenant_id
                )
            ),
        )
    )


def take_back_of(db: Session, tenant_id: UUID, loan_id: UUID) -> PayTakeBack | None:
    return db.scalar(
        select(PayTakeBack).where(
            PayTakeBack.tenant_id == tenant_id, PayTakeBack.loan_id == loan_id
        )
    )


def carried_by(
    db: Session, tenant_id: UUID, slip_ids: Sequence[UUID]
) -> dict[UUID, Decimal]:
    """What these payslips pay of other months, by component: no part of what
    their own month was paid."""
    out: dict[UUID, Decimal] = {}
    _add(
        out,
        db.scalars(
            select(PayDifference).where(
                PayDifference.tenant_id == tenant_id,
                PayDifference.payslip_id.in_(slip_ids),
            )
        ).all(),
    )
    return out


def over(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> list[PayDifference]:
    """Differences of this month that posted payslips which stand have paid."""
    return list(
        db.scalars(
            select(PayDifference)
            .join(Payslip, Payslip.id == PayDifference.payslip_id)
            .join(PayrollRun, PayrollRun.id == Payslip.run_id)
            .where(
                PayDifference.tenant_id == tenant_id,
                Payslip.employee_ref == employee_ref,
                Payslip.reversed_at.is_(None),
                PayrollRun.status == "finalized",
                PayDifference.period_start == first,
                PayDifference.period_end == last,
            )
        )
    )


def paid_over(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> dict[UUID, Decimal]:
    out: dict[UUID, Decimal] = {}
    _add(out, over(db, tenant_id, employee_ref, first, last))
    return out


def _carried(rule: Any, terms: worked.Terms) -> bool:
    """Whether a line's difference is carried to a later payslip. A rate works
    itself out again there on the higher amounts; loans are taken as they were;
    pay for leave is no part of a day's pay."""
    source = getattr(terms.sources.get(rule.component_code), "source", None)
    if source in (Source.RATE, Source.LOANS, Source.LEAVE_PAID, Source.UNUSED_LEAVE):
        return False
    return True


def outstanding(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    days_source: DaysSource,
    *,
    lock: bool = False,
    without: UUID | None = None,
) -> Due | Back | NotFollowed | None:
    """What is still due of one month that was paid, or was too much. None:
    nothing to say. ``lock``: hold the month's payslips, so one person and month
    are looked at by one posting at a time. ``without``: the waiting take-back
    that is being approved. Writes nothing."""
    from dotmac_payroll.pay import not_as_paid, terms_of

    slips = _standing(db, tenant_id, employee_ref, period=(first, last), lock=lock)
    if not slips:
        return None
    base, calculation = slips[-1]
    since = min(one.calculated_at for _, one in slips)
    changes = (
        ()
        if days_source.changes is None
        else days_source.changes(db, tenant_id, employee_ref, first, last, since)
    )
    # A payslip of a part of this month, or of more than it, paid days of it
    # too, and no rule here says what part of it was for them (D-921).
    if _other_days(db, tenant_id, employee_ref, first, last):
        if not changes:
            return None
        return NotFollowed(first, "another payslip paid days of this month too")
    by_hand = paid_by_hand(db, tenant_id, employee_ref, first)
    if by_hand is not None:
        after = (
            ()
            if days_source.changes is None
            else days_source.changes(
                db, tenant_id, employee_ref, first, last, by_hand.noted_at
            )
        )
        why = "it changed again after it was paid by hand"
        return NotFollowed(first, why) if after else None
    terms = terms_of(db, tenant_id, base)
    if terms is None:
        return NotFollowed(first, "its payslip kept nothing") if changes else None
    try:
        days, part, month = _part_now(
            db, tenant_id, employee_ref, first, last, days_source, terms
        )
    except service.PayrollRuleViolation as exc:
        return NotFollowed(first, str(exc)) if changes else None
    claims = take_backs(db, tenant_id, employee_ref, first, last)
    approved = [row for row, loan in claims if loan.status == "paid_out"]
    standing_loans = [(row, loan) for row, loan in claims if loan.status == "paid_out"]
    # Back at what was paid, with a difference paid or taken back since: that is
    # now too much, or due again.
    if (
        part == terms.proration
        and month == terms.month
        and not over(db, tenant_id, employee_ref, first, last)
        and not approved
    ):
        return None
    if not changes:
        return NotFollowed(first, "the days read differently and no change names why")
    if days.counted != terms.days_counted:
        return NotFollowed(first, "the calendar of the month changed")
    if bool(resolve(db, WORKING_DAYS_PAY, tenant_id=tenant_id)) != terms.settings.get(
        WORKING_DAYS_PAY.key
    ):
        return NotFollowed(first, "the way of counting days changed")
    for slip, _ in slips:
        if why := not_as_paid(db, tenant_id, slip):
            return NotFollowed(first, why)
    ids = [slip.id for slip, _ in slips]
    ours = {loan.id for _, loan in claims}
    # A claim somebody made by hand says no days: the month stays with them.
    for loan_id in db.scalars(
        select(Loan.id).where(
            Loan.tenant_id == tenant_id,
            Loan.over_payslip_id.in_(ids),
            Loan.status != "dropped",
        )
    ):
        if loan_id not in ours:
            return NotFollowed(first, "money of that month is being taken back")
    for _row, loan in claims:
        if loan.id != without and loan.status in ("draft", "approved"):
            return NotFollowed(first, "a take-back of it waits for approval")
    run = db.get(PayrollRun, calculation.run_id)
    revision = service.revision_with_rules(db, tenant_id, calculation.revision_id)
    if revision is None:
        return NotFollowed(first, "its pay structure is not there")
    try:
        should = worked.again(
            revision,
            replace(terms, proration=part, month=month, paid={}, extra={}),
            currency_code=calculation.currency_code,
            minor_units=run.minor_units,
        )
    except service.PayrollRuleViolation as exc:
        return NotFollowed(first, str(exc))
    paid: dict[UUID, Decimal] = {}
    for component, amount in db.execute(
        select(
            PayrollCalculationLine.component_id, PayrollCalculationLine.amount
        ).where(
            PayrollCalculationLine.tenant_id == tenant_id,
            PayrollCalculationLine.calculation_id.in_([one.id for _, one in slips]),
        )
    ):
        paid[component] = paid.get(component, Decimal(0)) + amount
    for component, amount in carried_by(db, tenant_id, ids).items():
        paid[component] = paid.get(component, Decimal(0)) - amount
    for component, amount in paid_over(
        db, tenant_id, employee_ref, first, last
    ).items():
        paid[component] = paid.get(component, Decimal(0)) + amount
    # Two measures (D-988): what is due to the person counts what was really
    # taken; what is too much counts all that was claimed, so that what was
    # written off is never asked a second time.
    claimed, taken = dict(paid), dict(paid)
    for row, loan in standing_loans:
        for component, _code, _name, _kind, amount in row.lines:
            key = UUID(component)
            claimed[key] = claimed.get(key, Decimal(0)) - Decimal(amount)
        for key, line in _taken(row, loan, run.minor_units).items():
            taken[key] = taken.get(key, Decimal(0)) - line[3]

    def against(had: dict[UUID, Decimal]) -> dict[UUID, tuple[str, str, str, Decimal]]:
        return {
            rule.component_id: (
                rule.component_code,
                rule.component_name,
                rule.component_kind,
                amount - had.get(rule.component_id, Decimal(0)),
            )
            for rule, amount, _ in should.lines
            if _carried(rule, terms)
            and amount != had.get(rule.component_id, Decimal(0))
        }

    lines = against(taken)
    if not lines:
        return None
    earned = [line[3] for line in lines.values() if line[2] == "earning"]
    if any(amount < 0 for amount in earned) or sum(earned, Decimal(0)) <= 0:
        if claimed != taken and not any(
            line[3] < 0 for line in against(claimed).values() if line[2] == "earning"
        ):
            return None  # within what was written off: nothing either way
        earned = [line[3] for line in against(claimed).values() if line[2] == "earning"]
        said = NotFollowed(first, "less is due than was paid: a person looks at it")
        if not resolve(db, TAKE_BACK, tenant_id=tenant_id):
            return said
        if any(amount > 0 for amount in earned) or len(slips) != 1:
            return said
        found = _back(
            db,
            tenant_id,
            employee_ref,
            slips[0],
            approved,
            revision,
            replace(terms, proration=part, month=month, paid={}),
            _stands(db, tenant_id, employee_ref, first, last, terms),
            part,
            changes,
        )
        # What was dropped as a take-back is not proposed a second time.
        if found and any(
            loan.status == "dropped"
            and row.part_due == part
            and loan.principal == found.net
            for row, loan in claims
        ):
            return NotFollowed(first, "its take-back was dropped")
        return found or said
    return Due(first, last, lines, terms.proration, part, changes)


def _by_rule(worked_out: Any) -> dict[UUID, tuple[Any, Decimal]]:
    return {rule.component_id: (rule, amount) for rule, amount, _ in worked_out.lines}


def _back(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    month: tuple[Payslip, PayrollCalculation],
    approved: Sequence[PayTakeBack],
    revision: Any,
    now_terms: worked.Terms,
    stands: Decimal,
    part: Decimal,
    changes: tuple[tuple[str, UUID, str], ...],
) -> Back | None:
    """The whole month as it should be against all that was paid of it, rates
    worked out again on both sides: gross, tax, pensions, net. None where it
    can't be said exactly."""
    from dotmac_payroll.pay import terms_of

    slip, calculation = month
    run = db.get(PayrollRun, calculation.run_id)
    money = {
        "currency_code": calculation.currency_code,
        "minor_units": run.minor_units,
    }
    first, last = slip.period_start, slip.period_end
    if now_terms.days_counted is None:
        return None
    try:
        should = _by_rule(worked.again(revision, now_terms, **money))
        paid: dict[UUID, Decimal] = dict(
            db.execute(
                select(
                    PayrollCalculationLine.component_id, PayrollCalculationLine.amount
                ).where(
                    PayrollCalculationLine.tenant_id == tenant_id,
                    PayrollCalculationLine.calculation_id == calculation.id,
                )
            ).all()
        )
        # What a later payslip paid of this month, with its tax and pension: that
        # payslip worked out with and without it.
        for row in over(db, tenant_id, employee_ref, first, last):
            later = db.get(Payslip, row.payslip_id)
            theirs = db.get(PayrollCalculation, later.calculation_id)
            terms = terms_of(db, tenant_id, later)
            held = service.revision_with_rules(db, tenant_id, theirs.revision_id)
            if terms is None or held is None:
                return None
            extra = dict(terms.extra)
            for component, _code, _name, _kind, amount in row.lines:
                key = UUID(component)
                extra[key] = extra.get(key, Decimal(0)) - Decimal(amount)
            minor = db.get(PayrollRun, theirs.run_id).minor_units
            said = {"currency_code": theirs.currency_code, "minor_units": minor}
            with_it = _by_rule(worked.again(held, terms, **said))
            without_it = _by_rule(
                worked.again(held, replace(terms, extra=extra), **said)
            )
            for key, (_rule, amount) in with_it.items():
                paid[key] = paid.get(key, Decimal(0)) + amount
                paid[key] -= without_it[key][1]
    except (service.PayrollRuleViolation, KeyError):
        return None
    for row in approved:
        for component, _code, _name, _kind, amount in row.lines:
            key = UUID(component)
            paid[key] = paid.get(key, Decimal(0)) - Decimal(amount)
    if set(paid) - set(should):
        return None
    lines = {
        key: (
            rule.component_code,
            rule.component_name,
            rule.component_kind,
            paid.get(key, Decimal(0)) - amount,
        )
        for key, (rule, amount) in should.items()
        if not worked.is_loans(now_terms, rule.component_code)
        and paid.get(key, Decimal(0)) != amount
    }
    net = sum((a for _, _, kind, a in lines.values() if kind == "earning"), Decimal(0))
    net -= sum(
        (a for _, _, kind, a in lines.values() if kind == "deduction"), Decimal(0)
    )
    if net <= 0:
        return None
    hourly = _hourly(now_terms)
    hours = sum(
        (
            amount / now_terms.agreed[code].amount
            for code, _name, _kind, amount in lines.values()
            if code in hourly and now_terms.agreed[code].amount
        ),
        Decimal(0),
    )
    return Back(
        first,
        last,
        slip.id,
        lines,
        net,
        stands,
        part,
        now_terms.days_counted,
        changes,
        hours,
    )


def _stands(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    terms: worked.Terms,
) -> Decimal:
    """The part of the month the pay stands on now: of the newest difference
    paid or take-back approved, else of the payslip itself."""
    said: list[tuple[datetime, Decimal]] = [
        (row[1].replace(tzinfo=None), row[0])
        for row in db.execute(
            select(PayDifference.part_due, PayrollRun.finalized_at)
            .join(Payslip, Payslip.id == PayDifference.payslip_id)
            .join(PayrollRun, PayrollRun.id == Payslip.run_id)
            .where(
                PayDifference.tenant_id == tenant_id,
                Payslip.employee_ref == employee_ref,
                Payslip.reversed_at.is_(None),
                PayrollRun.status == "finalized",
                PayDifference.period_start == first,
                PayDifference.period_end == last,
            )
        )
    ]
    said += [
        (loan.created_at.replace(tzinfo=None), row.part_due)
        for row, loan in take_backs(db, tenant_id, employee_ref, first, last)
        if loan.status == "paid_out"
    ]
    return max(said, key=lambda one: one[0])[1] if said else terms.proration


def _share_of(
    whole: dict[UUID, tuple[str, str, str, Decimal]],
    amount: Decimal,
    of: Decimal,
    minor_units: int,
) -> dict[UUID, tuple[str, str, str, Decimal]]:
    """Every line in the share ``amount`` is of ``of``, adding up to exactly
    ``amount``."""
    lines = {
        key: (code, name, kind, worked.round_money(value * amount / of, minor_units))
        for key, (code, name, kind, value) in whole.items()
    }
    net = sum((a for _, _, kind, a in lines.values() if kind == "earning"), Decimal(0))
    net -= sum(
        (a for _, _, kind, a in lines.values() if kind == "deduction"), Decimal(0)
    )
    # what rounding left over goes on the largest earning, so the lines say
    # exactly the amount
    key = max(
        (k for k, line in lines.items() if line[2] == "earning"),
        key=lambda k: lines[k][3],
    )
    code, name, kind, value = lines[key]
    lines[key] = (code, name, kind, value + amount - net)
    return lines


def cut(one: Back, amount: Decimal, minor_units: int) -> Back:
    """The same month, noted as ``amount`` of it, so that what is given back
    later is what was taken (D-963). The rest of the month stays too much."""
    lines = _share_of(one.lines, amount, one.net, minor_units)
    return replace(one, lines=lines, net=amount)


def _taken(
    row: PayTakeBack, loan: Loan, minor_units: int
) -> dict[UUID, tuple[str, str, str, Decimal]]:
    """What an approved take-back really takes: its lines, less the share that
    was written off since and stays with the person (D-988)."""
    lines = {
        UUID(component): (code, name, kind, Decimal(amount))
        for component, code, name, kind, amount in row.lines
    }
    kept = loan.principal - loan.written_off
    if not loan.written_off:
        return lines
    if kept <= 0:
        return {}
    return _share_of(lines, kept, loan.principal, minor_units)


def take_back_row(tenant_id: UUID, loan_id: UUID, one: Back) -> PayTakeBack:
    return PayTakeBack(
        tenant_id=tenant_id,
        loan_id=loan_id,
        payslip_id=one.payslip_id,
        period_start=one.period_start,
        period_end=one.period_end,
        lines=[
            [str(component), code, name, kind, str(amount)]
            for component, (code, name, kind, amount) in one.lines.items()
        ],
        part_paid=one.part_paid,
        part_due=one.part_due,
        days_counted=one.days_counted,
        changes=[[kind, str(item), words] for kind, item, words in one.changes],
        hours=one.hours,
    )


def due(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    run: PayrollRun,
    days_source: DaysSource,
    components: set[UUID],
) -> tuple[list[Due], list[NotFollowed]]:
    """Every earlier month of the person with something to say. ``components``:
    those of the structure the next payslip is worked out on."""
    limit = resolve(db, DIFFERENCE_MONTHS, tenant_id=tenant_id)
    back = (
        resolve(db, MINUS_MONTHS, tenant_id=tenant_id)
        if resolve(db, TAKE_BACK, tenant_id=tenant_id)
        else 0
    )
    window = max(limit, back)
    if not window:
        return [], []
    months = sorted(
        {
            (slip.period_start, slip.period_end)
            for slip, _ in _standing(
                db, tenant_id, employee_ref, before=run.period_start
            )
        }
    )
    if not months:
        return [], []
    # Past the setting a month is said once, on the first payslip after it
    # passed it, and never read again (D-922). ``gap``: months since the payslip
    # before this one, so a month without pay loses nothing.
    gap = max(months_back(months[-1][0], run.period_start), 1)
    found: list[Due] = []
    not_followed: list[NotFollowed] = []
    for first, last in months:
        age = months_back(first, run.period_start)
        if age > window + gap:
            continue
        one = outstanding(db, tenant_id, employee_ref, first, last, days_source)
        if one is None:
            continue
        if age > window:
            why = f"older than {window} months, and not looked at again"
            not_followed.append(NotFollowed(first, why))
        elif isinstance(one, NotFollowed):
            not_followed.append(one)
        elif isinstance(one, Back):
            why = "less is due than was paid: a person looks at it"
            not_followed.append(NotFollowed(first, why))
        elif not limit:
            continue  # differences are never paid here
        elif age > limit:
            why = f"older than {limit} months, and not looked at again"
            not_followed.append(NotFollowed(first, why))
        elif set(one.lines) - components:
            not_followed.append(
                NotFollowed(first, "a component is no longer in the pay structure")
            )
        else:
            found.append(one)
    return found, list({one.period_start: one for one in not_followed}.values())


def kept(tenant_id: UUID, slip_id: UUID, one: Due) -> PayDifference:
    return PayDifference(
        tenant_id=tenant_id,
        payslip_id=slip_id,
        period_start=one.period_start,
        period_end=one.period_end,
        lines=[
            [str(component), code, name, kind, str(amount)]
            for component, (code, name, kind, amount) in one.lines.items()
        ],
        part_paid=one.part_paid,
        part_due=one.part_due,
        changes=[[kind, str(item), words] for kind, item, words in one.changes],
    )


def too_much(
    db: Session, tenant_id: UUID, run_id: UUID, days_source: DaysSource
) -> str:
    """ "" when no difference on the run would pay more than is still due now.
    Looked at again at posting, with the month held; less than is due passes,
    and the rest comes with the next pay."""
    rows = db.execute(
        select(PayDifference, Payslip)
        .join(Payslip, Payslip.id == PayDifference.payslip_id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(
            PayDifference.tenant_id == tenant_id,
            PayrollCalculation.run_id == run_id,
        )
        .order_by(Payslip.employee_ref, PayDifference.period_start)
    ).all()
    for row, slip in rows:
        now = outstanding(
            db,
            tenant_id,
            slip.employee_ref,
            row.period_start,
            row.period_end,
            days_source,
            lock=True,
        )
        for component, _code, _name, kind, amount in row.lines:
            if kind != "earning":
                continue
            if (
                not isinstance(now, Due)
                or Decimal(amount)
                > now.lines.get(UUID(component), ("", "", "", Decimal(0)))[3]
            ):
                return (
                    f"A difference for {row.period_start:%B %Y} is no longer due "
                    "as this run holds it: cancel it and propose again."
                )
    return ""


def shown(
    db: Session, tenant_id: UUID, slip_id: UUID, *, paper: bool = False
) -> tuple[list[tuple[str, str, Decimal]], dict[UUID, Decimal]]:
    """``(named lines, carried by component)``: each difference on a line of its
    own. On the person's page and for payroll staff it says why; ``paper``, what
    is shown to a bank or a landlord, says only which month is corrected."""
    rows = db.scalars(
        select(PayDifference)
        .where(
            PayDifference.tenant_id == tenant_id,
            PayDifference.payslip_id == slip_id,
        )
        .order_by(PayDifference.period_start)
    ).all()
    named: list[tuple[str, str, Decimal]] = []
    carried: dict[UUID, Decimal] = {}
    _add(carried, rows)
    for row in rows:
        why = "; ".join(words for _, _, words in row.changes)
        for _component, _code, name, kind, amount in row.lines:
            named.append(
                (
                    f"Correction for {row.period_start:%B %Y}"
                    if paper
                    else f"Difference for {row.period_start:%B %Y}: {name} ({why})",
                    kind,
                    Decimal(amount),
                )
            )
    return named, carried


def page_lines(
    db: Session,
    tenant_id: UUID,
    slip_id: UUID,
    calculation_id: UUID,
    *,
    paper: bool = False,
) -> list[tuple[str, str, str, Decimal, str]]:
    """``(key, name, kind, amount, words)`` of a payslip as it is read: the
    month's own lines, then each difference of an earlier month on its own."""
    named, carried = shown(db, tenant_id, slip_id, paper=paper)
    out = [
        (
            str(line.id),
            line.component_name,
            line.component_kind,
            line.amount - carried.get(line.component_id, Decimal(0)),
            line.evidence_ref,
        )
        for line in db.scalars(
            select(PayrollCalculationLine)
            .where(
                PayrollCalculationLine.tenant_id == tenant_id,
                PayrollCalculationLine.calculation_id == calculation_id,
            )
            .order_by(PayrollCalculationLine.sequence)
        )
    ]
    out += [
        (f"difference-{number}", name, kind, amount, "")
        for number, (name, kind, amount) in enumerate(named)
    ]
    return out


__all__ = [
    "Back",
    "Due",
    "NotFollowed",
    "due",
    "outstanding",
    "shown",
    "too_much",
]
