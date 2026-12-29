# ruff: noqa: F811, F401, RUF059
"""The reporting row sources, through real saves."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from dotmac_response_obligations import ObligationKind
from dotmac_support_flows import (
    ClockRowFilter,
    first_response_by,
    late_tickets,
    results_by,
    ticket_clock_rows,
)
from dotmac_ticketing.lifecycle import Status
from sqlalchemy import select
from test_clocks_pg import _clock, _move, _open
from test_due_pg import _make_late
from test_lock_order_pg import (
    STAFF,
    admin,
    app,
    database,
    holds_all,
    world,
)

NOW = datetime.now(UTC)


def _rows(result):
    return getattr(result, "rows", result)


WIDE = (NOW - timedelta(days=1), NOW + timedelta(days=1))


def test_a_row_per_ticket_with_its_newest_clock_and_its_last_result(world):
    db, scope, ports, _t, _f, _team = world
    t = _open(db, scope, ports)
    row = db.execute(ticket_clock_rows(scope, as_of=NOW)).one()
    assert row.ticket_id == t.id and row.clock_status.value == "RUNNING"
    assert row.result is None and row.running_seconds >= 0
    t = _move(db, scope, ports, t, Status.RESOLVED)
    row = db.execute(ticket_clock_rows(scope, as_of=NOW)).one()
    assert row.result.value in ("MET", "ENDED")
    t = _move(db, scope, ports, t, Status.OPEN)  # a new round; the old result stays
    row = db.execute(ticket_clock_rows(scope, as_of=NOW)).one()
    assert row.round == 2 and row.clock_status.value == "RUNNING"
    assert row.result.value in ("MET", "ENDED")
    db.rollback()


def test_running_seconds_leaves_out_a_wait_still_open(world):
    from dotmac_response_obligations.models import ResponseClock
    from dotmac_response_obligations.service import set_stops

    db, scope, ports, touches, _f, _team = world
    set_stops(db, scope=scope, policy_id=touches.policy_id, stops={"pending": True})
    t = _open(db, scope, ports)
    clock = db.scalar(select(ResponseClock))
    clock.started_at = NOW - timedelta(hours=10)
    db.flush()
    t = _move(db, scope, ports, t, Status.PENDING)
    clock = db.scalar(
        select(ResponseClock), execution_options={"populate_existing": True}
    )
    clock.paused_at = NOW - timedelta(hours=4)  # waiting since 4 hours ago
    db.flush()
    row = db.execute(ticket_clock_rows(scope, as_of=NOW)).one()
    assert 6 * 3600 - 5 <= row.running_seconds <= 6 * 3600 + 5, row.running_seconds
    db.rollback()


def test_late_tickets_lists_only_open_late_ones_and_filters_by_priority(world):
    db, scope, ports, touches, _f, _team = world
    from dotmac_response_obligations import ObligationPorts

    a, b, c = (_open(db, scope, ports) for _ in range(3))
    for t in (a, b):
        _make_late(db, t)
    from dotmac_response_obligations.models import ResponseClock

    for clock in db.scalars(select(ResponseClock)):
        if clock.subject_reference in (str(a.id), str(b.id)):
            clock.breached_at = clock.due_at
    db.flush()
    _move(db, scope, ports, b, Status.RESOLVED)  # finished: no longer open late
    ids = [r.ticket_id for r in db.execute(late_tickets(scope, as_of=NOW))]
    assert ids == [a.id]
    assert (
        db.execute(
            late_tickets(scope, ClockRowFilter(priority="urgent"), as_of=NOW)
        ).all()
        == []
    )
    db.rollback()


def test_results_by_priority_and_month_count_finished_clocks_in_the_period(world):
    db, scope, ports, _t, _f, _team = world
    a, b = _open(db, scope, ports), _open(db, scope, ports)
    _make_late(db, a)
    _move(db, scope, ports, a, Status.RESOLVED)  # late
    _move(db, scope, ports, b, Status.RESOLVED)  # in time
    rows = _rows(results_by(db, scope, "priority", start=WIDE[0], end=WIDE[1]))
    assert [(r.group, r.met, r.breached) for r in rows] == [("medium", 1, 1)]
    month = _rows(
        results_by(
            db, scope, "month", start=WIDE[0], end=WIDE[1], timezone="Africa/Lagos"
        )
    )
    assert month[0].group == NOW.astimezone(ZoneInfo("Africa/Lagos")).strftime("%Y-%m")
    assert sum(r.total for r in month) == 2
    later = {"start": NOW + timedelta(days=2), "end": NOW + timedelta(days=3)}
    assert _rows(results_by(db, scope, "team", **later)) == ()
    assert (
        _rows(first_response_by(db, scope, "priority", start=WIDE[0], end=WIDE[1]))
        == ()
    )
    db.rollback()


def test_a_past_period_does_not_move_when_a_tickets_team_changes_later(world):
    import uuid

    from dotmac_ticketing import TenantTicket

    db, scope, ports, _t, _f, north = world
    t = _open(db, scope, ports, assigned_team_id=north)
    _move(db, scope, ports, t, Status.RESOLVED)
    first = _rows(results_by(db, scope, "team", start=WIDE[0], end=WIDE[1]))
    assert [(r.group, r.total) for r in first] == [(str(north), 1)]
    row = db.scalar(select(TenantTicket).where(TenantTicket.id == t.id))
    row.assigned_team_id = uuid.uuid4()  # changed long after the clock finished
    db.flush()
    again = _rows(results_by(db, scope, "team", start=WIDE[0], end=WIDE[1]))
    assert again == first
    db.rollback()


def test_an_old_clock_without_a_team_takes_the_tickets_and_is_counted(world):
    from dotmac_response_obligations import ClockStatus, ImportClock, import_clock

    db, scope, ports, _t, _f, north = world
    old = _open(
        db, scope, ports, assigned_team_id=north, quiet=True
    )  # no clock of its own
    import_clock(
        db, scope=scope,
        command=ImportClock(
            id=uuid.uuid4(), policy_code="ticket", subject_reference=str(old.id),
            kind=ObligationKind.RESOLUTION, status=ClockStatus.ENDED,
            started_at=NOW - timedelta(hours=2), settled_at=NOW - timedelta(hours=1),
        ),
    )  # fmt: skip
    out = results_by(db, scope, "team", start=WIDE[0], end=WIDE[1])
    assert [(r.group, r.total) for r in out.rows] == [(str(north), 1)]
    assert (out.from_ticket, out.unkept) == (1, 0)
    cat = results_by(db, scope, "category", start=WIDE[0], end=WIDE[1])
    assert (cat.from_ticket, cat.unkept) == (0, 1)  # no category was ever kept
    db.rollback()


def test_a_clock_that_finished_without_a_team_never_follows_a_later_team(world):
    import uuid as _uuid

    from dotmac_ticketing import TenantTicket

    db, scope, ports, _t, _f, _north = world
    t = _open(db, scope, ports)  # no team at all
    _move(db, scope, ports, t, Status.RESOLVED)
    row = db.scalar(select(TenantTicket).where(TenantTicket.id == t.id))
    row.assigned_team_id = _uuid.uuid4()  # a team arrives long after
    db.flush()
    out = results_by(db, scope, "team", start=WIDE[0], end=WIDE[1])
    assert [(r.group, r.total) for r in out.rows] == [(None, 1)]
    assert (out.from_ticket, out.unkept) == (0, 0)  # kept: it really had none
    db.rollback()
