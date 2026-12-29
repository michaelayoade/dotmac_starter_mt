"""Typed row sources for reporting: each ticket's newest clock joined to the
ticket's own columns, late tickets, and results by group. Selects and counts
only; nothing is written.

Team, category and priority are the clock's own, kept when it ended, so a past
period stays put. A clock that ended before they were kept takes the ticket's
team and category as they are now, and those rows are counted apart. A running
clock shows the ticket's values now."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_response_obligations import (
    ClockStatus,
    ObligationKind,
    ResultRow,
    clock_select,
    finished_clock_select,
)
from dotmac_ticketing import ticket_select
from sqlalchemy import Select, String, case, cast, func, select
from sqlalchemy.orm import Session

from dotmac_support_flows.contracts import FlowConfig

Group = Literal["team", "category", "priority", "month"]
GROUPS: tuple[str, ...] = ("team", "category", "priority", "month")
_DONE = (ClockStatus.MET, ClockStatus.BREACHED, ClockStatus.ENDED)


@dataclass(frozen=True, slots=True)
class ClockRowFilter:
    kind: ObligationKind = ObligationKind.RESOLUTION
    team_id: UUID | None = None
    category_id: UUID | None = None
    priority: str | None = None
    #: Only clocks that are late (open, or finished late).
    late_only: bool = False
    #: Only clocks still open.
    open_only: bool = False
    #: Open clocks that ran out between these two instants.
    due_from: datetime | None = None
    due_before: datetime | None = None


def ticket_clock_rows(
    scope: TenantScope,
    filters: ClockRowFilter | None = None,
    *,
    cfg: FlowConfig | None = None,
    as_of: datetime,
) -> Select[Any]:
    """One row per ticket: its newest clock of one kind and the ticket's own
    columns. ``running_seconds`` leaves every wait out, an open one too, and
    counts to ``as_of`` only while the clock is running."""
    f = filters or ClockRowFilter()
    clocks = clock_select((cfg or FlowConfig()).subject_type, kind=f.kind).subquery(
        "clocks"
    )
    end = func.coalesce(clocks.c.settled_at, clocks.c.paused_at, as_of)
    running = func.greatest(
        0,
        func.floor(func.extract("epoch", end - clocks.c.started_at)).cast(
            clocks.c.total_paused_seconds.type
        )
        - clocks.c.total_paused_seconds,
    )
    result = case(
        (clocks.c.status.in_(_DONE), clocks.c.status),
        else_=clocks.c.last_finished_status,
    )
    tickets = ticket_select().subquery("tickets")
    stmt = (
        select(
            tickets.c.ticket_id,
            tickets.c.number,
            tickets.c.team_id,
            tickets.c.category_id,
            tickets.c.priority,
            tickets.c.status.label("ticket_status"),
            clocks.c.clock_id,
            clocks.c.status.label("clock_status"),
            clocks.c.round,
            clocks.c.started_at,
            clocks.c.due_at,
            clocks.c.breached_at,
            clocks.c.settled_at,
            clocks.c.target_seconds,
            running.label("running_seconds"),
            result.label("result"),
        )
        .select_from(tickets)
        .join(
            clocks,
            (clocks.c.tenant_id == tickets.c.tenant_id)
            & (clocks.c.subject_reference == cast(tickets.c.ticket_id, String)),
        )
        .where(tickets.c.tenant_id == scope.tenant_id)
    )
    if f.team_id is not None:
        stmt = stmt.where(tickets.c.team_id == f.team_id)
    if f.category_id is not None:
        stmt = stmt.where(tickets.c.category_id == f.category_id)
    if f.priority is not None:
        stmt = stmt.where(tickets.c.priority == f.priority)
    if f.open_only:
        stmt = stmt.where(
            clocks.c.status.in_((ClockStatus.RUNNING, ClockStatus.PAUSED))
        )
    if f.late_only:
        stmt = stmt.where(clocks.c.breached_at.is_not(None))
    if f.due_from is not None:
        stmt = stmt.where(clocks.c.due_at >= f.due_from)
    if f.due_before is not None:
        stmt = stmt.where(clocks.c.due_at < f.due_before)
    return stmt


def late_tickets(
    scope: TenantScope,
    filters: ClockRowFilter | None = None,
    *,
    cfg: FlowConfig | None = None,
    as_of: datetime,
) -> Select[Any]:
    """Tickets whose clock is late and still open, longest late first."""
    f = filters or ClockRowFilter()
    base = ClockRowFilter(
        kind=f.kind,
        team_id=f.team_id,
        category_id=f.category_id,
        priority=f.priority,
        late_only=True,
        open_only=True,
        due_from=f.due_from,
        due_before=f.due_before,
    )
    rows = ticket_clock_rows(scope, base, cfg=cfg, as_of=as_of).subquery("late")
    return select(rows).order_by(rows.c.breached_at, rows.c.ticket_id)


@dataclass(frozen=True, slots=True)
class ResultsBy:
    """Counts by group. ``from_ticket`` is how many finished clocks came from
    before the clock kept its team and took the ticket's team as it is now
    (those can still move); ``unkept`` is how many have no value at all for the
    group asked (they sit under ``None``)."""

    rows: tuple[ResultRow, ...]
    from_ticket: int = 0
    unkept: int = 0


def results_by(
    db: Session,
    scope: TenantScope,
    group: Group,
    *,
    start: datetime,
    end: datetime,
    kind: ObligationKind = ObligationKind.RESOLUTION,
    cfg: FlowConfig | None = None,
    timezone: str = "UTC",
) -> ResultsBy:
    """Counts of results for clocks that settled in [start, end), by team,
    category, priority or month (in ``timezone``). Team, category and priority
    are the clock's own, kept when it ended, so a past period stays put. Old
    clocks without a team take the ticket's team now, and are counted."""
    if group not in GROUPS:
        raise ValueError(f"group by one of {GROUPS}")
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("start and end must be timezone-aware")
    subject_type = (cfg or FlowConfig()).subject_type
    done = finished_clock_select(subject_type, kind=kind).subquery("done")
    if group == "month":
        key: Any = func.to_char(func.timezone(timezone, done.c.settled_at), "YYYY-MM")
    else:
        key = {
            "team": done.c.team_ref,
            "category": done.c.category_ref,
            "priority": done.c.priority,
        }[group]
    counts = {
        name: _count(done.c.status, status)
        for name, status in (
            ("met", ClockStatus.MET),
            ("breached", ClockStatus.BREACHED),
            ("ended", ClockStatus.ENDED),
            ("cancelled", ClockStatus.CANCELLED),
        )
    }
    where = (
        done.c.tenant_id == scope.tenant_id,
        done.c.settled_at >= start,
        done.c.settled_at < end,
    )
    kept = done.c.facts_kept_at.is_not(None)
    merged: dict[str | None, list[int]] = {}
    old = [0, 0, 0, 0]  # clocks from before the facts were kept
    for g, k, m, b, e, c in db.execute(
        select(key, kept, *counts.values()).where(*where).group_by(key, kept)
    ).all():
        values = [int(m), int(b), int(e), int(c)]
        if bool(k) or group not in ("team", "category"):
            into = merged.setdefault(None if g is None else str(g), [0, 0, 0, 0])
        else:
            into = old
        for i, n in enumerate(values):
            into[i] += n
    from_ticket = unkept = 0
    if any(old):
        # Only a clock from before the facts were kept looks at the ticket (the
        # team) or stays unknown. A kept clock that had no team or category
        # really had none and never follows the ticket's later one.
        rest = list(old)
        if group == "team":
            tickets = ticket_select().subquery("tickets")
            for tid, m, b, e, c in db.execute(
                select(tickets.c.team_id, *counts.values())
                .select_from(done)
                .join(
                    tickets,
                    (tickets.c.tenant_id == done.c.tenant_id)
                    & (cast(tickets.c.ticket_id, String) == done.c.subject_reference),
                )
                .where(*where, ~kept)
                .group_by(tickets.c.team_id)
            ).all():
                if tid is None:
                    continue
                into = merged.setdefault(str(tid), [0, 0, 0, 0])
                for i, n in enumerate((m, b, e, c)):
                    into[i] += int(n)
                    rest[i] -= int(n)
                from_ticket += int(m) + int(b) + int(e) + int(c)
        unkept = sum(rest)
        into = merged.setdefault(None, [0, 0, 0, 0])
        for i, n in enumerate(rest):
            into[i] += n
    rows_out = merged
    out = [ResultRow(g, *v) for g, v in rows_out.items() if any(v)]
    return ResultsBy(
        tuple(sorted(out, key=lambda r: (r.group is None, r.group or ""))),
        from_ticket,
        unkept,
    )


def _count(column: Any, status: ClockStatus) -> Any:
    return func.coalesce(func.sum(case((column == status, 1), else_=0)), 0)


def first_response_by(
    db: Session,
    scope: TenantScope,
    group: Group,
    *,
    start: datetime,
    end: datetime,
    cfg: FlowConfig | None = None,
    timezone: str = "UTC",
) -> ResultsBy:
    return results_by(
        db,
        scope,
        group,
        start=start,
        end=end,
        kind=ObligationKind.FIRST_RESPONSE,
        cfg=cfg,
        timezone=timezone,
    )


__all__ = [
    "GROUPS",
    "ClockRowFilter",
    "ResultsBy",
    "first_response_by",
    "late_tickets",
    "results_by",
    "ticket_clock_rows",
]
