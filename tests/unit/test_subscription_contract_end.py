"""A service under a signed contract ends on the contract's day.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import Act
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import actions, contract_end

NOW = datetime(2026, 4, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _stands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actions, "object_session", lambda record: object())
    monkeypatch.setattr(actions, "company_day", lambda db, t, at: at.date())
    monkeypatch.setattr(
        actions, "_setting", stand_in(actions._setting, lambda *a: True)
    )
    monkeypatch.setattr(contract_end, "_ASK", [])


def _record() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=None,
        notice_days=30,
        planned_step=None,
        planned_on=None,
        planned_reason=None,
        end_asked_on=None,
    )


def _ask(record: SimpleNamespace, day: str) -> None:
    act = Act(None, "asked", values={"last_day": day})
    actions._asked_to_end(None, record, act, NOW)


def test_the_contract_day_stands_over_the_notice() -> None:
    contract_end.bind_contract_end(
        lambda *a: SimpleNamespace(last_day=date(2026, 12, 31))
    )
    record = _record()
    with pytest.raises(ConflictError, match="Under contract"):
        _ask(record, "2026-06-01")
    _ask(record, "2026-12-31")
    assert record.planned_on == date(2026, 12, 31)


@pytest.mark.parametrize("bound", [None, lambda *a: None])
def test_without_a_contract_the_notice_of_the_service_stands(bound) -> None:
    contract_end.bind_contract_end(bound)
    record = _record()
    with pytest.raises(ConflictError, match="notice"):
        _ask(record, "2026-05-01")
    _ask(record, "2026-05-10")


@pytest.mark.parametrize(
    ("last_day", "warned"), [(None, True), ("2026-06-01", True), ("2027-01-01", False)]
)
def test_staff_are_warned_and_not_refused(monkeypatch, last_day, warned) -> None:
    monkeypatch.setattr(contract_end, "company_day", lambda db, t, at: at.date())
    contract_end.bind_contract_end(
        lambda *a: SimpleNamespace(last_day=date(2026, 12, 31))
    )
    ctx = SimpleNamespace(db=None, tenant_id=None, now=NOW)
    values = {} if last_day is None else {"last_day": last_day}
    shown = contract_end.contract_warning(ctx, str(uuid.uuid4()), values)
    assert bool(shown.rows) is warned
