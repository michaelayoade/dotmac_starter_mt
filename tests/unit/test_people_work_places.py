"""How far from the work place a check was; noted, never refused."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_people import work_places

_PLACE = "6.500000,3.350000"


def _employee(place: Any) -> Any:
    return SimpleNamespace(tenant_id=uuid4(), work_place_id=place)


def _db(employee: Any) -> Any:
    place = SimpleNamespace(
        tenant_id=employee.tenant_id, active=True, position=_PLACE, name="Office"
    )
    return SimpleNamespace(get=lambda *a: place)


@pytest.mark.parametrize(
    ("most", "latitude", "noted"),
    [(0, "6.6", False), (200, "6.500500", False), (200, "6.510000", True)],
)
def test_noted_only_outside_a_set_distance(
    monkeypatch: pytest.MonkeyPatch, most: int, latitude: str, noted: bool
) -> None:
    monkeypatch.setattr(work_places, "resolve", lambda *a, **k: most)
    employee = _employee(uuid4())
    found = work_places.away(
        _db(employee), employee, Decimal(latitude), Decimal("3.35"), "10"
    )
    assert (found is not None) is noted


def test_no_work_place_or_position_says_nothing() -> None:
    one = Decimal(1)
    assert work_places.away(None, _employee(None), one, one, "1") is None
    assert work_places.away(None, _employee(uuid4()), None, None, "1") is None


@pytest.mark.parametrize("accuracy", [None, "", "nan", "-1", "5000"])
def test_a_coarse_or_unknown_position_is_not_noted(
    monkeypatch: pytest.MonkeyPatch, accuracy: Any
) -> None:
    monkeypatch.setattr(work_places, "resolve", lambda *a, **k: 200)
    employee = _employee(uuid4())
    found = work_places.away(
        _db(employee), employee, Decimal("6.51"), Decimal("3.35"), accuracy
    )
    assert found is None


@pytest.mark.parametrize("said", ["", "here", "91,0", None])
def test_a_point_that_is_not_one(said: Any) -> None:
    assert work_places.point(said) is None
