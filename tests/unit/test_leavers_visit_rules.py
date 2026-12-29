"""Rules for visits leave out who has left and judge "away" at the time of the
visit (W2, W3)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_workforce import candidates


def test_without_employment_records_nobody_has_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(candidates, "employment_road", lambda: None)
    moment = datetime(2027, 1, 4, tzinfo=UTC)
    assert candidates.gone_by(None, uuid.uuid4(), [uuid.uuid4()], moment) == set()


def test_the_time_of_the_work_is_taken() -> None:
    moment = datetime(2027, 1, 4, tzinfo=UTC)
    assert candidates.WorkforceCandidates(at=moment)._at == moment
