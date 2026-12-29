"""Two writers at once: a command locks the clock row it changes."""

from __future__ import annotations

import threading
import time

import pytest
from clock_support import RES, at, policy, start, subject, target
from dotmac_response_obligations import (
    ClockStatus,
    Conflict,
    ObligationKind,
    StartClock,
    clock_for,
    finish_clock,
    run_due,
    start_clock,
)
from dotmac_response_obligations.models import ResponseObservation
from ro_support import tenant_session
from sqlalchemy import func, select


def _prepare(engines, db, scope, refs):
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    for ref in refs:
        start(db, scope, ref=ref)
    db.commit()
    return pid


def _in_threads(engines, scope, jobs):
    _, app = engines
    results: list = [None] * len(jobs)
    gate = threading.Barrier(len(jobs))

    def work(index, job):
        session = tenant_session(app, scope.tenant_id)
        try:
            gate.wait()
            results[index] = job(session)
            session.commit()
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            session.rollback()
            results[index] = exc
        finally:
            session.close()

    threads = [threading.Thread(target=work, args=(i, j)) for i, j in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def test_two_finishes_make_one_settlement(engines, db, scope) -> None:
    _prepare(engines, db, scope, ["A"])
    s = subject("A")

    def finisher(hour):
        return lambda session: finish_clock(session, scope=scope, subject=s, kind=RES, at=at(hour))

    first, second = _in_threads(engines, scope, [finisher(0.5), finisher(0.7)])
    assert not isinstance(first, Exception) and not isinstance(second, Exception)
    assert first.status is ClockStatus.MET and second.status is ClockStatus.MET
    _, app = engines
    check = tenant_session(app, scope.tenant_id)
    try:
        final = clock_for(check, scope=scope, subject=s)
    finally:
        check.rollback()
        check.close()
    assert final.settled_at in (at(0.5), at(0.7))
    assert first.settled_at == second.settled_at == final.settled_at


def test_two_starts_make_one_clock(engines, db, scope) -> None:
    _prepare(engines, db, scope, [])

    def starter(key):
        return lambda session: start_clock(
            session,
            scope=scope,
            command=StartClock("tickets", "B", RES, at(0), key),
        )

    results = _in_threads(engines, scope, [starter("k1"), starter("k2")])
    clocks = [r for r in results if not isinstance(r, Exception)]
    errors = [r for r in results if isinstance(r, Conflict)]
    assert len(clocks) == 1 and len(errors) == 1


def test_two_runs_tell_each_late_once(engines, db, scope) -> None:
    _prepare(engines, db, scope, [f"r{n}" for n in range(8)])

    def runner(session):
        return run_due(session, scope=scope, now=at(2), limit=100)

    results = _in_threads(engines, scope, [runner, runner])
    assert all(not isinstance(r, Exception) for r in results), results
    told = [clock_id for r in results for clock_id in r.late]
    assert len(told) == 8 and len(set(told)) == 8
    _, app = engines
    check = tenant_session(app, scope.tenant_id)
    try:
        assert check.scalar(select(func.count()).select_from(ResponseObservation)) == 8
    finally:
        check.rollback()
        check.close()
    assert pytest and time and ObligationKind
