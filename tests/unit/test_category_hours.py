"""A category's hours and clock stops, without a database."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_support_flows.ticket_flow import TicketFlow
from dotmac_ticketing import TicketActor, category_hours
from dotmac_ticketing.contracts import CategorySaved

NOW = datetime(2030, 1, 10, 12, tzinfo=UTC)


def _row(day: int, response: int | None, resolution: int | None) -> SimpleNamespace:
    return SimpleNamespace(
        from_day=date(2030, 1, day),
        response_hours=response,
        resolution_hours=resolution,
    )


def test_the_row_in_force_is_the_newest_day_that_has_come(monkeypatch) -> None:
    rows = (_row(20, 9, 9), _row(5, 4, 48), _row(1, 1, 1))
    monkeypatch.setattr(category_hours, "history", lambda *_, **__: rows)
    held = category_hours.in_force(
        None, scope=None, category_id=uuid4(), day=NOW.date()
    )
    assert held is rows[1]


@pytest.mark.parametrize(
    ("given", "kept"), [((None, 72), (4, 72)), ((0, None), (None, 48))]
)
def test_a_number_left_out_is_kept_and_nought_is_none(monkeypatch, given, kept) -> None:
    monkeypatch.setattr(category_hours, "in_force", lambda *_, **__: _row(1, 4, 48))
    db = SimpleNamespace(add=lambda _: None, flush=lambda: None)
    row = category_hours.record(
        db,
        scope=TenantScope(uuid4()),
        category_id=uuid4(),
        from_day=NOW.date(),
        response_hours=given[0],
        resolution_hours=given[1],
        set_by=None,
        now=NOW,
    )
    assert (row.response_hours, row.resolution_hours) == kept


def test_the_day_is_the_companys(monkeypatch) -> None:
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(
        category_hours, "company_zone", lambda *_: ZoneInfo("Africa/Lagos")
    )
    late = datetime(2030, 1, 10, 23, 30, tzinfo=UTC)
    assert category_hours.company_day(None, uuid4(), late) == date(2030, 1, 11)


def test_hours_do_not_count_from_a_day_gone_by(monkeypatch) -> None:
    monkeypatch.setattr(category_hours, "company_day", lambda *_: NOW.date())
    with pytest.raises(BadRequestError):
        category_hours.set_hours(
            None,
            scope=TenantScope(uuid4()),
            actor=TicketActor.staff(uuid4()),
            holds=lambda _: True,
            category_id=uuid4(),
            from_day=date(2030, 1, 9),
            response_hours=1,
            resolution_hours=None,
            now=NOW,
        )


def test_a_change_that_says_nothing_about_hours_touches_no_target(
    monkeypatch,
) -> None:
    from dotmac_support_flows import ticket_flow

    def touched(*_: object, **__: object) -> None:
        raise AssertionError("a target was touched")

    monkeypatch.setattr(ticket_flow, "set_target", touched)
    monkeypatch.setattr(ticket_flow, "retire_target", touched)
    monkeypatch.setattr(
        ticket_flow, "find_policy", lambda *_, **__: SimpleNamespace(policy_id=uuid4())
    )
    flow = SimpleNamespace(
        config=SimpleNamespace(clock_policy_code="p", first_response=True)
    )
    event = CategorySaved(
        category_id=uuid4(),
        code="a",
        parent_code=None,
        change="changed",
        active=True,
        version=2,
    )
    TicketFlow.saved(flow, None, None, event)


def test_a_moved_deadline_is_written_to_the_history(monkeypatch) -> None:
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(category_hours, "company_zone", lambda *_: ZoneInfo("UTC"))
    lines: list[object] = []
    db = SimpleNamespace(add=lines.append, flush=lambda: None)
    category_hours.note_retimed(
        db,
        scope=TenantScope(uuid4()),
        ticket_id=uuid4(),
        actor=TicketActor.staff(uuid4()),
        version=3,
        moved=[("due_at", NOW, NOW.replace(day=12))],
        at=NOW,
    )
    assert [(x.field, x.origin, x.new_value) for x in lines] == [
        ("due_at", "retimed", "12 Jan 2030 12:00")
    ]


def test_waiting_stops_the_solution_clock_never_the_first_answer() -> None:
    import inspect

    from dotmac_support_flows import ticket_flow

    source = inspect.getsource(ticket_flow)
    calls = source.count("apply_stop(\n")
    assert calls == source.count("kind=ObligationKind.RESOLUTION,  # not the first")
