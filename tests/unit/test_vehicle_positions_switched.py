"""Nothing driven while reading was off is fetched or kept, also when it went
off and on between two runs or during one (D-1069). Written new, not run.

Real: the reading of one vehicle and the settings' history. Stood in: the
connector's answer, the switch, and since when a module is back."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_assets import tracking
from dotmac_assets.settings import SETTINGS_DOMAIN, TRACKING_ON, TRACKING_OUTSIDE_HOURS
from dotmac_integration.spi import QueryStatus
from dotmac_kernel.settings_models import (
    DomainSetting,
    DomainSettingHistory,
    SettingChangeAction,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.record_app_key import record_app_key

_TENANT = uuid4()


@pytest.fixture
def history() -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    DomainSetting.__table__.create(engine)
    DomainSettingHistory.__table__.create(engine)
    record_app_key(engine)
    with Session(engine) as session:
        yield session


def _changed(
    db: Session,
    spec: Any,
    at: datetime,
    before: str = "False",
    after: str = "True",
    tenant: Any = _TENANT,
) -> None:
    db.add(
        DomainSettingHistory(
            tenant_id=tenant,
            domain=str(SETTINGS_DOMAIN),
            key=spec.key,
            action=SettingChangeAction.update,
            value_before=before,
            value_after=after,
            changed_at=at,
        )
    )
    db.flush()


@pytest.fixture
def back(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Since when each module is back; none at the start."""
    said: dict[str, str] = {}
    monkeypatch.setattr(tracking, "away", lambda _db, code: ("", said.get(code, "")))
    return said


def _read(
    monkeypatch: pytest.MonkeyPatch, db: Session, vehicle: Any, on: bool = True
) -> list[datetime]:
    """One read of one vehicle; the starts that were asked for."""
    asked: list[dict] = []
    answer = SimpleNamespace(
        status=QueryStatus.SUCCEEDED, observation={"positions": []}
    )
    prepared = SimpleNamespace(connector_key="x", installation_id=uuid4())

    def prepare(_db: Any, _binding: Any, command: dict, **_: Any) -> Any:
        asked.append(command)
        return prepared

    monkeypatch.setattr(
        tracking,
        "connector_registry",
        lambda: SimpleNamespace(plugin=lambda key: None),
    )
    monkeypatch.setattr(tracking, "capability_registry", lambda: None)
    monkeypatch.setattr(tracking, "prepare_query", prepare)
    monkeypatch.setattr(tracking, "execute_prepared_query", lambda *a, **k: answer)
    monkeypatch.setattr(tracking, "running_in_task", nullcontext)
    monkeypatch.setattr(tracking, "session_slot", lambda *a: nullcontext())
    monkeypatch.setattr(tracking, "resolve", lambda *a, **k: on)
    monkeypatch.setattr(tracking, "_keep", lambda *a: None)
    monkeypatch.setattr(db, "get", lambda *a: vehicle)

    @contextmanager
    def transaction() -> Iterator[Any]:
        yield db

    sessions = SimpleNamespace(transaction=transaction)
    read = tracking._read_one(sessions, _TENANT, vehicle.id, uuid4())
    assert read is on
    return [tracking._instant(command["from"]) for command in asked]


def _vehicle(read: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tracker_ref="made-up",
        positions_read_at=read,
        positions_from=read - timedelta(days=9),
        positions_note=None,
    )


@pytest.mark.parametrize("tenant", [_TENANT, None])
def test_off_and_on_between_two_runs_starts_from_the_switch(
    monkeypatch: pytest.MonkeyPatch, history: Session, back: dict, tenant: Any
) -> None:
    now = datetime.now(UTC)
    on = now - timedelta(minutes=1)
    _changed(history, TRACKING_ON, now - timedelta(minutes=4), "True", "False", tenant)
    _changed(history, TRACKING_ON, on, tenant=tenant)
    vehicle = _vehicle(now - timedelta(minutes=5))

    assert _read(monkeypatch, history, vehicle) == [on]
    assert vehicle.positions_from == on


def test_a_save_of_the_same_value_and_another_company_move_nothing(
    monkeypatch: pytest.MonkeyPatch, history: Session, back: dict
) -> None:
    now = datetime.now(UTC)
    _changed(history, TRACKING_ON, now - timedelta(minutes=1), "True", "True")
    _changed(history, TRACKING_ON, now - timedelta(minutes=2), tenant=uuid4())
    read = now - timedelta(minutes=5)

    asked = _read(monkeypatch, history, _vehicle(read))

    assert asked == [read - tracking._OVERLAP]


@pytest.mark.parametrize(
    "code", ["assets_tracking", "assets", "integration", "positioning"]
)
def test_a_module_off_and_on_starts_from_its_return(
    monkeypatch: pytest.MonkeyPatch, history: Session, back: dict, code: str
) -> None:
    now = datetime.now(UTC)
    returned = now - timedelta(minutes=2)
    back[code] = returned.isoformat()
    vehicle = _vehicle(now - timedelta(hours=3))

    assert _read(monkeypatch, history, vehicle) == [returned]


def test_evenings_allowed_count_only_from_now_on(
    monkeypatch: pytest.MonkeyPatch, history: Session, back: dict
) -> None:
    now = datetime.now(UTC)
    allowed = now - timedelta(minutes=1)
    _changed(history, TRACKING_OUTSIDE_HOURS, allowed)

    asked = _read(monkeypatch, history, _vehicle(now - timedelta(minutes=5)))

    assert asked == [allowed]


def test_switched_off_during_a_run_nothing_more_is_asked(
    monkeypatch: pytest.MonkeyPatch, history: Session, back: dict
) -> None:
    vehicle = _vehicle(datetime.now(UTC) - timedelta(minutes=5))

    assert _read(monkeypatch, history, vehicle, on=False) == []
