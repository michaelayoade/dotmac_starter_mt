# ruff: noqa: F811, F401, C408, E501
"""Past figures stay put; one finish per round; the import's own status line;
a rerun's updated_at; settle_due with the setting off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions, confirmation, imports, reports, service
from dotmac_ticketing import settings as tsettings
from dotmac_ticketing.contracts import ImportChange, ImportTicket
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_ticketing.models import TenantTicketChange
from sqlalchemy import select
from test_confirmation_pg import _ask, _resolved, _setup, kit
from test_conversation_pg import (
    STAFF,
    admin,
    app,
    database,
    holds_all,
    tenant,
)
from ticketing_support import tenant_session


def D(m, d):
    return datetime(2026, m, d, 12, tzinfo=UTC)


MONTH = {
    k: (datetime(2026, k, 1, tzinfo=UTC), datetime(2026, k + 1, 1, tzinfo=UTC))
    for k in (5, 6, 7)
}


def _rec(**kw):
    base = {
        "id": uuid.uuid4(),
        "number": f"IMP-{uuid.uuid4().hex[:8]}",
        "title": "t",
        "status": Status.CLOSED,
        "priority": Priority.LOW,
        "created_at": D(5, 4),
        "updated_at": D(5, 20),
    }
    return ImportTicket(**{**base, **kw})


def _closed(db, scope, k):
    return sum(
        f.count
        for f in reports.closed_by(
            db, scope=scope, group="month", start=MONTH[k][0], end=MONTH[k][1]
        )
    )


def _opened(db, scope, k):
    return sum(
        f.count
        for f in reports.opened_by(
            db, scope=scope, group="month", start=MONTH[k][0], end=MONTH[k][1]
        )
    )


_ORDER: dict = {}


def _line(db, scope, ticket_id, at, old, new, order=None):
    """A status line as the source sent it; its own order number unless given."""
    if order is None:
        order = _ORDER[ticket_id] = _ORDER.get(ticket_id, 0) + 1
    imports.import_change(
        db,
        scope=scope,
        record=ImportChange(
            uuid.uuid4(), ticket_id, "status", at, old, new, order=order
        ),
    )


def _reopen(db, scope, ports, ticket_id, version=1):
    actions.move_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=ticket_id,
        expected_version=version, target=Status.OPEN, ports=ports,
    )  # fmt: skip


def test_resolved_then_closed_counts_one_finish_in_the_month_it_was_finished(
    app, tenant
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(
            db,
            scope=scope,
            record=_rec(resolved_at=D(5, 31), closed_at=D(6, 1), updated_at=D(6, 1)),
        )
        _line(db, scope, t, D(5, 4), "new", "open")
        _line(db, scope, t, D(5, 31), "open", "resolved")
        _line(db, scope, t, D(6, 1), "resolved", "closed")
        assert (_closed(db, scope, 5), _closed(db, scope, 6)) == (1, 0)
        db.rollback()


def test_a_finished_import_without_history_keeps_its_month_after_a_reopening(
    app, tenant, kit
):
    scope = TenantScope(tenant)
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(
            db, scope=scope, record=_rec(resolved_at=D(5, 20), closed_at=D(5, 20))
        )
        assert (_opened(db, scope, 5), _closed(db, scope, 5)) == (1, 1)
        before = reports.open_at(db, scope=scope, moment=MONTH[6][0])
        _reopen(db, scope, ports, t)
        assert (_opened(db, scope, 5), _closed(db, scope, 5)) == (1, 1)
        assert reports.open_at(db, scope=scope, moment=MONTH[6][0]) == before == 0
        db.rollback()


def test_an_open_import_without_history_stays_open_in_the_past_after_a_merge(
    app, tenant
):
    scope = TenantScope(tenant)
    from sqlalchemy import text

    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_rec(status=Status.OPEN))
        before = (
            _opened(db, scope, 5),
            reports.open_at(db, scope=scope, moment=MONTH[6][0]),
        )
        _line(db, scope, t, D(7, 2), "open", "merged")
        db.execute(
            text("update mod_tkt.tickets set status='merged' where id=:i"), {"i": t}
        )
        after = (
            _opened(db, scope, 5),
            reports.open_at(db, scope=scope, moment=MONTH[6][0]),
        )
        assert before == after == (1, 1)
        db.rollback()


def test_when_the_only_status_lines_are_later_the_first_ones_old_value_is_used(
    app, tenant
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_rec(status=Status.OPEN))
        assert reports.open_at(db, scope=scope, moment=MONTH[6][0]) == 1
        _line(db, scope, t, D(7, 2), "closed", "open")  # was closed before July
        assert reports.open_at(db, scope=scope, moment=MONTH[6][0]) == 0
        db.rollback()


def test_a_history_that_stops_before_the_close_still_counts_the_close(app, tenant):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(
            db, scope=scope, record=_rec(resolved_at=D(5, 20), closed_at=D(5, 20))
        )
        _line(db, scope, t, D(5, 5), "new", "open")  # nothing after
        assert _closed(db, scope, 5) == 1
        db.rollback()


def test_the_import_writes_one_status_line_for_a_finish_date_marked_as_import(
    app, tenant
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        r = _rec(resolved_at=D(5, 20), closed_at=D(5, 22))
        t = imports.import_ticket(db, scope=scope, record=r)
        imports.import_ticket(db, scope=scope, record=r)  # a rerun adds nothing
        lines = db.scalars(
            select(TenantTicketChange).where(
                TenantTicketChange.tenant_id == tenant,
                TenantTicketChange.ticket_id == t,
            )
        ).all()
        assert [
            (x.field, x.new_value, x.effective_at, x.origin, x.actor_kind)
            for x in lines
        ] == [("status", "resolved", D(5, 20), "import", "import")]
        db.rollback()


def test_a_rerun_does_not_call_updated_at_different_after_the_new_system_changed_it(
    app, tenant, kit
):
    scope = TenantScope(tenant)
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        r = _rec(resolved_at=D(5, 20))
        t = imports.import_ticket(db, scope=scope, record=r)
        _reopen(db, scope, ports, t)
        batch = imports.ImportBatch(scope)
        batch.ticket(db, r)
        fields = {k[1] for k in batch.differs}
        assert "status" in fields and "updated_at" not in fields, fields
        db.rollback()


def test_settle_due_with_the_setting_off_locks_nothing(app, tenant, kit):
    scope = TenantScope(tenant)
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        _setup(db, scope, auto_confirm=False)
        for _ in range(6):
            _ask(db, scope, ports, _resolved(db, scope, ports))
        db.commit()
    locked = []
    real = confirmation._lock_ticket

    def spy(*a, **k):
        locked.append(a[2])
        return real(*a, **k)

    confirmation._lock_ticket = spy
    try:
        with tenant_session(app, tenant) as db:
            run = confirmation.settle_due(
                db, scope=scope, now=datetime.now(UTC) + timedelta(days=3),
                limit=2, ports=ports,
            )  # fmt: skip
            db.rollback()
    finally:
        confirmation._lock_ticket = real
    assert (run.settled, run.blocked, run.failed) == (0, 0, 0)
    assert locked == []


def test_settle_due_with_the_setting_on_locks_no_more_than_it_settles(app, tenant, kit):
    scope = TenantScope(tenant)
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        _setup(db, scope, auto_confirm=True)
        for _ in range(6):
            _ask(db, scope, ports, _resolved(db, scope, ports))
        db.commit()
    locked = []
    real = confirmation._lock_ticket

    def spy(*a, **k):
        locked.append(a[2])
        return real(*a, **k)

    confirmation._lock_ticket = spy
    try:
        with tenant_session(app, tenant) as db:
            run = confirmation.settle_due(
                db, scope=scope, now=datetime.now(UTC) + timedelta(days=3),
                limit=2, ports=ports,
            )  # fmt: skip
            db.rollback()
    finally:
        confirmation._lock_ticket = real
    assert run.settled == 2 and len(locked) == 2


# -- past figures never move: every imported state against every later event ------

MONTHS = {
    k: (datetime(2026, k, 1, tzinfo=UTC), datetime(2026, k + 1, 1, tzinfo=UTC))
    for k in (4, 5, 6, 7, 8)
}
LATER = datetime(2026, 11, 1, 12, tzinfo=UTC)

#: name -> (record fields, the history lines (at, old, new), closed finishes expected, month)
STATES = {
    "open": (dict(status=Status.OPEN), [(D(5, 4), "new", "open")], 0, None),
    "resolved dated": (
        dict(status=Status.RESOLVED, resolved_at=D(5, 20)),
        [(D(5, 20), "open", "resolved")],
        1,
        5,
    ),
    "closed dated": (
        dict(status=Status.CLOSED, closed_at=D(5, 20)),
        [(D(5, 20), "open", "closed")],
        1,
        5,
    ),
    "closed, own dates differ from history": (
        dict(status=Status.CLOSED, resolved_at=D(6, 2), closed_at=D(6, 2)),
        [(D(5, 31), "open", "resolved"), (D(6, 2), "resolved", "closed")],
        1,
        5,
    ),
    "resolved then closed": (
        dict(status=Status.CLOSED, resolved_at=D(5, 31), closed_at=D(6, 1)),
        [(D(5, 31), "open", "resolved"), (D(6, 1), "resolved", "closed")],
        1,
        5,
    ),
    "cancelled dated": (
        dict(status=Status.CANCELLED, closed_at=D(5, 20)),
        [(D(5, 20), "open", "cancelled")],
        0,
        None,
    ),
    "resolved undated": (
        dict(status=Status.RESOLVED),
        [(D(5, 20), "open", "resolved")],
        1,
        5,
    ),
    "closed undated": (
        dict(status=Status.CLOSED),
        [(D(5, 20), "open", "closed")],
        1,
        5,
    ),
    "cancelled undated": (
        dict(status=Status.CANCELLED),
        [(D(5, 20), "open", "cancelled")],
        0,
        None,
    ),
}
HISTORY = ("none", "full", "stops before the close")
LATER_EVENTS = ("nothing", "reopening", "merge", "cancel")


def _figures(db, scope):
    return {
        k: (
            _closed(db, scope, k)
            if k in MONTH
            else sum(
                f.count
                for f in reports.closed_by(
                    db, scope=scope, group="month", start=a, end=b
                )
            ),
            reports.open_at(db, scope=scope, moment=b),
        )
        for k, (a, b) in MONTHS.items()
    }


def _later(db, scope, ticket_id, event):
    from sqlalchemy import text

    current = db.execute(
        text("select status from mod_tkt.tickets where id=:i"), {"i": ticket_id}
    ).scalar()
    target = {"reopening": "open", "merge": "merged", "cancel": "cancelled"}[event]
    _line(db, scope, ticket_id, LATER, current, target)
    db.execute(
        text(
            "update mod_tkt.tickets set status=:s, resolved_at=null, closed_at=null, "
            "updated_at=:u where id=:i"
        )
        if target == "open"
        else text("update mod_tkt.tickets set status=:s, updated_at=:u where id=:i"),
        {"s": target, "u": LATER, "i": ticket_id},
    )


#: Every state with every later event that can happen to it: only a finished
#: ticket is reopened.
STATE_AND_EVENT = [
    (state, event)
    for state, (fields, *_) in STATES.items()
    for event in LATER_EVENTS
    if event != "reopening" or fields["status"] in (Status.RESOLVED, Status.CLOSED)
]


@pytest.mark.parametrize("history", HISTORY)
@pytest.mark.parametrize(("state", "event"), STATE_AND_EVENT)
def test_past_figures_are_the_same_whatever_happens_later(
    app, tenant, state, event, history
):
    fields, lines, finishes, month = STATES[state]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        record = _rec(created_at=D(5, 4), updated_at=D(5, 20), **fields)
        t = imports.import_ticket(db, scope=scope, record=record)
        if history == "full":
            for at, old, new in lines:
                _line(db, scope, t, at, old, new)
            _line(db, scope, t, D(5, 4), "new", "open")
        elif history == "stops before the close":
            _line(db, scope, t, D(5, 5), "new", "open")
        before = _figures(db, scope)
        assert sum(v[0] for v in before.values()) == finishes, before
        if month is not None:
            # with no history of its own, the ticket's own dates say when
            if state.startswith("closed, own dates") and history != "full":
                month = 6
            assert before[month][0] == finishes, before
        if event != "nothing":
            _later(db, scope, t, event)
        assert _figures(db, scope) == before
        db.rollback()


def test_a_caller_cannot_override_the_auto_confirm_setting_of_settle_ticket():
    import inspect

    assert (
        "auto_confirm" not in inspect.signature(confirmation.settle_ticket).parameters
    )


# -- lines at one instant: the source's own order decides ------------------------

TIES = {
    # name: (record fields, [(at, old, new)] in the source's order, expected closed
    #        finishes per month May..Aug, current status)
    "in progress, resolved and closed in one second": (
        dict(status=Status.CLOSED, resolved_at=D(5, 31), closed_at=D(5, 31)),
        [(D(5, 4), "new", "open"), (D(5, 31), "open", "in_progress"),
         (D(5, 31), "in_progress", "resolved"), (D(5, 31), "resolved", "closed")],
        {5: 1, 6: 0, 7: 0, 8: 0},
    ),
    "resolved, reopened in the same second, closed in July": (
        dict(status=Status.CLOSED, resolved_at=D(5, 31), closed_at=D(7, 2)),
        [(D(5, 31), "open", "resolved"), (D(5, 31), "resolved", "open"),
         (D(7, 2), "open", "closed")],
        {5: 0, 6: 0, 7: 1, 8: 0},
    ),
    "resolved and reopened, nothing after": (
        dict(status=Status.OPEN),
        [(D(5, 31), "open", "resolved"), (D(5, 31), "resolved", "open")],
        {5: 0, 6: 0, 7: 0, 8: 0},
    ),
    "cancelled in July, resolved in May, with the history": (
        dict(status=Status.CANCELLED, resolved_at=D(5, 20), closed_at=D(7, 1)),
        [(D(5, 4), "new", "open"), (D(5, 20), "open", "resolved"),
         (D(7, 1), "resolved", "cancelled")],
        {5: 1, 6: 0, 7: 0, 8: 0},
    ),
    "cancelled in July with a resolved date, no history": (
        dict(status=Status.CANCELLED, resolved_at=D(5, 20), closed_at=D(7, 1)),
        [],
        {5: 0, 6: 0, 7: 0, 8: 0},
    ),
}  # fmt: skip


def _by_month(db, scope):
    return {
        k: sum(
            f.count
            for f in reports.closed_by(
                db, scope=scope, group="month", start=MONTHS[k][0], end=MONTHS[k][1]
            )
        )
        for k in (5, 6, 7, 8)
    }


@pytest.mark.parametrize("name", list(TIES))
def test_lines_at_one_instant_give_the_same_figures_in_any_arrival_order(
    app, tenant, name
):
    fields, lines, expected = TIES[name]
    scope = TenantScope(tenant)
    seen = []
    for reverse in (False, True, False):
        with tenant_session(app, tenant) as db:
            record = _rec(created_at=D(5, 4), updated_at=D(7, 10), **fields)
            t = imports.import_ticket(db, scope=scope, record=record)
            numbered = list(enumerate(lines, 1))
            for order, (when, old, new) in reversed(numbered) if reverse else numbered:
                _line(db, scope, t, when, old, new, order=order)  # new ids each time
            seen.append((_by_month(db, scope), _figures(db, scope)))
            db.rollback()
    assert seen[0][0] == expected, seen[0]
    assert seen[0] == seen[1] == seen[2]


def test_a_missing_or_double_order_number_is_a_named_refusal(app, tenant):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_rec(status=Status.OPEN))
        with pytest.raises(imports.ImportRefused) as none:
            imports.import_change(
                db, scope=scope,
                record=ImportChange(uuid.uuid4(), t, "status", D(5, 5), "new", "open"),
            )  # fmt: skip
        assert none.value.code == "no_order"
        _line(db, scope, t, D(5, 5), "new", "open", order=1)
        with pytest.raises(imports.ImportRefused) as double:
            _line(db, scope, t, D(5, 6), "open", "resolved", order=1)
        assert double.value.code == "double_order"
        db.rollback()


def test_a_change_made_here_does_not_take_an_imported_order_number(app, tenant, kit):
    scope = TenantScope(tenant)
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_rec(status=Status.OPEN))
        actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t,
            expected_version=1, target=Status.RESOLVED, ports=ports,
        )  # fmt: skip
        # staff changed the ticket before the source's line 1 arrived: still accepted
        _line(db, scope, t, D(5, 5), "new", "open", order=1)
        lines = service.list_ticket_changes(db, scope=scope, ticket_id=t)
        assert [c.origin for c in lines if c.field == "status"] == ["import", "transition"]  # fmt: skip
        with pytest.raises(
            imports.ImportRefused
        ) as double:  # imported ones still count
            _line(db, scope, t, D(5, 6), "open", "resolved", order=1)
        assert double.value.code == "double_order"
        db.rollback()


def test_the_same_import_twice_with_new_line_ids_is_refused_and_changes_nothing(
    app, tenant
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        record = _rec(resolved_at=D(5, 20))
        t = imports.import_ticket(db, scope=scope, record=record)
        _line(db, scope, t, D(5, 20), "open", "resolved", order=1)
        before = _figures(db, scope)
        with pytest.raises(imports.ImportRefused) as again:
            _line(db, scope, t, D(5, 20), "open", "resolved", order=1)
        assert again.value.code == "double_order"
        assert _figures(db, scope) == before
        db.rollback()


def test_a_cancelled_ticket_is_dated_by_closed_at_else_updated_at_never_resolved_at(
    app, tenant
):
    scope = TenantScope(tenant)
    from sqlalchemy import text

    with tenant_session(app, tenant) as db:
        for fields, day in (
            (dict(resolved_at=D(5, 20), closed_at=D(7, 1)), D(7, 1)),
            (dict(resolved_at=D(5, 20)), D(7, 10)),
        ):
            t = imports.import_ticket(
                db, scope=scope,
                record=_rec(status=Status.CANCELLED, created_at=D(5, 4), updated_at=D(7, 10), **fields),
            )  # fmt: skip
            got = (
                db.execute(
                    text(
                        "select effective_at from mod_tkt.ticket_changes where ticket_id=:i"
                    ),
                    {"i": t},
                )
                .scalars()
                .all()
            )
            assert got == [day]
        db.rollback()
