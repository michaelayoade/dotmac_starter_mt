"""A vehicle is booked once for a time, and only one without a regular driver."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_assets import actions, trips
from dotmac_assets.models import Vehicle, VehicleStatus
from dotmac_kernel.exceptions import BadRequestError

_AT = datetime(2030, 1, 7, 9, tzinfo=UTC)
_UNTIL = _AT + timedelta(hours=3)


def _vehicle(**said):
    base = {
        "id": uuid.uuid4(),
        "driver_id": None,
        "status": VehicleStatus.ACTIVE,
        "odometer_km": 100,
        "odometer_read_on": None,
    }
    return SimpleNamespace(**{**base, **said})


@pytest.mark.parametrize(
    ("said", "other", "why"),
    [
        ({"driver_id": uuid.uuid4()}, None, "regular driver"),
        ({"status": VehicleStatus.MAINTENANCE}, None, "not in service"),
        ({}, uuid.uuid4(), "already booked"),
    ],
)
def test_why_a_vehicle_is_not_free(said, other, why) -> None:
    db = SimpleNamespace(scalar=lambda query: other)

    found = trips.why_not_free(db, uuid.uuid4(), _vehicle(**said), _AT, _UNTIL)

    assert why in found


def test_a_booking_ends_after_it_starts_and_is_not_in_the_past() -> None:
    ctx = SimpleNamespace(now=_AT)
    with pytest.raises(BadRequestError):
        trips.book_vehicle(ctx, uuid.uuid4(), {"starts_at": _AT, "ends_at": _AT})
    with pytest.raises(BadRequestError):
        trips.book_vehicle(
            ctx,
            uuid.uuid4(),
            {"starts_at": _AT - timedelta(days=1), "ends_at": _UNTIL},
        )


def _locked(vehicle):
    return SimpleNamespace(one=lambda model: vehicle if model is Vehicle else None)


def test_kilometres_back_move_the_vehicle_on_and_never_back() -> None:
    vehicle = _vehicle()
    value = SimpleNamespace(day=None)
    row = SimpleNamespace(start_km=100, end_km=180, returned_at=None)

    actions._bring_back(_locked(vehicle), row, value, _AT)

    assert vehicle.odometer_km == 180
    assert vehicle.odometer_read_on == _AT.date()
    with pytest.raises(BadRequestError):
        actions._bring_back(
            _locked(vehicle),
            SimpleNamespace(start_km=180, end_km=90, returned_at=None),
            value,
            _AT,
        )
