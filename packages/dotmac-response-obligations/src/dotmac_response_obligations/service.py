"""Response-obligation commands; callers own authorization and transactions.

The whole module is one piece of arithmetic done carefully: how much time a
promise has left, given that some of the elapsed time did not count.

`due_at` is stored and MOVED when a wait ends, rather than derived from
`started_at + target - total_paused`. A derived due time disagrees with
whatever timer the assembly already scheduled against the old value, and it
makes the run's index impossible, forcing the rescan this module exists to
avoid.

Rules that hold for every command here:

* Time is an argument (`at`, `now`, `started_at`...); nothing reads a clock,
  so a command that touches several rows sees one instant.
* Commands flush inside the caller's transaction. They never commit, roll back
  or open a connection (the one savepoint is `conflict_savepoint`, around an
  insert that may lose a race).
* A command locks the clock row it changes and gives the same answer when it
  is repeated.
* Nothing here knows what a subject is, who reports on a clock, or which
  states a product calls what: stop codes, targets, hours and orders are data.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, overload
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.work_calendar import WorkCalendar
from sqlalchemy import Select, and_, case, func, literal, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from dotmac_response_obligations.contracts import (
    FINAL_STATUSES,
    LIVE_STATUSES,
    MATCH_STEPS,
    RESULT_GROUPS,
    TARGET_MATCH_KINDS,
    CancelClock,
    ClockFacts,
    ClockStatus,
    ClockView,
    CompleteClock,
    Conflict,
    DueRun,
    EscalationRequested,
    ImportClock,
    LateFilter,
    LatePage,
    ObligationKind,
    ObservationKind,
    Page,
    PauseClock,
    Period,
    PolicyRef,
    RegisterPolicy,
    ResultRow,
    ResumeClock,
    SavePolicy,
    SetTarget,
    StartClock,
    Subject,
)
from dotmac_response_obligations.counting import (
    after,
    calendar_of,
    seconds_between,
)
from dotmac_response_obligations.models import (
    ResponseClock,
    ResponseClockPause,
    ResponseObservation,
    ResponsePolicy,
    ResponsePolicyStop,
    ResponseTarget,
)
from dotmac_response_obligations.ports import (
    ObligationEvent,
    ObligationPortsNotInstalled,
    obligation_ports,
)

# Declared on this module's manifest; a producer may enqueue an event type only
# after the installed manifest set declares it, so these names and the manifest
# tuple move together.
WARNING_EVENT = "response_obligations.obligation_at_risk.v1"
BREACH_EVENT = "response_obligations.obligation_breached.v1"

# The severity each observation ASKS the escalation owner for. Opaque strings,
# not a declared vocabulary: `dotmac-operational-escalations` owns severity
# terms and naming them twice is how the two drift.
_SEVERITY: dict[ObservationKind, str] = {
    ObservationKind.WARNING: "NORMAL",
    ObservationKind.BREACH: "HIGH",
}

_LIVE = LIVE_STATUSES
# "Late" means strictly after the due time, so the first look at it is one
# microsecond past (a finish at the due time is still on time).
_LATE_AFTER = timedelta(microseconds=1)


# ── small helpers ───────────────────────────────────────────────────────────


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-response-obligations requires TenantScope")
    return scope.tenant_id


def _required(value: str, field: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def _aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value


def _instant(value: datetime) -> datetime:
    """Normalize a timezone-naive round trip to UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _norm(value: str, field: str) -> str:
    """The one comparison form for codes: trimmed, lower-case, single spaces."""
    text = " ".join(str(value).strip().lower().split())
    if not text:
        raise ValueError(f"{field} must not be empty")
    return text


def _norm_code(value: str) -> str:
    """A stop code is `status` or `status:reason`; each part is normalized."""
    status, sep, reason = str(value).partition(":")
    status = _norm(status, "stop status")
    return f"{status}:{_norm(reason, 'stop reason')}" if sep else status


def _view(
    clock: ResponseClock, escalations: tuple[EscalationRequested, ...] = ()
) -> ClockView:
    return ClockView(
        id=clock.id,
        policy_id=clock.policy_id,
        subject_type=clock.subject_type,
        subject_reference=clock.subject_reference,
        kind=clock.kind,
        round=clock.round,
        status=clock.status,
        priority=clock.priority,
        target_id=clock.target_id,
        target_seconds=clock.target_seconds,
        warning_seconds=clock.warning_seconds,
        due_source=clock.due_source,
        started_at=clock.started_at,
        due_at=clock.due_at,
        warn_at=clock.warn_at,
        due_revision=clock.due_revision,
        paused_at=clock.paused_at,
        total_paused_seconds=clock.total_paused_seconds,
        settled_at=clock.settled_at,
        settlement_reason=clock.settlement_reason,
        breached_at=clock.breached_at,
        next_check_at=clock.next_check_at,
        escalations=escalations,
        team_ref=clock.team_ref,
        category_ref=clock.category_ref,
        facts_kept_at=clock.facts_kept_at,
    )


def _refs(facts: ClockFacts) -> tuple[str | None, str | None]:
    """The team and the deepest category code a clock keeps for its reports."""
    team = facts.team.strip() if facts.team and facts.team.strip() else None
    category = None
    if facts.categories:
        first = facts.categories[0]
        code = first.subcategory_code or first.category_code
        category = _norm_code(code) if code and code.strip() else None
    return team, category


def _keep_refs(clock: ResponseClock, facts: ClockFacts | None, at: datetime) -> None:
    """Write what the subject has now (team, category, priority as it is), and
    when. Never on a finished clock."""
    if facts is None or clock.status not in _LIVE:
        return
    clock.team_ref, clock.category_ref = _refs(facts)
    clock.priority = facts.priority or clock.priority
    clock.facts_kept_at = at


def _round_key(subject: Subject, kind: ObligationKind, number: int) -> str:
    raw = f"{subject.subject_type}\0{subject.subject_reference}\0{kind.value}\0{number}"
    return "sla-round:" + hashlib.sha256(raw.encode()).hexdigest()


def _subject(subject: Subject) -> Subject:
    if not isinstance(subject, Subject):
        raise TypeError("a Subject is required")
    return Subject(
        _required(subject.subject_type, "subject type"),
        _required(subject.subject_reference, "subject reference"),
    )


# ── policies and targets ────────────────────────────────────────────────────


def register_policy(
    db: Session, *, scope: TenantScope, command: RegisterPolicy
) -> ResponsePolicy:
    """The older way to add a policy. It promises the first response, as it
    always did; `save_policy` is the full form and starts with it off."""
    row = ResponsePolicy(
        tenant_id=_tenant(scope),
        code=_required(command.code, "policy code"),
        name=_required(command.name, "policy name"),
        subject_type=_required(command.subject_type, "subject type"),
        active=True,
        first_response_enabled=True,
    )
    db.add(row)
    db.flush()
    return row


def _check_policy_fields(command: SavePolicy) -> tuple[str, ...]:
    order = tuple(_norm(step, "match step") for step in command.match_order)
    if not order or len(set(order)) != len(order):
        raise Conflict("a match order names each step once, and at least one")
    unknown = [step for step in order if step not in MATCH_STEPS]
    if unknown:
        raise Conflict(f"unknown match step: {unknown[0]}")
    if command.warning_seconds is not None and command.warning_seconds <= 0:
        raise Conflict("a default warning must be a positive duration")
    return order


def save_policy(
    db: Session,
    *,
    scope: TenantScope,
    command: SavePolicy,
    expected_version: int | None,
) -> UUID:
    """Create a policy (`expected_version` empty) or change one (with it).

    Repeating a create with the same values returns the same id; a change with
    a stale version is refused. The subject type cannot change once clocks
    exist under the policy.
    """
    tenant_id = _tenant(scope)
    code = _required(command.code, "policy code")
    name = _required(command.name, "policy name")
    subject_type = _required(command.subject_type, "subject type")
    order = list(_check_policy_fields(command))
    row = db.scalar(
        select(ResponsePolicy)
        .where(ResponsePolicy.tenant_id == tenant_id, ResponsePolicy.code == code)
        .with_for_update()
    )
    values: dict[str, Any] = {
        "name": name,
        "subject_type": subject_type,
        "active": command.active,
        "match_order": order,
        "warning_seconds": command.warning_seconds,
        "measure_without_target": command.measure_without_target,
        "retarget_on_change": command.retarget_on_change,
        "first_response_enabled": command.first_response_enabled,
        "typed_due_past_counts": command.typed_due_past_counts,
    }
    if row is None:
        if expected_version is not None:
            raise Conflict("response policy was not found")
        row = ResponsePolicy(tenant_id=tenant_id, code=code, version=1, **values)
        db.add(row)
        db.flush()
        return row.id
    unchanged = all(getattr(row, key) == value for key, value in values.items())
    if expected_version is None:
        if unchanged:
            return row.id
        raise Conflict("response policy already exists; give its expected version")
    if row.version != expected_version:
        raise Conflict("response policy changed since it was read")
    if unchanged:
        return row.id
    if row.subject_type != subject_type and db.scalar(
        select(ResponseClock.id)
        .where(ResponseClock.tenant_id == tenant_id, ResponseClock.policy_id == row.id)
        .limit(1)
    ):
        raise Conflict("a policy with clocks cannot change its subject type")
    for key, value in values.items():
        setattr(row, key, value)
    row.version += 1
    db.flush()
    return row.id


def _policy_by_id(db: Session, tenant_id: UUID, policy_id: UUID) -> ResponsePolicy:
    row = db.scalar(
        select(ResponsePolicy)
        .where(ResponsePolicy.tenant_id == tenant_id, ResponsePolicy.id == policy_id)
        .with_for_update()
    )
    if row is None:
        raise Conflict("response policy was not found")
    return row


def set_stops(
    db: Session, *, scope: TenantScope, policy_id: UUID, stops: Mapping[str, bool]
) -> None:
    """Make the policy's stop codes exactly `stops` (a code is `status` or
    `status:reason`). A code left out is removed; the policy version moves
    only if something changed. Clocks already waiting are not touched."""
    tenant_id = _tenant(scope)
    policy = _policy_by_id(db, tenant_id, policy_id)
    wanted: dict[str, bool] = {}
    for code, value in stops.items():
        normal = _norm_code(code)
        if normal in wanted and wanted[normal] != bool(value):
            raise Conflict(f"stop code given twice with different answers: {normal}")
        wanted[normal] = bool(value)
    rows = {
        row.stop_code: row
        for row in db.scalars(
            select(ResponsePolicyStop)
            .where(
                ResponsePolicyStop.tenant_id == tenant_id,
                ResponsePolicyStop.policy_id == policy.id,
            )
            .with_for_update()
        )
    }
    changed = False
    for code, row in rows.items():
        if code not in wanted:
            db.delete(row)
            changed = True
    for code, value in wanted.items():
        row = rows.get(code)
        if row is None:
            db.add(
                ResponsePolicyStop(
                    tenant_id=tenant_id,
                    policy_id=policy.id,
                    stop_code=code,
                    stops=value,
                )
            )
            changed = True
        elif row.stops != value:
            row.stops = value
            changed = True
    if changed:
        policy.version += 1
    db.flush()


def _stops_of(db: Session, tenant_id: UUID, policy_id: UUID) -> dict[str, bool]:
    return {
        row.stop_code: row.stops
        for row in db.scalars(
            select(ResponsePolicyStop).where(
                ResponsePolicyStop.tenant_id == tenant_id,
                ResponsePolicyStop.policy_id == policy_id,
            )
        )
    }


def _stops_at(stops: Mapping[str, bool], code: str) -> bool:
    """The longer code first, then the status alone; unknown means "runs"."""
    if code in stops:
        return stops[code]
    status = code.partition(":")[0]
    return stops.get(status, False)


def _normalise_match(command: SetTarget) -> tuple[str, str | None, str | None]:
    match_kind = command.match_kind
    list_code = command.list_code
    match_ref = command.match_ref
    priority = command.priority
    if match_kind is None:
        # The older shape: a priority row, or the default row.
        if priority is not None:
            match_kind, match_ref = "priority", priority
        else:
            match_kind = "default"
    match_kind = _norm(match_kind, "match kind")
    if match_kind not in TARGET_MATCH_KINDS:
        raise Conflict(f"unknown match kind: {match_kind}")
    if match_kind == "default":
        if list_code is not None or match_ref is not None:
            raise Conflict("the default match takes no list and no reference")
        list_code = match_ref = None
    else:
        if match_ref is None:
            raise Conflict(f"a {match_kind} match needs a reference")
        match_ref = _norm(match_ref, "match reference")
        if match_kind in ("category", "subcategory"):
            if list_code is None:
                raise Conflict(f"a {match_kind} match needs a list")
            list_code = _norm(list_code, "list code")
        elif list_code is not None:
            raise Conflict(f"a {match_kind} match takes no list")
    return match_kind, list_code, match_ref


def set_target(db: Session, *, scope: TenantScope, command: SetTarget) -> UUID:
    """Declare one promise. Setting a match again retires the old row.

    Clocks snapshot what they were promised, so a change tomorrow cannot move
    work that is already running; the retired row stays as history. Repeating
    the same promise returns the same id.
    """
    tenant_id = _tenant(scope)
    policy = _policy_by_id(db, tenant_id, command.policy_id)
    if not policy.active:
        raise Conflict("response policy was not found or is inactive")
    match_kind, list_code, match_ref = _normalise_match(command)
    priority = match_ref if match_kind == "priority" else None
    if command.no_target:
        if command.target_seconds is not None or command.warning_seconds is not None:
            raise Conflict("a no-target row carries no seconds")
    else:
        if command.target_seconds is None or command.target_seconds <= 0:
            raise Conflict("a response target must be a positive duration")
        if command.warning_seconds is not None and not (
            0 < command.warning_seconds < command.target_seconds
        ):
            raise Conflict("a warning must fall inside the target it warns about")
    existing = db.scalar(
        select(ResponseTarget)
        .where(
            ResponseTarget.tenant_id == tenant_id,
            ResponseTarget.policy_id == policy.id,
            ResponseTarget.kind == command.kind,
            ResponseTarget.match_kind == match_kind,
            func.coalesce(ResponseTarget.list_code, "") == (list_code or ""),
            func.coalesce(ResponseTarget.match_ref, "") == (match_ref or ""),
            ResponseTarget.active.is_(True),
        )
        .with_for_update()
    )
    if existing is not None:
        if (
            existing.no_target == command.no_target
            and existing.target_seconds == command.target_seconds
            and existing.warning_seconds == command.warning_seconds
        ):
            return existing.id
        existing.active = False
        db.flush()
    row = ResponseTarget(
        tenant_id=tenant_id,
        policy_id=policy.id,
        kind=command.kind,
        priority=priority,
        match_kind=match_kind,
        list_code=list_code,
        match_ref=match_ref,
        target_seconds=command.target_seconds,
        warning_seconds=command.warning_seconds,
        no_target=command.no_target,
        active=True,
    )
    db.add(row)
    db.flush()
    return row.id


def retire_target(db: Session, *, scope: TenantScope, command: SetTarget) -> bool:
    """Retire the live promise for one match (name the match as for
    `set_target`; the seconds are ignored). Clocks that run keep what they were
    promised. Returns whether a row was retired; none live is not an error."""
    tenant_id = _tenant(scope)
    policy = _policy_by_id(db, tenant_id, command.policy_id)
    match_kind, list_code, match_ref = _normalise_match(command)
    row = db.scalar(
        select(ResponseTarget)
        .where(
            ResponseTarget.tenant_id == tenant_id,
            ResponseTarget.policy_id == policy.id,
            ResponseTarget.kind == command.kind,
            ResponseTarget.match_kind == match_kind,
            func.coalesce(ResponseTarget.list_code, "") == (list_code or ""),
            func.coalesce(ResponseTarget.match_ref, "") == (match_ref or ""),
            ResponseTarget.active.is_(True),
        )
        .with_for_update()
    )
    if row is None:
        return False
    row.active = False
    db.flush()
    return True


# ── choosing a target ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Choice:
    due_at: datetime | None
    due_source: str | None
    target_id: UUID | None
    target_seconds: int | None
    warning_seconds: int | None


def _choose(
    db: Session,
    *,
    tenant_id: UUID,
    policy: ResponsePolicy,
    kind: ObligationKind,
    facts: ClockFacts,
    at: datetime,
    round_number: int,
    typed_counts: bool = True,
    typed_first: bool = False,
) -> _Choice | None:
    """Walk the policy's steps in order; the first that matches decides.

    `typed` is a due time a person typed: it wins in round 1 and counts in a
    later round only while it is still ahead of the round's start. A target row
    with `no_target` ends the search and means "no promise". Kinds are matched
    separately: a resolution target never answers for a first response.
    """
    rows = db.scalars(
        select(ResponseTarget).where(
            ResponseTarget.tenant_id == tenant_id,
            ResponseTarget.policy_id == policy.id,
            ResponseTarget.kind == kind,
            ResponseTarget.active.is_(True),
        )
    ).all()
    index = {
        (row.match_kind, row.list_code or "", row.match_ref or ""): row for row in rows
    }
    # `typed_first`: a time a person typed through change_due always counts,
    # even where the policy's order has no "typed" step; then it goes first.
    order = list(policy.match_order)
    if typed_first:
        order = ["typed"] + [step for step in order if step != "typed"]
    for step in order:
        found: ResponseTarget | None = None
        if step == "typed":
            typed = facts.due_at
            # A typed due time belongs to the resolution promise only: it
            # never sets the first-response time.
            if (
                typed_counts
                and kind is ObligationKind.RESOLUTION
                and typed is not None
                and (
                    round_number == 1
                    or policy.typed_due_past_counts
                    or _instant(typed) > _instant(at)
                )
            ):
                return _Choice(
                    due_at=typed,
                    due_source="typed",
                    target_id=None,
                    target_seconds=None,
                    warning_seconds=policy.warning_seconds,
                )
            continue
        if step in ("subcategory", "category"):
            for selection in facts.categories:
                code = (
                    selection.subcategory_code
                    if step == "subcategory"
                    else selection.category_code
                )
                if not code:
                    continue
                found = index.get(
                    (step, _norm(selection.list_code, "list"), _norm(code, "code"))
                )
                if found is not None:
                    break
        elif step == "team":
            if facts.team:
                found = index.get(("team", "", _norm(facts.team, "team")))
        elif step == "priority":
            if facts.priority:
                found = index.get(("priority", "", _norm(facts.priority, "priority")))
        elif step == "default":
            found = index.get(("default", "", ""))
        if found is None:
            continue
        if found.no_target:
            return None
        assert found.target_seconds is not None
        return _Choice(
            due_at=after(
                calendar_of(db, tenant_id), _instant(at), found.target_seconds
            ),
            due_source="target",
            target_id=found.id,
            target_seconds=found.target_seconds,
            warning_seconds=found.warning_seconds or policy.warning_seconds,
        )
    return None


def _warn_at(
    due_at: datetime | None,
    warning_seconds: int | None,
    started_at: datetime,
    cal: WorkCalendar | None,
) -> datetime | None:
    if due_at is None or not warning_seconds:
        return None
    if cal is None:
        warn = due_at - timedelta(seconds=warning_seconds)
    else:
        counted = seconds_between(cal, _instant(started_at), _instant(due_at))
        warn = after(cal, _instant(started_at), counted - warning_seconds)
    return warn if _instant(warn) > _instant(started_at) else None


# ── clock bookkeeping ───────────────────────────────────────────────────────


def _told(db: Session, clock: ResponseClock, kind: ObservationKind) -> bool:
    return (
        db.scalar(
            select(ResponseObservation.id).where(
                ResponseObservation.tenant_id == clock.tenant_id,
                ResponseObservation.clock_id == clock.id,
                ResponseObservation.kind == kind,
                ResponseObservation.due_revision == clock.due_revision,
            )
        )
        is not None
    )


def _schedule(db: Session, clock: ResponseClock) -> None:
    """Set `next_check_at`: the next instant something has to be told, or
    empty when nothing is left (waiting, late already told, finished,
    measured only)."""
    if (
        clock.status is not ClockStatus.RUNNING
        or clock.breached_at is not None
        or clock.due_at is None
    ):
        clock.next_check_at = None
        return
    late_at = clock.due_at + _LATE_AFTER
    if (
        clock.warn_at is not None
        and _instant(clock.warn_at) < _instant(late_at)
        and not _told(db, clock, ObservationKind.WARNING)
    ):
        clock.next_check_at = clock.warn_at
    else:
        clock.next_check_at = late_at


def _record(
    db: Session,
    *,
    clock: ResponseClock,
    kind: ObservationKind,
    at: datetime,
    requests: list[EscalationRequested],
) -> bool:
    """Write one threshold crossing, once per (clock, kind, due revision)."""
    assert clock.due_at is not None
    dedup_key = f"sla:{clock.id}:{kind.value}:r{clock.due_revision}"
    if _told(db, clock, kind):
        return False
    row = ResponseObservation(
        tenant_id=clock.tenant_id,
        clock_id=clock.id,
        dedup_key=dedup_key,
        kind=kind,
        due_at=clock.due_at,
        observed_at=at,
        due_revision=clock.due_revision,
    )
    db.add(row)
    db.flush()
    severity = _SEVERITY[kind]
    obligation_ports().events.emit(
        db,
        TenantScope(clock.tenant_id),
        ObligationEvent(
            WARNING_EVENT if kind is ObservationKind.WARNING else BREACH_EVENT,
            {
                "observation_id": str(row.id),
                "clock_id": str(clock.id),
                "subject_type": clock.subject_type,
                "subject_reference": clock.subject_reference,
                "obligation_kind": clock.kind.value,
                "severity": severity,
                "due_at": _instant(clock.due_at).isoformat(),
                "dedup_key": dedup_key,
                "round": clock.round,
                "due_revision": clock.due_revision,
            },
        ),
    )
    requests.append(
        EscalationRequested(
            observation_id=row.id,
            clock_id=clock.id,
            subject_type=clock.subject_type,
            subject_reference=clock.subject_reference,
            kind=clock.kind,
            observation=kind,
            severity=severity,
            dedup_key=dedup_key,
            due_at=clock.due_at,
            observed_at=at,
            round=clock.round,
            due_revision=clock.due_revision,
        )
    )
    return True


def _mark_passed(db: Session, clock: ResponseClock, now: datetime) -> None:
    """What has already passed is written as passed: no event and no escalation
    request, now or later."""
    passed = []
    if clock.warn_at is not None and _instant(clock.warn_at) <= _instant(now):
        passed.append(ObservationKind.WARNING)
    if clock.due_at is not None and _instant(clock.due_at) < _instant(now):
        clock.breached_at = clock.due_at
        passed.append(ObservationKind.BREACH)
    for kind in passed:
        dedup = f"sla:{clock.id}:{kind.value}:r{clock.due_revision}"
        if db.scalar(
            select(ResponseObservation.id).where(
                ResponseObservation.tenant_id == clock.tenant_id,
                ResponseObservation.dedup_key == dedup,
            )
        ):
            continue
        db.add(
            ResponseObservation(
                tenant_id=clock.tenant_id,
                clock_id=clock.id,
                dedup_key=dedup,
                kind=kind,
                due_at=clock.due_at,
                observed_at=now,
                due_revision=clock.due_revision,
            )
        )
    db.flush()
    _schedule(db, clock)
    db.flush()


def _late_first(
    db: Session,
    clock: ResponseClock,
    at: datetime,
    requests: list[EscalationRequested],
) -> None:
    """A running clock reached after its due time is late before anything else
    happens to it, so a wait or a stop cannot hide that."""
    if (
        clock.status is ClockStatus.RUNNING
        and clock.breached_at is None
        and clock.due_at is not None
        and _instant(at) > _instant(clock.due_at)
    ):
        clock.breached_at = clock.due_at
        _record(db, clock=clock, kind=ObservationKind.BREACH, at=at, requests=requests)
        clock.next_check_at = None


def _open_wait(
    db: Session,
    clock: ResponseClock,
    *,
    reason: str,
    at: datetime,
    actor_reference: str | None = None,
    note: str | None = None,
) -> ResponseClockPause:
    if _instant(at) < _instant(clock.started_at):
        raise Conflict("a pause cannot precede the clock it stops")
    clock.status = ClockStatus.PAUSED
    clock.paused_at = at
    clock.next_check_at = None
    row = ResponseClockPause(
        tenant_id=clock.tenant_id,
        clock_id=clock.id,
        reason=reason,
        paused_at=at,
        actor_reference=actor_reference,
        note=note,
    )
    db.add(row)
    db.flush()
    return row


def _close_wait(
    db: Session, clock: ResponseClock, *, at: datetime, by_settlement: bool
) -> int:
    """End the open wait at `at`. Its length is counted, and the due time and
    warning move by it - unless the clock is already late, which stays late.
    The clock is left running, for the caller to settle or stop again."""
    if clock.paused_at is None:
        return 0
    if _instant(at) < _instant(clock.paused_at):
        raise Conflict("a resume cannot precede the pause it ends")
    pause = db.scalar(
        select(ResponseClockPause)
        .where(
            ResponseClockPause.tenant_id == clock.tenant_id,
            ResponseClockPause.clock_id == clock.id,
            ResponseClockPause.resumed_at.is_(None),
        )
        .with_for_update()
    )
    if pause is None:  # pragma: no cover - write-time invariant
        raise Conflict("paused clock has no open pause interval")
    waited = _instant(at) - _instant(clock.paused_at)
    pause.resumed_at = at
    pause.resumed_by_settlement = by_settlement
    # Whole seconds are counted, the fraction is carried to the next wait, so
    # nothing is lost however many short waits there are.
    micros = waited // timedelta(microseconds=1) + clock.paused_carry_us
    clock.total_paused_seconds += micros // 1_000_000
    clock.paused_carry_us = micros % 1_000_000
    elapsed = int(waited.total_seconds())
    # Only the part of the wait after a person set the due time moves it.
    counted_from = _instant(clock.paused_at)
    if clock.wait_from is not None and _instant(clock.wait_from) > counted_from:
        counted_from = _instant(clock.wait_from)
    move = max(timedelta(0), _instant(at) - counted_from)
    if clock.due_at is not None and clock.breached_at is None and move > timedelta(0):
        cal = calendar_of(db, clock.tenant_id)
        moved = seconds_between(cal, counted_from, _instant(at))
        if moved > 0:
            clock.due_at = after(cal, _instant(clock.due_at), moved)
            if clock.warn_at is not None:
                clock.warn_at = after(cal, _instant(clock.warn_at), moved)
        clock.due_revision += 1
    clock.wait_from = None
    clock.paused_at = None
    clock.status = ClockStatus.RUNNING  # the caller sets what comes next
    db.flush()
    return elapsed


def _settle(
    db: Session,
    clock: ResponseClock,
    *,
    at: datetime,
    reason: str,
    cancelled: bool,
    requests: list[EscalationRequested] | None = None,
    facts: ClockFacts | None = None,
) -> None:
    """Finish or cancel a live clock. An open wait is counted first. A finish
    after the due time leaves the same observation as a late found by the run
    or a stop, so late figures do not depend on which path noticed it."""
    if _instant(at) < _instant(clock.started_at):
        raise Conflict("a completion cannot precede the clock it ends")
    _keep_refs(clock, facts, at)  # fixed here: the end is the last time they change
    if clock.status is ClockStatus.PAUSED:
        _close_wait(db, clock, at=at, by_settlement=True)
    if cancelled:
        clock.status = ClockStatus.CANCELLED
    elif clock.due_at is None:
        clock.status = (
            ClockStatus.BREACHED if clock.breached_at is not None else ClockStatus.ENDED
        )
    else:
        late = clock.breached_at is not None or _instant(at) > _instant(clock.due_at)
        if late and clock.breached_at is None:
            clock.breached_at = clock.due_at
            _record(
                db,
                clock=clock,
                kind=ObservationKind.BREACH,
                at=at,
                requests=requests if requests is not None else [],
            )
        clock.status = ClockStatus.BREACHED if late else ClockStatus.MET
    clock.settled_at = at
    clock.settlement_reason = reason
    clock.paused_at = None
    clock.next_check_at = None
    db.flush()


def _locked(db: Session, tenant_id: UUID, clock_id: UUID) -> ResponseClock:
    row = db.scalar(
        select(ResponseClock)
        .where(ResponseClock.tenant_id == tenant_id, ResponseClock.id == clock_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise Conflict("clock was not found in the tenant")
    return row


def _live_clock(db: Session, tenant_id: UUID, clock_id: UUID) -> ResponseClock:
    row = _locked(db, tenant_id, clock_id)
    if row.status not in _LIVE:
        raise Conflict("only a running or paused clock can be changed")
    return row


def _latest(
    db: Session, tenant_id: UUID, subject: Subject, kind: ObligationKind
) -> ResponseClock | None:
    return db.scalar(
        select(ResponseClock)
        .where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.subject_type == subject.subject_type,
            ResponseClock.subject_reference == subject.subject_reference,
            ResponseClock.kind == kind,
        )
        .order_by(ResponseClock.round.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


# ── starting ────────────────────────────────────────────────────────────────


def _by_dedup(db: Session, tenant_id: UUID, dedup_key: str) -> ResponseClock | None:
    return db.scalar(
        select(ResponseClock).where(
            ResponseClock.tenant_id == tenant_id, ResponseClock.dedup_key == dedup_key
        )
    )


def _create(
    db: Session,
    *,
    tenant_id: UUID,
    policy: ResponsePolicy,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    facts: ClockFacts,
    dedup_key: str | None,
    priority: str | None,
    typed_first: bool = False,
) -> ClockView | None:
    if kind is ObligationKind.FIRST_RESPONSE and not policy.first_response_enabled:
        return None
    latest = _latest(db, tenant_id, subject, kind)
    if latest is not None and latest.status in _LIVE:
        raise Conflict("the subject already has a live clock of this kind")
    number = 1 if latest is None else latest.round + 1
    key = dedup_key or _round_key(subject, kind, number)
    choice = _choose(
        db,
        tenant_id=tenant_id,
        policy=policy,
        kind=kind,
        facts=facts,
        at=at,
        round_number=number,
        typed_first=typed_first,
    )
    if choice is None and not policy.measure_without_target:
        return None
    if choice is None:
        choice = _Choice(None, None, None, None, None)
    team_ref, category_ref = _refs(facts)
    row = ResponseClock(
        tenant_id=tenant_id,
        policy_id=policy.id,
        target_id=choice.target_id,
        team_ref=team_ref,
        category_ref=category_ref,
        facts_kept_at=at,
        subject_type=subject.subject_type,
        subject_reference=subject.subject_reference,
        dedup_key=key,
        kind=kind,
        round=number,
        priority=priority,
        status=ClockStatus.RUNNING,
        started_at=at,
        due_at=choice.due_at,
        warn_at=_warn_at(
            choice.due_at,
            choice.warning_seconds,
            at,
            calendar_of(db, tenant_id),
        ),
        due_source=choice.due_source,
        target_seconds=choice.target_seconds,
        warning_seconds=choice.warning_seconds,
        due_revision=0,
        total_paused_seconds=0,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        winner = _by_dedup(db, tenant_id, key)
        if winner is not None:
            return _view(winner)
        raise Conflict("clock creation conflicted with operational state") from exc
    _schedule(db, row)
    db.flush()
    return _view(row)


def _policy_subject_type(
    db: Session, tenant_id: UUID, command: StartClock
) -> str | None:
    return db.scalar(
        select(ResponsePolicy.subject_type).where(
            ResponsePolicy.tenant_id == tenant_id,
            ResponsePolicy.code == _required(command.policy_code, "policy code"),
        )
    )


def start_clock(
    db: Session, *, scope: TenantScope, command: StartClock
) -> ClockView | None:
    """Begin measuring one promise. Idempotent on `dedup_key`.

    Returns nothing when no clock applies: no target matched and the policy
    does not measure without one, or the first response is not promised.
    """
    tenant_id = _tenant(scope)
    dedup_key = _required(command.dedup_key, "dedup key")
    subject_reference = _required(command.subject_reference, "subject reference")
    started_at = _aware(command.started_at, "started_at")
    priority = (
        _required(command.priority, "priority")
        if command.priority is not None
        else None
    )
    facts = command.facts
    if priority is not None and facts.priority is None:
        facts = replace(facts, priority=priority)
    if command.due_at is not None:
        facts = replace(facts, due_at=_aware(command.due_at, "due_at"))
    existing = _by_dedup(db, tenant_id, dedup_key)
    if existing is not None:
        policy_type = _policy_subject_type(db, tenant_id, command)
        if (
            existing.subject_reference != subject_reference
            or existing.kind is not command.kind
            or (policy_type is not None and existing.subject_type != policy_type)
        ):
            raise Conflict("clock dedup key was reused for different work")
        return _view(existing)
    policy = db.scalar(
        select(ResponsePolicy).where(
            ResponsePolicy.tenant_id == tenant_id,
            ResponsePolicy.code == _required(command.policy_code, "policy code"),
        )
    )
    if policy is None or not policy.active:
        raise Conflict("response policy was not found or is inactive")
    return _create(
        db,
        tenant_id=tenant_id,
        policy=policy,
        subject=Subject(policy.subject_type, subject_reference),
        kind=command.kind,
        at=started_at,
        facts=facts,
        dedup_key=dedup_key,
        priority=priority or facts.priority,
    )


def start_clock_in_retrospect(
    db: Session, *, scope: TenantScope, command: StartClock, now: datetime
) -> ClockView | None:
    """`start_clock` for a promise that was running before its clock existed.

    A warning or a lateness whose moment has already passed is recorded as
    passed: no event and no escalation request, now or later. Asked again, it
    returns the clock as it is.
    """
    tenant_id = _tenant(scope)
    now = _aware(now, "now")
    known = _by_dedup(db, tenant_id, _required(command.dedup_key, "dedup key"))
    view = start_clock(db, scope=scope, command=command)
    if view is None or known is not None:
        return view
    clock = _locked(db, tenant_id, view.id)
    if clock.due_at is None:
        return view
    _mark_passed(db, clock, now)
    return _view(clock)


def start_round(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    facts: ClockFacts,
    policy_code: str | None = None,
) -> ClockView | None:
    """A new round of the same promise (a reopened ticket): a new row with the
    full target from `at`. Earlier rounds keep their results. Repeating the
    call for the same instant returns the round it made.

    A subject that never had a clock (no target applied when it was made) gets
    nothing, without an error, unless a `policy_code` is given: then the first
    round starts here."""
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    at = _aware(at, "at")
    previous = _latest(db, tenant_id, subject, kind)
    if previous is None:
        if policy_code is None:
            return None
        first = db.scalar(
            select(ResponsePolicy).where(
                ResponsePolicy.tenant_id == tenant_id,
                ResponsePolicy.code == _required(policy_code, "policy code"),
            )
        )
        if first is None or not first.active:
            raise Conflict("response policy was not found or is inactive")
        return _create(
            db,
            tenant_id=tenant_id,
            policy=first,
            subject=subject,
            kind=kind,
            at=at,
            facts=facts,
            dedup_key=None,
            priority=facts.priority,
        )
    if previous.status in _LIVE:
        if (previous.round > 1 or policy_code is not None) and _instant(
            previous.started_at
        ) == _instant(at):
            return _view(previous)
        raise Conflict("the subject already has a live clock of this kind")
    policy = db.scalar(
        select(ResponsePolicy).where(
            ResponsePolicy.tenant_id == tenant_id,
            ResponsePolicy.id == previous.policy_id,
        )
    )
    if policy is None or not policy.active:
        raise Conflict("response policy was not found or is inactive")
    return _create(
        db,
        tenant_id=tenant_id,
        policy=policy,
        subject=subject,
        kind=kind,
        at=at,
        facts=facts,
        dedup_key=None,
        priority=facts.priority,
    )


# ── waits, finishing ────────────────────────────────────────────────────────


def pause_clock(
    db: Session, *, scope: TenantScope, command: PauseClock
) -> ResponseClockPause:
    """Stop counting, and record why (the older, by-id form of a wait)."""
    tenant_id = _tenant(scope)
    paused_at = _aware(command.paused_at, "paused_at")
    clock = _live_clock(db, tenant_id, command.clock_id)
    if clock.status is ClockStatus.PAUSED:
        raise Conflict("clock is already paused")
    if _instant(paused_at) < _instant(clock.started_at):
        raise Conflict("a pause cannot precede the clock it stops")
    _late_first(db, clock, paused_at, [])
    return _open_wait(
        db,
        clock,
        reason=command.reason.value,
        at=paused_at,
        actor_reference=command.actor_reference,
        note=command.note,
    )


def resume_clock(
    db: Session, *, scope: TenantScope, command: ResumeClock
) -> ResponseClock:
    """Start counting again; the due time moves by the wait (not once late)."""
    tenant_id = _tenant(scope)
    resumed_at = _aware(command.resumed_at, "resumed_at")
    clock = _live_clock(db, tenant_id, command.clock_id)
    if clock.status is not ClockStatus.PAUSED or clock.paused_at is None:
        raise Conflict("only a paused clock can be resumed")
    _close_wait(db, clock, at=resumed_at, by_settlement=False)
    clock.status = ClockStatus.RUNNING
    _schedule(db, clock)
    db.flush()
    return clock


def apply_stop(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    code: str,
    at: datetime,
    actor_reference: str | None = None,
    kind: ObligationKind | None = None,
    stops_over: Mapping[str, bool] | None = None,
) -> ClockView | None:
    """The subject entered the state `code` (`status` or `status:reason`).

    The policy's stop codes decide: a code that stops pauses the live clock; a
    code that does not (or is unknown) lets it run, ending any wait. The longer
    code is looked up first, so a status can stop the clock while one reason
    under it does not. Without `kind` every live clock of the subject follows;
    the resolution clock's view is returned (else the first). Repeating a call
    changes nothing. `stops_over` answers for its codes before the policy does
    (what the subject's own sort says).
    """
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    at = _aware(at, "at")
    normal = _norm_code(code)
    query = (
        select(ResponseClock)
        .where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.subject_type == subject.subject_type,
            ResponseClock.subject_reference == subject.subject_reference,
            ResponseClock.status.in_(_LIVE),
        )
        .order_by(ResponseClock.kind, ResponseClock.round)
        .with_for_update()
    )
    if kind is not None:
        query = query.where(ResponseClock.kind == kind)
    clocks = list(db.scalars(query))
    if not clocks:
        return None
    requests: list[EscalationRequested] = []
    cache: dict[UUID, dict[str, bool]] = {}
    for clock in clocks:
        stops = cache.get(clock.policy_id)
        if stops is None:
            stops = cache[clock.policy_id] = _stops_of(db, tenant_id, clock.policy_id)
        if _stops_at({**stops, **(stops_over or {})}, normal):
            if clock.status is ClockStatus.RUNNING:
                _late_first(db, clock, at, requests)
                _open_wait(
                    db, clock, reason=normal, at=at, actor_reference=actor_reference
                )
                continue
            current = db.scalar(
                select(ResponseClockPause.reason).where(
                    ResponseClockPause.tenant_id == tenant_id,
                    ResponseClockPause.clock_id == clock.id,
                    ResponseClockPause.resumed_at.is_(None),
                )
            )
            if current != normal:
                _close_wait(db, clock, at=at, by_settlement=False)
                _open_wait(
                    db, clock, reason=normal, at=at, actor_reference=actor_reference
                )
        elif clock.status is ClockStatus.PAUSED:
            _close_wait(db, clock, at=at, by_settlement=False)
            clock.status = ClockStatus.RUNNING
            _schedule(db, clock)
    db.flush()
    chosen = next((c for c in clocks if c.kind is ObligationKind.RESOLUTION), clocks[0])
    return _view(chosen, tuple(requests))


def _settle_by_subject(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    reason: str,
    cancelled: bool,
    facts: ClockFacts | None = None,
) -> ClockView | None:
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    at = _aware(at, "at")
    clock = _latest(db, tenant_id, subject, kind)
    if clock is None:
        return None
    if clock.status not in _LIVE:
        return _view(clock)  # already settled: the same answer again
    requests: list[EscalationRequested] = []
    _settle(
        db,
        clock,
        at=at,
        reason=reason,
        cancelled=cancelled,
        requests=requests,
        facts=facts,
    )
    return _view(clock, tuple(requests))


def finish_clock(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    reason: str | None = None,
    facts: ClockFacts | None = None,
) -> ClockView | None:
    """The promise was kept, or missed if this lands after the due time. An
    open wait is counted first. A clock with no due time ends as `ENDED`."""
    return _settle_by_subject(
        db,
        scope=scope,
        subject=subject,
        kind=kind,
        at=at,
        reason=(reason or "finished").strip() or "finished",
        cancelled=False,
        facts=facts,
    )


def complete_clock(
    db: Session, *, scope: TenantScope, command: CompleteClock
) -> ResponseClock:
    """The older, by-id form of `finish_clock`. Late completion does not erase
    the breach, and an open wait is counted first."""
    tenant_id = _tenant(scope)
    completed_at = _aware(command.completed_at, "completed_at")
    clock = _live_clock(db, tenant_id, command.clock_id)
    _settle(db, clock, at=completed_at, reason="response recorded", cancelled=False)
    return clock


@overload
def cancel_clock(
    db: Session, *, scope: TenantScope, command: CancelClock
) -> ResponseClock: ...


@overload
def cancel_clock(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    reason: str,
    facts: ClockFacts | None = None,
) -> ClockView | None: ...


def cancel_clock(
    db: Session,
    *,
    scope: TenantScope,
    command: CancelClock | None = None,
    subject: Subject | None = None,
    kind: ObligationKind | None = None,
    at: datetime | None = None,
    reason: str | None = None,
    facts: ClockFacts | None = None,
) -> ResponseClock | ClockView | None:
    """The promise stopped applying. Neither kept nor missed. An open wait is
    counted first.

    Two ways in, one name: the older form names the clock (`command`), the new
    form names the subject and kind. Exactly one form per call.
    """
    if command is None:
        if subject is None or kind is None or at is None or reason is None:
            raise TypeError("give a CancelClock, or subject, kind, at and reason")
        return _settle_by_subject(
            db,
            scope=scope,
            subject=subject,
            kind=kind,
            at=at,
            reason=_required(reason, "cancellation reason"),
            cancelled=True,
            facts=facts,
        )
    if any(item is not None for item in (subject, kind, at, reason)):
        raise TypeError("give a CancelClock, or subject, kind, at and reason: not both")
    tenant_id = _tenant(scope)
    cancelled_at = _aware(command.cancelled_at, "cancelled_at")
    cancel_reason = _required(command.reason, "cancellation reason")
    clock = _live_clock(db, tenant_id, command.clock_id)
    _settle(db, clock, at=cancelled_at, reason=cancel_reason, cancelled=True)
    return clock


# ── changing a clock ────────────────────────────────────────────────────────


def _live_by_subject(
    db: Session, tenant_id: UUID, subject: Subject, kind: ObligationKind
) -> ResponseClock:
    clock = _latest(db, tenant_id, subject, kind)
    if clock is None or clock.status not in _LIVE:
        raise Conflict("the subject has no live clock of this kind")
    return clock


def change_due(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    due_at: datetime,
    at: datetime,
    actor_reference: str,
    policy_code: str | None = None,
    quiet_if_passed: bool = False,
) -> ClockView | None:
    """A person set the due time. It replaces the clock's own; a late clock
    whose new due time is ahead runs again (the earlier observation stays).

    If the clock is already past its old due time at `at`, that lateness is
    recorded first, so the answer does not depend on when a run last looked.
    A subject with no clock gets nothing, without an error, unless a
    `policy_code` is given: then a clock starts at `at` with this due time
    (when the policy lets a typed due time decide).

    ``quiet_if_passed`` (an import): on a running clock, what has passed of the
    old and the new due time is marked passed and nothing is sent."""
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    due_at = _aware(due_at, "due_at")
    at = _aware(at, "at")
    actor = _required(actor_reference, "actor reference")
    clock = _latest(db, tenant_id, subject, kind)
    if clock is None:
        if policy_code is None:
            return None
        policy = db.scalar(
            select(ResponsePolicy).where(
                ResponsePolicy.tenant_id == tenant_id,
                ResponsePolicy.code == _required(policy_code, "policy code"),
            )
        )
        if policy is None or not policy.active:
            raise Conflict("response policy was not found or is inactive")
        return _create(
            db,
            tenant_id=tenant_id,
            policy=policy,
            subject=subject,
            kind=kind,
            at=at,
            facts=ClockFacts(due_at=due_at),
            dedup_key=None,
            priority=None,
            typed_first=True,
        )
    if clock.status not in _LIVE:
        db.flush()
        return _view(clock)  # finished: nothing to change
    if _instant(at) < _instant(clock.started_at):
        raise Conflict("a change cannot precede the clock it changes")
    silent = quiet_if_passed and clock.status is ClockStatus.RUNNING
    if silent:
        _mark_passed(db, clock, at)
    _late_first(db, clock, at, [])
    if clock.due_at is not None and _instant(clock.due_at) == _instant(due_at):
        db.flush()
        return _view(clock)  # the same answer again
    clock.due_at = due_at
    clock.due_source = "changed"
    clock.due_set_by = actor
    clock.due_revision += 1
    clock.warn_at = _warn_at(
        due_at,
        clock.warning_seconds,
        clock.started_at,
        calendar_of(db, clock.tenant_id),
    )
    if clock.paused_at is not None:
        # The wait up to now is already behind this due time.
        clock.wait_from = max(_instant(at), _instant(clock.paused_at))
    if clock.breached_at is not None and _instant(due_at) > _instant(at):
        clock.breached_at = None
    if silent:
        _mark_passed(db, clock, at)
    _schedule(db, clock)
    db.flush()
    return _view(clock)


def retarget(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    facts: ClockFacts,
    at: datetime,
) -> ClockView | None:
    """The facts changed: choose the target again. The start and the waits are
    kept, so the due time is the original start + the new target + the same
    waits. A due time a person set is theirs and stays. A late clock stays
    late. If nothing applies any more the clock keeps only measuring. A subject
    with no clock gets nothing, without an error."""
    return _retarget(
        db,
        scope=scope,
        subject=subject,
        kind=kind,
        facts=facts,
        at=at,
        release_typed=False,
    )


def clear_due(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    facts: ClockFacts,
    at: datetime,
) -> ClockView | None:
    """Take back a due time a person typed: the clock goes back to the target
    the facts select (or to measuring only). A late clock stays late."""
    return _retarget(
        db,
        scope=scope,
        subject=subject,
        kind=kind,
        facts=facts,
        at=at,
        release_typed=True,
    )


def _retarget(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind,
    facts: ClockFacts,
    at: datetime,
    release_typed: bool,
) -> ClockView | None:
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    at = _aware(at, "at")
    clock = _latest(db, tenant_id, subject, kind)
    if clock is None:
        return None
    if clock.status not in _LIVE:
        db.flush()
        return _view(clock)  # finished: nothing to change
    if _instant(at) < _instant(clock.started_at):
        raise Conflict("a change cannot precede the clock it changes")
    _keep_refs(clock, facts, at)
    _late_first(db, clock, at, [])
    typed = clock.due_source in ("typed", "changed")
    if typed and not release_typed:
        db.flush()
        return _view(clock)
    policy = db.scalar(
        select(ResponsePolicy).where(
            ResponsePolicy.tenant_id == tenant_id,
            ResponsePolicy.id == clock.policy_id,
        )
    )
    if policy is None:  # pragma: no cover - foreign key
        raise Conflict("response policy was not found")
    choice = _choose(
        db,
        tenant_id=tenant_id,
        policy=policy,
        kind=kind,
        facts=facts,
        at=clock.started_at,
        round_number=clock.round,
        typed_counts=False,
    )
    if clock.due_at is not None and clock.target_seconds is not None:
        counted = seconds_between(
            calendar_of(db, tenant_id),
            _instant(clock.started_at),
            _instant(clock.due_at),
        )
        shift = int(counted - clock.target_seconds)
    else:
        shift = clock.total_paused_seconds
    if choice is None:
        if clock.breached_at is not None:
            db.flush()
            return _view(clock)  # late stays late, with the due time it missed
        if clock.due_at is None and clock.target_id is None:
            return _view(clock)
        clock.due_at = None
        clock.warn_at = None
        clock.target_id = None
        clock.target_seconds = None
        clock.warning_seconds = None
        clock.due_source = None
        clock.due_set_by = None
    else:
        new_due = after(
            calendar_of(db, tenant_id),
            _instant(clock.started_at),
            (choice.target_seconds or 0) + shift,
        )
        if (
            not typed
            and clock.target_id == choice.target_id
            and clock.target_seconds == choice.target_seconds
            and clock.warning_seconds == choice.warning_seconds
        ):
            db.flush()
            return _view(clock)
        clock.due_at = new_due
        clock.warn_at = _warn_at(
            new_due,
            choice.warning_seconds,
            clock.started_at,
            calendar_of(db, tenant_id),
        )
        clock.target_id = choice.target_id
        clock.target_seconds = choice.target_seconds
        clock.warning_seconds = choice.warning_seconds
        clock.due_source = "target"
        clock.due_set_by = None
        clock.wait_from = None
    clock.priority = facts.priority or clock.priority
    clock.due_revision += 1
    _schedule(db, clock)
    db.flush()
    return _view(clock)


# ── the bounded run ─────────────────────────────────────────────────────────


def run_due(
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    limit: int,
    retry_after_seconds: int = 300,
) -> DueRun:
    """Record every warning and late the clocks have reached, up to `limit`.

    It reads the front of the `next_check_at` index, never the table. Once a
    clock's lateness is recorded its `next_check_at` empties, so late clocks
    cannot crowd out newly late ones. A waiting clock is never looked at.

    Each clock is handled in its own savepoint: one that fails is left as it
    was, its next check is moved `retry_after_seconds` on so it cannot block
    the front of the queue, and its id is listed in `failed`.
    """
    tenant_id = _tenant(scope)
    now = _aware(now, "now")
    if limit < 1:
        raise ValueError("limit must be positive")
    if retry_after_seconds < 1:
        raise ValueError("retry_after_seconds must be positive")
    candidates = list(
        db.scalars(
            select(ResponseClock)
            .where(
                ResponseClock.tenant_id == tenant_id,
                ResponseClock.status == ClockStatus.RUNNING,
                ResponseClock.next_check_at.is_not(None),
                ResponseClock.next_check_at <= now,
            )
            .order_by(ResponseClock.next_check_at, ResponseClock.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )
    warned: list[UUID] = []
    late: list[UUID] = []
    failed: list[UUID] = []
    requests: list[EscalationRequested] = []
    for clock in candidates:
        clock_id = clock.id
        own: list[EscalationRequested] = []
        try:
            with conflict_savepoint(db):
                outcome = _check_one(db, clock, now, own)
        except ObligationPortsNotInstalled:
            raise  # the whole run is mis-installed, not one row
        except Exception:
            failed.append(clock_id)
            row = db.get(ResponseClock, clock_id, populate_existing=True)
            if row is not None:
                row.next_check_at = now + timedelta(seconds=retry_after_seconds)
            continue
        requests.extend(own)
        if outcome == "late":
            late.append(clock_id)
        elif outcome == "warned":
            warned.append(clock_id)
    db.flush()
    return DueRun(
        warned=tuple(warned),
        late=tuple(late),
        escalation_requests=tuple(requests),
        next_check_at=next_check(db, scope=scope),
        failed=tuple(failed),
    )


def _check_one(
    db: Session,
    clock: ResponseClock,
    now: datetime,
    requests: list[EscalationRequested],
) -> str | None:
    if clock.due_at is None or clock.breached_at is not None:
        clock.next_check_at = None
        return None
    if _instant(now) > _instant(clock.due_at):
        clock.breached_at = clock.due_at
        before = len(requests)
        _record(db, clock=clock, kind=ObservationKind.BREACH, at=now, requests=requests)
        clock.next_check_at = None
        return "late" if len(requests) > before else None
    before = len(requests)
    _record(db, clock=clock, kind=ObservationKind.WARNING, at=now, requests=requests)
    _schedule(db, clock)
    return "warned" if len(requests) > before else None


# ── import ──────────────────────────────────────────────────────────────────


def _kept_at(command: ImportClock) -> datetime | None:
    if command.facts_kept_at is not None:
        return _aware(command.facts_kept_at, "facts_kept_at")
    if command.team_ref is not None or command.category_ref is not None:
        return command.settled_at or command.started_at
    return None


def _import_differences(
    db: Session, existing: ResponseClock, policy_id: UUID | None, command: ImportClock
) -> list[str]:
    """The names (never the values) of what a repeated import says differently."""
    due_source = command.due_source or ("imported" if command.due_at else None)
    pairs = [
        ("policy", existing.policy_id, policy_id),
        ("round", existing.round, command.round),
        ("status", existing.status, command.status),
        ("started_at", existing.started_at, command.started_at),
        ("due_at", existing.due_at, command.due_at),
        ("warn_at", existing.warn_at, command.warn_at),
        ("priority", existing.priority, command.priority),
        ("due_source", existing.due_source, due_source),
        ("target_seconds", existing.target_seconds, command.target_seconds),
        ("warning_seconds", existing.warning_seconds, command.warning_seconds),
        ("due_revision", existing.due_revision, command.due_revision),
        ("settled_at", existing.settled_at, command.settled_at),
        ("settlement_reason", existing.settlement_reason, command.settlement_reason),
        ("breached_at", existing.breached_at, command.breached_at),
        ("team_ref", existing.team_ref, command.team_ref),
        ("category_ref", existing.category_ref, command.category_ref),
        ("facts_kept_at", existing.facts_kept_at, _kept_at(command)),
    ]
    named = []
    for name, have, given in pairs:
        if isinstance(have, datetime) and isinstance(given, datetime):
            same = _instant(have) == _instant(given)
        else:
            same = have == given
        if not same:
            named.append(name)
    pauses = db.scalar(
        select(func.count())
        .select_from(ResponseClockPause)
        .where(
            ResponseClockPause.tenant_id == existing.tenant_id,
            ResponseClockPause.clock_id == existing.id,
        )
    )
    if int(pauses or 0) != len(command.pauses):
        named.append("pauses")
    seen = db.scalar(
        select(func.count())
        .select_from(ResponseObservation)
        .where(
            ResponseObservation.tenant_id == existing.tenant_id,
            ResponseObservation.clock_id == existing.id,
        )
    )
    if int(seen or 0) != len(command.observations):
        named.append("observations")
    return named


def import_clock(db: Session, *, scope: TenantScope, command: ImportClock) -> UUID:
    """Write a clock from another system as given: its id, dates, waits and
    observations. Repeating the same id returns it."""
    tenant_id = _tenant(scope)
    subject_reference = _required(command.subject_reference, "subject reference")
    started_at = _aware(command.started_at, "started_at")
    existing = db.scalar(
        select(ResponseClock).where(
            ResponseClock.tenant_id == tenant_id, ResponseClock.id == command.id
        )
    )
    if existing is not None:
        if (
            existing.subject_reference != subject_reference
            or existing.kind is not command.kind
        ):
            raise Conflict("clock id was reused for different work")
        policy_id = db.scalar(
            select(ResponsePolicy.id).where(
                ResponsePolicy.tenant_id == tenant_id,
                ResponsePolicy.code == command.policy_code,
            )
        )
        named = _import_differences(db, existing, policy_id, command)
        if named:
            raise Conflict(
                "clock was already imported with other values: " + ", ".join(named)
            )
        return existing.id
    policy = db.scalar(
        select(ResponsePolicy).where(
            ResponsePolicy.tenant_id == tenant_id,
            ResponsePolicy.code == _required(command.policy_code, "policy code"),
        )
    )
    if policy is None:
        raise Conflict("response policy was not found")
    live = command.status in _LIVE
    if live == (command.settled_at is not None):
        raise Conflict("a live clock has no settlement and a finished one has")
    if command.due_at is None and command.status not in (
        ClockStatus.ENDED,
        ClockStatus.CANCELLED,
        ClockStatus.RUNNING,
        ClockStatus.PAUSED,
    ):
        raise Conflict("a met or breached clock has a due time")
    open_pauses = [p for p in command.pauses if p.resumed_at is None]
    if command.status is ClockStatus.PAUSED:
        if len(open_pauses) != 1:
            raise Conflict("a paused clock has exactly one open wait")
    elif open_pauses:
        raise Conflict("only a paused clock has an open wait")
    total = 0
    for pause in command.pauses:
        _aware(pause.paused_at, "paused_at")
        if pause.resumed_at is not None:
            _aware(pause.resumed_at, "resumed_at")
            if _instant(pause.resumed_at) < _instant(pause.paused_at):
                raise Conflict("a wait ends after it begins")
            total += int(
                (_instant(pause.resumed_at) - _instant(pause.paused_at)).total_seconds()
            )
    row = ResponseClock(
        id=command.id,
        tenant_id=tenant_id,
        policy_id=policy.id,
        target_id=None,
        subject_type=policy.subject_type,
        subject_reference=subject_reference,
        dedup_key=f"import:{command.id}",
        kind=command.kind,
        round=command.round,
        priority=command.priority,
        status=command.status,
        started_at=started_at,
        due_at=command.due_at,
        warn_at=command.warn_at,
        paused_at=open_pauses[0].paused_at if open_pauses else None,
        total_paused_seconds=total,
        settled_at=command.settled_at,
        settlement_reason=command.settlement_reason,
        breached_at=command.breached_at,
        due_source=command.due_source or ("imported" if command.due_at else None),
        target_seconds=command.target_seconds,
        warning_seconds=command.warning_seconds,
        due_revision=command.due_revision,
        team_ref=command.team_ref,
        category_ref=command.category_ref,
        facts_kept_at=_kept_at(command),
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
            for pause in command.pauses:
                db.add(
                    ResponseClockPause(
                        tenant_id=tenant_id,
                        clock_id=row.id,
                        reason=_required(pause.reason, "wait reason"),
                        paused_at=pause.paused_at,
                        resumed_at=pause.resumed_at,
                        actor_reference=pause.actor_reference,
                        note=pause.note,
                        resumed_by_settlement=pause.resumed_by_settlement,
                    )
                )
            for item in command.observations:
                db.add(
                    ResponseObservation(
                        tenant_id=tenant_id,
                        clock_id=row.id,
                        dedup_key=f"sla:{row.id}:{item.kind.value}:r{item.due_revision}",
                        kind=item.kind,
                        due_at=item.due_at,
                        observed_at=item.observed_at,
                        due_revision=item.due_revision,
                    )
                )
            db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "the imported clock conflicts with a clock already held"
        ) from exc
    _schedule(db, row)
    db.flush()
    return row.id


# ── reads ───────────────────────────────────────────────────────────────────


def clock_for(
    db: Session,
    *,
    scope: TenantScope,
    subject: Subject,
    kind: ObligationKind = ObligationKind.RESOLUTION,
) -> ClockView | None:
    """The newest round of the subject's clock of this kind."""
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    row = db.scalar(
        select(ResponseClock)
        .where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.subject_type == subject.subject_type,
            ResponseClock.subject_reference == subject.subject_reference,
            ResponseClock.kind == kind,
        )
        .order_by(ResponseClock.round.desc())
        .limit(1)
    )
    return _view(row) if row is not None else None


def clock_history(
    db: Session, *, scope: TenantScope, subject: Subject
) -> tuple[ClockView, ...]:
    """Every round of every kind, oldest first within a kind."""
    tenant_id = _tenant(scope)
    subject = _subject(subject)
    rows = db.scalars(
        select(ResponseClock)
        .where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.subject_type == subject.subject_type,
            ResponseClock.subject_reference == subject.subject_reference,
        )
        .order_by(ResponseClock.kind, ResponseClock.round)
    )
    return tuple(_view(row) for row in rows)


def clocks_for(
    db: Session,
    *,
    scope: TenantScope,
    subjects: Sequence[Subject],
    kind: ObligationKind = ObligationKind.RESOLUTION,
) -> dict[Subject, ClockView]:
    """The newest round for many subjects in one query."""
    tenant_id = _tenant(scope)
    wanted = {_subject(item) for item in subjects}
    if not wanted:
        return {}
    pairs = [(s.subject_type, s.subject_reference) for s in wanted]
    rows = db.scalars(
        select(ResponseClock).where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.kind == kind,
            or_(
                *[
                    and_(
                        ResponseClock.subject_type == t,
                        ResponseClock.subject_reference == r,
                    )
                    for t, r in pairs
                ]
            ),
        )
    )
    newest: dict[Subject, ResponseClock] = {}
    for row in rows:
        key = Subject(row.subject_type, row.subject_reference)
        if key not in newest or row.round > newest[key].round:
            newest[key] = row
    return {key: _view(row) for key, row in newest.items()}


def late_clocks(
    db: Session, *, scope: TenantScope, filter: LateFilter, page: Page
) -> LatePage:
    """Clocks that are late, longest-late first. Open ones unless the filter
    asks for finished ones too."""
    tenant_id = _tenant(scope)
    if page.limit < 1 or page.offset < 0:
        raise ValueError("a page needs a positive limit and no negative offset")
    conditions = [
        ResponseClock.tenant_id == tenant_id,
        ResponseClock.breached_at.is_not(None),
    ]
    if not filter.include_finished:
        conditions.append(ResponseClock.status.in_(_LIVE))
    if filter.subject_type is not None:
        conditions.append(ResponseClock.subject_type == filter.subject_type)
    if filter.kind is not None:
        conditions.append(ResponseClock.kind == filter.kind)
    if filter.policy_id is not None:
        conditions.append(ResponseClock.policy_id == filter.policy_id)
    if filter.priority is not None:
        conditions.append(ResponseClock.priority == filter.priority)
    if filter.late_since is not None:
        conditions.append(ResponseClock.breached_at >= filter.late_since)
    if filter.late_before is not None:
        conditions.append(ResponseClock.breached_at < filter.late_before)
    total = db.scalar(
        select(func.count()).select_from(ResponseClock).where(*conditions)
    )
    rows = db.scalars(
        select(ResponseClock)
        .where(*conditions)
        .order_by(ResponseClock.breached_at, ResponseClock.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return LatePage(items=tuple(_view(r) for r in rows), total=int(total or 0))


def results(
    db: Session, *, scope: TenantScope, period: Period, by: str | None = None
) -> tuple[ResultRow, ...]:
    """Counts of results for clocks that settled in the period, optionally
    grouped by `kind`, `subject_type`, `priority`, `policy`, `team` or
    `category` (the team and category the clock kept, so a past period does
    not move). Clocks from before they were kept group under `None`."""
    tenant_id = _tenant(scope)
    if by is not None and by not in RESULT_GROUPS:
        raise ValueError(f"group by one of {RESULT_GROUPS}")
    group_column: Any = None
    if by == "kind":
        group_column = ResponseClock.kind
    elif by == "subject_type":
        group_column = ResponseClock.subject_type
    elif by == "priority":
        group_column = ResponseClock.priority
    elif by == "policy":
        group_column = ResponseClock.policy_id
    elif by == "team":
        group_column = ResponseClock.team_ref
    elif by == "category":
        group_column = ResponseClock.category_ref

    def count(status: ClockStatus) -> Any:
        return func.coalesce(
            func.sum(case((ResponseClock.status == status, 1), else_=0)), 0
        )

    columns = [
        count(ClockStatus.MET),
        count(ClockStatus.BREACHED),
        count(ClockStatus.ENDED),
        count(ClockStatus.CANCELLED),
    ]
    conditions = [
        ResponseClock.tenant_id == tenant_id,
        ResponseClock.status.in_(FINAL_STATUSES),
        ResponseClock.settled_at >= period.start,
        ResponseClock.settled_at < period.end,
    ]
    if period.subject_type is not None:
        conditions.append(ResponseClock.subject_type == period.subject_type)
    if period.kind is not None:
        conditions.append(ResponseClock.kind == period.kind)
    if group_column is None:
        met, breached, ended, cancelled = db.execute(
            select(*columns).where(*conditions)
        ).one()
        return (ResultRow(None, int(met), int(breached), int(ended), int(cancelled)),)
    # Team, category and priority are facts the clock kept: rows from before they
    # were kept (no marker) group apart, so a report falls back to the ticket
    # only for those and never for a clock that really had no team.
    kept_group = by in ("team", "category", "priority")
    kept = ResponseClock.facts_kept_at.is_not(None)
    rows = db.execute(
        select(group_column, kept if kept_group else literal(None), *columns)
        .where(*conditions)
        .group_by(group_column, *([kept] if kept_group else []))
    ).all()
    out = [
        ResultRow(
            None if g is None else (g.value if hasattr(g, "value") else str(g)),
            int(m),
            int(b),
            int(e),
            int(c),
            facts_kept=None if k is None else bool(k),
        )
        for g, k, m, b, e, c in rows
    ]
    return tuple(
        sorted(
            out,
            key=lambda r: (r.group is None, r.group or "", r.facts_kept is not False),
        )
    )


def finished_clock_select(subject_type: str, *, kind: ObligationKind) -> Select[Any]:
    """A selectable of every finished clock of one kind, for a report to count
    and to join to its own rows. Columns: tenant_id, subject_reference, status,
    settled_at, team_ref, category_ref, priority, facts_kept_at. The caller
    restricts it to its tenant and period."""
    return select(
        ResponseClock.tenant_id,
        ResponseClock.subject_reference,
        ResponseClock.status,
        ResponseClock.settled_at,
        ResponseClock.team_ref,
        ResponseClock.category_ref,
        ResponseClock.priority,
        ResponseClock.facts_kept_at,
    ).where(
        ResponseClock.subject_type == subject_type,
        ResponseClock.kind == kind,
        ResponseClock.status.in_(FINAL_STATUSES),
    )


def breach_select(subject_type: str) -> Select[Any]:
    """A selectable of every clock that was ever late, for a report to join to
    its own rows. Columns: tenant_id, subject_reference, clock_id, kind, round,
    priority, due_at, breached_at, settled_at. The caller restricts it to its
    tenant and period."""
    return select(
        ResponseClock.tenant_id,
        ResponseClock.subject_reference,
        ResponseClock.id.label("clock_id"),
        ResponseClock.kind,
        ResponseClock.round,
        ResponseClock.priority,
        ResponseClock.due_at,
        ResponseClock.breached_at,
        ResponseClock.settled_at,
    ).where(
        ResponseClock.subject_type == subject_type,
        ResponseClock.breached_at.is_not(None),
    )


def find_policy(db: Session, *, scope: TenantScope, code: str) -> PolicyRef | None:
    """The tenant's policy of this code, or None."""
    row = db.execute(
        select(
            ResponsePolicy.id,
            ResponsePolicy.retarget_on_change,
            ResponsePolicy.active,
        ).where(ResponsePolicy.tenant_id == _tenant(scope), ResponsePolicy.code == code)
    ).one_or_none()
    return None if row is None else PolicyRef(row[0], bool(row[1]), bool(row[2]))


def lock_clocks(
    db: Session, *, scope: TenantScope, subject: Subject
) -> tuple[UUID, ...]:
    """Lock the subject's clock rows, in id order, until the end of the save."""
    return tuple(
        db.scalars(
            select(ResponseClock.id)
            .where(
                ResponseClock.tenant_id == _tenant(scope),
                ResponseClock.subject_type == subject.subject_type,
                ResponseClock.subject_reference == subject.subject_reference,
            )
            .order_by(ResponseClock.id)
            .with_for_update()
        )
    )


def clock_select(
    subject_type: str, *, kind: ObligationKind = ObligationKind.RESOLUTION
) -> Select[Any]:
    """A selectable of each subject's newest clock of one kind, for an app to
    join to its own lists. Columns: tenant_id, subject_reference, clock_id,
    status, round, started_at, due_at, breached_at, settled_at, paused_at,
    total_paused_seconds, target_seconds, due_source, and `last_finished_*`
    (clock id, status, round, settled_at, breached_at) of the newest round
    that has finished, so a reopened subject still shows its last result. The
    `last_finished_*` columns are empty while no round has finished."""
    newer = aliased(ResponseClock)
    done = aliased(ResponseClock)
    finished = (
        select(done.id)
        .where(
            done.tenant_id == ResponseClock.tenant_id,
            done.subject_type == ResponseClock.subject_type,
            done.subject_reference == ResponseClock.subject_reference,
            done.kind == ResponseClock.kind,
            done.status.in_((ClockStatus.MET, ClockStatus.BREACHED, ClockStatus.ENDED)),
        )
        .order_by(done.round.desc())
        .limit(1)
        .correlate(ResponseClock)
        .scalar_subquery()
    )
    last = aliased(ResponseClock)
    return (
        select(
            ResponseClock.tenant_id,
            ResponseClock.subject_reference,
            ResponseClock.id.label("clock_id"),
            ResponseClock.status,
            ResponseClock.round,
            ResponseClock.started_at,
            ResponseClock.due_at,
            ResponseClock.breached_at,
            ResponseClock.settled_at,
            ResponseClock.paused_at,
            ResponseClock.total_paused_seconds,
            ResponseClock.target_seconds,
            ResponseClock.due_source,
            last.id.label("last_finished_clock_id"),
            last.status.label("last_finished_status"),
            last.round.label("last_finished_round"),
            last.settled_at.label("last_finished_settled_at"),
            last.breached_at.label("last_finished_breached_at"),
        )
        .select_from(ResponseClock)
        .outerjoin(last, last.id == finished)
        .where(
            ResponseClock.subject_type == subject_type,
            ResponseClock.kind == kind,
            ~select(newer.id)
            .where(
                newer.tenant_id == ResponseClock.tenant_id,
                newer.subject_type == ResponseClock.subject_type,
                newer.subject_reference == ResponseClock.subject_reference,
                newer.kind == ResponseClock.kind,
                newer.round > ResponseClock.round,
            )
            .exists(),
        )
    )


def next_check(db: Session, *, scope: TenantScope) -> datetime | None:
    """When the next run is needed: the earliest `next_check_at`."""
    tenant_id = _tenant(scope)
    return db.scalar(
        select(func.min(ResponseClock.next_check_at)).where(
            ResponseClock.tenant_id == tenant_id,
            ResponseClock.next_check_at.is_not(None),
            ResponseClock.status.in_(_LIVE),
        )
    )


def running_seconds(clock: ClockView, at: datetime) -> int:
    """Seconds the clock actually ran by `at` (or until it settled): elapsed
    time with every wait, including one still open, left out."""
    at = _aware(at, "at")
    end = clock.settled_at if clock.settled_at is not None else at
    elapsed = (_instant(end) - _instant(clock.started_at)).total_seconds()
    waiting = float(clock.total_paused_seconds)
    if clock.paused_at is not None and clock.settled_at is None:
        waiting += max(0.0, (_instant(end) - _instant(clock.paused_at)).total_seconds())
    return max(0, int(elapsed - waiting))


__all__ = [
    "BREACH_EVENT",
    "WARNING_EVENT",
    "apply_stop",
    "cancel_clock",
    "change_due",
    "clock_for",
    "clock_history",
    "clear_due",
    "clock_select",
    "retire_target",
    "clocks_for",
    "complete_clock",
    "finish_clock",
    "import_clock",
    "late_clocks",
    "next_check",
    "pause_clock",
    "register_policy",
    "results",
    "resume_clock",
    "retarget",
    "run_due",
    "running_seconds",
    "save_policy",
    "set_stops",
    "set_target",
    "start_clock",
    "start_round",
]
