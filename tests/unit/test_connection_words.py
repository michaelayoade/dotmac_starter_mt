"""Why a service is off, said only where it is true. Written new, not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_services import connection
from dotmac_services.contracts import CauseKind, ServiceStatus

_NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _facts(
    monkeypatch: pytest.MonkeyPatch, status: ServiceStatus, until: datetime | None
) -> list[tuple[str, str]]:
    monkeypatch.setattr(
        connection,
        "standing_causes",
        lambda *_: [
            SimpleNamespace(kind=CauseKind.NOT_PAID),
            SimpleNamespace(kind=CauseKind.LIMIT),
        ],
    )
    monkeypatch.setattr(connection, "resolve_value", lambda *a, **k: 30)
    monkeypatch.setattr(connection, "_partners", list)
    row: Any = SimpleNamespace(
        id=uuid.uuid4(),
        status=status,
        why_off="not_paid",
        off_since=None,
        override_until=until,
        device_ref=None,
        served_from_ref=None,
    )
    db: Any = SimpleNamespace(scalar=lambda *_: None)
    found = connection.facts(db, uuid.uuid4(), row, _NOW)
    return [(one["code"], one["state"]) for one in found]


def test_a_new_service_is_not_blamed_on_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _facts(monkeypatch, ServiceStatus.ORDERED, None) == [("service", "new")]


def test_what_an_override_covers_is_not_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    covered = _facts(monkeypatch, ServiceStatus.SUSPENDED, _NOW + timedelta(days=1))
    assert covered == [("service", "bad")]
    over = _facts(monkeypatch, ServiceStatus.SUSPENDED, _NOW - timedelta(days=1))
    assert over == [("account", "bad"), ("data", "bad"), ("service", "bad")]
