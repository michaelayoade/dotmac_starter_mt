"""Billing project time: who is offered it, which rate holds for a day and
which new date is refused."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from dotmac_projects import time_billing

TODAY = date(2026, 6, 15)


def _rate(day: date) -> SimpleNamespace:
    return SimpleNamespace(holds_from=day)


def test_it_needs_a_binding_and_leaves_the_right_to_the_action() -> None:
    held = list(time_billing._BILLING)
    # no right of Billing's is asked here (D-1347): the action has its own
    anybody = SimpleNamespace(can=lambda right: False)
    try:
        time_billing.bind_time_billing(None)
        assert not time_billing._may(anybody)  # type: ignore[arg-type]
        # with nobody to ask, a line counts as still there
        assert time_billing.on_a_draft(None, None, {1}) == {1}  # type: ignore[arg-type]
        time_billing.bind_time_billing(
            time_billing.TimeBilling(lambda c, a: (), lambda d, t, ids: ids)
        )
        assert time_billing._may(anybody)  # type: ignore[arg-type]
        assert time_billing.on_a_draft(None, None, {1}) == set()  # type: ignore[arg-type]
    finally:
        time_billing._BILLING[:] = held


def test_hours_are_priced_by_the_day_worked() -> None:
    first, second = _rate(date(2026, 1, 1)), _rate(date(2026, 6, 1))
    rates = (first, second)
    assert time_billing.rate_on(rates, date(2025, 12, 31)) is None
    assert time_billing.rate_on(rates, date(2026, 5, 31)) is first
    assert time_billing.rate_on(rates, date(2026, 6, 1)) is second


def test_a_new_rate_never_reprices_earlier_hours() -> None:
    rates = (_rate(date(2026, 1, 1)),)
    worked = [(date(2026, 6, 1), False)]
    reprices = time_billing.reprices
    assert reprices(rates, worked, date(2026, 5, 1), TODAY)
    assert not reprices(rates, worked, TODAY, TODAY)
    # today's hours, once billed, keep their price
    assert reprices(rates, [(TODAY, True)], TODAY, TODAY)
    # hours with no price yet may be given one
    assert not reprices((), worked, date(2026, 1, 1), TODAY)
    assert not reprices(rates, [(date(2025, 12, 1), False)], date(2025, 12, 1), TODAY)


def test_two_rates_make_lines_of_one_period() -> None:
    lines = time_billing.lines_for(
        "Fibre",
        [
            (Decimal(100), [(date(2026, 1, 5), Decimal(2))]),
            (Decimal(120), [(date(2026, 6, 2), Decimal(3))]),
        ],
    )
    assert {(line.first, line.last) for line in lines} == {
        (date(2026, 1, 5), date(2026, 6, 2))
    }
    assert [line.hours for line in lines] == [2, 3]
    assert lines[1].description == "Time on Fibre, 2026-06-02 to 2026-06-02"


def test_hours_on_a_draft_or_marked_do_not_wait() -> None:
    def entry(line: int | None, note: str | None) -> SimpleNamespace:
        return SimpleNamespace(billed_line_id=line, closed_note=note)

    open_, gone, drafted, marked = (
        entry(None, None),
        entry(1, None),
        entry(2, None),
        entry(None, "INV-1"),
    )
    there = {2}
    assert time_billing.waiting([open_, gone, drafted, marked], there) == [open_, gone]


def test_a_marked_hour_keeps_a_price_only_where_it_had_one() -> None:
    marked = SimpleNamespace(
        billed_line_id=None, closed_note="INV-1", worked_on=date(2026, 6, 1)
    )
    held = time_billing._priced_already
    assert not held(marked, set(), ())
    assert held(marked, set(), (_rate(date(2026, 1, 1)),))


def test_the_form_has_seen_each_waiting_entry() -> None:
    one = SimpleNamespace(id="a", hours=Decimal("2.50"))
    two = SimpleNamespace(id="b", hours=Decimal(1))
    assert time_billing._covered([one]) == {"a": "2.5"}
    assert time_billing._covered([one, two]) != time_billing._covered([one])
