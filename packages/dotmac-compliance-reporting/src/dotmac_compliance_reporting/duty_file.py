"""The duty's own file: made when a period has ended, from a published layout,
and waiting to be looked at.

"Send by itself" never catches up: only a period that ended after the switch
went on and after the job first ran for the duty, and none where more than one
ended period is waiting. Figures that are not complete wait for a person.

"Send by itself", off at start, is for one duty and one outside address set by
an administrator, and only where the connection chosen to send report e-mails is
on. Then the
file the duty made goes, only when its checks find no fault, is recorded like a
person's sending with the duty as the sender, and the holders of the duty are
told.

The module that makes files contributes to ``compliance_reporting.file_makers``
a ``Partner`` whose target has ``choices(db, tenant_id, person_id)``,
``address(text) -> str``, ``make(db, tenant_id, person_id, source, first, last,
now) -> Made`` and ``send(db, tenant_id, person_id, made, address, now)``.
``Made.rights`` are the rights of the data in the file; the file asks them of
whoever opens it. No rights named: the file is not made.
Without it nothing is offered and nothing is made. Everything is done as the
person who set the duty's file, with their rights at that moment.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import channels
from dotmac_kernel.audit_record import acting_for
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import keep_staff_file, resource_of
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Party, PartyRoleGrant, Tenant
from dotmac_kernel.person_now import person_now
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import holders, regulator_figures, sent
from dotmac_compliance_reporting.models import (
    DutyPeriod,
    ReportingObligation,
    SentFile,
)

FILE_MAKERS_POINT: Final = "compliance_reporting.file_makers"
#: Who knows that the figures of some days are not complete. A ``Partner`` whose
#: target has ``open_in(db, tenant_id, first, last) -> list[str]``.
FIGURES_POINT: Final = "compliance_reporting.figures_open"
#: All that is said of why figures hold a file: never which items are open, how
#: many, or whose.
FIGURES_UNKNOWN: Final = "nothing here can say whether its figures are complete"
FIGURES_STILL_OPEN: Final = (
    "the month still has open items; whoever keeps the accounts sees which"
)
logger = logging.getLogger(__name__)
#: Said where a look is asked for and the file asks more than the duty does.
_OPENS: Final = " It opens for who may read every figure in it."
NO_CONNECTION: Final = "no connection is chosen and on to send report e-mails"
_DO: Final = "compliance_reporting.calendar.do"

#: ``(db, tenant, duty, holders, key, words)``; installed where notices are sent.
Told = Callable[..., None]
_told: list[Told] = []


def on_told(told: Told) -> None:
    if told not in _told:
        _told.append(told)


class FileRefused(DomainError):
    """Why the duty's file cannot be set; a stable word."""

    def __init__(self, message: str) -> None:
        super().__init__(message, refusal="duty_file_refused")


def _maker() -> Any:
    try:
        found = active_contributions(FILE_MAKERS_POINT)
    except ContributionError:
        return None
    return next((entry.target for entry in found), None)  # type: ignore[attr-defined]


def _mail_connected(db: Session, tenant_id: UUID) -> bool:
    """Whether the connection chosen for report e-mails (the kind the file goes
    as) is on. Without one nothing is sent by itself."""
    return channels.would_send(db, tenant_id, channels.EMAIL, "report")


def choices(db: Session, tenant_id: UUID, person_id: UUID) -> list[tuple[str, str]]:
    maker = _maker()
    return [] if maker is None else list(maker.choices(db, tenant_id, person_id))


def set_file(
    db: Session,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    duty_id: UUID,
    source: str,
    send_to: str,
    by_itself: bool,
    today: date,
    days: int | None = None,
) -> None:
    """``source`` empty: a person adds the file again. Whoever sets it must be
    able to take that data out in a file: the file is made, and sent, as them."""
    if days is not None and not 0 <= days <= 366:
        raise FileRefused("0 to 366 days after the period")
    duty = db.scalar(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.id == duty_id,
        )
        .with_for_update()
    )
    if duty is None:
        raise FileRefused("choose a published layout you may take out in a file")
    maker = _maker()
    if source and maker is None:
        raise FileRefused("nothing here makes files")
    if source and source not in dict(maker.choices(db, tenant_id, actor_id)):
        raise FileRefused("choose a published layout you may take out in a file")
    address = ""
    if send_to:
        address = "" if maker is None else maker.address(send_to)
        if not address:
            raise FileRefused("give one e-mail address")
    if by_itself and not (source and address):
        raise FileRefused("to send by itself it needs a layout and an address")
    if by_itself and days is None:
        raise FileRefused("to send by itself say how many days after the period")
    if by_itself and not _mail_connected(db, tenant_id):
        raise FileRefused(NO_CONNECTION)
    if by_itself and duty.proof_needed:  # nothing of this duty goes by itself
        raise FileRefused("this duty needs proof of filing: a person sends it")
    if not by_itself:
        duty.send_since = None
    elif not duty.send_by_itself or duty.send_since is None:
        duty.send_since = today  # switched on now
    layout, _, data = source.partition(" ")
    duty.file_layout = layout or None
    duty.file_data = data or None
    duty.file_by = actor_id if source else None
    duty.file_since = today if source else None
    duty.send_to = address or None
    duty.file_days = days
    duty.file_not_made = None
    duty.send_by_itself = by_itself
    db.flush()


def waiting(
    db: Session, tenant_id: UUID, today: date, *, period_id: UUID | None = None
) -> list[tuple[UUID, UUID]]:
    """(duty, period) of every period whose file is due to be made: ended, and
    the duty's days after it have passed."""
    rows = db.execute(
        select(
            ReportingObligation.id,
            DutyPeriod.id,
            DutyPeriod.period_end,
            ReportingObligation.file_days,
        )
        .join(DutyPeriod, DutyPeriod.obligation_id == ReportingObligation.id)
        .where(
            ReportingObligation.tenant_id == tenant_id,
            DutyPeriod.tenant_id == tenant_id,
            ReportingObligation.active.is_(True),
            ReportingObligation.file_by.is_not(None),
            DutyPeriod.status == "open",
            DutyPeriod.period_end < today,
            DutyPeriod.period_end >= ReportingObligation.file_since,
            *(() if period_id is None else (DutyPeriod.id == period_id,)),
            ~exists().where(
                SentFile.tenant_id == tenant_id, SentFile.period_id == DutyPeriod.id
            ),
        )
        .order_by(DutyPeriod.period_end)
    ).all()
    return [
        (duty, period)
        for duty, period, end, days in rows
        if end < today - timedelta(days=days or 0)
    ]


def _first_run(db: Session, tenant_id: UUID, today: date) -> None:
    """Note the first run for each duty that has a file."""
    for duty in db.scalars(
        select(ReportingObligation).where(
            ReportingObligation.tenant_id == tenant_id,
            ReportingObligation.active.is_(True),
            ReportingObligation.file_by.is_not(None),
            ReportingObligation.file_job_since.is_(None),
        )
    ):
        duty.file_job_since = today
    db.flush()


def _standstill(
    db: Session, tenant_id: UUID, found: list[tuple[UUID, UUID]]
) -> set[UUID]:
    """The periods of duties that send by themselves and have more than one
    waiting: made, none sent, one line. The duty's day moves past them, so one
    left over by a failed run does not go later either."""
    periods: dict[UUID, list[UUID]] = {}
    for duty_id, period_id in found:
        periods.setdefault(duty_id, []).append(period_id)
    held: set[UUID] = set()
    for duty_id, waiting_ones in periods.items():
        if len(waiting_ones) < 2:
            continue
        duty = db.get(ReportingObligation, duty_id)
        if duty is None or duty.tenant_id != tenant_id or not duty.send_by_itself:
            continue
        last = db.scalar(
            select(func.max(DutyPeriod.period_end)).where(
                DutyPeriod.tenant_id == tenant_id, DutyPeriod.id.in_(waiting_ones)
            )
        )
        duty.send_since = last + timedelta(days=1)
        held.update(waiting_ones)
        _tell(
            db,
            duty,
            f"compliance.file:{duty.id}:waiting:{last}",
            f"{len(waiting_ones)} periods were waiting: none of their files is "
            "sent by itself. Look at each and send it.",
        )
    return held


def _figures_open(db: Session, tenant_id: UUID, first: date, last: date) -> list[str]:
    """Empty only where somebody answered that the figures are complete."""
    try:
        found = active_contributions(FIGURES_POINT)
    except ContributionError:
        return [FIGURES_UNKNOWN]
    if not found:
        return [FIGURES_UNKNOWN]
    open_items: list[str] = []
    for entry in found:
        try:
            with db.begin_nested():
                target: Any = entry.target  # type: ignore[attr-defined]
                open_items += target.open_in(db, tenant_id, first, last)
        except Exception:  # not known is not complete
            logger.exception("compliance: nobody could say whether figures are open")
            return [FIGURES_UNKNOWN]
    return [FIGURES_STILL_OPEN] if open_items else []


def _why_held(
    db: Session,
    duty: ReportingObligation,
    period: DutyPeriod,
    made: Any,
) -> str:
    """Why this file waits for a person, or "" where it may go by itself."""
    since = duty.file_job_since
    if since is None or period.period_end < max(since, duty.send_since or since):
        return "it ended before sending by itself was on for this duty"
    if made.faults:
        return f"to check: {made.faults}"
    if made.unconfirmed:
        return "its layout has a new version nobody has confirmed"
    # the books are asked about only for a file that may hold an amount; a maker
    # that says nothing may
    if getattr(made, "money", True) and (
        open_ := _figures_open(
            db, duty.tenant_id, period.period_start, period.period_end
        )
    ):
        return "; ".join(open_)
    if not _mail_connected(db, duty.tenant_id):
        return NO_CONNECTION
    return ""


def _with_the_right(db: Session, tenant_id: UUID) -> set[UUID]:
    """Who works here and may do duties: told where nobody holds one."""
    tenant = db.get(Tenant, tenant_id)
    granted = db.scalars(
        select(PartyRoleGrant.party_id)
        .where(PartyRoleGrant.tenant_id == tenant_id)
        .distinct()
        .limit(1000)
    ).all()
    found = set()
    for person_id in granted:
        party = person_now(db, tenant_id, person_id, STAFF)
        if tenant is None or party is None:
            continue
        if authorize_party(db, tenant=tenant, party=party, code=_DO):
            found.add(person_id)
    return found


def _tell(db: Session, duty: ReportingObligation, key: str, said: str) -> None:
    """The duty's holders; else whoever set its file, if they still work here;
    else those who may do duties."""
    people = holders.holders(db, duty.tenant_id, duty)
    if not people and duty.file_by is not None:
        if holders.works(db, duty.tenant_id, duty.file_by):
            people = {duty.file_by}
    people = people or _with_the_right(db, duty.tenant_id)
    for told in _told:
        try:
            with db.begin_nested():
                told(db, duty.tenant_id, duty, people, key, said)
        except Exception:  # the file and its record stand
            logger.exception("compliance: nobody could be told of a duty's file")


def settle(db: Session, tenant_id: UUID, row_id: UUID, now: datetime) -> None:
    """A file on its way: sent once its message has gone, back where it failed."""
    maker = _maker()
    row = db.scalar(
        select(SentFile)
        .where(SentFile.tenant_id == tenant_id, SentFile.id == row_id)
        .with_for_update()
    )
    if maker is None or row is None or row.status != sent.ON_ITS_WAY:
        return
    state = maker.state(db, tenant_id, row.dispatch_id, now)
    if state not in ("sent", "failed", "unknown"):
        return
    period = db.get(DutyPeriod, row.period_id)
    duty = None if period is None else db.get(ReportingObligation, period.obligation_id)
    how = row.sent_how or ""
    if state == "unknown":  # it stays on its way: a second one could go twice
        said = (
            "It is not known whether its file went: ask the receiver. Who manages "
            "duties then records that it went, or that it did not."
        )
    elif state == "sent":
        sent.arrived(db, row, now=now)
        said = f"Its file was sent. {how}"
    else:
        sent.not_arrived(db, row)
        row.held_why = "the message failed"
        said = "Its file was not sent: the message failed. Look at it and send it."
    if duty is not None:
        _tell(db, duty, f"compliance.file:{row.id}:{state}", said)


def may_be_said(db: Session, tenant_id: UUID, row: SentFile, now: datetime) -> None:
    """A person says what became of a message only where the mail can't."""
    maker = _maker()
    if maker is None or row.dispatch_id is None:
        return
    state = maker.state(db, tenant_id, row.dispatch_id, now)
    if state != "unknown":
        raise FileRefused("the mail can still say what became of it: wait")


def _context(
    db: Session, tenant_id: UUID, person: UUID, item: Any, now: datetime
) -> ListContext:
    """The person's rights over a sent file as they are now, and no other."""
    tenant = db.get(Tenant, tenant_id)
    party = person_now(db, tenant_id, person, STAFF)
    kind = item.model.__kind__
    held = (
        frozenset(
            code
            for code in (kind.read, kind.change)
            if authorize_party(db, tenant=tenant, party=party, code=code)
        )
        if tenant is not None and party is not None
        else frozenset()
    )
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=party,
        actor_id=str(person),
        now=now,
        permissions=held,
        audience=STAFF,
    )


def _with_money(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    period: DutyPeriod,
    now: datetime,
    made: Any,
) -> Any:
    """The regulator's figures are chosen by a setting, so whether the file holds
    an amount is judged file by file."""
    if not hasattr(made, "money") or not regulator_figures.without_amounts(
        db,
        tenant_id,
        sent.viewer_now(db, tenant_id, person),
        first=period.period_start,
        last=period.period_end,
        now=now,
        columns=made.fields,
    ):
        return made
    return replace(made, money=False)


def _with_holes(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    period: DutyPeriod,
    now: datetime,
    made: Any,
) -> Any:
    """A figure the file is without is a fault of the file: it then waits for a
    person and never goes by itself."""
    missing = regulator_figures.holes(
        db,
        tenant_id,
        sent.viewer_now(db, tenant_id, person),
        first=period.period_start,
        last=period.period_end,
        now=now,
        columns=made.fields,
    )
    if not missing:
        return made
    said = "no figure for " + ", ".join(missing)
    return replace(made, faults="; ".join(filter(None, (made.faults, said))))


def _make(
    db: Session,
    duty: ReportingObligation,
    period: DutyPeriod,
    now: datetime,
    *,
    in_batch: bool = False,
) -> None:
    """One period, inside ``acting_for`` of ``duty.file_by``."""
    maker, item, person = _maker(), resource_of(sent.RECORD_TYPE), duty.file_by
    if maker is None or item is None or person is None:
        return
    # under the period's lock, everything asked again: a person may have recorded
    # a sending, switched the duty off or closed the period since the run began
    db.scalar(
        select(DutyPeriod.id)
        .where(DutyPeriod.tenant_id == duty.tenant_id, DutyPeriod.id == period.id)
        .with_for_update()
    )
    if not waiting(
        db, duty.tenant_id, company_day(db, duty.tenant_id, now), period_id=period.id
    ):
        return
    ctx = _context(db, duty.tenant_id, person, item, now)
    made = maker.make(
        db,
        duty.tenant_id,
        person,
        f"{duty.file_layout} {duty.file_data}",
        period.period_start,
        period.period_end,
        now,
    )
    if duty.file_data == regulator_figures.DATA.code:
        made = _with_holes(db, duty.tenant_id, person, period, now, made)
        made = _with_money(db, duty.tenant_id, person, period, now, made)
    # a file nobody could be kept from opening is not made at all
    if not getattr(made, "rights", ()):
        name = getattr(made, "unknown", "") or duty.file_data
        raise FileRefused(
            f"the list {name} has no known right, so who may open its file "
            "can't be said"
        )
    row_id = sent.start(
        db, tenant_id=duty.tenant_id, actor_id=person, period_id=period.id
    )
    row = db.get(SentFile, row_id)
    assert row is not None
    # who opens it holds the rights of what it holds
    duty.file_not_made = None
    rights = set(made.rights)
    opens = ""
    if duty.file_data == regulator_figures.DATA.code:  # and of what it holds
        viewer = sent.viewer_now(db, duty.tenant_id, person)
        figures = regulator_figures.rights_of(db, duty.tenant_id, viewer)
        rights.update(figures)
        opens = _OPENS if figures else ""
    row.data_rights = " ".join(sorted(rights))
    db.flush()
    # the rules of a file added by hand: the right to do it, and its status
    # (the ending is put on by the files)
    name = f"{duty.code}-{period.period_end.isoformat()}"
    keep_staff_file(ctx, item, row_id, made.content, name)
    key = f"compliance.file:{period.id}"
    if not (duty.send_by_itself and duty.send_to):
        said = "Its file is made and waits to be looked at."
        if made.faults:
            said = f"{said} To check: {made.faults}."
        _tell(db, duty, key, said + opens)
        return
    why = (
        "more than one ended period was waiting"
        if in_batch
        else _why_held(db, duty, period, made)
    )
    if why:
        row.held_why = why[:300]
        db.flush()
        if not in_batch:  # a batch is told in one line
            said = f"Its file was not sent: {why}. Look at it.{opens}"
            _tell(db, duty, key, said)
        return
    tenant = db.get(Tenant, duty.tenant_id)
    words = (
        f"{getattr(tenant, 'name', '')} sends the attached file: {duty.title}, "
        f"{period.period_start} to {period.period_end}."
    )
    try:  # a refused message leaves the file waiting to be looked at
        with db.begin_nested():
            message = maker.send(
                db, duty.tenant_id, person, made, duty.send_to, now, words
            )
    except DomainError as refused:
        row.held_why = str(refused)[:300]
        said = f"Its file was not sent: {refused}. Look at it.{opens}"
        _tell(db, duty, key, said)
        return
    party = db.get(Party, person)
    who = str(getattr(party, "display_name", person))
    sent.queue(
        db,
        row,
        dispatch_id=message,
        actor_id=person,
        how=f"E-mail to {duty.send_to}",
        by_duty=f"By the duty, switched on by {who}",
    )


def run_duty_files(sessions: Any, scope: TenantScope, run_context: Any) -> Any:
    now = run_context.started_at
    with sessions.transaction() as db:
        on_way = list(
            db.scalars(
                select(SentFile.id)
                .where(
                    SentFile.tenant_id == scope.tenant_id,
                    SentFile.status == sent.ON_ITS_WAY,
                )
                .limit(100)
            )
        )
    for row_id in on_way:
        try:  # one file's fault is its own
            with sessions.transaction() as db:
                settle(db, scope.tenant_id, row_id, now)
        except Exception:
            logger.exception("compliance: a sent file could not be settled")
    with sessions.transaction() as db:
        _first_run(db, scope.tenant_id, company_day(db, scope.tenant_id, now))
        found = waiting(db, scope.tenant_id, company_day(db, scope.tenant_id, now))
        batch = _standstill(db, scope.tenant_id, found)
    made = 0
    for duty_id, period_id in found[:100]:
        with sessions.transaction() as db:
            duty = db.get(ReportingObligation, duty_id)
            period = db.get(DutyPeriod, period_id)
            if duty is None or period is None or duty.file_by is None:
                continue
            try:
                with (
                    db.begin_nested(),
                    acting_for(
                        db,
                        person_id=duty.file_by,
                        audience=STAFF,
                        stored=duty.id,
                        label=f"The duty {duty.code}",
                        tenant_id=scope.tenant_id,
                    ),
                ):
                    _make(db, duty, period, now, in_batch=period_id in batch)
                made += 1
            except Exception as problem:  # one duty's fault is its own
                words = (
                    str(problem)
                    if isinstance(problem, DomainError)
                    else type(problem).__name__
                )
                mark = sha256(words.encode()).hexdigest()[:12]
                said = f"Its file could not be made: {words}."
                duty.file_not_made = words[:300]
                _tell(db, duty, f"compliance.file:{period.id}:{mark}", said)
    return JobOutcome(detail=f"files {made}", counters={"files": made})


__all__ = [
    "FILE_MAKERS_POINT",
    "FileRefused",
    "choices",
    "may_be_said",
    "on_told",
    "run_duty_files",
    "set_file",
    "settle",
    "waiting",
]
