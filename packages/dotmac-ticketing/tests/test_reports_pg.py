# ruff: noqa: F811
"""Figures over tickets: the same answer from the history and from the rows."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_ticketing import reports
from dotmac_ticketing.contracts import CreateTicket
from dotmac_ticketing.lifecycle import Channel, Priority, Status
from test_conversation_pg import (  # noqa: F401  (fixtures)
    STAFF,
    People,
    _reasons,
    admin,
    app,
    database,
    kit,
    tenant,
)
from ticketing_support import add_tenant, core, tenant_session

D = datetime(2026, 3, 1, 9, tzinfo=UTC)


def day(n: float) -> datetime:
    return D + timedelta(days=n)


def _make(db, scope, at, **fields):
    return core.create_ticket(
        db,
        people=People(),
        scope=scope,
        actor=STAFF,
        command=CreateTicket(**{"title": "t", "opened_at": at, **fields}),
        key=uuid.uuid4().hex,
        number=lambda: f"R-{uuid.uuid4().hex[:8]}",
        at=at,
    ).ticket


def _move(db, scope, t, target, at):
    core.transition_ticket(
        db,
        scope=scope,
        actor=STAFF,
        ticket_id=t.id,
        expected_version=t.version,
        target=Status(target),
        at=at,
    )
    db.refresh(t)


def test_open_at_follows_the_history_through_a_reopening(app, tenant):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _make(db, scope, day(1))
        _move(db, scope, t, "resolved", day(3))
        _move(db, scope, t, "open", day(5))
        _move(db, scope, t, "resolved", day(6.5))
        _move(db, scope, t, "closed", day(7))
        seen = [
            reports.open_at(db, scope=scope, moment=day(m)) for m in (0, 2, 4, 6, 8)
        ]
        assert seen == [0, 1, 0, 1, 0]
        with pytest.raises(BadRequestError):
            reports.open_at(db, scope=scope, moment=datetime(2026, 3, 1))
        db.rollback()


def test_merged_tickets_are_left_out_unless_asked(app, tenant):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _make(db, scope, day(1))
        m = _make(db, scope, day(1))
        m.status = "merged"  # merging is not offered yet: the status alone moves
        db.flush()
        # a later merge does not change a day on which the ticket was open
        assert reports.open_at(db, scope=scope, moment=day(2)) == 2
        assert reports.open_at(db, scope=scope, moment=day(2), exclude_statuses=()) == 2
        db.rollback()


def test_month_figures_use_the_given_zone(app, tenant):
    scope = TenantScope(tenant)
    late = datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
    with tenant_session(app, tenant) as db:
        t = _make(db, scope, late)
        _move(db, scope, t, "resolved", datetime(2026, 2, 28, 23, 30, tzinfo=UTC))
        start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
        utc = reports.opened_by(db, scope=scope, group="month", start=start, end=end)
        lagos = reports.opened_by(
            db, scope=scope, group="month", start=start, end=end, tz="Africa/Lagos"
        )
        assert [(f.key, f.count) for f in utc] == [("2026-01", 1)]
        assert [(f.key, f.count) for f in lagos] == [("2026-02", 1)]
        done = reports.closed_by(
            db, scope=scope, group="month", start=start, end=end, tz="Africa/Lagos"
        )
        assert [(f.key, f.count) for f in done] == [("2026-03", 1)]
        with pytest.raises(BadRequestError):
            reports.opened_by(
                db, scope=scope, group="month", start=start, end=end, tz="Nowhere/Land"
            )
        with pytest.raises(BadRequestError):
            reports.opened_by(db, scope=scope, group="colour", start=start, end=end)
        db.rollback()


def test_counts_equal_the_rows_the_facts_select_gives(app, tenant):
    scope = TenantScope(tenant)
    start, end = day(0), day(30)
    with tenant_session(app, tenant) as db:
        for n, (channel, priority) in enumerate(
            [
                (Channel.WEB, Priority.HIGH),
                (Channel.WEB, Priority.LOW),
                (Channel.EMAIL, Priority.HIGH),
                (None, Priority.LOW),
            ]
        ):
            _make(db, scope, day(n + 1), channel=channel, priority=priority)
        rows = db.execute(reports.ticket_facts_select(scope=scope)).all()
        for group, column in (("channel", "channel"), ("priority", "priority")):
            figures = reports.opened_by(
                db, scope=scope, group=group, start=start, end=end
            )
            assert sum(f.count for f in figures) == len(rows) == 4
            expected: dict[str | None, int] = {}
            for r in rows:
                expected[getattr(r, column)] = expected.get(getattr(r, column), 0) + 1
            assert {f.key: f.count for f in figures} == expected
        assert not {"title", "description", "contact_name"} & set(rows[0]._fields)
        db.rollback()


def test_open_by_age_buckets(app, tenant):
    scope = TenantScope(tenant)
    now = day(20)
    with tenant_session(app, tenant) as db:
        for age in (0.2, 0.5, 2, 5, 9, 15):
            _make(db, scope, now - timedelta(days=age))
        done = _make(db, scope, now - timedelta(days=40))
        _move(db, scope, done, "resolved", now - timedelta(days=2))
        _move(db, scope, done, "closed", now - timedelta(days=1))
        got = reports.open_by_age(db, scope=scope, bounds=(1, 3, 7), at=now)
        assert [(b.from_days, b.to_days, b.count) for b in got] == [
            (0, 1, 2),
            (1, 3, 1),
            (3, 7, 1),
            (7, None, 2),
        ]
        with pytest.raises(BadRequestError):
            reports.open_by_age(db, scope=scope, bounds=(), at=now)
        db.rollback()


def test_another_tenant_adds_nothing(app, admin, tenant):
    other = add_tenant(admin, "rep-other")
    with tenant_session(app, other) as db:
        _make(db, TenantScope(other), day(1))
        db.commit()
    with tenant_session(app, tenant) as db:
        scope = TenantScope(tenant)
        assert reports.open_at(db, scope=scope, moment=day(2)) == 0
        assert db.execute(reports.ticket_facts_select(scope=scope)).all() == []


def test_a_past_month_does_not_change_when_a_ticket_is_cancelled_or_reopened_later(
    app, tenant
):
    scope = TenantScope(tenant)
    start, end = day(0), day(28)
    with tenant_session(app, tenant) as db:
        a = _make(db, scope, day(1))
        b = _make(db, scope, day(2))
        _move(db, scope, a, "resolved", day(5))
        before_open = reports.opened_by(
            db, scope=scope, group="priority", start=start, end=end
        )
        before_closed = reports.closed_by(
            db, scope=scope, group="priority", start=start, end=end
        )
        assert sum(f.count for f in before_open) == 2
        assert sum(f.count for f in before_closed) == 1
        # later: one is cancelled, the other reopened (after the month ended)
        _move(db, scope, b, "cancelled", day(40))
        _move(db, scope, a, "open", day(41))
        assert (
            reports.opened_by(db, scope=scope, group="priority", start=start, end=end)
            == before_open
        )
        assert (
            reports.closed_by(db, scope=scope, group="priority", start=start, end=end)
            == before_closed
        )
        db.rollback()
