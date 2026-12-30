"""D-739: the two times of a correction are judged together, also with a time
that was there already. Not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_people import work

_ON = date(2026, 3, 2)


@pytest.fixture(autouse=True)
def _made(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work, "company_zone", lambda *a: ZoneInfo("UTC"))
    monkeypatch.setattr(work, "resolve", lambda *a, **k: 16)


@pytest.mark.parametrize(
    ("noted", "came", "left", "refused", "said"),
    [
        (None, time(9), time(5), True, "09:00 to 05:00 next day, 20 hours"),
        (None, time(22), time(6), False, "22:00 to 06:00 next day, 8 hours"),
        # the coming time was there already
        (datetime(2026, 3, 2, 9, tzinfo=UTC), None, time(5), True, ""),
        (datetime(2026, 3, 2, 22, tzinfo=UTC), None, time(6), False, ""),
    ],
)
def test_a_night_is_filled_within_the_limit(
    monkeypatch: pytest.MonkeyPatch,
    noted: datetime | None,
    came: time | None,
    left: time,
    refused: bool,
    said: str,
) -> None:
    day = None if noted is None else SimpleNamespace(came_at=noted, left_at=None)
    monkeypatch.setattr(work, "_day_of", lambda *a: day)
    pair = work._pair(None, uuid4(), uuid4(), _ON, came, left)  # type: ignore[arg-type]
    if refused:
        with pytest.raises(work.Refused):
            work._judge_times(None, uuid4(), *pair)  # type: ignore[arg-type]
    else:
        work._judge_times(None, uuid4(), *pair)  # type: ignore[arg-type]
    if said:
        row = SimpleNamespace(
            tenant_id=uuid4(),
            employee_id=uuid4(),
            from_day=_ON,
            came_time=came,
            left_time=left,
        )
        assert work.times_asked(None, row) == said  # type: ignore[arg-type]


@pytest.mark.parametrize(("noted", "allowed"), [(9, False), (22, True)])
def test_asking_and_approving_judge_the_noted_time(
    monkeypatch: pytest.MonkeyPatch, noted: int, allowed: bool
) -> None:
    """Through the two commands: a leaving time beside a coming time already
    noted."""
    came = datetime(2026, 3, 2, noted, tzinfo=UTC)
    day = SimpleNamespace(came_at=came, left_at=None, status=None, noted=None)
    employee = SimpleNamespace(id=uuid4(), party_id=uuid4())
    for name, value in {
        "staff_of": lambda *a: employee,
        "works_here": lambda *a: True,
        "manager_to_ask": lambda *a: uuid4(),
        "today": lambda: date(2026, 3, 4),
        "_locked": lambda *a: employee,
        "_may_decide": lambda *a, **k: None,
        "_record": lambda *a: None,
        "_posts_passed": lambda *a: None,
        "_day_of": lambda *a: day,
    }.items():
        monkeypatch.setattr(work, name, value)
    saved: list[object] = []
    db = SimpleNamespace(
        add=saved.append, flush=lambda: None, scalar=lambda query: saved[0]
    )
    tenant = uuid4()

    def ask() -> None:
        work.ask_correction(
            db,  # type: ignore[arg-type]
            tenant_id=tenant,
            actor=employee.party_id,
            first=_ON,
            last=_ON,
            explanation="made up",
            left=time(6),
        )

    def approve() -> None:
        work.decide_correction(
            db,  # type: ignore[arg-type]
            tenant_id=tenant,
            actor=uuid4(),
            correction_id=uuid4(),
            approve=True,
            any_of=True,
            manager=False,
        )

    if allowed:
        ask()
        approve()
        assert day.left_at == datetime(2026, 3, 3, 6, tzinfo=UTC)
        return
    with pytest.raises(work.Refused):
        ask()
    assert not saved
    # asked before the coming time was noted: approval judges it again
    saved.append(
        SimpleNamespace(
            tenant_id=tenant,
            employee_id=employee.id,
            from_day=_ON,
            came_time=None,
            left_time=time(6),
            ask=work.AttendanceAsk.CORRECTION,
            status=work.CorrectionStatus.SUBMITTED,
            asked_party_id=None,
        )
    )
    with pytest.raises(work.Refused):
        approve()
    assert day.left_at is None
