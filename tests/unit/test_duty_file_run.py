"""One sent file that cannot be settled stops no other."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import duty_file

NOW = datetime(2026, 3, 2, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duty_file, "company_day", lambda db, tenant, at: at.date())


def test_one_file_that_cannot_be_settled_stops_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    seen = []

    def settle(db: object, tenant: object, row_id: uuid.UUID, now: object) -> None:
        seen.append(row_id)
        if row_id == first:
            raise RuntimeError("stuck")

    db = SimpleNamespace(scalars=lambda query: [first, second])
    sessions = SimpleNamespace(transaction=lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(duty_file, "settle", settle)
    monkeypatch.setattr(duty_file, "waiting", lambda *a, **k: [])
    monkeypatch.setattr(duty_file, "_first_run", lambda *a: None)
    duty_file.run_duty_files(
        sessions,
        SimpleNamespace(tenant_id=uuid.uuid4()),
        SimpleNamespace(started_at=NOW),
    )
    assert seen == [first, second]
