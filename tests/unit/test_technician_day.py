"""A technician's day: the order by hand. Stand-ins only; no database.

New from the design; not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_work_orders.day import earlier
from dotmac_work_orders.settings import TECHNICIAN_DAY
from dotmac_work_orders.travel import day_key


def _visit(hour: int, number: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        public_id=number or f"WO-{hour}",
        day_order=None,
        scheduled_start=datetime(2030, 1, 2, hour, tzinfo=UTC),
    )


def test_one_press_moves_a_visit_one_place_up_and_numbers_the_day() -> None:
    nine, ten, noon = _visit(9), _visit(10), _visit(12)
    earlier(noon, [nine, ten], "2030-01-02")
    assert [v.day_order[-2:] for v in (nine, noon, ten)] == ["01", "02", "03"]
    earlier(noon, [nine, ten], "2030-01-02")
    assert noon.day_order == "2030-01-02 01"
    earlier(noon, [nine, ten], "2030-01-02")
    assert noon.day_order == "2030-01-02 01"


def test_two_visits_of_one_minute_stand_in_the_order_of_their_numbers() -> None:
    first, second = _visit(9, "WO-1"), _visit(9, "WO-2")
    assert day_key(first) < day_key(second)
    earlier(first, [second], "2030-01-02")
    assert [v.day_order[-2:] for v in (first, second)] == ["01", "02"]


def test_the_day_is_off_at_the_start() -> None:
    assert TECHNICIAN_DAY.default is False
