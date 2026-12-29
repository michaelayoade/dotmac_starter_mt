"""The straight line between two map points. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_work_orders import day
from dotmac_work_orders.travel import IN_THE_DAY, kilometres


def test_the_line_between_a_point_and_itself_is_nothing() -> None:
    assert kilometres((9.0, 7.0), (9.0, 7.0)) == 0


def test_one_degree_of_latitude_is_about_111_km() -> None:
    assert 110 < kilometres((9.0, 7.0), (10.0, 7.0)) < 112
    assert kilometres((9.0, 7.0), (10.0, 7.0)) == kilometres((10.0, 7.0), (9.0, 7.0))


def test_my_day_counts_the_visits_the_travel_column_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An approved visit stays in the day, so the next way starts from it."""
    monkeypatch.setattr(day, "_on", lambda *_: True)
    monkeypatch.setattr(day, "_zone", lambda *_: ZoneInfo("UTC"))
    asked: list[Any] = []

    def scalars(statement: Any) -> Any:
        asked.append(statement)
        return SimpleNamespace(all=lambda: [])

    ctx = SimpleNamespace(
        db=SimpleNamespace(scalars=scalars),
        tenant_id=uuid4(),
        actor=SimpleNamespace(id=uuid4()),
    )
    day.my_day(ctx, None)  # type: ignore[arg-type]
    values = asked[0].compile().params.values()
    assert list(IN_THE_DAY) in [list(v) for v in values if isinstance(v, (list, tuple))]
    assert "approved" in IN_THE_DAY
