"""Reads for reports over tickets. Plain queries; nothing here writes or locks.

Every function takes ``scope`` as a keyword and runs in the CALLER's session.
They return plain typed values, so a report module reads them through its own
port without importing this one, and ``ticket_facts_select`` hands out the one
select another module's read may join on.

Rules the figures keep:

* A ticket is *opened* when it says so (``opened_at``), else when it was created.
* A ticket is *finished* when it was resolved or closed (the first of the two).
  A reopened ticket is not finished again until it is finished again.
* Merged tickets are left out of every figure (their content lives on the
  ticket they were merged into); ``exclude_statuses`` says otherwise.
* ``open_at`` reads the status history, so a ticket that was finished and then
  reopened is counted open at a moment before it was finished and again after
  the reopening. A ticket with no status history (imported without it) is
  judged by its finishing time.
* Nothing here reads names or text a person typed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import Session, aliased

from dotmac_ticketing.lifecycle import Status, is_open
from dotmac_ticketing.models import TenantTicket, TenantTicketChange, TicketCategory

Group = Literal["team", "person", "channel", "category", "priority", "month"]
GROUPS: tuple[str, ...] = ("team", "person", "channel", "category", "priority", "month")

#: What a figure leaves out unless told otherwise.
DEFAULT_EXCLUDED: tuple[str, ...] = (Status.MERGED.value,)

_T = TenantTicket
_OPENED = func.coalesce(_T.opened_at, _T.created_at)
_FINISHED = func.coalesce(_T.resolved_at, _T.closed_at)
_FINISHED_VALUES = (Status.RESOLVED.value, Status.CLOSED.value)
_OPEN_VALUES = sorted(s.value for s in Status if is_open(s))


@dataclass(frozen=True, slots=True)
class Figure:
    """One row of a grouped count. ``key`` is None for tickets with no value."""

    key: str | None
    count: int


@dataclass(frozen=True, slots=True)
class AgeBucket:
    """Open tickets whose age in whole days is ``from_days`` or more and less
    than ``to_days`` (None: no upper bound)."""

    from_days: int
    to_days: int | None
    count: int


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None:
        raise BadRequestError(f"{name} must carry a time zone")
    return value


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise BadRequestError(f"unknown time zone {name!r}") from exc
    return name


def _kept(tenant: UUID, exclude_statuses: Sequence[str]) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = [_T.tenant_id == tenant]
    if exclude_statuses:
        where.append(_T.status.not_in(list(exclude_statuses)))
    return where


def _kept_at(
    tenant: UUID, exclude_statuses: Sequence[str], moment: datetime
) -> list[ColumnElement[bool]]:
    """Which tickets count, judged by the status the history gave them at
    ``moment`` (a past figure never changes because of a LATER merge or
    cancel). A ticket with no history line falls back to its current status."""
    where: list[ColumnElement[bool]] = [_T.tenant_id == tenant]
    if exclude_statuses:
        excluded = list(exclude_statuses)
        status = _status_at(moment)
        where.append(
            case(
                (status.is_(None), _T.status.not_in(excluded)),
                else_=status.not_in(excluded),
            )
        )
    return where


def _status_at(moment: datetime) -> ColumnElement[str | None]:
    """The status the history last gave the ticket at or before ``moment``. When
    every status line is LATER than ``moment`` (an import that came without its
    early history), the first of those lines' old value is what it was."""
    c = TenantTicketChange
    last_before = (
        select(c.new_value)
        .where(
            c.tenant_id == _T.tenant_id,
            c.ticket_id == _T.id,
            c.field == "status",
            c.effective_at <= moment,
        )
        .order_by(
            c.effective_at.desc(),
            c.ticket_version.desc().nulls_last(),
            c.line_no.desc().nulls_last(),
            c.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    first_after = (
        select(c.old_value)
        .where(
            c.tenant_id == _T.tenant_id,
            c.ticket_id == _T.id,
            c.field == "status",
            c.effective_at > moment,
        )
        .order_by(
            c.effective_at.asc(),
            c.ticket_version.asc().nulls_first(),
            c.line_no.asc().nulls_first(),
            c.id.asc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    has_before = (
        select(literal(1))
        .where(
            c.tenant_id == _T.tenant_id,
            c.ticket_id == _T.id,
            c.field == "status",
            c.effective_at <= moment,
        )
        .exists()
    )
    return case((has_before, last_before), else_=first_after)


def _before(line):  # type: ignore[no-untyped-def]
    """The status the history had just before ``line`` (a status line of the same
    ticket), or None when it is the first."""
    p = aliased(TenantTicketChange)
    return (
        select(p.new_value)
        .where(
            p.tenant_id == line.tenant_id,
            p.ticket_id == line.ticket_id,
            p.field == "status",
            or_(
                p.effective_at < line.effective_at,
                and_(
                    p.effective_at == line.effective_at,
                    p.id != line.id,
                    func.coalesce(p.line_no, -1) < func.coalesce(line.line_no, -1),
                ),
            ),
        )
        .order_by(
            p.effective_at.desc(),
            p.ticket_version.desc().nulls_last(),
            p.line_no.desc().nulls_last(),
            p.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )


def open_at(
    db: Session,
    *,
    scope: TenantScope,
    moment: datetime,
    exclude_statuses: Sequence[str] = DEFAULT_EXCLUDED,
) -> int:
    """How many tickets were open at ``moment``: opened by then and, by the
    status history, in an open status."""
    _aware(moment, "moment")
    status = _status_at(moment)
    no_history = status.is_(None)
    excluded = list(exclude_statuses)
    # A past day is judged by the state on that day: a ticket merged or
    # cancelled LATER is still counted open on a day it was open. Only a ticket
    # with no history at all falls back to its current status and its dates.
    open_by_history = status.in_(_OPEN_VALUES)
    if excluded:
        open_by_history = and_(open_by_history, status.not_in(excluded))
    open_by_dates = or_(
        and_(_FINISHED.is_(None), _T.status.in_(_OPEN_VALUES)), _FINISHED > moment
    )
    if excluded:
        open_by_dates = and_(open_by_dates, _T.status.not_in(excluded))
    statement = (
        select(func.count())
        .select_from(_T)
        .where(
            _T.tenant_id == _tenant(scope),
            _OPENED <= moment,
            case((no_history, open_by_dates), else_=open_by_history),
        )
    )
    return int(db.scalar(statement) or 0)


def open_by_age(
    db: Session,
    *,
    scope: TenantScope,
    bounds: Sequence[int],
    at: datetime | None = None,
    exclude_statuses: Sequence[str] = DEFAULT_EXCLUDED,
) -> tuple[AgeBucket, ...]:
    """The tickets open now (or at ``at``, by their current status) in buckets by
    age in whole days. ``bounds`` (1, 3, 7) makes 0-1, 1-3, 3-7 and 7 and more."""
    edges = sorted({int(b) for b in bounds})
    if not edges or edges[0] < 1:
        raise BadRequestError("bounds must be positive whole days")
    now = _aware(at, "at") if at is not None else datetime.now(UTC)
    age = func.floor(func.extract("epoch", literal(now) - _OPENED) / 86400)
    lows = [0, *edges]
    highs: list[int | None] = [*edges, None]
    bucket = case(
        *[
            (and_(age >= lo, age < hi) if hi is not None else (age >= lo), i)
            for i, (lo, hi) in enumerate(zip(lows, highs, strict=True))
        ],
        else_=0,
    )
    rows = db.execute(
        select(bucket.label("b"), func.count())
        .select_from(_T)
        .where(
            *_kept(_tenant(scope), exclude_statuses),
            _T.status.in_(_OPEN_VALUES),
            _OPENED <= now,
        )
        .group_by("b")
    ).all()
    counts = {int(b): int(n) for b, n in rows}
    return tuple(
        AgeBucket(lo, hi, counts.get(i, 0))
        for i, (lo, hi) in enumerate(zip(lows, highs, strict=True))
    )


def _grouped(
    db: Session,
    scope: TenantScope,
    group: str,
    moment_column: ColumnElement[datetime],
    start: datetime,
    end: datetime,
    tz: str,
    exclude_statuses: Sequence[str],
    extra: Sequence[ColumnElement[bool]] = (),
) -> tuple[Figure, ...]:
    if group not in GROUPS:
        raise BadRequestError(f"cannot group by {group!r}; use one of {GROUPS}")
    _aware(start, "start")
    _aware(end, "end")
    if end <= start:
        raise BadRequestError("end must be after start")
    zone = _zone(tz)
    key: ColumnElement[str | None]
    if group == "month":
        key = func.to_char(func.timezone(zone, moment_column), "YYYY-MM")
    elif group == "category":
        key = TicketCategory.code
    else:
        column = {
            "team": _T.assigned_team_id,
            "person": _T.assigned_to_id,
            "channel": _T.channel,
            "priority": _T.priority,
        }[group]
        key = cast(column, Text)
    statement = select(key.label("k"), func.count()).select_from(_T)
    if group == "category":
        statement = statement.outerjoin(
            TicketCategory,
            and_(
                TicketCategory.tenant_id == _T.tenant_id,
                TicketCategory.id == _T.category_id,
            ),
        )
    statement = (
        statement.where(
            *_kept_at(_tenant(scope), exclude_statuses, end),
            *extra,
            moment_column >= start,
            moment_column < end,
        )
        .group_by("k")
        .order_by("k")
    )
    return tuple(Figure(k, int(n)) for k, n in db.execute(statement).all())


def opened_by(
    db: Session,
    *,
    scope: TenantScope,
    group: str,
    start: datetime,
    end: datetime,
    tz: str = "UTC",
    exclude_statuses: Sequence[str] = DEFAULT_EXCLUDED,
) -> tuple[Figure, ...]:
    """Tickets opened in ``[start, end)``, counted by ``group`` (``tz`` only
    matters for ``month``). Team, person and category are today's values."""
    return _grouped(db, scope, group, _OPENED, start, end, tz, exclude_statuses)


def closed_by(
    db: Session,
    *,
    scope: TenantScope,
    group: str,
    start: datetime,
    end: datetime,
    tz: str = "UTC",
    exclude_statuses: Sequence[str] = DEFAULT_EXCLUDED,
) -> tuple[Figure, ...]:
    """Tickets finished (resolved or closed) in ``[start, end)`` and still
    finished at the end of the period, counted by ``group``: judged by the
    history, so a later reopening or merge does not change a past month."""
    c = TenantTicketChange
    # The day it was finished comes from the history (a later reopening clears
    # the ticket's own date). A ticket with no history line keeps its own date.
    finished_in_period = (
        select(func.min(c.effective_at))
        .where(
            c.tenant_id == _T.tenant_id,
            c.ticket_id == _T.id,
            c.field == "status",
            c.new_value.in_(_FINISHED_VALUES),
            # a finish is a move out of an unfinished status, judged by the line
            # BEFORE it in time (not by the old value it carries): resolved and
            # then closed is ONE finish, in the month it was first finished
            func.coalesce(_before(c).in_(_FINISHED_VALUES), False).is_(False),
            c.effective_at >= start,
            c.effective_at < end,
        )
        .scalar_subquery()
    )
    moment = func.coalesce(
        finished_in_period,
        case((_status_at(end).is_(None), _FINISHED), else_=None),
    )
    return _grouped(
        db,
        scope,
        group,
        moment,
        start,
        end,
        tz,
        exclude_statuses,
        extra=(
            case(
                (_status_at(end).is_(None), _T.status.in_(_FINISHED_VALUES)),
                else_=_status_at(end).in_(_FINISHED_VALUES),
            ),
        ),
    )


def ticket_facts_select(*, scope: TenantScope) -> Select:
    """A SELECT of the ticket columns another module's read may join on, for
    one tenant. Only values the ticket holds: ids, codes, dates. No text a
    person typed (title, description, contact details) and nothing staff-only
    beyond who and which team it is assigned to."""
    return select(
        _T.id.label("ticket_id"),
        _T.tenant_id.label("tenant_id"),
        _T.number.label("number"),
        _T.status.label("status"),
        _T.priority.label("priority"),
        _T.channel.label("channel"),
        _T.category_id.label("category_id"),
        _T.assigned_to_id.label("assigned_to_id"),
        _T.assigned_team_id.label("assigned_team_id"),
        _T.requested_by_id.label("requested_by_id"),
        _OPENED.label("opened_at"),
        _FINISHED.label("finished_at"),
        _T.created_at.label("created_at"),
    ).where(_T.tenant_id == _tenant(scope))


__all__ = [
    "DEFAULT_EXCLUDED",
    "GROUPS",
    "AgeBucket",
    "Figure",
    "Group",
    "closed_by",
    "open_at",
    "open_by_age",
    "opened_by",
    "ticket_facts_select",
]
