"""What was kept is booked by commands, under the button's own right."""

from __future__ import annotations

from dotmac_accounting import commands
from dotmac_accounting.models import RefusedBooking


def test_the_right_is_the_buttons() -> None:
    assert commands.KEPT.permission == "accounting.settings.manage"
    assert commands.KEPT_REVERSE.permission == "accounting.settings.manage"


def test_a_post_may_settle_what_was_refused_earlier() -> None:
    for command in (commands.KEPT, commands.KEPT_REVERSE, commands.TOTAL):
        assert RefusedBooking in command.writes


def test_taking_back_moves_a_posted_entry() -> None:
    assert commands.KEPT_REVERSE.move.from_states == ("posted",)
    assert commands.KEPT_REVERSE.move.end == "reversed"


def test_booking_and_taking_back_in_one_press_lock_once(monkeypatch) -> None:
    """A second ``run_together`` asks for nothing the first did not lock: only what
    this very press booked is reversed in one."""
    from datetime import date
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_accounting import commands, kept

    day = date(2026, 1, 5)
    new = SimpleNamespace(
        part="book",
        ended_on=None,
        order_id=uuid4(),
        owner="billing",
        kind="invoice",
        document_id=uuid4(),
        entry={"day": day.isoformat(), "lines": []},
        here=False,
        opening=False,
        takes_back=(),
        may_post_later=False,
    )
    ended = SimpleNamespace(
        part="end",
        ended_on=day,
        order_id=uuid4(),
        owner="billing",
        kind="invoice",
        document_id=uuid4(),
    )
    pressed: list = []
    marked: list = []
    here: list = []
    monkeypatch.setattr(
        kept, "_mark_booked_here", lambda db, t, owner, order_id: here.append(order_id)
    )
    monkeypatch.setattr(kept, "has_books", lambda: True)
    monkeypatch.setattr(
        kept, "bound_ledger", lambda: SimpleNamespace(booked=lambda db, **kw: None)
    )
    monkeypatch.setattr(kept, "kept_not_sent", lambda db, t: [new, ended])
    monkeypatch.setattr(kept, "ended_before_sent", lambda db, t: [])
    monkeypatch.setattr(kept, "opening_balances_turn", lambda db, t: True)
    monkeypatch.setattr(kept, "books_began", lambda db, t: None)
    monkeypatch.setattr(kept, "mark_sent", lambda db, t, rows: marked.extend(rows))
    monkeypatch.setattr(kept, "entry_of", lambda order: SimpleNamespace(rate=1))
    monkeypatch.setattr(kept, "write_audit_event", lambda db, **kw: None)
    monkeypatch.setattr(commands, "books_nothing", lambda db, t, value: False)
    monkeypatch.setattr(commands, "standing_entry", lambda db, t, order: uuid4())
    # the entry stands later than the taking back, in a month that is closed
    monkeypatch.setattr(commands, "entry_day", lambda db, t, order: date(2026, 1, 9))
    monkeypatch.setattr(commands, "open_day", lambda db, t, day: date(2026, 2, 1))
    monkeypatch.setattr(kept, "run_together", lambda ctx, calls: pressed.append(calls))
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))
    done = kept.book_kept(ctx)
    assert done == {"booked": 1, "opening": 0, "reversed": 1}
    assert pressed[0][1][1].day == date(2026, 2, 1)
    assert len(pressed) == 1
    assert [call[0] for call in pressed[0]] == [commands.KEPT, commands.KEPT_REVERSE]
    assert marked == [new, ended]
    assert here == [new.order_id, ended.order_id]


def test_t4_a_taking_back_with_nothing_left_to_reverse_is_closed(monkeypatch) -> None:
    from datetime import date
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_accounting import commands, kept

    day = date(2026, 1, 5)
    back = SimpleNamespace(
        part="end",
        ended_on=day,
        order_id=uuid4(),
        owner="payroll",
        kind="run",
        document_id=uuid4(),
        entry={"day": day.isoformat(), "lines": []},
    )
    marked: list = []
    here: list = []
    monkeypatch.setattr(
        kept, "_mark_booked_here", lambda db, t, owner, order_id: here.append(order_id)
    )
    monkeypatch.setattr(kept, "has_books", lambda: True)
    monkeypatch.setattr(kept, "bound_ledger", lambda: SimpleNamespace())
    monkeypatch.setattr(kept, "kept_not_sent", lambda db, t: [back])
    monkeypatch.setattr(kept, "ended_before_sent", lambda db, t: [])
    monkeypatch.setattr(kept, "opening_balances_turn", lambda db, t: True)
    monkeypatch.setattr(kept, "books_began", lambda db, t: None)
    monkeypatch.setattr(kept, "mark_sent", lambda db, t, rows: marked.extend(rows))
    monkeypatch.setattr(kept, "write_audit_event", lambda db, **kw: None)
    monkeypatch.setattr(commands, "standing_entry", lambda db, t, order: None)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))

    done = kept.book_kept(ctx)

    assert done == {"booked": 0, "opening": 0, "reversed": 0, "closed": 1}
    assert marked == [back] and here == [back.order_id]
