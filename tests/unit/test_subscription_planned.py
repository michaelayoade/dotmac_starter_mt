"""A chosen last day: planned once, never in the past, and said to listeners."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import Act
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import actions
from dotmac_subscriptions.manifest import module
from dotmac_subscriptions.status_events import STATUS_EVENT

NOW = datetime(2026, 4, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(actions, "object_session", lambda record: object())
    monkeypatch.setattr(actions, "company_day", lambda db, t, at: at.date())
    # notice is not enforced unless the company says so
    monkeypatch.setattr(
        actions, "_setting", stand_in(actions._setting, lambda *a: False)
    )


def _record(**values: object) -> SimpleNamespace:
    held = {
        "tenant_id": None,
        "planned_step": None,
        "planned_on": None,
        "planned_reason": None,
        "end_asked_on": None,
    }
    return SimpleNamespace(**{**held, **values})


def _act(day: str, reason: str = "asked") -> Act:
    return Act(None, reason, values={"last_day": day})


def test_an_end_is_planned_for_today_or_later() -> None:
    record = _record()
    with pytest.raises(ConflictError):
        actions._planned("end")(None, record, _act("2026-04-09"), NOW)
    actions._planned("end")(None, record, _act("2026-04-30"), NOW)
    assert (record.planned_step, record.planned_on) == ("end", date(2026, 4, 30))


def test_one_kind_of_step_is_planned_at_a_time() -> None:
    record = _record(planned_step="suspend")
    with pytest.raises(ConflictError):
        actions._planned("end")(None, record, _act("2026-04-30"), NOW)
    actions._kept_running(None, record, _act("2026-04-30"), NOW)
    assert record.planned_step is None


def test_asking_to_end_plans_the_end_and_stops_nothing_now(monkeypatch) -> None:
    monkeypatch.setattr(
        actions, "_setting", stand_in(actions._setting, lambda *a: True)
    )  # enforced
    record = _record(notice_days=30)
    with pytest.raises(ConflictError):
        actions._asked_to_end(None, record, _act("2026-05-01"), NOW)
    actions._asked_to_end(None, record, _act("2026-05-10"), NOW)
    assert record.end_asked_on == date(2026, 5, 10)
    assert (record.planned_step, record.planned_on) == ("end", date(2026, 5, 10))


def test_the_status_event_is_declared() -> None:
    assert STATUS_EVENT in module.outbox_event_types


def test_a_customer_neither_moves_nor_drops_an_end_staff_planned() -> None:
    record = _record(planned_step="end", planned_reason="not paid")
    with pytest.raises(ConflictError):
        actions._asked_to_end(None, record, _act("2026-05-10"), NOW)
    assert actions._not_asked(None, record)


def test_their_own_end_can_be_withdrawn_until_the_day() -> None:
    record = _record(
        planned_step="end",
        planned_on=date(2999, 1, 1),
        planned_reason=actions.BY_CUSTOMER,
        end_asked_on=date(2999, 1, 1),
    )
    assert actions._not_asked(None, record) is None
    actions._withdrawn(None, record, _act("2999-01-01"), NOW)
    assert record.planned_on is None and record.end_asked_on is None
