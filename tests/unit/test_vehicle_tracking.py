"""Positions are off at the start, outside hours stay out, stops end trips."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_assets import tracking
from dotmac_assets.settings import TRACKING_ON, TRACKING_OUTSIDE_HOURS
from dotmac_connector_traccar.plugin import CONTRACT_DIGESTS, MANIFEST, PLUGIN
from dotmac_integration.declared import declared_contracts


def _at(minute: int, north: float) -> SimpleNamespace:
    return SimpleNamespace(
        captured_at=datetime(2026, 1, 5, 9, tzinfo=UTC) + timedelta(minutes=minute),
        latitude=north,
        longitude=0.0,
    )


def test_nothing_is_read_at_the_start() -> None:
    assert TRACKING_ON.default is False
    assert TRACKING_OUTSIDE_HOURS.default is False


def test_the_connector_claims_the_contract_an_app_declares() -> None:
    contract = tracking.positions_contract("any")

    assert CONTRACT_DIGESTS[tracking.CAPABILITY_ID] == contract.contract_digest
    assert tracking.CAPABILITY_ID not in {
        item.capability_id
        for old in PLUGIN.historical_manifests
        for item in old.capabilities
    }
    assert MANIFEST.version == "0.1.0a2"


def test_a_long_stop_ends_a_trip_and_wavering_is_no_move() -> None:
    points = [
        _at(0, 0.0),
        _at(2, 0.01),
        _at(3, 0.0101),
        _at(30, 0.0101),
        _at(32, 0.02),
    ]

    trips = tracking.trips_of(points, timedelta(minutes=5))

    assert len(trips) == 2
    assert trips[0].ended == points[1].captured_at


def test_the_application_with_vehicles_composes_it_and_asks_the_connection() -> None:
    from app.example.modules import MODULES

    assert tracking.module in MODULES
    asked = declared_contracts("example", [tracking.module])
    assert [c.capability_id for c in asked] == [tracking.CAPABILITY_ID]


def test_the_page_says_that_there_is_no_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calendar = SimpleNamespace(zone=UTC)
    monkeypatch.setattr(tracking, "calendar_for", lambda *_: calendar)
    monkeypatch.setattr(tracking, "resolve", lambda _db, spec, **_: spec is TRACKING_ON)
    monkeypatch.setattr(tracking, "get_trail", lambda *_, **__: [])
    monkeypatch.setattr(tracking, "_bindings", lambda *_: [])
    ctx = SimpleNamespace(tenant_id=None, db=None)
    vehicle = SimpleNamespace(id=None, positions_read_at=None, positions_note=None)

    lines = tracking._Positions().lines(ctx, vehicle)  # type: ignore[arg-type]

    assert lines == [("Not read", "no tracking connection")]
