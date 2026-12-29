"""Planned or moved is told every time it changes: there and back again, and
with no technician yet. Written new, not run.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_work_orders import notices

_NINE = datetime(2026, 1, 5, 9, tzinfo=UTC)


def _told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    said: list[dict[str, Any]] = []
    monkeypatch.setattr(notices, "object_session", lambda _row: object())
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(notices.raise_notice, lambda *a, **k: said.append(k)),
    )
    return said


def _visit(installer: uuid.UUID | None) -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        public_id="V-1",
        customer_id=uuid.uuid4(),
        installer_id=installer,
        scheduled_start=_NINE,
    )


def test_back_to_the_first_time_is_told_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _told(monkeypatch)
    row = _visit(uuid.uuid4())
    notices._tell(row, _NINE, "")
    notices._tell(row, _NINE, "moved back")
    assert said[0]["key"] != said[1]["key"]


def test_the_customer_hears_without_a_technician(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = _told(monkeypatch)
    row = _visit(None)
    notices._tell(row, _NINE, "")
    assert said[0]["audiences"] == {"customer": [row.customer_id], "installer": []}
    row.installer_id = uuid.uuid4()
    notices._given(row)
    assert said[1]["audiences"] == {"customer": [], "installer": [row.installer_id]}
