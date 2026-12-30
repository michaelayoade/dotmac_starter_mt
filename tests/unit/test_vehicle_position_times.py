"""Positions never reach back past where reading began, and they really go
after their days (D-1014). Written new, not run.

Real: the reading of one vehicle, the job, and positioning's tables. Stood in:
the connector's answer, the company's settings and its working calendar."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from dotmac_assets import tracking
from dotmac_assets.models import Vehicle
from dotmac_assets.settings import (
    TRACKING_KEEP_DAYS,
    TRACKING_ON,
    TRACKING_OUTSIDE_HOURS,
)
from dotmac_connector_traccar.client import (
    ORIGIN,
    SERVICE_EMAIL,
    SERVICE_PASSWORD_BINDING,
)
from dotmac_connector_traccar.plugin import TraccarPlugin
from dotmac_connector_traccar.query import HISTORY_CAPABILITY_ID
from dotmac_integration.spi import QueryRequest, QueryStatus
from dotmac_kernel.cache import TenantScope
from dotmac_positioning import get_current_position, get_trail, service
from dotmac_positioning.models import TENANT_MODELS
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.record_app_key import record_app_key

_TENANT = uuid4()


def _vehicle(**over: Any) -> SimpleNamespace:
    said = {
        "id": uuid4(),
        "tenant_id": _TENANT,
        "tracker_ref": "made-up",
        "positions_read_at": None,
        "positions_from": None,
        "positions_note": None,
    }
    return SimpleNamespace(**{**said, **over})


def _connector(monkeypatch: pytest.MonkeyPatch, positions: list) -> list[dict]:
    asked: list[dict] = []
    answer = SimpleNamespace(
        status=QueryStatus.SUCCEEDED, observation={"positions": positions}
    )
    registry = SimpleNamespace(plugin=lambda key: None)
    prepared = SimpleNamespace(connector_key="x", installation_id=uuid4())

    def prepare(db: Any, binding: Any, command: dict, **over: Any) -> Any:
        asked.append(command)
        return prepared

    monkeypatch.setattr(tracking, "connector_registry", lambda: registry)
    monkeypatch.setattr(tracking, "capability_registry", lambda: None)
    monkeypatch.setattr(tracking, "prepare_query", prepare)
    monkeypatch.setattr(tracking, "execute_prepared_query", lambda *a, **k: answer)
    monkeypatch.setattr(tracking, "running_in_task", nullcontext)
    monkeypatch.setattr(tracking, "session_slot", lambda *a: nullcontext())
    return asked


def _sessions(db: Any) -> SimpleNamespace:
    @contextmanager
    def transaction() -> Iterator[Any]:
        yield db

    return SimpleNamespace(transaction=transaction)


def _read(monkeypatch: pytest.MonkeyPatch, vehicle: Any) -> datetime:
    """One read; the start of what was asked."""
    asked = _connector(monkeypatch, [])
    monkeypatch.setattr(tracking, "_keep", lambda *a: None)
    monkeypatch.setattr(tracking, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(tracking, "_floor", lambda *a: None)
    db = SimpleNamespace(get=lambda *a: vehicle)
    assert tracking._read_one(_sessions(db), _TENANT, vehicle.id, uuid4())
    return tracking._instant(asked[0]["from"])


def test_a_first_read_asks_from_now(monkeypatch: pytest.MonkeyPatch) -> None:
    vehicle = _vehicle()
    before = datetime.now(UTC)

    since = _read(monkeypatch, vehicle)

    assert since >= before
    assert vehicle.positions_from == since


def test_the_overlap_never_passes_where_reading_began(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    began = datetime.now(UTC) - timedelta(minutes=5)
    vehicle = _vehicle(positions_read_at=began, positions_from=began)

    assert _read(monkeypatch, vehicle) == began


def test_a_long_reading_still_asks_a_little_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    read = now - timedelta(minutes=5)
    vehicle = _vehicle(positions_read_at=read, positions_from=now - timedelta(days=9))

    assert _read(monkeypatch, vehicle) == read - tracking._OVERLAP


def test_another_tracker_starts_again() -> None:
    now = datetime.now(UTC)
    vehicle = Vehicle(tracker_ref="one")
    vehicle.positions_read_at = vehicle.positions_from = now
    vehicle.tracker_ref = "one"
    assert vehicle.positions_read_at == now

    vehicle.tracker_ref = "two"

    assert vehicle.positions_read_at is None and vehicle.positions_from is None


class _Store(Session):
    """Positioning's tables are real; the vehicle is handed over as it is."""

    vehicle: Any = None

    def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        first = statement.column_descriptions[0]
        if first["entity"] is Vehicle:
            whole = first["expr"] is Vehicle
            found = self.vehicle if whole else self.vehicle.id
            return type("Found", (list,), {"all": lambda self: list(self)})([found])
        return super().scalars(statement, *args, **kwargs)


@pytest.fixture
def store() -> Iterator[_Store]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_pos": None}},
    )
    for model in TENANT_MODELS:
        model.__table__.create(engine)
    record_app_key(engine)
    with _Store(engine) as session:
        yield session


@pytest.mark.parametrize(("age", "kept"), [(29, True), (31, False)])
def test_positions_are_kept_and_go_after_their_days(
    monkeypatch: pytest.MonkeyPatch, store: _Store, age: int, kept: bool
) -> None:
    # switched off: nothing is asked, and what is too old still goes
    settings = {
        TRACKING_KEEP_DAYS: 30,
        TRACKING_ON: False,
        TRACKING_OUTSIDE_HOURS: True,
    }
    monkeypatch.setattr(tracking, "resolve", lambda db, spec, **k: settings[spec])
    monkeypatch.setattr(tracking, "calendar_for", lambda *a: None)
    then = datetime.now(UTC) - timedelta(days=age)
    store.vehicle = vehicle = _vehicle(positions_read_at=then, positions_from=then)
    place = {
        "provider_position_ref": "1",
        "observed_at": then.isoformat(),
        "latitude": 1.0,
        "longitude": 2.0,
        "valid": True,
    }
    early = {
        **place,
        "provider_position_ref": "0",
        "observed_at": (then - timedelta(minutes=1)).isoformat(),
    }
    tracking._keep(store, _TENANT, vehicle, [early, place], then, then)

    def trail() -> list:
        return list(
            get_trail(
                store,
                scope=TenantScope(_TENANT),
                tracked_unit_id=vehicle.id,
                limit=10,
            )
        )

    assert len(trail()) == 1  # nothing from before what was asked for

    run = (_sessions(store), None, SimpleNamespace(tenant_id=_TENANT))
    tracking.read_positions(*run)
    assert len(trail()) == 1  # reading deletes nothing
    tracking.forget_positions(*run)

    assert bool(trail()) is kept
    last = get_current_position(
        store, scope=TenantScope(_TENANT), tracked_unit_id=vehicle.id
    )
    assert (last is not None and last.latitude is not None) is kept
    assert vehicle.positions_read_at is None


@pytest.mark.parametrize("held", [False, True])
def test_deleting_asks_no_link_and_a_legal_hold_stops_it(
    monkeypatch: pytest.MonkeyPatch, store: _Store, held: bool
) -> None:
    # nothing of the tracking link is asked: not its switch, not a connection,
    # not the tracker
    monkeypatch.setattr(tracking, "resolve", lambda db, spec, **k: 30)
    monkeypatch.setattr(tracking, "_bindings", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(tracking, "_read_one", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(service, "removal_held", lambda *a: held)
    old, new = (datetime.now(UTC) - timedelta(days=days) for days in (31, 1))
    store.vehicle = vehicle = _vehicle()
    for number, at in enumerate((old, new)):
        monkeypatch.setattr(tracking, "calendar_for", lambda *a: None)
        place = {
            "provider_position_ref": str(number),
            "observed_at": at.isoformat(),
            "latitude": 1.0,
            "longitude": 2.0,
            "valid": True,
        }
        tracking._keep(store, _TENANT, vehicle, [place], at, at)

    tracking.forget_positions(
        _sessions(store), None, SimpleNamespace(tenant_id=_TENANT)
    )

    left = get_trail(
        store, scope=TenantScope(_TENANT), tracked_unit_id=vehicle.id, limit=10
    )
    assert len(list(left)) == (2 if held else 1)


def test_the_deleting_is_a_job_no_switch_holds_back() -> None:
    jobs = {job.code: job for job in tracking.module.jobs}
    forget = jobs["forget_vehicle_positions"]

    assert forget.even_off and forget.interval_seconds == 3600
    assert not jobs["read_vehicle_positions"].even_off


def test_nothing_from_before_the_connection_was_switched_on_again() -> None:
    # D-1177: paused and resumed; the newer of the two times is the floor
    now = datetime.now(UTC)
    bound = SimpleNamespace(installation_id=uuid4(), enabled_at=now)
    held = SimpleNamespace(enabled_at=(now - timedelta(hours=1)).replace(tzinfo=None))
    rows = iter((bound, held))
    db = SimpleNamespace(get=lambda *a: next(rows))

    assert max(tracking._switched_on(db, _TENANT, uuid4())) == now


def test_a_read_after_a_pause_asks_from_the_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    resumed = now - timedelta(minutes=2)
    vehicle = _vehicle(
        positions_read_at=now - timedelta(hours=5),
        positions_from=now - timedelta(days=2),
    )
    asked = _connector(monkeypatch, [])
    monkeypatch.setattr(tracking, "_keep", lambda *a: None)
    monkeypatch.setattr(tracking, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(tracking, "_floor", lambda *a: resumed)
    db = SimpleNamespace(get=lambda *a: vehicle)

    assert tracking._read_one(_sessions(db), _TENANT, vehicle.id, uuid4())

    assert tracking._instant(asked[0]["from"]) >= resumed - timedelta(seconds=1)
    assert vehicle.positions_from == resumed


def test_the_connector_takes_what_a_first_read_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-1384: a first read starts now, and the connector refuses an empty
    span. The words asked go to the real handler; the tracker is made up."""
    vehicle = _vehicle()
    asked = _connector(monkeypatch, [])
    monkeypatch.setattr(tracking, "_keep", lambda *a: None)
    monkeypatch.setattr(tracking, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(tracking, "_floor", lambda *a: None)

    device = {"id": 42, "uniqueId": "made-up", "name": "Made up"}

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                headers={"set-cookie": "JSESSIONID=one; Path=/; HttpOnly"},
                json={"id": 1},
            )
        if request.url.path == "/api/devices":
            return httpx.Response(200, json=[device])
        return httpx.Response(200, json=[])

    handler = TraccarPlugin(transport=httpx.MockTransport(respond)).request_handler_for(
        HISTORY_CAPABILITY_ID
    )
    monkeypatch.setattr(
        tracking,
        "execute_prepared_query",
        lambda *a, **k: handler.query(
            QueryRequest(
                installation_id=uuid4(),
                capability_id=HISTORY_CAPABILITY_ID,
                payload=asked[-1],
                config={
                    "base_url": ORIGIN,
                    "connect_timeout_seconds": 2.5,
                    "read_timeout_seconds": 8.0,
                },
                secrets={
                    SERVICE_EMAIL: "service@example.invalid",
                    SERVICE_PASSWORD_BINDING: "made-up-password",
                },
            )
        ),
    )
    db = SimpleNamespace(get=lambda *a: vehicle)

    assert tracking._read_one(_sessions(db), _TENANT, vehicle.id, uuid4())
    assert vehicle.positions_note is None
    assert vehicle.positions_read_at is not None
