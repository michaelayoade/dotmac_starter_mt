"""Durable Timers' answers in Collections' words."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from dotmac_collections import CancelTimerV1, NothingScheduled, Stale, TimerIdentityV1
from dotmac_durable_timers import CancelOutcome, CancelResult
from dotmac_kernel.cache import TenantScope

from app.example import timers


def test_a_cancel_says_what_the_timer_said(monkeypatch) -> None:
    identity = TimerIdentityV1(
        TenantScope(uuid4()), "collections.case", "case", "c", "p"
    )
    request = CancelTimerV1(identity, 1, datetime(2026, 6, 1, tzinfo=UTC))

    def said(outcome: CancelOutcome, current: int | None) -> object:
        monkeypatch.setattr(
            timers, "cancel_timer", lambda db, **kw: CancelResult(outcome, 1, current)
        )
        return timers.CollectionsDurableTimer().cancel(None, request)

    assert said(CancelOutcome.STALE, 2) == Stale(1, 2)
    assert said(CancelOutcome.NOTHING_SCHEDULED, None) == NothingScheduled(1)
