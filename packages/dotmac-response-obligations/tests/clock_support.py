"""Helpers for the clock tests (no tests here)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from dotmac_response_obligations import (
    ClockFacts,
    ObligationKind,
    SavePolicy,
    SetTarget,
    StartClock,
    Subject,
    save_policy,
    set_stops,
    set_target,
    start_clock,
)

BASE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
HOUR = 3600
RES = ObligationKind.RESOLUTION
FIRST = ObligationKind.FIRST_RESPONSE
TICKET_STOPS = {"waiting_on_customer": True, "pending": True, "on_hold": True}


def at(hours: float) -> datetime:
    return BASE + timedelta(hours=hours)


def policy(db, scope, *, code="tickets", subject_type="ticket", stops=None, **fields):
    """A policy with stops. Everything else is the module's default unless given."""
    policy_id = save_policy(
        db,
        scope=scope,
        command=SavePolicy(code, code.title(), subject_type, **fields),
        expected_version=None,
    )
    if stops is not None:
        set_stops(db, scope=scope, policy_id=policy_id, stops=stops)
    return policy_id


def target(db, scope, policy_id, hours=None, *, kind=RES, **fields):
    seconds = None if hours is None else int(hours * HOUR)
    return set_target(
        db,
        scope=scope,
        command=SetTarget(policy_id=policy_id, kind=kind, target_seconds=seconds, **fields),
    )


def start(
    db,
    scope,
    *,
    ref="T-1",
    code="tickets",
    kind=RES,
    started=0.0,
    key=None,
    facts=None,
    due=None,
):
    return start_clock(
        db,
        scope=scope,
        command=StartClock(
            policy_code=code,
            subject_reference=ref,
            kind=kind,
            started_at=at(started),
            dedup_key=key or f"{code}:{ref}:{kind.value}:{started}",
            facts=facts or ClockFacts(),
            due_at=None if due is None else at(due),
        ),
    )


def subject(ref="T-1", subject_type="ticket") -> Subject:
    return Subject(subject_type, ref)


def new_subject_ref() -> str:
    return f"T-{uuid.uuid4().hex[:8]}"
