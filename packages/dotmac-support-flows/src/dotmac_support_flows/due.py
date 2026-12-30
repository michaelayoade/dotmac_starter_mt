"""The timed work, safe to run at any time: clocks that reached a warning or
their due time, failed soft parts waiting for a retry, and rating requests
that ran out. Each ticket is handled as its own unit, so one ticket's failure
never undoes another's. Flush only; the application commits (or passes a
``unit`` that does, once per ticket)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_response_obligations import (
    EscalationRequested,
    ObligationKind,
    Subject,
    clock_for,
    clocks_for,
)
from dotmac_response_obligations import run_due as run_clocks_due
from dotmac_surveys import expire_due
from dotmac_ticketing import existing_ticket_ids as core_existing_ticket_ids
from dotmac_ticketing import lock_tickets as core_lock_tickets
from dotmac_ticketing import open_tickets_with_due as core_open_tickets_with_due
from dotmac_ticketing import ticket_awaits_removal
from sqlalchemy.orm import Session

from dotmac_support_flows.contracts import (
    BulkRun,
    DueRun,
    Fault,
    FlowMisconfigured,
    round_of,
)
from dotmac_support_flows.ticket_flow import (
    FINISHED_CLASSES,
    TicketFlow,
    class_of,
    run_escalation_part,
    run_rating_part,
)


class Busy(Exception):
    """The ticket is held by another save; try again on the next run."""


class Parked(Busy):
    """The ticket is in the recycle bin: what is due waits for its restore, and
    is dropped once it is removed for good."""


Unit = Callable[[Session], AbstractContextManager[object]]


def run_due(
    flow: TicketFlow,
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    limit: int = 200,
    unit: Unit = conflict_savepoint,
) -> DueRun:
    """One bounded pass. A second pass straight after changes nothing."""
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if limit < 1:
        raise ValueError("limit must be positive")
    cfg = flow.config
    retry = timedelta(seconds=cfg.retry_after_seconds)

    # 1. failed soft parts, one unit each. A retry first takes the ticket row and
    #    reads the ticket, and acts only if the ticket is still where it was; a
    #    part that fails again waits longer and is given up after a set number
    #    of attempts.
    retried = still = dropped = gave_up = busy = busy_long = 0
    earliest: datetime | None = None  # the soonest note we ourselves left behind

    def note(at: datetime) -> None:
        nonlocal earliest
        if earliest is None or at < earliest:
            earliest = at

    seen: set[str] = set()
    worked = 0  # tries that were not just "held"; a held ticket costs nothing
    while worked < limit and len(seen) < limit * 10:
        batch = [
            f for f in flow.ports.faults.due(db, scope, now, limit) if f.key not in seen
        ]
        if not batch:
            break
        for fault in batch:
            if worked >= limit:
                break
            seen.add(fault.key)
            try:
                with unit(db):
                    acted = _again(db, scope, flow, fault)
                    flow.ports.faults.settle(db, scope, fault.key)
                worked += 1
                if acted:
                    retried += 1
                else:
                    dropped += 1
            except FlowMisconfigured:
                raise
            except Parked:
                flow.ports.faults.record(
                    db, scope, replace(fault, next_try_at=now + retry)
                )
                note(now + retry)
            except Busy:
                # held by another save: not an attempt. The next try moves on,
                # so it never stands in front of the tickets behind it.
                since = fault.busy_since or now
                flow.ports.faults.record(
                    db,
                    scope,
                    replace(fault, next_try_at=now + retry, busy_since=since),
                )
                note(now + retry)
                busy += 1
                if now - since >= timedelta(seconds=cfg.busy_report_after_seconds):
                    busy_long += 1
            except Exception as exc:
                worked += 1
                attempts = fault.attempts + 1
                over = attempts >= cfg.max_fault_attempts
                next_try = now + retry * min(attempts, 12)
                flow.ports.faults.record(
                    db,
                    scope,
                    Fault(
                        kind=fault.kind,
                        subject_id=fault.subject_id,
                        key=fault.key,
                        code=type(exc).__name__,
                        attempts=attempts,
                        next_try_at=next_try,
                        payload=dict(fault.payload),
                        given_up=over,
                    ),
                )
                if over:
                    gave_up += 1
                else:
                    still += 1
                    note(next_try)

    # 2a. a due date with no clock gets one, so the date has one owner of its
    #     time. Asked again, the clock is there and nothing happens.
    adopted = 0
    after: UUID | None = None
    while adopted < limit:
        found = core_open_tickets_with_due(db, scope=scope, after=after, limit=limit)
        if not found:
            break
        after = found[-1]
        have = clocks_for(
            db,
            scope=scope,
            subjects=[Subject(cfg.subject_type, str(one)) for one in found],
        )
        for ticket_id in found:
            if Subject(cfg.subject_type, str(ticket_id)) in have:
                continue
            with unit(db):
                if flow._lock_ticket(db, scope, ticket_id, skip_locked=True):
                    adopted += flow.adopt_due_date(db, scope, ticket_id, now)

    # 2. clocks. What a clock tells is written down as a fault in the same save
    #    that marks the clock told; each ticket's alerts are then sent in a unit
    #    of their own and the note is struck out when they are. If the process
    #    stops between tickets the notes are still there, and the next pass
    #    sends them.
    ran = run_clocks_due(
        db,
        scope=scope,
        now=now,
        limit=limit,
        retry_after_seconds=cfg.retry_after_seconds,
    )
    by_ticket: dict[str, list[EscalationRequested]] = {}
    for request in ran.escalation_requests:
        by_ticket.setdefault(request.subject_reference, []).append(request)
    planned: list[tuple[str, list[tuple[str, dict[str, object]]]]] = []
    for subject_id, requests in by_ticket.items():
        parts = flow._request_parts(UUID(subject_id), now, requests)
        for key, payload in parts:
            flow.ports.faults.record(
                db,
                scope,
                Fault(
                    kind="escalation",
                    subject_id=UUID(subject_id),
                    key=key,
                    code="pending",
                    attempts=0,
                    next_try_at=now + retry,
                    payload=dict(payload),
                ),
            )
        planned.append((subject_id, parts))
    db.flush()
    for subject_id, parts in planned:
        with unit(db):
            for key, payload in parts:
                failed, left_until = _send(
                    flow, db, scope, key, UUID(subject_id), now, payload
                )
                still += 1 if failed else 0
                if left_until is not None:
                    note(left_until)

    # 3. rating requests that ran out
    expired = expire_due(db, scope=scope, now=now, limit=limit)

    # 4. wake at the earliest next need; a lost wake is healed by the next pass
    soonest = flow.wake_time(db, scope)  # clocks and every note still waiting
    if earliest is not None and (soonest is None or earliest < soonest):
        soonest = earliest
    flow.ports.wake.wake_at(db, scope, "clocks", soonest)
    return DueRun(
        clocks_late=len(ran.late),
        clocks_warned=len(ran.warned),
        clocks_failed=len(ran.failed),
        retried=retried,
        still_failing=still,
        ratings_expired=expired,
        dropped=dropped,
        given_up=gave_up,
        busy=busy,
        busy_long=busy_long,
        next_check_at=soonest,
    )


def _send(
    flow: TicketFlow,
    db: Session,
    scope: TenantScope,
    key: str,
    subject_id: UUID,
    now: datetime,
    payload: dict[str, object],
) -> tuple[bool, datetime | None]:
    """Send one alert, through the same check as a retry: the ticket row is
    taken (never waited for), and nothing is sent if the ticket has finished or
    moved on. On success, or when there is nothing to send, its note is struck
    out; on failure the note becomes a fault that waits for its retry; a ticket
    another save holds, or a stop of the whole process, leaves the note as it
    is. Returns (failed, the time of the note still left, if any)."""
    retry_at = now + timedelta(seconds=flow.config.retry_after_seconds)
    note = Fault(
        kind="escalation",
        subject_id=subject_id,
        key=key,
        code="pending",
        attempts=0,
        next_try_at=retry_at,
        payload=dict(payload),  # type: ignore[arg-type]
    )
    try:
        with conflict_savepoint(db):
            _again(db, scope, flow, note)
    except FlowMisconfigured:
        raise
    except Busy:
        return False, retry_at  # the note stays; the retry picks it up
    except Exception as exc:
        flow.ports.faults.record(
            db,
            scope,
            Fault(
                kind="escalation",
                subject_id=subject_id,
                key=key,
                code=type(exc).__name__,
                attempts=1,
                next_try_at=retry_at,
                payload=dict(payload),  # type: ignore[arg-type]
            ),
        )
        return True, retry_at
    flow.ports.faults.settle(db, scope, key)
    return False, None


def _again(db: Session, scope: TenantScope, flow: TicketFlow, fault: Fault) -> bool:
    """Run a failed part again, if the ticket is still where it was. Returns
    False when it had moved on and nothing was done."""
    cfg = flow.config
    ticket_id = fault.subject_id
    # a ticket that is not there is given up on; one another save holds is left
    # alone (the ticket row first, as a save does)
    if not core_existing_ticket_ids(db, scope=scope, ticket_ids=(ticket_id,)):
        if ticket_awaits_removal(db, scope=scope, ticket_id=ticket_id):
            raise Parked
        return False
    if not flow._lock_ticket(db, scope, ticket_id, skip_locked=True):
        raise Busy
    facts = flow._read(db, scope, ticket_id)
    payload = fault.payload
    state = class_of(facts.status)
    round_now = round_of(facts)
    if fault.kind == "escalation":
        op = payload.get("op")
        if "c_kind" in payload:  # a clock's alert: only while the ticket is open
            if state in FINISHED_CLASSES:
                return False
            # and only for the round its clock is in now: an old round's late
            # alert is not raised on a new round
            clock = clock_for(
                db,
                scope=scope,
                subject=Subject(cfg.subject_type, str(ticket_id)),
                kind=ObligationKind(str(payload["c_kind"])),
            )
            if clock is None or payload.get("c_round") not in (None, clock.round):
                return False
        elif "c_status" in payload:  # the "created" alert: while it is unfinished
            if state in FINISHED_CLASSES:
                return False
        elif op == "cancel":
            if state not in FINISHED_CLASSES or payload.get("round") != round_now:
                return False
        elif payload.get("state") not in (None, facts.status) or payload.get(
            "round"
        ) not in (None, round_now):
            return False
        run_escalation_part(db, scope, cfg, payload)
    elif fault.kind == "rating":
        op = payload.get("op")
        if op == "ask":
            cycle = f"{cfg.rating_cycle_prefix}{round_now}"
            if facts.status != "closed" or payload.get("cycle_key") != cycle:
                return False
        elif op == "withdraw":
            if state not in ("open", "waiting") or payload.get("round") != round_now:
                return False
        run_rating_part(db, scope, cfg, payload)
    else:
        raise ValueError(f"no retry is known for faults of kind {fault.kind}")
    return True


def rerun_rules_each(
    flow: TicketFlow,
    db: Session,
    *,
    scope: TenantScope,
    ticket_ids: Sequence[UUID],
    at: datetime,
    unit: Unit = conflict_savepoint,
) -> BulkRun:
    """A bulk "auto assign": one save per ticket, in the order given, so one
    ticket's failure never undoes another and every ticket takes its locks in
    the fixed order on its own. Failures carry the class name only."""
    changed: list[UUID] = []
    unchanged: list[UUID] = []
    failed: list[tuple[UUID, str]] = []
    busy: list[UUID] = []
    missing: list[UUID] = []
    # Take every ticket we can get in id order, once, and wait for none: two bulk
    # changes then cannot wait on each other. The rest is left for next time.
    got = core_lock_tickets(db, scope=scope, ticket_ids=ticket_ids, skip_locked=True)
    rest = [i for i in ticket_ids if i not in got]
    there = (
        core_existing_ticket_ids(db, scope=scope, ticket_ids=rest) if rest else set()
    )
    for ticket_id in ticket_ids:
        if ticket_id not in got:
            (busy if ticket_id in there else missing).append(ticket_id)
            continue
        try:
            with unit(db):
                did = flow.rerun_rules(db, scope, ticket_id, at)
        except FlowMisconfigured:
            raise
        except Exception as exc:
            failed.append((ticket_id, type(exc).__name__))
            continue
        (changed if did else unchanged).append(ticket_id)
    return BulkRun(
        tuple(changed), tuple(unchanged), tuple(failed), tuple(busy), tuple(missing)
    )


__all__ = ["rerun_rules_each", "run_due"]
