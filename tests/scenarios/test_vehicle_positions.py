"""Where a vehicle is and the trips it made, from the tracking system: the
administrator connects it, says which tracker is in the car and switches
reading on; the job asks, and the vehicle's page shows the last position and
the day's trip. Written new, not run.

The connector is the real Traccar one. Only its transport is replaced: what the
tracking server would answer is made up here and nothing is contacted. The
connector source is the integrator's own, given that registry.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import httpx
import pytest
from dotmac_assets.models import Vehicle
from dotmac_assets.settings import TRACKING_ON, TRACKING_OUTSIDE_HOURS
from dotmac_assets.vehicle_positions import vehicle_positions
from dotmac_connector_traccar.plugin import TraccarPlugin
from dotmac_integration import connector_source
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.access import ADMIN
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.test_online_payment import _connect
from tests.test_integration_organisation_pg import _activate, _key

_CAPABILITY = "vehicle.tracking.positions.v1"
_PASSWORD = "made-up-tracker-" + "password"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk-track")  # a made-up app key, to seal the password
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


class _Tracking:
    """What the tracking server would answer; no network."""

    def __init__(self, unit: str) -> None:
        self.unit = unit
        self.driven: list[dict[str, object]] = []

    def drive(self) -> None:
        """Two places a minute and some way apart, from now on."""
        now = datetime.now(UTC)
        self.driven = [
            {
                "id": number,
                "deviceId": 1,
                "fixTime": (now + timedelta(seconds=60 * number)).isoformat(),
                "latitude": 6.50 + number * 0.01,
                "longitude": 3.35,
                "valid": True,
            }
            for number in (1, 2)
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "traccar", request.url
        path = request.url.path
        if path == "/api/session":
            return httpx.Response(200, json={}, headers={"set-cookie": "JSESSIONID=1"})
        if path == "/api/devices":
            device = {"id": 1, "uniqueId": self.unit, "name": "Van"}
            return httpx.Response(200, json=[device])
        assert path == "/api/positions", request.url
        return httpx.Response(200, json=self.driven)


@pytest.mark.journey("E44")
def test_a_vehicle_is_seen_where_it_is(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    unit = f"T-{held.run[:8]}"
    with cast.acting("store", "stores") as ctx:
        make(
            ctx,
            held,
            f"{key}:car",
            "car",
            "vehicle",
            given={
                "code": f"V{held.run[:6]}",
                "make": "Made",
                "model": "Up",
                "year": "2025",
                "ownership": "leased",
                "asset_id": "",
                "driver_id": "",
            },
        )
    tracking = _Tracking(unit)
    registry = ConnectorRegistry(
        (TraccarPlugin(transport=httpx.MockTransport(tracking)),)
    )
    connector_source.install_connector_source(lambda: registry)
    try:
        with planted(connector_source, "discover", lambda: registry):
            _walk(cast, held, key, tracking, registry, unit)
    finally:
        connector_source.install_connector_source(None)


def _walk(
    cast: Cast,
    held: Held,
    key: str,
    tracking: _Tracking,
    registry: ConnectorRegistry,
    unit: str,
) -> None:
    with cast.acting(*ADMIN) as ctx:
        _connect(
            ctx,
            registry,
            "traccar",
            given={
                "base_url": "http://traccar:8082",
                "connect_timeout_seconds": "5",
                "read_timeout_seconds": "5",
            },
            passwords={
                "service_email": "tracker@example.com",
                "service_password": _PASSWORD,
            },
            wanted=(_CAPABILITY,),
        )
        act(
            ctx,
            held,
            f"{key}:tracker",
            "car",
            "vehicle",
            "set_tracker",
            values={"set_tracker_ref": unit},
        )
        for setting in (TRACKING_ON, TRACKING_OUTSIDE_HOURS):
            upsert_by_key(
                ctx.db, setting.domain, setting.key, True, tenant_id=ctx.tenant_id
            )

    def read() -> None:
        cast.run_job("assets_tracking", "read_vehicle_positions")

    def shown() -> dict[str, str]:
        with cast.acting(*ADMIN) as ctx:
            entries = vehicle_positions(ctx, held.ids["car"], limit=50, offset=0)
            return {entry.who: entry.text for entry in entries}

    read()  # reading starts from here
    tracking.drive()
    read()
    lines = shown()
    assert "Not read" not in lines, lines
    assert lines["Last position"].startswith("6.52000, 3.35000"), lines
    assert lines["Distance today"] == "1.1 km", lines
    assert lines["Trip"].endswith("1.1 km"), lines
    with cast.acting(*ADMIN) as ctx:
        row = ctx.db.get(Vehicle, UUID(held.ids["car"]))
        assert row.positions_read_at is not None and not row.positions_note
