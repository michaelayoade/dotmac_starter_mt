"""Counting what a service used, from its session reports.

A report says the counters of a session at one moment. It counts once however
often it arrives; the use between two reports is worked out from all reports of
the session in the order of their time, so a late or out of order report gives
the same totals. Only what is above the highest counter so far counts. A day is
the company's day. Where no report arrives the use is not known, which is never
read as none, and nothing here stops or charges anybody.

Use belongs to who held the login when it was used, not when it is counted. A
stretch between two reports can't be split by measurement, so no part of one
that crosses a month's end or a change of holder is anybody's: it raises the
highest counter, counts nobody and is kept with its reason and size."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from dotmac_kernel.display import settings_display
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session, aliased

from dotmac_usage.contracts import Conflict
from dotmac_usage.models import (
    UsageDay,
    UsageDayCorrection,
    UsageFeedPlace,
    UsageMeter,
    UsageSessionReport,
)
from dotmac_usage.settings import STALE_HOURS

#: Why a stretch counts nobody. "start" is said with the report; the two others
#: are judged here.
START, MONTH, HOLDER = "start", "month", "holder"
_WHY: Final = {
    START: "start not proven",
    MONTH: "across a month's end",
    HOLDER: "across a change of holder",
}


@dataclass(frozen=True, slots=True)
class SessionReport:
    source: str
    session_ref: str
    service_id: UUID
    reported_at: datetime
    in_total: int
    out_total: int
    #: Who held the login when the session started; None: the same as now.
    began: UUID | None = None
    #: The session said it stopped: silence after it hides nothing.
    ended: bool = False
    #: When the session started, as it says itself; None: not said.
    started: datetime | None = None
    #: "start": nothing proves where its counters began, so they count nobody.
    withheld: str = ""
    #: Whose the service was when the session started; None: not said.
    began_customer: UUID | None = None
    #: The last moment before this report at which the login or the service
    #: changed hands, also back and forth; None: none known.
    changed_at: datetime | None = None


def deltas(totals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """What was used up to each report, from totals in the order of time: only
    what is above the highest so far. A counter that went back counts nothing
    until it passes it: never twice."""
    highest = (0, 0)
    used = []
    for current in totals:
        used.append((max(0, current[0] - highest[0]), max(0, current[1] - highest[1])))
        highest = (max(highest[0], current[0]), max(highest[1], current[1]))
    return used


def day_of(moment: datetime, zone: ZoneInfo) -> date:
    return moment.astimezone(zone).date()


_LOCK: Final = text("SELECT pg_advisory_xact_lock(hashtext(:key))")


def _lock(db: Session, key: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(_LOCK, {"key": key})


def _day(
    db: Session, tenant_id: UUID, service_id: UUID, day: date, customer: UUID | None
) -> UsageDay:
    row = db.scalar(
        select(UsageDay).where(
            UsageDay.tenant_id == tenant_id,
            UsageDay.service_id == service_id,
            UsageDay.day == day,
        )
    )
    if row is None:
        row = UsageDay(
            id=uuid4(),
            tenant_id=tenant_id,
            service_id=service_id,
            customer_id=customer,
            day=day,
            in_bytes=0,
            out_bytes=0,
            correction_bytes=0,
            total_bytes=0,
        )
        db.add(row)
    elif row.customer_id is not None and customer not in (None, row.customer_id):
        row.customer_id = None  # it changed hands: the day belongs to nobody
    return row


def _total_day(db: Session, row: UsageDay) -> None:
    used_in, used_out = db.execute(
        select(
            func.coalesce(func.sum(UsageSessionReport.used_in), 0),
            func.coalesce(func.sum(UsageSessionReport.used_out), 0),
        ).where(
            UsageSessionReport.tenant_id == row.tenant_id,
            UsageSessionReport.service_id == row.service_id,
            UsageSessionReport.day == row.day,
        )
    ).one()
    row.in_bytes, row.out_bytes = int(used_in), int(used_out)
    # a correction can outweigh what is left after use moved to its holder
    row.total_bytes = max(0, row.in_bytes + row.out_bytes + row.correction_bytes)
    held: list[tuple[str | None, int]] = [
        (reason, int(size))
        for reason, size in db.execute(
            select(
                UsageSessionReport.withheld,
                func.sum(UsageSessionReport.held_in + UsageSessionReport.held_out),
            )
            .where(
                UsageSessionReport.tenant_id == row.tenant_id,
                UsageSessionReport.service_id == row.service_id,
                UsageSessionReport.day == row.day,
                UsageSessionReport.held_in + UsageSessionReport.held_out > 0,
            )
            .group_by(UsageSessionReport.withheld)
        )
    ]
    row.unclear_bytes = sum(size for _, size in held)
    row.unclear_why = ", ".join(sorted(_WHY.get(r or "", "") for r, _ in held)) or None
    row.unread_stretches = int(
        db.scalar(
            select(func.count())
            .select_from(UsageSessionReport)
            .where(
                UsageSessionReport.tenant_id == row.tenant_id,
                UsageSessionReport.service_id == row.service_id,
                UsageSessionReport.day == row.day,
                UsageSessionReport.no_stop.is_(True),
            )
        )
        or 0
    )


def record_report(
    db: Session,
    *,
    tenant_id: UUID,
    report: SessionReport,
    customer_id: UUID | None,
    now: datetime,
) -> bool:
    """Count one report; False when it was counted before. Of two reports of
    one moment the higher counts."""
    if report.in_total < 0 or report.out_total < 0:
        raise Conflict("a counter is never negative")
    if report.reported_at.tzinfo is None:
        raise Conflict("a report says its moment with the time zone")
    _lock(db, f"usage:{tenant_id}:{report.source}:{report.session_ref}")
    same = (
        UsageSessionReport.tenant_id == tenant_id,
        UsageSessionReport.source == report.source,
        UsageSessionReport.session_ref == report.session_ref,
    )
    known = db.scalar(
        select(UsageSessionReport).where(
            *same, UsageSessionReport.reported_at == report.reported_at
        )
    )
    if known is not None and (
        report.in_total <= known.in_total and report.out_total <= known.out_total
    ):
        return False
    zone = settings_display(db, tenant_id).timezone
    added = known or UsageSessionReport(
        id=uuid4(),
        tenant_id=tenant_id,
        source=report.source,
        session_ref=report.session_ref,
        service_id=report.service_id,
        holder_service_id=report.service_id,
        began_service_id=report.began or report.service_id,
        ended=report.ended,
        started_at=report.started,
        reported_at=report.reported_at,
        in_total=report.in_total,
        out_total=report.out_total,
        used_in=0,
        used_out=0,
        day=day_of(report.reported_at, zone),
        withheld=report.withheld or None,
        holder_customer_id=customer_id,
        holder_changed_at=report.changed_at,
        held_in=0,
        held_out=0,
    )
    if known is None:
        db.add(added)
    else:
        # of two reports of one moment the higher one's word on its start counts
        if report.in_total >= known.in_total and report.out_total >= known.out_total:
            known.withheld = report.withheld or None
        elif report.withheld:
            known.withheld = report.withheld
        known.in_total = max(known.in_total, report.in_total)
        known.out_total = max(known.out_total, report.out_total)
        known.ended = known.ended or report.ended
    db.flush()
    # only the report added and those after it can change: of the earlier ones
    # the one just before and the highest counter of all are enough
    earlier = (*same, UsageSessionReport.reported_at < added.reported_at)
    before = db.scalar(
        select(UsageSessionReport)
        .where(*earlier)
        .order_by(UsageSessionReport.reported_at.desc())
        .limit(1)
    )
    top_in, top_out = db.execute(
        select(
            func.coalesce(func.max(UsageSessionReport.in_total), 0),
            func.coalesce(func.max(UsageSessionReport.out_total), 0),
        ).where(*earlier)
    ).one()
    rows = db.scalars(
        select(UsageSessionReport)
        .where(*same, UsageSessionReport.reported_at >= added.reported_at)
        .order_by(UsageSessionReport.reported_at)
    ).all()
    was = {row.id: row.withheld for row in rows}
    # only the report added and the one after it have a new stretch: what was
    # judged before stays as it was judged
    for i, row in enumerate(rows[:2]):
        if row.withheld != START:
            row.withheld = _judged(
                rows[i - 1] if i else before, row, zone, report.began_customer
            )
    used = deltas(
        [(int(top_in), int(top_out)), *((r.in_total, r.out_total) for r in rows)]
    )[1:]
    head = rows[0] if before is None else None
    unread_since = None
    if head and (head.in_total or head.out_total) and head.started_at is None:
        # what stood on the counter is of days nobody counted
        used[0] = (0, 0)
        unread_since = day_of(_aware(head.started_at or head.reported_at), zone)
    changed: set[tuple[UUID, date]] = set()
    for row, (used_in, used_out) in zip(rows, used, strict=True):
        row.unread_since = unread_since if row is head else None
        service_id = row.holder_service_id or row.service_id
        held_in, held_out = (used_in, used_out) if row.withheld else (0, 0)
        used_in, used_out = (0, 0) if row.withheld else (used_in, used_out)
        now_held = (
            row.service_id,
            row.used_in,
            row.used_out,
            row.held_in,
            row.held_out,
            was[row.id],
        )
        judged = (service_id, used_in, used_out, held_in, held_out, row.withheld)
        if now_held != judged or row is added:
            changed.add((row.service_id, row.day))
            changed.add((service_id, row.day))
        row.service_id, row.used_in, row.used_out = service_id, used_in, used_out
        row.held_in, row.held_out = held_in, held_out
        # it reports again later: that stretch was read after all
        if row.no_stop and row is not rows[-1]:
            row.no_stop = False
            changed.add((row.service_id, row.day))
    if before is not None and before.no_stop:
        before.no_stop = False
        changed.add((before.service_id, before.day))
    db.flush()
    # a stretch that began with one customer and ends with another is nobody's,
    # also when it is put on a day of the second
    before_hand = db.scalar(
        select(UsageMeter.customer_id).where(
            UsageMeter.tenant_id == tenant_id,
            UsageMeter.service_id == report.service_id,
        )
    )
    changed_hands = (before is not None or len(rows) > 1) and None not in (
        before_hand,
        customer_id,
    )
    changed_hands = changed_hands and before_hand != customer_id
    for service_id, day in sorted(changed):
        _lock(db, f"usage:{tenant_id}:{service_id}")
        held = customer_id
        if service_id != report.service_id:
            held = db.scalar(
                select(UsageMeter.customer_id).where(
                    UsageMeter.tenant_id == tenant_id,
                    UsageMeter.service_id == service_id,
                )
            )
        found = _day(db, tenant_id, service_id, day, held or customer_id)
        if changed_hands and service_id == report.service_id:
            found.customer_id = None
        _total_day(db, found)
    meter = _meter(db, tenant_id, report.service_id, customer_id)
    if meter.last_report_at is None or _later(report.reported_at, meter):
        meter.last_report_at = report.reported_at
        meter.not_known_since = None
        meter.customer_id = customer_id or meter.customer_id
    db.flush()
    return True


def _judged(
    before: UsageSessionReport | None,
    row: UsageSessionReport,
    zone: ZoneInfo,
    began_customer: UUID | None,
) -> str | None:
    """Why the stretch that ends at ``row`` is nobody's; None: it is its
    holder's. The first one of a session begins where the session did."""
    holder = row.holder_service_id or row.service_id
    if before is None:
        since = row.started_at
    else:
        since = before.reported_at
    changed = row.holder_changed_at
    if before is None:
        day = row.day if since is None else day_of(_aware(since), zone)
        former = row.began_service_id or holder
        customer = began_customer or row.holder_customer_id
    else:
        day = before.day
        former = before.holder_service_id or before.service_id
        customer = before.holder_customer_id
    if (day.year, day.month) != (row.day.year, row.day.month):
        return MONTH
    if changed is not None and since is not None and _aware(changed) > _aware(since):
        return HOLDER  # it was another's in between, whoever holds it at both ends
    if former != holder or (
        None not in (customer, row.holder_customer_id)
        and customer != row.holder_customer_id
    ):
        return HOLDER
    return None


def _later(moment: datetime, meter: UsageMeter) -> bool:
    held = meter.last_report_at
    assert held is not None
    if held.tzinfo is None:
        held = held.replace(tzinfo=moment.tzinfo)
    return moment > held


def _meter(
    db: Session, tenant_id: UUID, service_id: UUID, customer: UUID | None
) -> UsageMeter:
    row = db.scalar(
        select(UsageMeter).where(
            UsageMeter.tenant_id == tenant_id, UsageMeter.service_id == service_id
        )
    )
    if row is None:
        row = UsageMeter(
            id=uuid4(),
            tenant_id=tenant_id,
            service_id=service_id,
            customer_id=customer,
        )
        db.add(row)
    return row


def mark_unknown(
    db: Session, *, tenant_id: UUID, now: datetime, stale_hours: int
) -> int:
    """A counter that sent nothing for too long is not known since its last
    report. Nothing else follows from it."""
    rows = db.scalars(
        select(UsageMeter).where(
            UsageMeter.tenant_id == tenant_id,
            UsageMeter.not_known_since.is_(None),
            UsageMeter.last_report_at < now - timedelta(hours=stale_hours),
        )
    ).all()
    for row in rows:
        row.not_known_since = row.last_report_at
    db.flush()
    return len(rows)


def correct_day(
    db: Session,
    *,
    tenant_id: UUID,
    day_id: UUID,
    delta_bytes: int,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> None:
    """A correction is a new entry beside what was counted."""
    row = db.scalar(
        select(UsageDay)
        .where(UsageDay.tenant_id == tenant_id, UsageDay.id == day_id)
        .with_for_update()
    )
    if row is None:
        raise Conflict("that day is not there")
    if not delta_bytes or not reason.strip():
        raise Conflict("say how much and why")
    if row.total_bytes + delta_bytes < 0:
        raise Conflict("a day's use is never negative")
    db.add(
        UsageDayCorrection(
            id=uuid4(),
            tenant_id=tenant_id,
            day_id=row.id,
            delta_bytes=delta_bytes,
            reason=reason.strip(),
            corrected_by=actor_ref,
            corrected_at=now,
        )
    )
    row.correction_bytes += delta_bytes
    row.total_bytes += delta_bytes
    db.flush()


def mark_no_stop(
    db: Session, *, tenant_id: UUID, source: str, session_ref: str
) -> bool:
    """The session is over and said no stop: kept on its last report, so that
    its use is what was read."""
    last = db.scalar(
        select(UsageSessionReport)
        .where(
            UsageSessionReport.tenant_id == tenant_id,
            UsageSessionReport.source == source,
            UsageSessionReport.session_ref == session_ref,
        )
        .order_by(UsageSessionReport.reported_at.desc())
        .limit(1)
        .with_for_update()
    )
    if last is None or last.ended or last.no_stop:
        return False
    last.no_stop = True
    db.flush()
    _total_day(db, _day(db, tenant_id, last.service_id, last.day, None))
    db.flush()
    return True


def used_between(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
) -> int:
    """Bytes confirmed on the days ``first`` to ``last``, both included. Days
    not read and use that is not clear add nothing: ``unread_days`` and the
    days' own figures show them."""
    return int(
        db.scalar(
            select(func.coalesce(func.sum(UsageDay.total_bytes), 0)).where(
                UsageDay.tenant_id == tenant_id,
                UsageDay.service_id == service_id,
                UsageDay.day >= first,
                UsageDay.day <= last,
            )
        )
        or 0
    )


def unclear_between(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
) -> int:
    """Bytes on those days that could not be confirmed as anybody's."""
    return int(
        db.scalar(
            select(func.coalesce(func.sum(UsageDay.unclear_bytes), 0)).where(
                UsageDay.tenant_id == tenant_id,
                UsageDay.service_id == service_id,
                UsageDay.day >= first,
                UsageDay.day <= last,
            )
        )
        or 0
    )


def first_read(db: Session, tenant_id: UUID, service_id: UUID) -> date | None:
    """The day of the first reading held of this service; None: none."""
    return db.scalar(
        select(func.min(UsageSessionReport.day)).where(
            UsageSessionReport.tenant_id == tenant_id,
            UsageSessionReport.service_id == service_id,
        )
    )


def countable_from(db: Session, tenant_id: UUID) -> date | None:
    """The first month counted wholly by the present rule, where reports from
    before it are held; None: every month is."""
    placed = db.scalar(
        select(UsageFeedPlace.countable_from).where(
            UsageFeedPlace.tenant_id == tenant_id
        )
    )
    last = db.scalar(
        select(func.max(UsageSessionReport.day)).where(
            UsageSessionReport.tenant_id == tenant_id,
            UsageSessionReport.carried.is_(True),
        )
    )
    found = [placed] if placed else []
    if last is not None:
        found.append(_next_month(last))
    return max(found) if found else None


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def upgraded_from(db: Session, tenant_id: UUID, now: datetime) -> date | None:
    """Where days of use are held before anything was read here, also days an
    earlier step carried with no report: the first month that may be charged, the
    next one; None: nothing is held."""
    if not db.scalar(select(exists().where(UsageDay.tenant_id == tenant_id))):
        return None
    return _next_month(day_of(now, settings_display(db, tenant_id).timezone))


def read_place(db: Session, tenant_id: UUID) -> datetime | None:
    """How far the kept reports were read; None: nothing was read yet."""
    held = db.scalar(
        select(UsageFeedPlace.read_to).where(UsageFeedPlace.tenant_id == tenant_id)
    )
    return None if held is None else _aware(held)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _server_silent_days(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    last: date,
    now: datetime,
    stale: timedelta,
    zone: ZoneInfo,
) -> set[date]:
    """The days on which a server the service reports from sent nothing at all,
    of anyone, for longer than the setting: what began and ended then was never
    read."""
    mine = (
        UsageSessionReport.tenant_id == tenant_id,
        UsageSessionReport.service_id == service_id,
    )
    sources = set(
        db.scalars(
            select(UsageSessionReport.source)
            .where(
                *mine,
                UsageSessionReport.day >= first,
                UsageSessionReport.day <= last,
            )
            .distinct()
        )
    )
    before_period = db.scalar(
        select(UsageSessionReport.source)
        .where(*mine, UsageSessionReport.day < first)
        .order_by(UsageSessionReport.reported_at.desc())
        .limit(1)
    )
    if before_period is not None:
        sources.add(before_period)
    start = datetime.combine(first, datetime.min.time(), tzinfo=zone)
    end = min(
        now,
        datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=zone),
    )
    found: set[date] = set()

    def gap(since: datetime, until: datetime) -> None:
        day = max(first, day_of(since, zone))
        while day <= min(last, day_of(until, zone)):
            found.add(day)
            day += timedelta(days=1)

    for source in sources:
        theirs = (
            UsageSessionReport.tenant_id == tenant_id,
            UsageSessionReport.source == source,
        )
        previous = db.scalar(
            select(func.max(UsageSessionReport.reported_at)).where(
                *theirs, UsageSessionReport.reported_at < start
            )
        )
        # one row for each hour that had a report, not every report
        for low, high in db.execute(
            select(
                func.min(UsageSessionReport.reported_at),
                func.max(UsageSessionReport.reported_at),
            )
            .where(
                *theirs,
                UsageSessionReport.reported_at >= start,
                UsageSessionReport.reported_at < end,
            )
            .group_by(
                UsageSessionReport.day,
                func.extract("hour", UsageSessionReport.reported_at),
            )
            .order_by(func.min(UsageSessionReport.reported_at))
        ):
            if previous is not None and _aware(low) - _aware(previous) > stale:
                gap(_aware(previous), _aware(low))
            previous = high
        if previous is not None and end - _aware(previous) > stale:
            gap(_aware(previous), end)
    return found


def unread_days(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    last: date,
    *,
    now: datetime,
) -> list[date]:
    """The days of the period that were not read: all of them where nothing was
    ever counted by its end; those a server sent nothing at all; those from the
    last report of a session, not yet over, silent too long."""
    zone = settings_display(db, tenant_id).timezone
    today = day_of(now, zone)

    def days(since: date) -> set[date]:
        day, out = max(first, since), set[date]()
        while day <= min(last, today):
            out.add(day)
            day += timedelta(days=1)
        return out

    mine = (
        UsageSessionReport.tenant_id == tenant_id,
        UsageSessionReport.service_id == service_id,
        UsageSessionReport.day <= last,
    )
    if not db.scalar(select(exists().where(*mine))):
        return sorted(days(first))
    if today < first:
        return []
    stale = timedelta(
        hours=int(
            str(
                resolve_value(
                    db, STALE_HOURS.domain, STALE_HOURS.key, tenant_id=tenant_id
                )
            )
        )
    )
    found = _server_silent_days(
        db, tenant_id, service_id, first, last, now, stale, zone
    )
    later = aliased(UsageSessionReport)
    since = db.scalar(
        select(func.min(UsageSessionReport.day)).where(
            *mine,
            # rows from before don't say whether their session stopped
            UsageSessionReport.holder_service_id.is_not(None),
            UsageSessionReport.ended.is_(False),
            UsageSessionReport.no_stop.is_(False),
            UsageSessionReport.reported_at < now - stale,
            ~exists().where(
                later.tenant_id == UsageSessionReport.tenant_id,
                later.source == UsageSessionReport.source,
                later.session_ref == UsageSessionReport.session_ref,
                later.reported_at > UsageSessionReport.reported_at,
            ),
        )
    )
    if since is not None:
        found |= days(since)
    for unread_since, reported_on in db.execute(
        select(UsageSessionReport.unread_since, UsageSessionReport.day).where(
            UsageSessionReport.tenant_id == tenant_id,
            UsageSessionReport.service_id == service_id,
            UsageSessionReport.unread_since <= last,
            UsageSessionReport.day >= first,
        )
    ):
        day = max(first, unread_since)
        while day <= min(last, reported_on):
            found.add(day)
            day += timedelta(days=1)
    for before, after in _session_gaps(db, tenant_id, service_id, first, stale):
        day = max(first, day_of(before, zone))
        while day <= min(last, day_of(after, zone)):
            found.add(day)
            day += timedelta(days=1)
    return sorted(found)


def _session_gaps(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, stale: timedelta
) -> list[tuple[datetime, datetime]]:
    """Stretches of this service longer than the setting between two reports of
    one session: all their use stands on the later day, so none of their days is
    read. After a report that said stop, the number is another session's."""
    report = UsageSessionReport
    session = {
        "partition_by": (report.source, report.session_ref),
        "order_by": report.reported_at,
    }
    mine = aliased(report)
    paired = (
        select(
            report.service_id,
            report.day,
            report.reported_at,
            func.lag(report.reported_at, type_=report.reported_at.type)
            .over(**session)
            .label("before"),
            func.lag(report.ended, type_=report.ended.type)
            .over(**session)
            .label("stopped"),
        )
        .where(
            report.tenant_id == tenant_id,
            exists().where(
                mine.tenant_id == report.tenant_id,
                mine.source == report.source,
                mine.session_ref == report.session_ref,
                mine.service_id == service_id,
                mine.day >= first,
            ),
        )
        .subquery()
    )
    return [
        (_aware(before), _aware(after))
        for after, before, stopped in db.execute(
            select(paired.c.reported_at, paired.c.before, paired.c.stopped).where(
                paired.c.service_id == service_id,
                paired.c.day >= first,
                paired.c.before.is_not(None),
            )
        )
        if not stopped and _aware(after) - _aware(before) > stale
    ]


def others_days(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    customer_id: UUID | None,
    first: date,
    last: date,
) -> list[date]:
    """The days whose use is not ``customer_id``'s, so is not theirs to pay."""
    return [
        day
        for day, holder in db.execute(
            select(UsageDay.day, UsageDay.customer_id)
            .where(
                UsageDay.tenant_id == tenant_id,
                UsageDay.service_id == service_id,
                UsageDay.day >= first,
                UsageDay.day <= last,
                UsageDay.total_bytes != 0,
            )
            .order_by(UsageDay.day)
        )
        if customer_id is None or holder != customer_id
    ]


def take_in(
    db: Session,
    *,
    tenant_id: UUID,
    reports: Iterable[tuple[SessionReport, UUID | None]],
    now: datetime,
) -> int:
    counted = 0
    for report, customer_id in reports:
        counted += record_report(
            db,
            tenant_id=tenant_id,
            report=report,
            customer_id=customer_id,
            now=now,
        )
    return counted


__all__ = [
    "SessionReport",
    "correct_day",
    "countable_from",
    "day_of",
    "deltas",
    "first_read",
    "mark_unknown",
    "others_days",
    "read_place",
    "record_report",
    "take_in",
    "unclear_between",
    "unread_days",
    "upgraded_from",
    "used_between",
]
