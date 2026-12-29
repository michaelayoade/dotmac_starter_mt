"""The calendar: each duty's periods, shown until somebody did them.

Nothing here files or pays anything, and no law is in the code: a person sets
each duty's rhythm and, from a day on, when it is due and at what percentage.
A duty is counted from the calendar or from an event, its date moves off the
company calendar's days off as its rule says, and a proof may tick it. A date
once set stays when the company calendar changes.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.work_calendar import WorkCalendar, calendar_for
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_compliance_reporting.models import (
    DutyPeriod,
    DutyTerm,
    ReportingObligation,
)
from dotmac_compliance_reporting.proofs import DONE, NOT_DONE, proofs
from dotmac_compliance_reporting.service import (
    ComplianceRefused,
    create_obligation,
)

SETTINGS_DOMAIN: Final = SettingDomain("compliance_reporting")
SOON_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="calendar.soon_days",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days before the date from which a duty counts as soon",
    min_value=0,
    max_value=90,
)
CALENDAR_CODE: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="calendar.company_calendar",
    value_type=SettingValueType("string"),
    default="",
    label="Company calendar that dates duties; empty takes the default",
)
TELL_BEFORE: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="calendar.tell_before",
    value_type=SettingValueType("string"),
    default="14,7,1,0",
    label="Days before the date on which the holder is told",
)
TELL_LATE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="calendar.tell_late",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Tell the holder every working day while a duty is late",
)
MANAGER_AFTER: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="calendar.manager_after_days",
    value_type=SettingValueType("integer"),
    default=3,
    label="Days late from which the holder's manager is told too",
    min_value=0,
    max_value=90,
)
register_specs([SOON_DAYS, CALENDAR_CODE, TELL_BEFORE, TELL_LATE, MANAGER_AFTER])

#: The events a duty can be counted from: only those something reports.
EVENT_WORDS: Final = {
    "invoice_made": "An invoice is made",
    "employee_hired": "Somebody joins the staff",
    "month_closed": "A month is closed",
}
DAY_OFF: Final = ("unchanged", "before", "after")
#: Four duties that usually exist. No date: the accountant gives it.
SUGGESTED: Final = (
    ("vat", "VAT return"),
    ("withholding", "Withheld tax return"),
    ("staff_income_tax", "Income tax of staff"),
    ("pension", "Pension contributions"),
)

_MONTHS: Final = {"monthly": 1, "quarterly": 3, "yearly": 12}
#: A week begins on Monday; its date is a number of days after it ends.
WEEKLY: Final = "weekly"
#: Rhythms whose date is counted in days after an end.
_IN_DAYS: Final = ("event", WEEKLY)
#: How far ahead periods are made.
_AHEAD_MONTHS: Final = 3


def add_months(day: date, months: int) -> date:
    """The first of the month ``months`` after that of ``day``."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def due_date(period_end: date, *, due_day: int, months_after: int) -> date:
    month = add_months(period_end, months_after)
    return month.replace(day=min(due_day, monthrange(month.year, month.month)[1]))


def numbers(text: str, *, below: int) -> frozenset[int]:
    """The whole numbers of a comma separated setting; anything else is left."""
    found = (part.strip() for part in text.split(","))
    return frozenset(
        int(part) for part in found if part.isdigit() and int(part) < below
    )


def work_days(db: Session, tenant_id: UUID) -> WorkCalendar:
    """The company calendar that dates duties."""
    code = str(resolve(db, CALENDAR_CODE, tenant_id=tenant_id) or "")
    return calendar_for(db, tenant_id, code.strip())


def _date_of(term: DutyTerm, period_end: date, days: WorkCalendar) -> date | None:
    """None where the rule is of the other kind."""
    if term.event_days is not None:
        if term.working_days:
            found = days.add_working_days(period_end, term.event_days)
        else:
            found = period_end + timedelta(days=term.event_days)
    elif term.due_day is None or term.months_after is None:
        return None
    else:
        found = due_date(
            period_end, due_day=term.due_day, months_after=term.months_after
        )
    return days.move(found, term.day_off)


def _audit(db: Session, tenant_id: UUID, actor_id: UUID | None, action: str, row, said):
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user" if actor_id else "system",
        actor_id=str(actor_id) if actor_id else None,
        action=action,
        entity_type="compliance_reporting.duty",
        entity_id=str(row),
        details=said,
    )


def _duty(db: Session, tenant_id: UUID, duty_id: UUID) -> ReportingObligation:
    row = db.scalar(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.id == duty_id,
        )
        .with_for_update()
    )
    if row is None:
        raise ComplianceRefused("no such duty")
    return row


def set_calendar(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    duty_id: UUID,
    rhythm: str,
    starts_on: date,
    responsible_party_id: UUID | None,
    responsible_role: str | None = None,
    event_word: str | None = None,
    proof_code: str | None = None,
) -> ReportingObligation:
    duty = _duty(db, tenant_id, duty_id)
    if rhythm == "event":
        if event_word not in EVENT_WORDS:
            raise ComplianceRefused("choose the event it is counted from")
    elif rhythm == WEEKLY:
        if starts_on.weekday() != 0 or event_word:
            raise ComplianceRefused("a weekly duty starts on a Monday")
    elif rhythm not in _MONTHS or starts_on.day != 1 or event_word:
        raise ComplianceRefused(
            "a rhythm is monthly, quarterly or yearly, from the first of a month"
        )
    if responsible_party_id and responsible_role:
        raise ComplianceRefused("a person or a role, not both")
    if proof_code and proof_code not in {source.code for source in proofs()}:
        raise ComplianceRefused("no such proof")
    has_periods = db.scalar(
        select(DutyPeriod.id)
        .where(DutyPeriod.tenant_id == tenant_id, DutyPeriod.obligation_id == duty.id)
        .limit(1)
    )
    if has_periods and (duty.rhythm, duty.starts_on) != (rhythm, starts_on):
        raise ComplianceRefused(
            "periods exist; switch the duty off and set up a new one"
        )
    duty.rhythm, duty.starts_on = rhythm, starts_on
    duty.responsible_party_id = responsible_party_id
    duty.responsible_role = responsible_role or None
    duty.event_word = event_word or None
    duty.proof_code = proof_code or None
    _audit(
        db,
        tenant_id,
        actor_id,
        "compliance_reporting.calendar.set",
        duty.id,
        {
            "rhythm": rhythm,
            "starts_on": starts_on.isoformat(),
            "person": str(responsible_party_id or ""),
            "role": responsible_role or "",
            "event": event_word or "",
            "proof": proof_code or "",
        },
    )
    db.flush()
    return duty


def _term(terms: list[DutyTerm], period_start: date) -> DutyTerm | None:
    """The term in force for a period: the latest that began by its first day."""
    found = [term for term in terms if term.applies_from <= period_start]
    return max(found, key=lambda term: term.applies_from, default=None)


def set_term(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    duty_id: UUID,
    applies_from: date,
    due_day: int | None = None,
    months_after: int | None = None,
    rate_basis_points: int | None,
    today: date,
    event_days: int | None = None,
    working_days: bool = False,
    day_off: str = "before",
) -> DutyTerm:
    """A new rule from a day on. Periods that have begun keep their date."""
    duty = _duty(db, tenant_id, duty_id)
    if duty.rhythm in _IN_DAYS:
        if event_days is None or not 0 <= event_days <= 366 or due_day is not None:
            raise ComplianceRefused("0 to 366 days after the event")
    elif (
        due_day is None
        or months_after is None
        or event_days is not None
        or not 1 <= due_day <= 31
        or not 0 <= months_after <= 12
    ):
        raise ComplianceRefused("a day of 1 to 31, 0 to 12 months after")
    if day_off not in DAY_OFF:
        raise ComplianceRefused("on a day off: unchanged, before or after")
    if rate_basis_points is not None and rate_basis_points < 0:
        raise ComplianceRefused("a percentage is not below zero")
    if db.scalar(
        select(DutyTerm.id).where(
            DutyTerm.tenant_id == tenant_id,
            DutyTerm.obligation_id == duty.id,
            DutyTerm.applies_from == applies_from,
        )
    ):
        raise ComplianceRefused("there is a rule from that day; choose a later one")
    term = DutyTerm(
        tenant_id=tenant_id,
        obligation_id=duty.id,
        applies_from=applies_from,
        due_day=due_day,
        months_after=months_after,
        event_days=event_days,
        working_days=working_days,
        day_off=day_off,
        rate_basis_points=rate_basis_points,
    )
    db.add(term)
    db.flush()
    terms = _terms(db, tenant_id, duty.id)
    days = work_days(db, tenant_id)
    for period in db.scalars(
        select(DutyPeriod).where(
            DutyPeriod.tenant_id == tenant_id,
            DutyPeriod.obligation_id == duty.id,
            DutyPeriod.status == "open",
            DutyPeriod.period_start > today,
        )
    ):
        ruling = _term(terms, period.period_start)
        due = None if ruling is None else _date_of(ruling, period.period_end, days)
        if ruling is not None and due is not None:
            period.due_on = due
            period.rate_basis_points = ruling.rate_basis_points
    _audit(
        db,
        tenant_id,
        actor_id,
        "compliance_reporting.calendar.term_set",
        duty.id,
        {
            "applies_from": applies_from.isoformat(),
            "due_day": due_day,
            "months_after": months_after,
            "event_days": event_days,
            "working_days": working_days,
            "day_off": day_off,
            "rate_basis_points": rate_basis_points,
        },
    )
    db.flush()
    return term


def _terms(db: Session, tenant_id: UUID, duty_id: UUID) -> list[DutyTerm]:
    return list(
        db.scalars(
            select(DutyTerm).where(
                DutyTerm.tenant_id == tenant_id, DutyTerm.obligation_id == duty_id
            )
        )
    )


def fill_periods(db: Session, *, tenant_id: UUID, today: date) -> int:
    """Make every period that is missing, from each active duty's start to three
    months ahead, so a missed night leaves no hole. Safe to run at any time."""
    made = 0
    duties = db.scalars(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.active.is_(True),
            ReportingObligation.rhythm.in_((*_MONTHS, WEEKLY)),
            ReportingObligation.starts_on.is_not(None),
        )
        .order_by(ReportingObligation.id)
        .with_for_update()
    ).all()
    last = add_months(today, _AHEAD_MONTHS)
    days = work_days(db, tenant_id)
    for duty in duties:
        assert duty.rhythm is not None and duty.starts_on is not None
        terms = _terms(db, tenant_id, duty.id)
        there = set(
            db.scalars(
                select(DutyPeriod.period_start).where(
                    DutyPeriod.tenant_id == tenant_id,
                    DutyPeriod.obligation_id == duty.id,
                )
            )
        )
        start = duty.starts_on
        while start <= last:
            following = (
                start + timedelta(days=7)
                if duty.rhythm == WEEKLY
                else add_months(start, _MONTHS[duty.rhythm])
            )
            term = _term(terms, start)
            end = following - timedelta(days=1)
            due = None if term is None else _date_of(term, end, days)
            if start not in there and term is not None and due is not None:
                db.add(
                    DutyPeriod(
                        tenant_id=tenant_id,
                        obligation_id=duty.id,
                        period_start=start,
                        period_end=end,
                        due_on=due,
                        rate_basis_points=term.rate_basis_points,
                        status="open",
                    )
                )
                made += 1
            start = following
    db.flush()
    return made


def record_event(
    db: Session,
    *,
    tenant_id: UUID,
    word: str,
    on: date,
    subject: str,
    once: bool = False,
) -> int:
    """Something happened that duties are counted from: a period per such duty,
    day and subject. ``once``: a subject gets one, however often it is said.
    A duty without a rule for that day gets none."""
    made = 0
    days = work_days(db, tenant_id)
    for duty in db.scalars(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.active.is_(True),
            ReportingObligation.rhythm == "event",
            ReportingObligation.event_word == word,
        )
        .order_by(ReportingObligation.id)
        .with_for_update()
    ).all():
        term = _term(_terms(db, tenant_id, duty.id), on)
        due = None if term is None else _date_of(term, on, days)
        there = db.scalar(
            select(DutyPeriod.id).where(
                DutyPeriod.tenant_id == tenant_id,
                DutyPeriod.obligation_id == duty.id,
                *(() if once else (DutyPeriod.period_start == on,)),
                DutyPeriod.subject == subject[:80],
            )
        )
        if term is None or due is None or there:
            continue
        db.add(
            DutyPeriod(
                tenant_id=tenant_id,
                obligation_id=duty.id,
                period_start=on,
                period_end=on,
                due_on=due,
                rate_basis_points=term.rate_basis_points,
                status="open",
                subject=subject[:80],
            )
        )
        made += 1
    db.flush()
    return made


def switch(
    db: Session, *, tenant_id: UUID, actor_id: UUID, duty_id: UUID, on: bool
) -> None:
    """A duty switched on needs its rhythm and a rule; off keeps what is open."""
    duty = _duty(db, tenant_id, duty_id)
    if on and (duty.rhythm is None or not _terms(db, tenant_id, duty.id)):
        raise ComplianceRefused("set its rhythm and when it is due first")
    duty.active = on
    _audit(
        db,
        tenant_id,
        actor_id,
        "compliance_reporting.calendar.switched",
        duty.id,
        {"on": on},
    )
    db.flush()


def suggest(db: Session, *, tenant_id: UUID) -> int:
    """The usual duties, switched off and without rhythm or date."""
    there = set(
        db.scalars(
            select(ReportingObligation.code).where(
                ReportingObligation.tenant_id == tenant_id
            )
        )
    )
    made = [item for item in SUGGESTED if item[0] not in there]
    for code, title in made:
        row = create_obligation(
            db,
            tenant_id=tenant_id,
            code=code,
            title=title,
            jurisdiction="Not yet set",
        )
        row.active = False
    db.flush()
    return len(made)


def check_proofs(db: Session, *, tenant_id: UUID, now: datetime) -> int:
    """Tick what its proof shows done, and open again what it shows undone.
    "Can't tell" changes nothing; what a person closed is theirs."""
    sources = {source.code: source for source in proofs()}
    changed = 0
    rows = db.execute(
        select(DutyPeriod, ReportingObligation.proof_code)
        .join(
            ReportingObligation,
            (ReportingObligation.tenant_id == DutyPeriod.tenant_id)
            & (ReportingObligation.id == DutyPeriod.obligation_id),
        )
        .where(
            DutyPeriod.tenant_id == tenant_id,
            ReportingObligation.proof_code.is_not(None),
            ReportingObligation.proof_needed.is_(False),
            (DutyPeriod.status == "open") | DutyPeriod.proof_source.is_not(None),
        )
        .with_for_update(of=DutyPeriod)
    ).all()
    for period, code in rows:
        source = sources.get(code if period.status == "open" else period.proof_source)
        if source is None:
            continue
        answer = source.check(
            db, tenant_id, period.obligation_id, period.period_start, period.period_end
        )
        if period.status == "open" and answer == DONE:
            period.status, period.proof = "done", source.label
            period.proof_source, period.closed_at = source.code, now
            action = "compliance_reporting.period.done"
        elif period.status == "done" and answer == NOT_DONE:
            period.status, period.proof = "open", None
            period.proof_source = period.closed_at = None
            action = "compliance_reporting.period.reopened"
        else:
            continue
        _audit(db, tenant_id, None, action, period.id, {"proof_source": source.code})
        changed += 1
    db.flush()
    return changed


def _period(db: Session, tenant_id: UUID, period_id: UUID) -> DutyPeriod:
    row = db.scalar(
        select(DutyPeriod)
        .where(DutyPeriod.tenant_id == tenant_id, DutyPeriod.id == period_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ComplianceRefused("no such period")
    return row


def _close(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    period_id: UUID,
    status: str,
    proof: str,
    now: datetime,
) -> DutyPeriod:
    row = _period(db, tenant_id, period_id)
    said = proof.strip()[:500]
    if row.status != "open":
        raise ComplianceRefused("only an open period is closed")
    if not said:
        raise ComplianceRefused(
            "give the proof" if status == "done" else "say why it does not apply"
        )
    row.status, row.proof = status, said
    row.closed_by_id, row.closed_at = actor_id, now
    _audit(
        db,
        tenant_id,
        actor_id,
        f"compliance_reporting.period.{status}",
        row.id,
        {"proof": said, "due_on": row.due_on.isoformat()},
    )
    db.flush()
    return row


def mark_done(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    period_id: UUID,
    proof: str,
    now: datetime,
) -> DutyPeriod:
    return _close(db, tenant_id, actor_id, period_id, "done", proof, now)


def mark_not_applicable(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    period_id: UUID,
    reason: str,
    now: datetime,
) -> DutyPeriod:
    return _close(db, tenant_id, actor_id, period_id, "not_applicable", reason, now)


def reopen(
    db: Session, *, tenant_id: UUID, actor_id: UUID, period_id: UUID, reason: str
) -> DutyPeriod:
    """What was done was not; the change history keeps the old proof."""
    row = _period(db, tenant_id, period_id)
    why = reason.strip()[:500]
    if row.status == "open" or not why:
        raise ComplianceRefused("reopen a closed period, and say why")
    _audit(
        db,
        tenant_id,
        actor_id,
        "compliance_reporting.period.reopened",
        row.id,
        {"reason": why, "was": row.status, "proof": row.proof},
    )
    row.status, row.proof = "open", None
    row.closed_by_id = row.closed_at = row.proof_source = None
    db.flush()
    return row


def level(period: DutyPeriod, *, today: date, soon_days: int) -> str:
    if period.status != "open":
        return period.status
    if period.due_on < today:
        return "late"
    return "soon" if (period.due_on - today).days <= soon_days else "on time"


def open_periods(
    db: Session, *, tenant_id: UUID, mine: UUID | None = None, limit: int = 200
) -> list[tuple[DutyPeriod, ReportingObligation]]:
    """What is not done, soonest first; ``mine`` narrows to one person's."""
    query = (
        select(DutyPeriod, ReportingObligation)
        .join(
            ReportingObligation,
            (ReportingObligation.tenant_id == DutyPeriod.tenant_id)
            & (ReportingObligation.id == DutyPeriod.obligation_id),
        )
        .where(DutyPeriod.tenant_id == tenant_id, DutyPeriod.status == "open")
        .order_by(DutyPeriod.due_on, ReportingObligation.code)
        .limit(limit)
    )
    if mine is not None:
        query = query.where(ReportingObligation.responsible_party_id == mine)
    return [(period, duty) for period, duty in db.execute(query).all()]


def closed_periods(
    db: Session, *, tenant_id: UUID, limit: int = 30
) -> list[tuple[DutyPeriod, ReportingObligation]]:
    """What was closed last, to see who did it and with what proof."""
    query = (
        select(DutyPeriod, ReportingObligation)
        .join(
            ReportingObligation,
            (ReportingObligation.tenant_id == DutyPeriod.tenant_id)
            & (ReportingObligation.id == DutyPeriod.obligation_id),
        )
        .where(DutyPeriod.tenant_id == tenant_id, DutyPeriod.status != "open")
        .order_by(DutyPeriod.closed_at.desc(), ReportingObligation.code)
        .limit(limit)
    )
    return [(period, duty) for period, duty in db.execute(query).all()]


def soon_days(db: Session, tenant_id: UUID) -> int:
    return int(resolve(db, SOON_DAYS, tenant_id=tenant_id))


__all__ = [
    "CALENDAR_CODE",
    "DAY_OFF",
    "EVENT_WORDS",
    "MANAGER_AFTER",
    "SETTINGS_DOMAIN",
    "SOON_DAYS",
    "SUGGESTED",
    "TELL_BEFORE",
    "TELL_LATE",
    "check_proofs",
    "numbers",
    "record_event",
    "suggest",
    "switch",
    "work_days",
    "add_months",
    "closed_periods",
    "due_date",
    "fill_periods",
    "level",
    "mark_done",
    "mark_not_applicable",
    "open_periods",
    "reopen",
    "set_calendar",
    "set_term",
    "soon_days",
]
