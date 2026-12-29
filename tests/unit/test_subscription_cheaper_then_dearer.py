"""D-903: 16,000 paid for April; on the 11th down to 10,000 and back up the
same hour, before the charge run credited the 4,000. The way back up is refused
until it is credited: without that it asked nothing.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import plan_change

TENANT = uuid.uuid4()
CHANGED = datetime(2026, 4, 11, tzinfo=UTC)
ENDS = datetime(2026, 5, 1, tzinfo=UTC)


def _say(monkeypatch, waiting, on: bool) -> None:
    monkeypatch.setattr(plan_change, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(
        plan_change, "may_charge", stand_in(plan_change.may_charge, lambda *a: on)
    )
    db = SimpleNamespace(scalar=lambda *a: waiting)
    plan_change._say_uncredited(db, TENANT, uuid.uuid4(), 1, ENDS, 0)


def test_nothing_waiting_refuses_nothing(monkeypatch) -> None:
    _say(monkeypatch, None, True)


@pytest.mark.parametrize(
    ("on", "words"),
    [(True, "after the next charge run"), (False, "charging was not on")],
)
def test_the_refusal_says_when(monkeypatch, on, words) -> None:
    with pytest.raises(ConflictError, match=words) as said:
        _say(monkeypatch, CHANGED, on)
    assert "01 May 2026" in str(said.value)
